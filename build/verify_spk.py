#!/usr/bin/env python3
"""Verify the built SPK: structure, payload and shell script line endings."""

import hashlib
import io
import json
import os
import sys
import tarfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUILD_DIR = os.path.join(ROOT, "build")


def _newest_spk():
    """Return the most recently built SPK."""
    candidates = [os.path.join(BUILD_DIR, name)
                  for name in os.listdir(BUILD_DIR)
                  if name.startswith("DrimeSync-") and name.endswith(".spk")]
    if not candidates:
        return None
    return max(candidates, key=os.path.getmtime)


SPK = _newest_spk()

failures = []


def check(condition, message):
    status = "OK  " if condition else "FAIL"
    print("[%s] %s" % (status, message))
    if not condition:
        failures.append(message)


def main():
    if not os.path.isfile(SPK):
        print("SPK not found: %s" % SPK)
        return 1

    size = os.path.getsize(SPK)
    print("SPK: %s (%.1f MiB)\n" % (SPK, size / 1048576.0))

    with open(SPK, "rb") as handle:
        magic = handle.read(2)
    check(magic != b"\x1f\x8b", "SPK is a plain tar (not gzipped)")

    with tarfile.open(SPK, "r") as tar:
        names = tar.getnames()
        check(names[0] == "INFO", "INFO is the first entry")
        for required in ("INFO", "package.tgz", "scripts/preinst", "scripts/postinst",
                         "scripts/start-stop-status", "scripts/prestop",
                         "scripts/postuninst", "scripts/postcheck", "scripts/upgrade"):
            check(required in names, "contains %s" % required)

        members = {m.name: m for m in tar.getmembers()}
        check(members["INFO"].mode == 0o644, "INFO is mode 0644")
        check(members["package.tgz"].mode == 0o644, "package.tgz is mode 0644")
        for name, member in members.items():
            if name.startswith("scripts/") and member.isfile():
                check(member.mode == 0o755, "%s is executable (0755)" % name)

        info = tar.extractfile("INFO").read().decode("utf-8")
        check('package="DrimeSync"' in info, "INFO declares the package name")
        check('arch="noarch"' in info, "INFO is architecture independent")
        check('adminport="5055"' in info, "INFO declares the web UI port")
        check('os_min_ver="7.0-40000"' in info,
              "INFO declares os_min_ver (required on DSM 7)")
        for field in ("package", "version", "os_min_ver", "description",
                      "arch", "maintainer"):
            check(("%s=" % field) in info, "INFO has the required field %s" % field)

        # DSM 7 refuses to install a package that does not lower its
        # privileges explicitly.
        check("conf/privilege" in names, "contains conf/privilege")
        for required in ("conf/PKG_DEPS", "conf/PKG_CONX", "conf/resource"):
            check(required in names, "contains %s" % required)
        privilege = json.loads(tar.extractfile("conf/privilege").read().decode("utf-8"))
        check(privilege.get("defaults", {}).get("run-as") == "package",
              "conf/privilege lowers the privilege to the package user")
        json.loads(tar.extractfile("conf/resource").read().decode("utf-8"))

        scripts = {}
        for name in names:
            if name.startswith("scripts/"):
                scripts[name] = tar.extractfile(name).read()

        for name, payload in scripts.items():
            check(b"\r\n" not in payload, "%s uses LF line endings" % name)
            check(payload.startswith(b"#!/bin/sh"), "%s has a shebang" % name)
            check(b"/var/run/" not in payload,
                  "%s keeps its pid file inside the package data dir" % name)

        # A non-zero exit code of a lifecycle script aborts the whole
        # installation ("the package cannot be installed properly"), so the
        # install-time scripts must always exit 0.
        for name in ("scripts/preinst", "scripts/postinst", "scripts/upgrade",
                     "scripts/postuninst"):
            body = scripts[name].decode("utf-8")
            check("exit 1" not in body, "%s never exits with an error" % name)
        start_body = scripts["scripts/start-stop-status"].decode("utf-8")
        check("exit 1" not in start_body.split("status_service")[0],
              "scripts/start-stop-status start never exits with an error")

        payload = tar.extractfile("package.tgz").read()
        checksum = ""
        for line in info.splitlines():
            if line.startswith("checksum="):
                checksum = line.split('"')[1]
        check(checksum == hashlib.md5(payload).hexdigest(),
              "INFO checksum matches package.tgz")

    with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as tar:
        inner = tar.getmembers()
        inner_names = [m.name for m in inner]
        check("app/main.py" in inner_names, "payload contains app/main.py")
        check("app/drimesync/planner.py" in inner_names, "payload contains the planner")
        check("app/drimesync/server.py" in inner_names, "payload contains the server")
        check("app/web/index.html" in inner_names, "payload contains the web UI")
        check("app/web/app.js" in inner_names, "payload contains the web UI script")
        check("app/web/style.css" in inner_names, "payload contains the stylesheet")
        check("bin/rclone-linux-amd64" in inner_names, "payload contains the amd64 rclone")
        check("bin/rclone-linux-arm64" in inner_names, "payload contains the arm64 rclone")
        check(not any("__pycache__" in name for name in inner_names),
              "payload has no __pycache__ leftovers")

        app_js = tar.extractfile("app/web/app.js").read().decode("utf-8")
        check("clear(byId('set-workspace'))" in app_js,
              "web UI contains the select clearing fix")

        for binary in ("bin/rclone-linux-amd64", "bin/rclone-linux-arm64"):
            member = tar.getmember(binary)
            check(member.mode == 0o755, "%s is executable (0755)" % binary)
            handle = tar.extractfile(binary)
            header = handle.read(20)
            check(header[:4] == b"\x7fELF", "%s is an ELF binary" % binary)
            machine = int.from_bytes(header[18:20], "little")
            expected = 0x3E if "amd64" in binary else 0xB7
            check(machine == expected,
                  "%s targets the right machine type (0x%X)" % (binary, machine))

    print()
    if failures:
        print("%d check(s) failed:" % len(failures))
        for item in failures:
            print("  - %s" % item)
        return 1
    print("All checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
