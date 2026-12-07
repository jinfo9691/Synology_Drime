#!/usr/bin/env python3
"""Publish the SPK as a GitHub Release.

    python tools/publish_release.py build/DrimeSync-1.0.0-0010.spk
    python tools/publish_release.py build/DrimeSync-1.0.0-0010.spk --repo owner/name

Why a release and not a file in the repository?
    The SPK is about 53 MB and does not compress any further (it already
    contains a gzip stream). Keeping it in the git history would add 53 MB
    to the repository for every version - and git history cannot be cleaned
    up afterwards. A release asset does not count towards the repository
    size and always points at one fixed version.

The GitHub token is taken from the credential helper that Git for Windows
already stores (Git Credential Manager). It is only ever kept in memory -
it is never written to a file and never appears on a command line.
"""

import argparse
import hashlib
import json
import mimetypes
import os
import subprocess
import sys
import urllib.error
import urllib.request

API = "https://api.github.com"
DEFAULT_REPO = "jinfo9691/Synology_Drime"
CHUNK = 1024 * 1024


def github_token():
    """Ask the git credential helper for a GitHub token."""
    try:
        result = subprocess.run(
            ["git", "credential", "fill"],
            input="protocol=https\nhost=github.com\n\n",
            capture_output=True, text=True, timeout=60,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise SystemExit("Could not run the git credential helper: %s" % exc)
    for line in result.stdout.splitlines():
        if line.startswith("password="):
            return line.split("=", 1)[1].strip()
    raise SystemExit(
        "No GitHub token found in the git credential helper.\n"
        "Sign in first, for example with:  git push" )


def api_call(token, method, path, payload=None, data=None, content_type=None,
             base=API):
    """Call the GitHub REST API."""
    url = base + path
    headers = {
        "Authorization": "Bearer %s" % token,
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "DrimeSync-release-tool",
    }
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    elif content_type:
        headers["Content-Type"] = content_type
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=300) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")
        raise SystemExit("GitHub API error %s on %s:\n%s" % (exc.code, path, detail))
    except urllib.error.URLError as exc:
        raise SystemExit("Could not reach the GitHub API: %s" % exc)
    if not raw:
        return {}
    return json.loads(raw.decode("utf-8"))


def find_release(token, repo, tag):
    """Return the release with this tag, or None."""
    try:
        request = urllib.request.Request(
            "%s/repos/%s/releases/tags/%s" % (API, repo, tag),
            headers={
                "Authorization": "Bearer %s" % token,
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "DrimeSync-release-tool",
            },
        )
        with urllib.request.urlopen(request, timeout=60) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise SystemExit("GitHub API error %s while looking for %s" % (exc.code, tag))
    except urllib.error.URLError as exc:
        raise SystemExit("Could not reach the GitHub API: %s" % exc)


def delete_asset(token, repo, asset_id):
    """Remove an asset from a release."""
    request = urllib.request.Request(
        "%s/repos/%s/releases/assets/%d" % (API, repo, asset_id),
        headers={
            "Authorization": "Bearer %s" % token,
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "DrimeSync-release-tool",
        },
        method="DELETE",
    )
    try:
        urllib.request.urlopen(request, timeout=60)
        return True
    except urllib.error.HTTPError:
        return False


def sha256_of(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def version_of(path):
    """``DrimeSync-1.0.0-0010.spk`` -> ``1.0.0-0010``."""
    name = os.path.basename(path)
    stem = name[:-4] if name.endswith(".spk") else name
    if "-" not in stem:
        raise SystemExit("Cannot read a version out of %r" % name)
    return stem.split("-", 1)[1]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("spk", help="path of the .spk to publish")
    parser.add_argument("--repo", default=DEFAULT_REPO,
                        help="owner/name of the repository (default: %s)" % DEFAULT_REPO)
    parser.add_argument("--draft", action="store_true", help="create it as a draft")
    parser.add_argument("--notes", default=None, help="release notes (Markdown)")
    args = parser.parse_args(argv)

    if not os.path.isfile(args.spk):
        raise SystemExit("No such file: %s" % args.spk)

    version = version_of(args.spk)
    tag = "v%s" % version
    name = os.path.basename(args.spk)
    checksum = sha256_of(args.spk)
    size = os.path.getsize(args.spk)

    notes = args.notes
    if notes is None:
        notes = (
            "DrimeSync %s — Synology DSM 的 Drime Cloud 備份套件。\n\n"
            "**安裝**\n\n"
            "1. 把這個 `.spk` 放進 NAS（任何資料夾都行）\n"
            "2. 套件中心 → 手動安裝 → 選擇檔案\n\n"
            "> 從舊版升級請先 **移除**（**不要勾「刪除套件資料」**，保留 manifest 與 token），"
            "再安裝新版。\n\n"
            "**SHA256**\n\n"
            "```\n%s\n```\n\n"
            "**檔案資訊**\n\n"
            "- 檔名：`%s`\n"
            "- 大小：%.1f MiB\n"
            "- 格式：未壓縮純 tar（DSM 只接受這個）\n"
        ) % (version, checksum, name, size / 1048576.0)

    token = github_token()
    print("repository : %s" % args.repo)
    print("tag        : %s" % tag)
    print("asset      : %s (%.1f MiB)" % (name, size / 1048576.0))
    print("sha256     : %s" % checksum)

    release = find_release(token, args.repo, tag)
    if release is None:
        release = api_call(token, "POST", "/repos/%s/releases" % args.repo, payload={
            "tag_name": tag,
            "name": "DrimeSync %s" % version,
            "body": notes,
            "draft": bool(args.draft),
            "prerelease": False,
        })
        print("release    : created %s" % release.get("html_url"))
    else:
        # Re-running the tool replaces the asset of an existing release.
        print("release    : reusing %s" % release.get("html_url"))
        for asset in release.get("assets") or ():
            if asset.get("name") == name:
                print("asset      : removing the old %s" % name)
                delete_asset(token, args.repo, asset["id"])

    # The asset has to go to the upload host that the release hands out -
    # api.github.com answers 404 for this route with a classic token.
    upload_url = release["upload_url"].split("{")[0]
    with open(args.spk, "rb") as handle:
        content = handle.read()
    content_type = mimetypes.guess_type(name)[0] or "application/octet-stream"
    asset = api_call(
        token, "POST", upload_url + "?name=" + name,
        data=content, content_type=content_type, base="",
    )
    print("asset      : %s (%d bytes)" % (asset.get("name"), asset.get("size", 0)))
    print("download   : %s" % asset.get("browser_download_url"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
