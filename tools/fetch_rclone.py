#!/usr/bin/env python3
"""Download the rclone binaries that are shipped inside the SPK.

The Drime backend requires rclone >= 1.73. Two builds are fetched so that a
single ``.spk`` works on Intel/AMD and on ARM64 NAS models.

    python tools/fetch_rclone.py [--version v1.76.0] [--out bin]

The binaries are stored as ``rclone-linux-amd64`` and ``rclone-linux-arm64``.
"""

import argparse
import io
import os
import stat
import sys
import urllib.request
import zipfile

DEFAULT_VERSION = "v1.76.0"
BASE_URL = "https://downloads.rclone.org/%s"

TARGETS = (
    ("linux-amd64", "rclone-linux-amd64"),
    ("linux-arm64", "rclone-linux-arm64"),
)


def download(url):
    request = urllib.request.Request(
        url, headers={"User-Agent": "DrimeSync-build/1.0"}
    )
    with urllib.request.urlopen(request, timeout=180) as response:
        return response.read()


def extract_binary(archive_bytes, target_name):
    """Pull the ``rclone`` executable out of the release zip."""
    with zipfile.ZipFile(io.BytesIO(archive_bytes)) as archive:
        candidates = [
            name for name in archive.namelist()
            if name.endswith("/rclone") or name == "rclone"
        ]
        if not candidates:
            raise RuntimeError("No rclone binary inside the archive")
        candidates.sort(key=len)
        with archive.open(candidates[0]) as handle:
            return handle.read()


def fetch(version=DEFAULT_VERSION, out_dir="bin"):
    os.makedirs(out_dir, exist_ok=True)
    written = []
    for platform, filename in TARGETS:
        url = "%s/rclone-%s-%s.zip" % (BASE_URL % version, version, platform)
        print("Downloading %s ..." % url)
        try:
            payload = download(url)
            binary = extract_binary(payload, filename)
        except Exception as exc:
            print("  FAILED: %s" % exc, file=sys.stderr)
            continue
        path = os.path.join(out_dir, filename)
        with open(path, "wb") as handle:
            handle.write(binary)
        mode = os.stat(path).st_mode
        os.chmod(path, mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        written.append((path, len(binary)))
        print("  -> %s (%.1f MiB)" % (path, len(binary) / 1048576.0))
    return written


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", default=DEFAULT_VERSION)
    parser.add_argument("--out", default=os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bin"))
    args = parser.parse_args(argv)
    written = fetch(args.version, args.out)
    if not written:
        print("No rclone binary could be downloaded.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
