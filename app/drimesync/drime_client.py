"""Minimal Drime Cloud REST client (stdlib only).

Only the read-only parts of the API are implemented here: they power the
folder picker in the Web UI and the "test connection" button. All bulk
transfer work is delegated to rclone, which speaks the same API through its
official ``drime`` backend.

API base: https://app.drime.cloud/api/v1
Auth:     Authorization: Bearer <personal access token>
"""

import json
import socket
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_BASE = "https://app.drime.cloud/api/v1"

#: Largest page size the API tolerates - we simply ask for everything.
BIG_PAGE = 9999999999


class DrimeError(Exception):
    """Base class for every error raised by this module."""

    def __init__(self, message, status=None, payload=None):
        super().__init__(message)
        self.status = status
        self.payload = payload


class DrimeAuthError(DrimeError):
    """The token was rejected (401/403) or is malformed."""


class DrimeNotFound(DrimeError):
    """The requested entry does not exist (404)."""


class DrimeRateLimited(DrimeError):
    """The API asked us to slow down (429)."""

    def __init__(self, message, status=None, payload=None, retry_after=5):
        super().__init__(message, status, payload)
        self.retry_after = retry_after


class DrimeClient(object):
    """Thin, synchronous wrapper around the Drime REST API."""

    def __init__(self, token, base=DEFAULT_BASE, timeout=30, retries=3,
                 user_agent="DrimeSync/1.0 (Synology DSM)"):
        self.token = token or ""
        self.base = (base or DEFAULT_BASE).rstrip("/")
        self.timeout = timeout
        self.retries = max(1, int(retries))
        self.user_agent = user_agent

    # -- plumbing ---------------------------------------------------------

    def _url(self, path, params=None):
        url = "%s/%s" % (self.base, path.lstrip("/"))
        if params:
            url = "%s?%s" % (url, urllib.parse.urlencode(params, doseq=True))
        return url

    def _request(self, method, path, params=None, body=None):
        headers = {
            "Accept": "application/json",
            "User-Agent": self.user_agent,
        }
        if self.token:
            headers["Authorization"] = "Bearer %s" % self.token
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"

        last_error = None
        for attempt in range(self.retries):
            request = urllib.request.Request(
                self._url(path, params), data=data, headers=headers, method=method
            )
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    raw = response.read().decode("utf-8", "replace")
                    return self._decode(raw)
            except urllib.error.HTTPError as exc:
                raw = ""
                try:
                    raw = exc.read().decode("utf-8", "replace")
                except Exception:  # pragma: no cover - defensive
                    pass
                payload = self._decode(raw) if raw else None
                if exc.code in (401, 403):
                    raise DrimeAuthError(
                        self._message(payload, "Drime rejected the access token"),
                        exc.code,
                        payload,
                    )
                if exc.code == 404:
                    raise DrimeNotFound(
                        self._message(payload, "Drime resource not found"),
                        exc.code,
                        payload,
                    )
                if exc.code == 429:
                    retry_after = 5
                    try:
                        retry_after = int(exc.headers.get("Retry-After", 5))
                    except (TypeError, ValueError):
                        pass
                    last_error = DrimeRateLimited(
                        "Drime rate limit reached", exc.code, payload, retry_after
                    )
                    if attempt + 1 < self.retries:
                        time.sleep(min(retry_after, 60))
                        continue
                    raise last_error
                if exc.code >= 500:
                    last_error = DrimeError(
                        self._message(payload, "Drime server error %s" % exc.code),
                        exc.code,
                        payload,
                    )
                    if attempt + 1 < self.retries:
                        time.sleep(2 ** attempt)
                        continue
                    raise last_error
                raise DrimeError(
                    self._message(payload, "Drime request failed (%s)" % exc.code),
                    exc.code,
                    payload,
                )
            except (urllib.error.URLError, socket.timeout, ssl.SSLError) as exc:
                last_error = DrimeError("Cannot reach Drime: %s" % exc)
                if attempt + 1 < self.retries:
                    time.sleep(2 ** attempt)
                    continue
                raise last_error
        raise last_error or DrimeError("Drime request failed")

    @staticmethod
    def _decode(raw):
        if not raw:
            return {}
        try:
            return json.loads(raw)
        except ValueError:
            return {"raw": raw}

    @staticmethod
    def _message(payload, fallback):
        if isinstance(payload, dict):
            for key in ("message", "error", "msg"):
                value = payload.get(key)
                if isinstance(value, str) and value:
                    return value
        return fallback

    @staticmethod
    def _data(payload):
        """Drime wraps collections in ``data``; tolerate a bare list too."""
        if isinstance(payload, dict):
            if "data" in payload:
                return payload["data"]
            return payload
        return payload

    # -- endpoints --------------------------------------------------------

    def logged_user(self):
        """Return the account behind the current token."""
        payload = self._request("GET", "/cli/loggedUser")
        data = self._data(payload)
        if isinstance(data, dict):
            return data
        return {"raw": data}

    def workspaces(self):
        """Return the list of workspaces the token can reach."""
        payload = self._request("GET", "/me/workspaces")
        data = self._data(payload)
        if isinstance(data, list):
            return data
        if isinstance(data, dict):
            for key in ("workspaces", "items"):
                if isinstance(data.get(key), list):
                    return data[key]
        return []

    def folders(self, workspace_id="0", user_id=None):
        """Return every folder of a workspace as a flat list.

        Each item is normalised to ``{id, name, parent_id, hash}``.
        """
        if user_id is None:
            user = self.logged_user()
            user_id = user.get("id")
        params = [("workspaceId", str(workspace_id)), ("perPage", BIG_PAGE)]
        if user_id is not None:
            payload = self._request(
                "GET", "/users/%s/folders" % user_id, params=params
            )
        else:
            payload = self._request("GET", "/users/folders", params=params)
        data = self._data(payload)
        if isinstance(data, dict):
            for key in ("folders", "items", "data"):
                if isinstance(data.get(key), list):
                    data = data[key]
                    break
        if not isinstance(data, list):
            return []
        return [self._normalise_folder(item) for item in data if isinstance(item, dict)]

    @staticmethod
    def _normalise_folder(item):
        entry = {
            "id": item.get("id"),
            "name": item.get("name") or item.get("filename") or "",
            "parent_id": item.get("parent_id") or item.get("parentId"),
            "hash": item.get("hash"),
        }
        return entry

    def file_entries(self, workspace_id="0", parent_ids=None):
        """Return the children of one or more folders."""
        params = [("workspaceId", str(workspace_id))]
        for parent in parent_ids or []:
            params.append(("parentIds[]", str(parent)))
        payload = self._request("GET", "/drive/file-entries", params=params)
        data = self._data(payload)
        if isinstance(data, dict):
            for key in ("file_entries", "fileEntries", "items"):
                if isinstance(data.get(key), list):
                    data = data[key]
                    break
        return data if isinstance(data, list) else []

    def create_folder(self, name, parent_id=None, workspace_id="0"):
        body = {"name": name, "workspaceId": str(workspace_id)}
        if parent_id is not None:
            body["parentId"] = parent_id
        return self._data(self._request("POST", "/folders", body=body))

    def usage(self):
        """Best effort storage usage; returns ``{}`` when unavailable."""
        for path in ("/cli/usage", "/me/usage", "/usage"):
            try:
                data = self._data(self._request("GET", path))
            except DrimeError:
                continue
            if isinstance(data, dict):
                return data
        return {}

    def check_token(self):
        """Validate the token and return a summary of the account."""
        user = self.logged_user()
        workspaces = self.workspaces()
        return {
            "user_id": user.get("id"),
            "name": user.get("name") or user.get("email") or "",
            "email": user.get("email") or "",
            "workspaces": [
                {
                    "id": str(ws.get("id")),
                    "name": ws.get("name") or "",
                    "is_default": str(ws.get("id")) == "0",
                }
                for ws in workspaces
                if isinstance(ws, dict)
            ],
        }
