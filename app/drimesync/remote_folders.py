"""Create the folder structure on the remote before the files are uploaded.

Drime only knows the folders that really exist. Without this step the first
backup run would create them one by one, in the middle of the file transfer.
This module walks the local directory tree, maps it onto the target path and
creates every missing folder through the Drime API, so the remote mirrors the
local layout *before* the first byte is transferred.
"""

from .drime_client import DrimeError


def local_directories(rel_paths):
    """Return every directory that holds at least one of the given files.

    ``["a/b/c.txt", "a/d.txt"]`` becomes ``["a", "a/b"]``.
    """
    dirs = set()
    for rel_path in rel_paths or ():
        parts = [part for part in str(rel_path).replace("\\", "/").split("/") if part]
        for index in range(len(parts) - 1):
            dirs.add("/".join(parts[: index + 1]))
    return sorted(dirs)


def _parent_key(parent_id):
    """Normalise a parent id so that the workspace root always maps to ""."""
    if parent_id is None:
        return ""
    text = str(parent_id).strip()
    if text in ("", "0", "null", "None"):
        return ""
    return text


def _folder_id(result):
    """Pick the folder id out of the different shapes the API may return."""
    if not isinstance(result, dict):
        return None
    folder = result.get("folder") or result.get("Folder") or result
    if isinstance(folder, dict):
        for key in ("id", "ID"):
            if folder.get(key) is not None:
                return folder[key]
    return None


def create_structure(client, workspace_id="0", remote_path="", rel_paths=(),
                     log=None):
    """Create every missing folder of the target path.

    ``client``    - a :class:`drimesync.drime_client.DrimeClient`
    ``rel_paths`` - the relative paths of the files that will be uploaded

    Returns the number of folders that were created.
    """

    def say(level, message):
        if log:
            log(level, message)

    try:
        existing = client.folders(workspace_id)
    except DrimeError as exc:
        say("warn", "Could not read the remote folder list: %s" % exc)
        existing = []

    index = {}
    for folder in existing or ():
        name = (folder.get("name") or "").strip()
        if not name:
            continue
        index[(_parent_key(folder.get("parent_id")), name)] = folder.get("id")

    # Every folder that has to exist, as a list of paths. The target path
    # comes first, the local directory structure follows below it.
    paths = []
    target = [part.strip() for part in (remote_path or "").replace("\\", "/").split("/")
              if part.strip()]
    if target:
        paths.append(target)
    for rel_dir in local_directories(rel_paths):
        # The local directories live below the target path.
        paths.append(target + [part for part in rel_dir.split("/") if part])

    created = 0
    resolved = {}       # tuple of path segments -> folder id
    failed = False
    for path in paths:
        if failed:
            break
        for depth in range(1, len(path) + 1):
            key = tuple(path[:depth])
            if key in resolved:
                continue
            parent_id = resolved.get(tuple(path[:depth - 1]))
            name = path[depth - 1]
            folder_id = index.get((_parent_key(parent_id), name))
            if folder_id is None:
                try:
                    result = client.create_folder(name, parent_id, workspace_id)
                except DrimeError as exc:
                    say("warn", "Could not create the remote folder %s: %s"
                        % ("/".join(key), exc))
                    failed = True
                    break
                folder_id = _folder_id(result)
                if folder_id is None:
                    say("warn", "The remote folder %s was created but its id is unknown"
                        % "/".join(key))
                    failed = True
                    break
                created += 1
                say("info", "建立資料夾 %s" % "/".join(key))
                index[(_parent_key(parent_id), name)] = folder_id
            resolved[key] = folder_id

    return created
