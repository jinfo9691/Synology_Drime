#!/usr/bin/env python3
"""Build the DrimeSync SPK.

    python build/build_spk.py [--version 1.0.0] [--build 0001] [--skip-rclone]

The result is ``build/DrimeSync-<version>-<build>.spk``.

Layout of the generated package::

    INFO                       package metadata
    scripts/                   pre/post install hooks
    package.tgz                payload, extracted into /var/packages/DrimeSync/target
        app/                   the Python service and the web interface
        bin/rclone-linux-*     the rclone binaries for both architectures

A ``.spk`` is an **uncompressed** tar archive - DSM rejects gzipped archives
with "the package file format is incorrect". Only ``package.tgz`` inside it is
gzipped. The ``INFO`` file has to be the first entry so that DSM can read the
metadata without unpacking everything.

File modes are set explicitly: the build runs on Windows, where ``os.stat``
never reports an execute bit, so anything that has to run on the NAS
(``scripts/*`` and ``bin/rclone-*``) must be forced to 0755 in the archive.
"""

import argparse
import hashlib
import io
import os
import shutil
import sys
import tarfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUILD_DIR = os.path.join(ROOT, "build")
STAGE_DIR = os.path.join(BUILD_DIR, "stage")
PACKAGING_DIR = os.path.join(ROOT, "packaging")


def _tar_filter(tarinfo):
    """Keep the archive deterministic and free of owner information."""
    tarinfo.uid = 0
    tarinfo.gid = 0
    tarinfo.uname = "root"
    tarinfo.gname = "root"
    tarinfo.mtime = int(time.time())
    if tarinfo.isdir():
        tarinfo.mode = 0o755
    elif tarinfo.mode & 0o111:
        tarinfo.mode = 0o755
    else:
        tarinfo.mode = 0o644
    return tarinfo


def _mode_for(arcname):
    """Everything that has to be executed on the NAS gets 0755."""
    if arcname.startswith("scripts/") or arcname.startswith("bin/"):
        return 0o755
    return 0o644


def _normalize(tarinfo):
    tarinfo.uid = 0
    tarinfo.gid = 0
    tarinfo.uname = "root"
    tarinfo.gname = "root"
    tarinfo.mtime = int(time.time())
    return tarinfo


def _add_file(tar, path, arcname, mode=None):
    info = tar.gettarinfo(path, arcname)
    _normalize(info)
    info.mode = mode if mode is not None else _mode_for(arcname)
    with open(path, "rb") as handle:
        tar.addfile(info, handle)


def _add_dir(tar, path, arcname):
    info = tar.gettarinfo(path, arcname)
    _normalize(info)
    info.mode = 0o755
    tar.addfile(info)


def _add_tree(tar, source_dir, arcname):
    for root, dirs, files in os.walk(source_dir):
        dirs.sort()
        rel_root = os.path.relpath(root, source_dir)
        target_base = arcname if rel_root == "." else os.path.join(
            arcname, rel_root.replace(os.sep, "/"))
        _add_dir(tar, root, target_base)
        for name in sorted(files):
            full = os.path.join(root, name)
            arc = os.path.join(target_base, name).replace(os.sep, "/")
            _add_file(tar, full, arc)


def build_payload(stage, skip_rclone=False):
    """Create ``package.tgz`` with the application payload."""
    payload_dir = os.path.join(stage, "payload")
    if os.path.isdir(payload_dir):
        shutil.rmtree(payload_dir)
    os.makedirs(os.path.join(payload_dir, "bin"), exist_ok=True)

    app_src = os.path.join(ROOT, "app")
    app_dst = os.path.join(payload_dir, "app")
    shutil.copytree(
        app_src, app_dst,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".pytest_cache"),
    )

    missing = []
    for target in ("rclone-linux-amd64", "rclone-linux-arm64"):
        source = os.path.join(ROOT, "bin", target)
        destination = os.path.join(payload_dir, "bin", target)
        if not os.path.isfile(source):
            missing.append(target)
            continue
        if skip_rclone:
            continue
        shutil.copy2(source, destination)
        os.chmod(destination, 0o755)

    if missing and not skip_rclone:
        raise SystemExit(
            "Missing rclone binaries: %s\n"
            "Run: python tools/fetch_rclone.py" % ", ".join(missing)
        )
    if missing:
        print("WARNING: building without %s" % ", ".join(missing))

    tgz_path = os.path.join(stage, "package.tgz")
    with tarfile.open(tgz_path, "w:gz", format=tarfile.GNU_FORMAT) as tar:
        tar.add(os.path.join(payload_dir, "app"), arcname="app", filter=_tar_filter)
        bin_dir = os.path.join(payload_dir, "bin")
        if os.path.isdir(bin_dir):
            for name in sorted(os.listdir(bin_dir)):
                _add_file(tar, os.path.join(bin_dir, name), "bin/%s" % name, 0o755)
    return tgz_path


