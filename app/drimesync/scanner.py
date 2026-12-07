"""Local file tree scanner with rclone-flavoured include/exclude patterns."""

import fnmatch
import os
import re

#: Directories and files DSM/rclone consider noise; skipped unless the user
#: explicitly includes them.
DEFAULT_EXCLUDES = (
    "@eaDir",
    "#recycle#",
    "#snapshot#",
    ".DS_Store",
    "Thumbs.db",
    "desktop.ini",
    "~$*",
    "*.tmp",
    "*.swp",
    "*.part",
)


class PatternSet(object):
    """A compiled set of include/exclude glob patterns.

    Semantics (deliberately close to rclone):

    * a pattern without ``/`` matches the *basename* at any depth;
    * a pattern with ``/`` is anchored at the root of the scanned folder;
    * ``**`` matches any number of path segments;
    * ``*`` never crosses a ``/`` boundary.
    """

    def __init__(self, patterns, anchored=False):
        self.patterns = [p for p in _split(patterns) if p]
        self.anchored = anchored
        self._compiled = [self._compile(p) for p in self.patterns]

    def __bool__(self):
        return bool(self._patterns_active())

    def _patterns_active(self):
        return self._compiled

    def _compile(self, pattern):
        pattern = pattern.strip().replace("\\", "/")
        anchored = "/" in pattern
        if pattern.startswith("/"):
            pattern = pattern[1:]
        regex = _glob_to_regex(pattern)
        if anchored:
            # A pattern that contains a slash is relative to the scan root.
            return re.compile("^" + regex + r"$", re.IGNORECASE)
        # A pattern without a slash matches the basename at any depth.
        return re.compile(r"(?:.*/)?" + regex + r"$", re.IGNORECASE)

    def matches(self, rel_path):
        rel_path = rel_path.replace("\\", "/")
        for regex in self._compiled:
            if regex.match(rel_path):
                return True
        return False


def _split(patterns):
    if not patterns:
        return []
    if isinstance(patterns, (list, tuple)):
        items = []
        for item in patterns:
            items.extend(_split(item))
        return items
    text = str(patterns)
    for separator in ("\n", "\r"):
        text = text.replace(separator, ",")
    return [item.strip() for item in text.split(",") if item.strip()]


def _glob_to_regex(pattern):
    out = []
    index = 0
    length = len(pattern)
    while index < length:
        char = pattern[index]
        if char == "*":
            if pattern[index:index + 2] == "**":
                index += 2
                if pattern[index:index + 1] == "/":
                    index += 1
                    out.append("(?:[^/]+/)*")
                else:
                    out.append(".*")
                continue
            out.append("[^/]*")
            index += 1
            continue
        if char == "?":
            out.append("[^/]")
            index += 1
            continue
        if char == "[":
            end = pattern.find("]", index + 1)
            if end == -1:
                out.append(re.escape(char))
                index += 1
                continue
            body = pattern[index + 1:end]
            if body.startswith("!"):
                body = "^" + body[1:]
            out.append("[" + body.replace("\\", "\\\\") + "]")
            index = end + 1
            continue
        out.append(re.escape(char))
        index += 1
    return "".join(out)


class ScanResult(object):
    """Outcome of a local scan."""

    def __init__(self):
        self.files = []
        self.warnings = []
        self.skipped_by_filter = 0
        self.skipped_by_size = 0
        self.total_bytes = 0

    def as_dict(self):
        return {
            "files": self.files,
            "warnings": self.warnings[:50],
            "warning_count": len(self.warnings),
            "skipped_by_filter": self.skipped_by_filter,
            "skipped_by_size": self.skipped_by_size,
            "total_bytes": self.total_bytes,
            "file_count": len(self.files),
        }


