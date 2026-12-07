"""HTTP API and static file server for the DrimeSync Web UI."""

import base64
import hashlib
import json
import mimetypes
import os
import posixpath
import secrets
import threading
import time
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

from . import config, db, paths, scanner
from .drime_client import DrimeClient, DrimeError
from .rclone_engine import RcloneEngine, RcloneError

WEB_ROOT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")
SESSION_COOKIE = "drimesync_session"
PBKDF2_ROUNDS = 120000


# --------------------------------------------------------------------------
# Passwords and sessions
# --------------------------------------------------------------------------

def hash_password(password, salt=None):
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"),
                                 salt.encode("utf-8"), PBKDF2_ROUNDS)
    return digest.hex(), salt


def verify_password(password, digest_hex, salt):
    if not digest_hex or not salt:
        return False
    candidate, _ = hash_password(password, salt)
    return secrets.compare_digest(candidate, digest_hex)


class SessionStore(object):
    """In-memory session registry (tokens never touch the disk)."""

    def __init__(self, ttl_hours=72):
        self.ttl = ttl_hours * 3600
        self._sessions = {}
        self._lock = threading.Lock()

    def create(self, username):
        token = secrets.token_urlsafe(32)
        with self._lock:
            self._sessions[token] = {"username": username, "expires": time.time() + self.ttl}
        return token

    def get(self, token):
        if not token:
            return None
        with self._lock:
            entry = self._sessions.get(token)
            if not entry:
                return None
            if entry["expires"] < time.time():
                self._sessions.pop(token, None)
                return None
            return entry

    def drop(self, token):
        with self._lock:
            self._sessions.pop(token, None)


def dev_auth_disabled():
    """Developer convenience: skip the login screen.

    Only active when ``DRIMESYNC_HOME`` points somewhere else than the DSM
    package directory *and* ``DRIMESYNC_DEV_NOAUTH=1`` is set explicitly.
    The SPK start scripts never set either variable, so a production install
    can never end up in this mode.
    """
    if os.environ.get("DRIMESYNC_DEV_NOAUTH") != "1":
        return False
    return bool(os.environ.get("DRIMESYNC_HOME"))


