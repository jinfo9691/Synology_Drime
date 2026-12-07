"""Filesystem layout resolution for both DSM (SPK) and developer machines.

On DSM the package lives at /var/packages/DrimeSync/ and all mutable state is
kept in the ``var`` subdirectory so that uninstalling the package (without
"delete data") never destroys the manifest, the job list or the logs.
"""

import os
import platform
from pathlib import Path

PACKAGE_NAME = "DrimeSync"

#: Environment variable used by the developer/test harness to relocate state.
HOME_ENV = "DRIMESYNC_HOME"


def _dev_home() -> Path:
    # app/drimesync/paths.py -> app/drimesync -> app -> <repo root>
    return Path(__file__).resolve().parents[2] / ".drimesync"


def _state_candidates():
    """Yield the directories that may hold the mutable state, best first.

    On DSM the package runs as the package user, so the state directory is
    only writable when DSM chowned it to that user. If it is not, fall back
    to the package home directory instead of crashing on startup.
    """
    env = os.environ.get(HOME_ENV)
    if env:
        yield Path(env)

    pkg_var = os.environ.get("SYNOPKG_PKGVAR")
    if pkg_var:
        yield Path(pkg_var)

    # Only on DSM the package root exists - never create it by accident.
    pkg_root = Path("/var/packages")
    if pkg_root.exists():
        yield pkg_root / PACKAGE_NAME / "var"

    home = os.environ.get("HOME")
    if home and home.startswith("/var/packages/" + PACKAGE_NAME):
        yield Path(home) / ".drimesync"

    yield _dev_home()


def _writable(path: Path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError:
        return False
    return os.access(str(path), os.W_OK)


def home() -> Path:
    """Return the writable state directory, creating it when missing."""
    fallback = None
    for candidate in _state_candidates():
        if _writable(candidate):
            return candidate
        if fallback is None:
            fallback = candidate
    # Nothing is writable - let the caller fail with a clear error instead of
    # silently writing into an unexpected place.
    raise OSError("No writable state directory found for DrimeSync")


def config_file() -> Path:
    return home() / "config.json"


def database_file() -> Path:
    return home() / "state.sqlite3"


def log_dir() -> Path:
    d = home() / "logs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def log_file() -> Path:
    return log_dir() / "drimesync.log"


def rclone_conf(job_id=None):
    """Path of the rclone configuration file.

    Every job gets its **own** file. A shared file would be fatal when two
    jobs run at the same time: each of them rewrites the file with its own
    remote definition, so the transfer that is already running would lose
    its remote and fail (or worse, write to the wrong target).
    """
    d = home() / "rclone"
    d.mkdir(parents=True, exist_ok=True)
    if job_id:
        return d / ("rclone-%s.conf" % job_id)
    return d / "rclone.conf"


def rclone_workdir() -> Path:
    d = home() / "rclone"
    d.mkdir(parents=True, exist_ok=True)
    return d


def bundle_dir() -> Path:
    """Directory that holds the rclone binaries shipped inside the SPK."""
    env = os.environ.get("DRIMESYNC_BUNDLE_DIR")
    if env:
        return Path(env)
    spk = Path("/var/packages") / PACKAGE_NAME / "target" / "bin"
    if spk.exists():
        return spk
    return Path(__file__).resolve().parents[2] / "bin"


def machine_arch() -> str:
    """Normalised architecture string: ``amd64`` or ``arm64``."""
    raw = (platform.machine() or "").lower()
    if raw in ("x86_64", "amd64", "x64"):
        return "amd64"
    if raw in ("aarch64", "arm64"):
        return "arm64"
    if raw.startswith("armv7") or raw == "arm":
        return "armv7"
    return raw or "unknown"


def default_rclone_candidates():
    """Yield plausible locations of the bundled rclone binary, best first."""
    arch = machine_arch()
    names = ["rclone-linux-%s" % arch]
    if arch == "amd64":
        names.append("rclone-linux-x86_64")
    elif arch == "arm64":
        names.append("rclone-linux-aarch64")
    bundle = bundle_dir()
    for name in names:
        yield bundle / name
        yield bundle / (name + ".bin")
    yield bundle / "rclone"
