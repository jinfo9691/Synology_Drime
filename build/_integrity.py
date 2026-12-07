import hashlib
import os
import tarfile

spk = r"D:\PWA\Synology_Drime\build\DrimeSync-1.0.0-0005.spk"
size = os.path.getsize(spk)

md5 = hashlib.md5()
sha = hashlib.sha256()
with open(spk, "rb") as handle:
    for chunk in iter(lambda: handle.read(1024 * 1024), b""):
        md5.update(chunk)
        sha.update(chunk)

print("file   :", spk)
print("size   :", size)
print("md5    :", md5.hexdigest())
print("sha256 :", sha.hexdigest())

with open(spk, "rb") as handle:
    handle.seek(-1024, os.SEEK_END)
    tail = handle.read(1024)
print("tar trailer is zero filled:", tail == b"\x00" * 1024)

with tarfile.open(spk, "r") as tar:
    members = tar.getmembers()
    print("\nentries:", len(members))
    total = 0
    for member in members:
        data = tar.extractfile(member).read() if member.isfile() else b""
        total += len(data)
        print("  %-26s %-6s %-10d crc-ok=%s" % (
            member.name, oct(member.mode), member.size,
            hashlib.md5(data).hexdigest()[:8]))
    print("uncompressed payload:", total)

    info = tar.extractfile("INFO").read().decode("utf-8")
    tgz = tar.extractfile("package.tgz").read()
    stated = [l for l in info.splitlines() if l.startswith("checksum=")][0]
    stated = stated.split('"')[1]
    actual = hashlib.md5(tgz).hexdigest()
    print("\nINFO checksum :", stated)
    print("actual  md5   :", actual)
    print("checksum match:", stated == actual)
    print("package.tgz   :", hashlib.sha256(tgz).hexdigest())