def scan(local_path, include_patterns="", exclude_patterns="", max_size_mb=0,
         min_size_kb=0, follow_symlinks=False, use_default_excludes=True,
         max_depth=None):
    """Walk ``local_path`` and return the files that should be uploaded."""
    result = ScanResult()
    root = os.path.abspath(local_path)
    if not os.path.isdir(root):
        result.warnings.append("Local path is not a directory: %s" % root)
        return result

    include = PatternSet(include_patterns)
    excludes = list(DEFAULT_EXCLUDES) if use_default_excludes else []
    exclude_set = PatternSet(",".join(excludes + list(_split(exclude_patterns))))
    max_bytes = int(max_size_mb or 0) * 1024 * 1024
    min_bytes = int(min_size_kb or 0) * 1024

    visited = set()
    stack = [(root, 0)]
    while stack:
        current, depth = stack.pop()
        if max_depth is not None and depth > max_depth:
            continue
        try:
            real = os.path.realpath(current)
            stat = os.stat(real)
            key = (stat.st_dev, stat.st_ino)
            if key in visited:
                continue
            visited.add(key)
        except OSError as exc:
            result.warnings.append("Cannot read %s (%s)" % (current, exc))
            continue
        try:
            entries = sorted(os.scandir(current), key=lambda e: e.name)
        except OSError as exc:
            result.warnings.append("Cannot list %s (%s)" % (current, exc))
            continue
        for entry in entries:
            try:
                is_dir = entry.is_dir(follow_symlinks=follow_symlinks)
            except OSError:
                continue
            rel_path = os.path.relpath(entry.path, root).replace("\\", "/")
            if is_dir:
                if not follow_symlinks and entry.is_symlink():
                    continue
                if exclude_set.matches(rel_path) or exclude_set.matches(rel_path + "/"):
                    continue
                if include and not (include.matches(rel_path)
                                    or include.matches(rel_path + "/")):
                    continue
                stack.append((entry.path, depth + 1))
                continue
            try:
                stat = entry.stat(follow_symlinks=follow_symlinks)
            except OSError as exc:
                result.warnings.append("Cannot stat %s (%s)" % (entry.path, exc))
                continue
            if exclude_set.matches(rel_path):
                result.skipped_by_filter += 1
                continue
            if include and not include.matches(rel_path):
                result.skipped_by_filter += 1
                continue
            if max_bytes and stat.st_size > max_bytes:
                result.skipped_by_size += 1
                continue
            if min_bytes and stat.st_size < min_bytes:
                result.skipped_by_size += 1
                continue
            result.files.append(
                {
                    "rel_path": rel_path,
                    "abs_path": entry.path,
                    "size": stat.st_size,
                    "mtime": stat.st_mtime,
                }
            )
            result.total_bytes += stat.st_size

    result.files.sort(key=lambda item: item["rel_path"])
    return result


def list_shared_folders():
    """Return the DSM shared folders found under /volume*."""
    folders = []
    for root in ("/volume1", "/volume2", "/volume3", "/volume4"):
        if not os.path.isdir(root):
            continue
        try:
            names = sorted(os.listdir(root))
        except OSError:
            continue
        for name in names:
            path = os.path.join(root, name)
            if os.path.isdir(path):
                folders.append({"name": name, "path": path, "volume": root})
    return folders


def list_directory(path):
    """List one directory for the folder picker."""
    path = os.path.abspath(path)
    if not os.path.isdir(path):
        return {"path": path, "exists": False, "entries": [], "parent": None}
    try:
        entries = sorted(os.scandir(path), key=lambda e: e.name.lower())
    except OSError as exc:
        return {
            "path": path,
            "exists": True,
            "error": str(exc),
            "entries": [],
            "parent": os.path.dirname(path),
        }
    result = []
    for entry in entries:
        try:
            is_dir = entry.is_dir(follow_symlinks=False)
        except OSError:
            continue
        if not is_dir and not entry.name.lower().endswith(
            (".mp4", ".mkv", ".mov", ".avi", ".jpg", ".jpeg", ".png", ".pdf",
             ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".txt", ".md",
             ".zip", ".rar", ".7z", ".iso", ".tar", ".gz")
        ):
            continue
        result.append(
            {
                "name": entry.name,
                "path": entry.path,
                "is_dir": is_dir,
            }
        )
    return {
        "path": path,
        "exists": True,
        "entries": result,
        "parent": os.path.dirname(path) if os.path.dirname(path) != path else None,
    }


def fnmatch_name(name, pattern):
    return fnmatch.fnmatch(name, pattern)