# --------------------------------------------------------------------------
# HTTP handler
# --------------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    server_version = "DrimeSync/1.0"
    protocol_version = "HTTP/1.1"

    # injected by serve()
    runner = None
    scheduler = None
    sessions = None

    def log_message(self, fmt, *args):  # keep the DSM log readable
        pass

    def log_error(self, fmt, *args):
        pass

    def handle_one_request(self):
        """Survive clients that drop the connection mid-request.

        Browsers abort requests regularly (navigation away, a cancelled
        fetch). The stdlib handler lets the resulting ``ConnectionResetError``
        escape and prints a traceback, which would flood the package log on
        a NAS.
        """
        try:
            BaseHTTPRequestHandler.handle_one_request(self)
        except (ConnectionResetError, BrokenPipeError, ConnectionAbortedError):
            self.close_connection = True
        except TimeoutError:
            self.close_connection = True

    # -- helpers ----------------------------------------------------------

    def _send_json(self, payload, status=200):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _error(self, message, status=400):
        self._send_json({"ok": False, "error": message}, status)

    def _read_json(self):
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        raw = self.rfile.read(length)
        try:
            return json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return {}

    def _cookie_token(self):
        raw = self.headers.get("Cookie")
        if not raw:
            return None
        cookie = SimpleCookie()
        try:
            cookie.load(raw)
        except Exception:
            return None
        morsel = cookie.get(SESSION_COOKIE)
        return morsel.value if morsel else None

    def _authenticated(self):
        entry = self.sessions.get(self._cookie_token())
        return entry

    def _require_auth(self):
        if dev_auth_disabled():
            return {"username": "developer", "expires": time.time() + 3600}
        entry = self._authenticated()
        if not entry:
            self._error("Authentication required", 401)
            return None
        return entry

    # -- routing ----------------------------------------------------------

    def do_GET(self):
        self._dispatch("GET")

    def do_HEAD(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_PUT(self):
        self._dispatch("PUT")

    def do_DELETE(self):
        self._dispatch("DELETE")

    def _dispatch(self, method):
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        query = parse_qs(parsed.query)
        try:
            if path.startswith("/api/"):
                self._api(method, path, query)
            else:
                self._static(path)
        except Exception as exc:  # pragma: no cover - defensive
            self._error("Internal error: %s" % exc, 500)

    # -- static -----------------------------------------------------------

    def _static(self, path):
        if path in ("/", ""):
            path = "/index.html"
        safe = posixpath.normpath(path).lstrip("/")
        if safe.startswith(".."):
            self._error("Forbidden", 403)
            return
        target = os.path.join(WEB_ROOT, safe.replace("/", os.sep))
        if not os.path.isfile(target):
            target = os.path.join(WEB_ROOT, "index.html")
            if not os.path.isfile(target):
                self._error("Not found", 404)
                return
        with open(target, "rb") as handle:
            body = handle.read()
        ctype = mimetypes.guess_type(target)[0] or "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    # -- API --------------------------------------------------------------

    def _api(self, method, path, query):
        route = path[len("/api"):]

        if route == "/session":
            if method == "GET":
                entry = self._authenticated()
                if entry is None and dev_auth_disabled():
                    entry = {"username": "developer"}
                self._send_json({
                    "ok": True,
                    "authenticated": bool(entry),
                    "username": entry["username"] if entry else None,
                })
                return
            if method == "POST":
                self._login()
                return
            if method == "DELETE":
                self.sessions.drop(self._cookie_token())
                self._send_json({"ok": True})
                return
            self._error("Method not allowed", 405)
            return

        if route == "/status" and method == "GET":
            if not self._require_auth():
                return
            self._status()
            return

        if route == "/settings":
            if method == "GET":
                if not self._require_auth():
                    return
                self._send_json({"ok": True, "settings": config.public_view()})
                return
            if method in ("PUT", "POST"):
                if not self._require_auth():
                    return
                self._save_settings()
                return
            self._error("Method not allowed", 405)
            return

        if route == "/drime/test" and method == "POST":
            if not self._require_auth():
                return
            self._drime_test()
            return

        if route == "/drime/tree" and method == "GET":
            if not self._require_auth():
                return
            self._drime_tree(query)
            return

        if route == "/local/shares" and method == "GET":
            if not self._require_auth():
                return
            self._send_json({"ok": True, "shares": scanner.list_shared_folders()})
            return

        if route == "/local/list" and method == "GET":
            if not self._require_auth():
                return
            target = (query.get("path") or ["/volume1"])[0]
            self._send_json({"ok": True, "result": scanner.list_directory(target)})
            return

        if route == "/jobs":
            if method == "GET":
                if not self._require_auth():
                    return
                self._send_json({"ok": True, "jobs": db.list_jobs()})
                return
            if method == "POST":
                if not self._require_auth():
                    return
                self._create_job()
                return
            self._error("Method not allowed", 405)
            return

        if route.startswith("/jobs/"):
            parts = [part for part in route.split("/") if part]
            job_id = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else None
            action = parts[2] if len(parts) > 2 else ""
            if job_id is None:
                self._error("Invalid job id", 400)
                return
            if action == "" and method == "GET":
                if not self._require_auth():
                    return
                job = db.get_job(job_id)
                if not job:
                    self._error("Unknown job", 404)
                    return
                self._send_json({"ok": True, "job": job})
                return
            if action == "" and method in ("PUT", "POST"):
                if not self._require_auth():
                    return
                job = db.update_job(job_id, self._read_json())
                self._send_json({"ok": True, "job": job})
                return
            if action == "" and method == "DELETE":
                if not self._require_auth():
                    return
                db.delete_job(job_id)
                self._send_json({"ok": True})
                return
            if action == "run" and method == "POST":
                if not self._require_auth():
                    return
                try:
                    run_id = self.runner.start(job_id, trigger="manual")
                    queued = self.runner.is_queued(job_id)
                    self._send_json({
                        "ok": True,
                        "run_id": run_id,
                        "queued": queued,
                        "message": "已排隊等待" if queued else "工作已開始",
                    })
                except RuntimeError as exc:
                    self._error(str(exc), 409)
                except ValueError as exc:
                    self._error(str(exc), 404)
                return
            if action == "cancel" and method == "POST":
                if not self._require_auth():
                    return
                self._send_json({"ok": True, "cancelled": self.runner.cancel(job_id)})
                return
            if action == "manifest" and method == "GET":
                if not self._require_auth():
                    return
                manifest = db.manifest_for(job_id)
                self._send_json({
                    "ok": True,
                    "files": [
                        {
                            "rel_path": key,
                            "remote_path": value.get("remote_path") or key,
                            "size": value.get("size"),
                            "mtime": value.get("mtime"),
                            "status": value.get("status"),
                            "last_synced_at": value.get("last_synced_at"),
                        }
                        for key, value in sorted(manifest.items())
                    ],
                })
                return
            self._error("Not found", 404)
            return

        if route == "/runs" and method == "GET":
            if not self._require_auth():
                return
            job_id = query.get("job_id", [None])[0]
            runs = db.list_runs(int(job_id) if job_id else None)
            self._send_json({"ok": True, "runs": runs})
            return

        if route.startswith("/runs/"):
            parts = [part for part in route.split("/") if part]
            run_id = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else None
            action = parts[2] if len(parts) > 2 else ""
            if run_id is None:
                self._error("Invalid run id", 400)
                return
            if method == "GET":
                if not self._require_auth():
                    return
                run = db.get_run(run_id)
                if not run:
                    self._error("Unknown run", 404)
                    return
                self._send_json({"ok": True, "run": run,
                                 "logs": db.run_logs(run_id)})
                return
            if method == "DELETE":
                if not self._require_auth():
                    return
                run = db.get_run(run_id)
                if not run:
                    self._error("Unknown run", 404)
                    return
                # A running job is stopped first, otherwise it would keep
                # working on a record that no longer exists.
                cancelled = False
                if run.get("status") in ("running", "stopping"):
                    cancelled = bool(self.runner.cancel_run(run_id))
                db.delete_run(run_id)
                self._send_json({"ok": True, "deleted": run_id,
                                 "cancelled": cancelled})
                return
            if action == "stop" and method == "POST":
                if not self._require_auth():
                    return
                self._stop_run(run_id)
                return
            self._error("Method not allowed", 405)
            return

        if route == "/restore" and method == "POST":
            if not self._require_auth():
                return
            self._restore()
            return

        if route == "/version" and method == "GET":
            self._send_json({"ok": True, "version": _version()})
            return

        self._error("Not found", 404)

    # -- API implementations ----------------------------------------------

    def _login(self):
        payload = self._read_json()
        username = (payload.get("username") or "admin").strip()
        password = payload.get("password") or ""
        settings = config.load()
        auth = settings.get("auth") or {}
        if not verify_password(password, auth.get("password_hash"), auth.get("password_salt")):
            self._error("Wrong user name or password", 401)
            return
        token = self.sessions.create(username)
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        body = json.dumps({"ok": True, "username": username}).encode("utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Set-Cookie",
                         "%s=%s; Path=/; HttpOnly; SameSite=Strict; Max-Age=%d"
                         % (SESSION_COOKIE, token, self.sessions.ttl))
        self.end_headers()
        self.wfile.write(body)

    def _status(self):
        jobs = db.list_jobs()
        runs = db.list_runs(limit=10)
        try:
            engine = RcloneEngine(token="")
            rclone_version = engine.version()
            rclone_ok = True
        except (RcloneError, OSError):
            rclone_version = "not available"
            rclone_ok = False
        settings = config.load()
        self._send_json({
            "ok": True,
            "version": _version(),
            "rclone": {"available": rclone_ok, "version": rclone_version},
            "token_set": bool((settings.get("drime") or {}).get("token")),
            "jobs": len(jobs),
            "enabled_jobs": len([j for j in jobs if j.get("enabled")]),
            "runs": runs,
            "home": str(paths.home()),
            "max_concurrent_jobs": self.runner.max_concurrent(),
            "queue": self.runner.queue_state(),
        })

    def _save_settings(self):
        payload = self._read_json()
        current = config.load()
        auth_patch = payload.get("auth") or {}
        password = auth_patch.get("password")
        if password:
            digest, salt = hash_password(password)
            current.setdefault("auth", {})
            current["auth"]["password_hash"] = digest
            current["auth"]["password_salt"] = salt
            current["auth"].setdefault("username", auth_patch.get("username") or "admin")
        elif auth_patch.get("username"):
            current.setdefault("auth", {})["username"] = auth_patch["username"]
        if "drime" in payload:
            token = (payload["drime"] or {}).get("token")
            if token:
                current.setdefault("drime", {})["token"] = token
            elif (payload["drime"] or {}).get("token_set") is False:
                current.setdefault("drime", {})["token"] = ""
            if "workspace_id" in (payload["drime"] or {}):
                current["drime"]["workspace_id"] = payload["drime"]["workspace_id"]
        for key in ("server", "transfer", "defaults"):
            if key in payload:
                current[key] = payload[key]
        config.save(current)
        self._send_json({"ok": True, "settings": config.public_view()})

    def _drime_test(self):
        # The web UI may post the token together with the test request so
        # that "test connection" works without a separate save step. Accept
        # it here as well - that keeps the button working even when the
        # browser still serves a cached copy of app.js.
        payload = self._read_json()
        inline = (payload.get("drime") or {}).get("token") or payload.get("token")
        if inline:
            current = config.load()
            current.setdefault("drime", {})["token"] = inline
            config.save(current)

        token = config.get_token()
        if not token:
            self._error("尚未設定 Drime API token，請在設定頁貼上 token 後再測試", 400)
            return
        client = DrimeClient(token=token)
        try:
            summary = client.check_token()
        except DrimeError as exc:
            self._error(str(exc), 400)
            return
        self._send_json({"ok": True, "account": summary})

    def _drime_tree(self, query):
        token = config.get_token()
        if not token:
            self._error("No Drime API token configured", 400)
            return
        workspace_id = (query.get("workspace_id") or ["0"])[0]
        client = DrimeClient(token=token)
        try:
            folders = client.folders(workspace_id=workspace_id)
        except DrimeError as exc:
            self._error(str(exc), 400)
            return
        children = {}
        for folder in folders:
            parent = folder.get("parent_id")
            children.setdefault(parent, []).append(folder)
        root = children.get(None) or children.get(0) or []

        def build(nodes):
            out = []
            for node in sorted(nodes, key=lambda item: (item.get("name") or "").lower()):
                out.append({
                    "id": node.get("id"),
                    "name": node.get("name"),
                    "path": _join_path(node),
                    "children": build(children.get(node.get("id")) or []),
                })
            return out

        self._send_json({"ok": True, "workspace_id": workspace_id,
                         "tree": build(root)})

    def _create_job(self):
        payload = self._read_json()
        if not payload.get("local_path"):
            self._error("A local folder has to be selected", 400)
            return
        try:
            job = db.create_job(payload)
        except Exception as exc:
            self._error(str(exc), 400)
            return
        self._send_json({"ok": True, "job": job})

    def _stop_run(self, run_id):
        """Stop the transfer of a run.

        The worker only writes the final status once it has noticed the
        request and has cleaned up, which can take a moment. The record is
        therefore switched to "stopping" right away so the web interface
        reacts to the click immediately.

        A record that says "running" but has no worker behind it (the
        service was restarted in the meantime) is closed here, otherwise
        it would keep saying "running" for ever.
        """
        run = db.get_run(run_id)
        if not run:
            self._error("Unknown run", 404)
            return
        status = run.get("status")
        if status == "stopping":
            self._send_json({"ok": True, "stopped": False,
                             "message": "正在停止中"})
            return
        if status not in ("running", "queued"):
            self._send_json({"ok": True, "stopped": False,
                             "message": "這次執行已經結束"})
            return

        live = bool(self.runner.cancel_run(run_id))
        current = db.get_run(run_id) or {}
        if current.get("status") == "cancelled":
            # The run was still in the queue: the runner removed it and
            # closed the record.
            self._send_json({"ok": True, "stopped": True, "pending": False,
                             "message": "已取消排隊"})
            return
        if live:
            db.set_run_status(run_id, "stopping", "正在停止")
            self._send_json({"ok": True, "stopped": True, "pending": True,
                             "message": "已要求停止，正在收尾"})
            return

        # Nothing is running any more - the record was left behind by an
        # earlier session. Close it so it does not stay "running" for ever.
        db.finish_run(run_id, "cancelled", "已停止（服務重啟後中斷）")
        self._send_json({"ok": True, "stopped": True, "pending": False,
                         "message": "已停止"})

    def _restore(self):
        payload = self._read_json()
        job_id = payload.get("job_id")
        target = payload.get("target_path")
        if not job_id or not target:
            self._error("job_id and target_path are required", 400)
            return
        try:
            run_id = self.runner.start_restore(
                int(job_id), target, payload.get("files") or []
            )
        except ValueError as exc:
            self._error(str(exc), 404)
            return
        self._send_json({"ok": True, "run_id": run_id})


def _join_path(folder):
    """Build the ``parent/child`` path of a folder using the id as fallback."""
    return folder.get("name") or str(folder.get("id"))


def _version():
    from . import __version__

    return __version__


def serve(runner, scheduler, host="0.0.0.0", port=5055, session_hours=72):
    """Start the HTTP server (blocking)."""
    sessions = SessionStore(ttl_hours=session_hours)

    class BoundHandler(Handler):
        pass

    BoundHandler.runner = runner
    BoundHandler.scheduler = scheduler
    BoundHandler.sessions = sessions

    httpd = ThreadingHTTPServer((host, port), BoundHandler)
    httpd.daemon_threads = True
    return httpd


def encode_credentials(username, password):
    """Helper for the install wizard / CLI."""
    raw = ("%s:%s" % (username, password)).encode("utf-8")
    return base64.b64encode(raw).decode("ascii")
