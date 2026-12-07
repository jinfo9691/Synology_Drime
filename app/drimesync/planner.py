"""Decide what has to be transferred.

Drime keeps neither modification times nor content hashes. rclone therefore
treats "same size" as "unchanged", which silently misses files that were
edited without changing their length - a very common case for documents,
spreadsheets and photos that get re-saved.

The planner closes that gap by comparing the local file against our own
manifest (size + mtime + upload status). Files that changed are uploaded
again; the previous remote copy is replaced through a safe
upload -> delete -> server-side move sequence so the remote never keeps two
versions of the same name.
"""

#: Upload strategies for files whose name already exists on the remote.
DUPLICATE_POLICIES = ("replace", "skip", "rename")


class PlanEntry(object):
    """One file that has to be transferred."""

    def __init__(self, rel_path, abs_path, size, mtime, reason, needs_replace=False,
                 remote_name=None):
        self.rel_path = rel_path
        self.abs_path = abs_path
        self.size = size
        self.mtime = mtime
        self.reason = reason          # new | changed | conflict
        self.needs_replace = needs_replace
        self.remote_name = remote_name or rel_path

    def as_dict(self):
        return {
            "rel_path": self.rel_path,
            "size": self.size,
            "mtime": self.mtime,
            "reason": self.reason,
            "needs_replace": self.needs_replace,
            "remote_name": self.remote_name,
        }


class Plan(object):
    """The full transfer decision for one job."""

    def __init__(self):
        self.upload = []       # brand new files, can be batched
        self.replace = []      # files that need the remote copy swapped
        self.skip = []         # unchanged files
        self.conflicts = []    # unknown remote files with the same name
        self.removed = []      # present in manifest, gone locally
        self.failed = []       # previously failed, retry them

    @property
    def total(self):
        return len(self.upload) + len(self.replace) + len(self.skip)

    def as_dict(self):
        return {
            "upload": [item.as_dict() for item in self.upload],
            "replace": [item.as_dict() for item in self.replace],
            "skip": [item.as_dict() for item in self.skip],
            "conflicts": [item.as_dict() for item in self.conflicts],
            "removed": self.removed,
            "upload_count": len(self.upload),
            "replace_count": len(self.replace),
            "skip_count": len(self.skip),
            "conflict_count": len(self.conflicts),
            "removed_count": len(self.removed),
            "total_count": self.total,
            "total_bytes": sum(item.size for item in self.upload + self.replace),
        }


def build(scan_result, manifest, remote_files=None, duplicate_policy="replace"):
    """Compare a scan against the manifest and the remote listing.

    ``manifest``    - ``{rel_path: {...}}`` as returned by ``db.manifest_for``
    ``remote_files``- ``{rel_path: size}`` known on the remote (may be None)
    """
    plan = Plan()
    remote_files = remote_files or {}
    policy = duplicate_policy if duplicate_policy in DUPLICATE_POLICIES else "replace"

    for item in scan_result.files:
        rel_path = item["rel_path"]
        known = manifest.get(rel_path)
        if known is not None:
            same_size = int(known.get("size") or -1) == int(item["size"])
            same_time = abs(float(known.get("mtime") or 0) - float(item["mtime"])) < 1.0
            if same_size and same_time and known.get("status") == "uploaded":
                plan.skip.append(PlanEntry(rel_path, item["abs_path"], item["size"],
                                           item["mtime"], "unchanged"))
                continue
            reason = "changed"
            if known.get("status") == "failed":
                reason = "retry"
            plan.replace.append(
                PlanEntry(rel_path, item["abs_path"], item["size"], item["mtime"],
                          reason, needs_replace=True)
            )
            continue

        # Unknown to the manifest. If the remote already carries a file with
        # that name it was either uploaded from somewhere else or the manifest
        # was lost - apply the duplicate policy.
        if rel_path in remote_files:
            entry = PlanEntry(rel_path, item["abs_path"], item["size"], item["mtime"],
                              "conflict", needs_replace=True)
            if policy == "skip":
                plan.skip.append(entry)
                plan.conflicts.append(entry)
            elif policy == "rename":
                entry.remote_name = _renamed(rel_path, remote_files)
                plan.replace.append(entry)
                plan.conflicts.append(entry)
            else:
                plan.replace.append(entry)
                plan.conflicts.append(entry)
            continue

        plan.upload.append(
            PlanEntry(rel_path, item["abs_path"], item["size"], item["mtime"], "new")
        )

    scanned = {item["rel_path"] for item in scan_result.files}
    for rel_path in manifest:
        if rel_path not in scanned:
            plan.removed.append(rel_path)

    return plan


def _renamed(rel_path, remote_files):
    """Return ``name (1).ext`` style name that is free on the remote."""
    base = rel_path.rsplit("/", 1)[-1]
    folder = rel_path[: len(rel_path) - len(base)]
    stem, dot, ext = base.partition(".")
    for index in range(1, 1000):
        candidate = "%s%d%s%s" % (stem, index, dot, ext)
        if folder + candidate not in remote_files:
            return folder + candidate
    return rel_path