def _md5(path):
    digest = hashlib.md5()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _info_fields():
    """Read the key="value" pairs of packaging/INFO."""
    fields = {}
    with open(os.path.join(PACKAGING_DIR, "INFO"), encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            fields[key.strip()] = value.strip().strip('"')
    return fields


def _stage_info(stage, package_tgz, version=None):
    """Write the staged INFO file.

    DSM verifies the ``checksum`` field against package.tgz, so the MD5 is
    computed here instead of being hard coded in packaging/INFO.
    """
    source = os.path.join(PACKAGING_DIR, "INFO")
    target = os.path.join(stage, "INFO")
    with open(source, "r", encoding="utf-8") as handle:
        lines = handle.read().splitlines()
    lines = [line for line in lines if not line.startswith("checksum=")]
    if version:
        lines = [line for line in lines if not line.startswith("version=")]
        lines.append('version="%s"' % version)
    lines.append('checksum="%s"' % _md5(package_tgz))
    with open(target, "w", encoding="utf-8", newline="\n") as handle:
        handle.write("\n".join(lines) + "\n")
    return target


def build_spk(version, skip_rclone=False):
    if os.path.isdir(STAGE_DIR):
        shutil.rmtree(STAGE_DIR)
    os.makedirs(STAGE_DIR, exist_ok=True)

    tgz_path = build_payload(STAGE_DIR, skip_rclone=skip_rclone)

    # Copy the metadata and the hook scripts into the staging directory.
    _stage_info(STAGE_DIR, tgz_path, version=version)
    scripts_src = os.path.join(PACKAGING_DIR, "scripts")
    scripts_dst = os.path.join(STAGE_DIR, "scripts")
    os.makedirs(scripts_dst, exist_ok=True)
    for name in sorted(os.listdir(scripts_src)):
        source = os.path.join(scripts_src, name)
        target = os.path.join(scripts_dst, name)
        shutil.copy2(source, target)
        os.chmod(target, 0o755)

    # conf/ carries the privilege declaration that DSM 7 requires; without it
    # the package is treated as a root package and the installation is
    # refused with "the package runs with root privileges".
    conf_src = os.path.join(PACKAGING_DIR, "conf")
    conf_dst = os.path.join(STAGE_DIR, "conf")
    os.makedirs(conf_dst, exist_ok=True)
    for name in sorted(os.listdir(conf_src)):
        source = os.path.join(conf_src, name)
        if os.path.isfile(source):
            shutil.copy2(source, os.path.join(conf_dst, name))

    for optional in ("WIZARD_UIFILES", "ui"):
        source = os.path.join(PACKAGING_DIR, optional)
        if os.path.isdir(source):
            shutil.copytree(source, os.path.join(STAGE_DIR, optional))

    tgz_source = tgz_path
    tgz_target = os.path.join(STAGE_DIR, "package.tgz")
    if os.path.abspath(tgz_source) != os.path.abspath(tgz_target):
        shutil.copy2(tgz_source, tgz_target)

    spk_path = os.path.join(BUILD_DIR, "DrimeSync-%s.spk" % version)
    # "w" - the SPK itself must NOT be gzipped, otherwise DSM refuses it with
    # "the package file format is incorrect".
    with tarfile.open(spk_path, "w", format=tarfile.GNU_FORMAT) as tar:
        # INFO first - DSM expects the metadata at the beginning.
        _add_file(tar, os.path.join(STAGE_DIR, "INFO"), "INFO", 0o644)
        for name in sorted(os.listdir(STAGE_DIR)):
            if name in ("INFO", "payload"):
                # "payload" is the staging area of package.tgz - it must not
                # be shipped twice or the SPK doubles in size.
                continue
            full = os.path.join(STAGE_DIR, name)
            if os.path.isdir(full):
                _add_tree(tar, full, name)
            else:
                _add_file(tar, full, name)

    return spk_path


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", default=None,
                        help="version to stamp into INFO (default: packaging/INFO)")
    parser.add_argument("--build", default=None,
                        help="build number (default: packaging/INFO)")
    parser.add_argument("--skip-rclone", action="store_true",
                        help="build without the rclone binaries (for testing)")
    args = parser.parse_args(argv)

    fields = _info_fields()
    version = args.version or fields.get("version", "1.0.0-0001")
    if args.build:
        version = "%s-%s" % (version.split("-")[0], args.build)

    os.makedirs(BUILD_DIR, exist_ok=True)
    spk = build_spk(version, skip_rclone=args.skip_rclone)
    size = os.path.getsize(spk)
    print("Built %s (%.1f MiB)" % (spk, size / 1048576.0))

    # Sanity check: the SPK must be a plain (uncompressed) tar with INFO first.
    with open(spk, "rb") as handle:
        magic = handle.read(2)
    if magic == b"\x1f\x8b":
        print("ERROR: the SPK is gzipped; DSM only accepts a plain tar",
              file=sys.stderr)
        return 1
    with tarfile.open(spk, "r") as tar:
        names = tar.getnames()
    for required in ("INFO", "package.tgz", "scripts/start-stop-status",
                     "conf/privilege", "conf/PKG_DEPS", "conf/PKG_CONX",
                     "conf/resource"):
        if required not in names:
            print("ERROR: %s missing from the archive" % required, file=sys.stderr)
            return 1
    print("Contents verified: %d entries" % len(names))
    return 0


if __name__ == "__main__":
    sys.exit(main())
