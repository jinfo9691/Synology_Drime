"""Wrapper around the bundled rclone binary (official ``drime`` backend).

Why rclone instead of hand written uploads?

* the backend is maintained upstream and marked Tier 1 by the rclone project;
* multipart uploads, retries and the S3 presign dance are already handled;
* the Drime REST API used for transfers is not documented as a stable public
  contract, whereas the rclone backend is versioned and released.

Because Drime exposes neither modification times nor content hashes, rclone can
only decide whether a file changed by comparing its size. This module is
deliberately dumb: it executes transfers. The *decision* what to transfer is
made by :mod:`drimesync.planner`, which uses our own manifest.
"""

import os
import queue
import shutil
import subprocess
import threading
import time

from . import paths

REMOTE_PREFIX = "drime-job"


class RcloneError(Exception):
    """rclone exited with a non-zero status."""


class RcloneCancelled(RcloneError):
    """The transfer was cancelled while rclone was running."""


class RcloneNotFound(RcloneError):
    """No usable rclone binary could be located."""


#: The rclone processes that are running right now. They are started by the
#: service as the package user, so the package user is allowed to kill them.
#: The registry makes sure that no transfer is left behind when the service
#: is stopped or the package is uninstalled.
_ACTIVE = set()
_ACTIVE_LOCK = threading.Lock()


def active_processes():
    """Return the rclone processes that are currently running."""
    with _ACTIVE_LOCK:
        return list(_ACTIVE)


def terminate_all(timeout=5.0):
    """Terminate every rclone process that is still running.

    Returns the number of processes that were killed. This is the safety net
    for the shutdown path: if the service is killed while a transfer is in
    progress, rclone would survive as an orphan and keep uploading to Drime.
    """
    with _ACTIVE_LOCK:
        processes = list(_ACTIVE)
    killed = 0
    for proc in processes:
        if proc.poll() is None:
            try:
                proc.terminate()
                killed += 1
            except OSError:
                pass
    deadline = time.time() + timeout
    for proc in processes:
        remaining = deadline - time.time()
        if remaining <= 0:
            break
        try:
            proc.wait(timeout=remaining)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
            except OSError:
                pass
        except OSError:
            pass
    with _ACTIVE_LOCK:
        _ACTIVE.difference_update(processes)
    return killed


