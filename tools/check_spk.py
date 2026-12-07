#!/usr/bin/env python3
"""Check a DrimeSync SPK before uploading it to the NAS.

Usage:
    python tools/check_spk.py path/to/DrimeSync-1.0.0-0005.spk

The Package Center only accepts a plain (uncompressed) tar archive. The very
first builds of this package were gzipped and produced the misleading error
"the package file format is incorrect" - this script tells the three possible
problems apart: a wrong file, a truncated download or a healthy package.
"""

import hashlib
import json
import os
import sys
import tarfile


def check(path):
    print("file   : %s" % path)
    size = os.path.getsize(path)
    print("size   : %d bytes (%.1f MiB)" % (size, size / 1048576.0))

    with open(path, "rb") as handle:
        magic = handle.read(2)
        handle.seek(0)
        digest = hashlib.sha256()
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    print("sha256 : %s" % digest.hexdigest())

    if magic == b"\x1f\x8b":
        print("\nFAIL: this file is gzipped. DSM only accepts a plain tar "
              "archive - this is one of the old builds.")
        return 1

    try:
        with tarfile.open(path, "r") as tar:
            members = tar.getmembers()
            names = [m.name for m in members]
            if not names or names[0] != "INFO":
                print("\nFAIL: INFO is not the first entry of the archive.")
                return 1
            for required in ("INFO", "package.tgz", "conf/privilege",
                             "scripts/start-stop-status"):
                if required not in names:
                    print("\nFAIL: %s is missing from the archive." % required)
                    return 1

            info = tar.extractfile("INFO").read().decode("utf-8", "replace")
            payload = tar.extractfile("package.tgz").read()
            privilege = json.loads(
                tar.extractfile("conf/privilege").read().decode("utf-8"))
    except tarfile.TarError as exc:
        print("\nFAIL: the archive cannot be read (%s)." % exc)
        print("The download was most likely incomplete - download the file again.")
        return 1
    except ValueError as exc:
        print("\nFAIL: the package metadata is broken (%s)." % exc)
        return 1

    stated = ""
    for line in info.splitlines():
        if line.startswith("checksum="):
            stated = line.split('"')[1]
    actual = hashlib.md5(payload).hexdigest()
    if stated and stated != actual:
        print("\nFAIL: the checksum in INFO does not match package.tgz "
              "(%s != %s)." % (stated, actual))
        print("The file was modified or truncated - download it again.")
        return 1

    version = ""
    for line in info.splitlines():
        if line.startswith("version="):
            version = line.split('"')[1]

    print("\nOK: the package is a healthy plain tar archive.")
    print("     version    : %s" % version)
    print("     run-as     : %s" % privilege.get("defaults", {}).get("run-as"))
    print("     entries    : %d" % len(names))
    return 0


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        print(__doc__)
        return 2
    path = argv[0]
    if not os.path.isfile(path):
        print("File not found: %s" % path)
        return 2
    return check(path)


if __name__ == "__main__":
    sys.exit(main())
