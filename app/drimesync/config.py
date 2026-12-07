"""Application settings persisted as JSON.

The Drime API token is the only secret. It is stored in the same file as the
rest of the settings but the file is chmod'ed to 0600 on POSIX systems and the
token is never returned to the Web UI in clear text.
"""

import copy
import json
import os
import stat
import threading

from . import paths

_LOCK = threading.RLock()

DEFAULT_SETTINGS = {
    "version": 1,
    "drime": {
        "token": "",
        "workspace_id": "0",
    },
    "server": {
        "bind": "0.0.0.0",
        "port": 5055,
        "session_hours": 72,
    },
    "auth": {
        "username": "admin",
        "password_hash": "",
        "password_salt": "",
    },
    "transfer": {
        "chunk_size": "16Mi",
        "upload_concurrency": 4,
        "bandwidth_limit": "",
        "retries": 3,
        # How many backup jobs may run at the same time. One is the safe
        # choice on a NAS; the others wait in the queue.
        "max_concurrent_jobs": 1,
    },
    "defaults": {
        "mode": "copy",
        "duplicate_policy": "replace",
    },
}

#: Settings that are safe to expose through the Web UI.
PUBLIC_KEYS = ("drime", "server", "transfer", "defaults")


def _deep_merge(base, override):
    out = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def _secure_write(path, payload):
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2, ensure_ascii=False)
        handle.write("\n")
    try:
        os.chmod(tmp, stat.S_IRUSR | stat.S_IWUSR)
    except (OSError, AttributeError):
        pass
    os.replace(str(tmp), str(path))
    try:
        os.chmod(str(path), stat.S_IRUSR | stat.S_IWUSR)
    except (OSError, AttributeError):
        pass


def load():
    """Read the settings file, falling back to defaults when unreadable."""
    path = paths.config_file()
    with _LOCK:
        if not path.exists():
            return copy.deepcopy(DEFAULT_SETTINGS)
        try:
            with open(path, "r", encoding="utf-8") as handle:
                raw = json.load(handle)
        except (ValueError, OSError):
            return copy.deepcopy(DEFAULT_SETTINGS)
        return _deep_merge(DEFAULT_SETTINGS, raw)


def save(settings):
    """Persist settings atomically and return the stored payload."""
    payload = _deep_merge(DEFAULT_SETTINGS, settings)
    with _LOCK:
        _secure_write(paths.config_file(), payload)
    return payload


def update(patch):
    """Merge ``patch`` into the stored settings and persist the result."""
    with _LOCK:
        current = load()
        merged = _deep_merge(current, patch)
        return save(merged)


def get_token():
    return (load().get("drime") or {}).get("token", "")


def public_view():
    """Settings safe to serialise towards the browser (token masked)."""
    data = load()
    view = {key: copy.deepcopy(data.get(key)) for key in PUBLIC_KEYS}
    drime = view.setdefault("drime", {})
    token = drime.get("token") or ""
    drime["token_set"] = bool(token)
    drime["token_masked"] = _mask(token)
    drime.pop("token", None)
    auth = data.get("auth") or {}
    view["auth"] = {
        "username": auth.get("username") or "admin",
        "password_set": bool(auth.get("password_hash")),
    }
    return view


def _mask(token):
    if not token:
        return ""
    if len(token) <= 8:
        return "*" * len(token)
    return token[:4] + "*" * (len(token) - 8) + token[-4:]
