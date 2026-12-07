#!/usr/bin/env python3
"""Integration test of the rclone command lines DrimeSync generates.

The Drime backend cannot be exercised without a Drime account, but the flag
combination the runner relies on is backend independent. This test drives the
real :class:`drimesync.rclone_engine.RcloneEngine` helpers against a local
directory, so a syntax error in the production code path cannot slip through
unnoticed.

Two things were found this way and are worth keeping in mind:

* ``--files-from-raw`` takes the file name as its own value (it is a string
  array flag since rclone 1.66). Writing ``--files-from list --files-from-raw``
  makes rclone swallow the following flag as a file name.
* ``--no-check-dest`` is required because the Drime backend offers neither
  hashes nor modification times: without it rclone treats a file with an
  unchanged size as "already there" and silently skips it.

    python tests/test_rclone_cli.py [path-to-rclone]
"""

import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app"))

from drimesync.rclone_engine import RcloneEngine  # noqa: E402

DEFAULT_CANDIDATES = [
    r"C:\Users\jesse\AppData\Local\Temp\rclinetest\x\rclone-v1.76.0-windows-amd64\rclone.exe",
    "/usr/local/bin/rclone",
    "/usr/bin/rclone",
]


def find_rclone():
    for candidate in sys.argv[1:] + DEFAULT_CANDIDATES:
        if candidate and os.path.isfile(candidate):
            return candidate
    return shutil.which("rclone")


def write_listing(path, names):
    with open(path, "w", encoding="utf-8") as handle:
        for name in names:
            handle.write(name.replace("\\", "/") + "\n")


def main():
    binary = find_rclone()
    if not binary:
        print("rclone binary not found - pass the path as an argument.")
        print("The test is optional and is skipped when rclone is unavailable.")
        return 0

    root = tempfile.mkdtemp(prefix="drimesync-cli-")
    source = os.path.join(root, "src")
    target = os.path.join(root, "dst")
    os.makedirs(os.path.join(source, "sub"))
    os.makedirs(target)

    for rel, content in (("a.txt", "hello"), ("sub/b.txt", "world"),
                         ("c[1].txt", "brackets")):
        path = os.path.join(source, rel.replace("/", os.sep))
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(content)

    config = os.path.join(root, "rclone.conf")
    engine = RcloneEngine(binary=binary, token="", config_path=config)

    failures = []

    def check(condition, message):
        print("[%s] %s" % ("OK  " if condition else "FAIL", message))
        if not condition:
            failures.append(message)

    listing = os.path.join(root, "files.txt")
    write_listing(listing, ["a.txt", "sub/b.txt", "c[1].txt"])

    # 1) The batched upload: exactly the call the runner makes.
    engine.copy(
        source,
        target,
        files_from=listing,
        extra=["--no-check-dest", "--stats", "5s", "--log-level", "INFO"],
    )
    for rel in ("a.txt", "sub/b.txt", "c[1].txt"):
        check(os.path.isfile(os.path.join(target, rel.replace("/", os.sep))),
              "%s was uploaded literally (no glob expansion)" % rel)

    # 2) lsjson, the way the runner reads the remote listing.
    remote = engine.list_files(target)
    print("       lsjson -> %r" % (remote,))
    check(remote.get("a.txt") == 5, "lsjson reports the file size")
    check("sub/b.txt" in remote, "lsjson reports nested paths")

    # 3) The delete step that replaces a changed file.
    delete_listing = os.path.join(root, "delete.txt")
    write_listing(delete_listing, ["a.txt"])
    engine.delete(target, files_from=delete_listing, extra=["--log-level", "INFO"])
    check(not os.path.exists(os.path.join(target, "a.txt")), "a.txt was deleted")
    check(os.path.isfile(os.path.join(target, "sub", "b.txt")),
          "the other files survived the delete")

    # 4) Deleting a file that is not there must not fail the whole run.
    missing_listing = os.path.join(root, "missing.txt")
    write_listing(missing_listing, ["not-there.txt"])
    engine.delete(target, files_from=missing_listing, extra=["--log-level", "INFO"])
    check(os.path.isfile(os.path.join(target, "sub", "b.txt")),
          "deleting a missing file does not fail the run")

    # 5) The "rename" duplicate policy uses copyto.
    engine.execute(["copyto", os.path.join(source, "a.txt"),
                    os.path.join(target, "a (1).txt"), "--log-level", "INFO"])
    check(os.path.isfile(os.path.join(target, "a (1).txt")),
          "copyto wrote the renamed file")

    # 6) The critical scenario: a file whose content changed but whose size
    #    did not. rclone must be told to copy regardless of the destination.
    same_size_source = os.path.join(root, "same")
    os.makedirs(same_size_source)
    with open(os.path.join(same_size_source, "doc.txt"), "w") as handle:
        handle.write("AAAA")
    same_target = os.path.join(root, "same-dst")
    os.makedirs(same_target)
    same_listing = os.path.join(root, "same.txt")
    write_listing(same_listing, ["doc.txt"])

    engine.copy(same_size_source, same_target, files_from=same_listing,
                extra=["--no-check-dest", "--log-level", "INFO"])
    with open(os.path.join(same_size_source, "doc.txt"), "w") as handle:
        handle.write("BBBB")
    engine.copy(same_size_source, same_target, files_from=same_listing,
                extra=["--no-check-dest", "--log-level", "INFO"])
    with open(os.path.join(same_target, "doc.txt")) as handle:
        content = handle.read()
    check(content == "BBBB",
          "a same-size file was transferred again (--no-check-dest works)")

    shutil.rmtree(root, ignore_errors=True)
    print()
    if failures:
        print("%d check(s) failed." % len(failures))
        return 1
    print("All rclone command line checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