class RcloneEngine(object):
    """Executes rclone commands against Drime remotes."""

    def __init__(self, binary=None, token="", config_path=None, timeout=None):
        self.binary = binary or self.locate_binary()
        self.token = token or ""
        self.config_path = str(config_path or paths.rclone_conf())
        self.timeout = timeout
        self._lock = threading.Lock()

    # -- binary discovery -------------------------------------------------

    @staticmethod
    def locate_binary():
        """Find the rclone binary: bundled first, then ``PATH``."""
        for candidate in paths.default_rclone_candidates():
            try:
                if candidate.exists() and os.access(str(candidate), os.X_OK):
                    return str(candidate)
            except OSError:
                continue
            try:
                if candidate.exists():
                    os.chmod(str(candidate), 0o755)
                    return str(candidate)
            except OSError:
                continue
        found = shutil.which("rclone")
        if found:
            return found
        raise RcloneNotFound(
            "rclone binary not found. Expected one of: %s"
            % ", ".join(str(p) for p in paths.default_rclone_candidates())
        )

    def available(self):
        try:
            self.locate_binary()
            return True
        except RcloneNotFound:
            return False

    def version(self):
        out = self.execute(["version", "--check=false"])
        return out.strip().splitlines()[0] if out.strip() else "unknown"

    # -- configuration ----------------------------------------------------

    def remote_name(self, job_id):
        return "%s-%s" % (REMOTE_PREFIX, job_id)

    def write_config(self, remotes):
        """(Re)write the rclone config file.

        ``remotes`` is a list of ``(name, workspace_id, root_folder_id)``.
        The access token is injected through ``RCLONE_DRIME_ACCESS_TOKEN``
        so it never has to be stored twice on disk.
        """
        lines = [
            "[global]",
            "log_level = ERROR",
            "no_check_cert = false",
            "",
        ]
        for name, workspace_id, root_folder_id in remotes:
            lines.append("[%s]" % name)
            lines.append("type = drime")
            lines.append("access_token = %s" % self.token)
            lines.append("workspace_id = %s" % (workspace_id or "0"))
            if root_folder_id:
                lines.append("root_folder_id = %s" % root_folder_id)
            lines.append("")
        directory = os.path.dirname(self.config_path)
        if directory and not os.path.isdir(directory):
            os.makedirs(directory)
        tmp = self.config_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            handle.write("\n".join(lines))
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, self.config_path)
        try:
            os.chmod(self.config_path, 0o600)
        except OSError:
            pass

    # -- execution --------------------------------------------------------

    def command_env(self):
        env = os.environ.copy()
        if self.token:
            env["RCLONE_DRIME_ACCESS_TOKEN"] = self.token
        env["RCLONE_CONFIG"] = self.config_path
        env.setdefault("RCLONE_NO_CONSOLE", "1")
        return env

    def build_command(self, args):
        cmd = [self.binary, "--config", self.config_path]
        cmd.extend(args)
        return cmd

    def execute(self, args, timeout=None, check=True, capture=True):
        """Run rclone and return stdout as text."""
        cmd = self.build_command(args)
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE if capture else None,
                stderr=subprocess.PIPE if capture else None,
                env=self.command_env(),
            )
        except FileNotFoundError as exc:
            raise RcloneNotFound(str(exc))
        with _ACTIVE_LOCK:
            _ACTIVE.add(proc)
        try:
            out, err = proc.communicate(timeout=timeout or self.timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            raise RcloneError("rclone timed out after %ss" % (timeout or self.timeout))
        finally:
            with _ACTIVE_LOCK:
                _ACTIVE.discard(proc)
        stdout = (out or b"").decode("utf-8", "replace")
        stderr = (err or b"").decode("utf-8", "replace")
        if check and proc.returncode != 0:
            raise RcloneError(
                "rclone exited with %s: %s" % (proc.returncode, (stderr or stdout).strip())
            )
        return stdout

    def execute_stream(self, args, on_line, timeout=None, cancel=None):
        """Run rclone, forwarding stderr/stdout lines to ``on_line``.

        ``cancel`` is an optional object with a ``cancelled()`` method. It is
        polled while the transfer runs, and a cancellation terminates the
        rclone process instead of waiting for the whole batch to finish.
        """
        cmd = self.build_command(args)
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env=self.command_env(),
            bufsize=1,
            universal_newlines=True,
        )
        lines = queue.Queue()
        tail = []

        def pump():
            try:
                for line in iter(proc.stdout.readline, ""):
                    lines.put(line.rstrip())
            except Exception:
                # The pipe is closed while the process is being terminated.
                pass
            finally:
                lines.put(None)

        reader = threading.Thread(target=pump, daemon=True)
        reader.start()
        with _ACTIVE_LOCK:
            _ACTIVE.add(proc)

        cancelled = False
        try:
            while True:
                try:
                    line = lines.get(timeout=0.5)
                except queue.Empty:
                    line = ""
                if line is None:
                    break
                if line:
                    on_line(line)
                    tail.append(line)
                    if len(tail) > 20:
                        del tail[0]
                if cancel is not None and cancel.cancelled():
                    cancelled = True
                    break
            if not cancelled:
                proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            raise RcloneError("rclone timed out after %ss" % (timeout or self.timeout))
        finally:
            # The process has to die *before* the pipe is closed: closing a
            # pipe while the reader thread is still blocked on it deadlocks
            # and the transfer would keep running instead of stopping.
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    try:
                        proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        pass
            reader.join(timeout=2)
            if proc.stdout:
                try:
                    proc.stdout.close()
                except OSError:
                    pass
            with _ACTIVE_LOCK:
                _ACTIVE.discard(proc)
        if cancelled:
            raise RcloneCancelled("the transfer was cancelled")
        if proc.returncode != 0:
            detail = " / ".join(tail[-5:]).strip()
            raise RcloneError(
                "rclone exited with %s%s"
                % (proc.returncode, (": %s" % detail) if detail else "")
            )

    # -- transfer helpers -------------------------------------------------

    def copy(self, source, destination, files_from=None, extra=None, timeout=None,
             on_line=None, cancel=None):
        """Copy files (or a whole tree) to a Drime remote.

        ``files_from`` is the path of a file listing the relative paths that
        should be copied. ``--files-from-raw`` is used because it treats every
        line literally; the plain ``--files-from`` would expand glob
        characters that really occur in file names on the NAS.
        """
        args = ["copy", source, destination]
        if files_from is not None:
            args.extend(["--files-from-raw", str(files_from)])
        args.extend(extra or [])
        if on_line:
            return self.execute_stream(args, on_line, timeout=timeout, cancel=cancel)
        return self.execute(args, timeout=timeout)

    def delete(self, remote_path, files_from=None, extra=None, timeout=None):
        """Delete files from a Drime remote (moves them to the Drime trash)."""
        args = ["delete", remote_path]
        if files_from is not None:
            args.extend(["--files-from-raw", str(files_from)])
        args.extend(extra or [])
        return self.execute(args, timeout=timeout)

    def list_files(self, remote_path, timeout=None):
        """Return ``{relative_path: size}`` for a remote directory.

        ``rclone lsjson`` prints a JSON array (older builds printed one JSON
        object per line), so both shapes are accepted here.
        """
        import json

        out = self.execute(
            ["lsjson", "--recursive", "--files-only", remote_path], timeout=timeout
        )
        items = []
        text = out.strip()
        if text.startswith("["):
            try:
                data = json.loads(text)
            except ValueError:
                data = None
            if isinstance(data, list):
                items = data
        if not items:
            for line in out.splitlines():
                line = line.strip().rstrip(",")
                if not line or line in ("[", "]"):
                    continue
                try:
                    items.append(json.loads(line))
                except ValueError:
                    continue
        result = {}
        for item in items:
            if isinstance(item, dict) and item.get("Path"):
                result[item["Path"]] = item.get("Size")
        return result

    def about(self, remote_path, timeout=None):
        """Return the quota information of the remote, when available."""
        out = self.execute(["about", "--json", remote_path], timeout=timeout)
        import json

        try:
            return json.loads(out)
        except ValueError:
            return {}
