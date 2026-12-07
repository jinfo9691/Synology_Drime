"""End-to-end smoke test of the HTTP API."""

import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

TEMP_HOME = tempfile.mkdtemp(prefix="drimesync-apihome-")

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app"))

from drimesync import config, db  # noqa: E402
from drimesync.runner import Runner  # noqa: E402
from drimesync.scheduler import Scheduler  # noqa: E402
from drimesync.server import hash_password, serve  # noqa: E402


class ApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._previous_home = os.environ.get("DRIMESYNC_HOME")
        os.environ["DRIMESYNC_HOME"] = TEMP_HOME
        db.init()
        digest, salt = hash_password("testpass")
        config.save({
            "auth": {"username": "admin", "password_hash": digest,
                     "password_salt": salt},
            "drime": {"token": ""},
        })
        runner = Runner()
        scheduler = Scheduler(runner)
        cls.httpd = serve(runner, scheduler, host="127.0.0.1", port=0)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = "http://127.0.0.1:%d" % cls.port
        cls.cookie = None

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        if cls._previous_home is None:
            os.environ.pop("DRIMESYNC_HOME", None)
        else:
            os.environ["DRIMESYNC_HOME"] = cls._previous_home
        shutil.rmtree(TEMP_HOME, ignore_errors=True)

    # -- helpers ----------------------------------------------------------

    def request(self, method, path, payload=None, authenticated=True):
        url = self.base + path
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        request = urllib.request.Request(url, data=data, method=method)
        request.add_header("Content-Type", "application/json")
        if authenticated and self.cookie:
            request.add_header("Cookie", self.cookie)
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                raw = response.read().decode("utf-8")
                headers = response.headers
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8")
            headers = exc.headers
        body = json.loads(raw) if raw else {}
        set_cookie = headers.get("Set-Cookie")
        if set_cookie:
            # The session has to survive between test methods, so it is kept
            # on the class rather than on the (per method) test instance.
            type(self).cookie = set_cookie.split(";")[0]
        return body

    def login(self):
        body = self.request("POST", "/api/session",
                             {"username": "admin", "password": "testpass"},
                             authenticated=False)
        self.assertTrue(body.get("ok"))

    # -- tests ------------------------------------------------------------

    def test_01_unauthenticated_requests_are_rejected(self):
        body = self.request("GET", "/api/jobs", authenticated=False)
        self.assertFalse(body.get("ok"))
        self.assertEqual(body.get("error"), "Authentication required")

    def test_02_login_fails_with_a_wrong_password(self):
        body = self.request("POST", "/api/session",
                             {"username": "admin", "password": "nope"},
                             authenticated=False)
        self.assertFalse(body.get("ok"))

    def test_03_login_sets_a_session(self):
        self.login()
        body = self.request("GET", "/api/session")
        self.assertTrue(body.get("authenticated"))
        self.assertEqual(body.get("username"), "admin")

    def test_04_status_is_reported(self):
        body = self.request("GET", "/api/status")
        self.assertTrue(body.get("ok"))
        self.assertIn("version", body)
        self.assertIn("rclone", body)

    def test_05_settings_roundtrip(self):
        body = self.request("GET", "/api/settings")
        self.assertTrue(body["settings"]["auth"]["password_set"])
        self.assertEqual(body["settings"]["server"]["port"], 5055)

    def test_06_job_crud(self):
        payload = {
            "name": "Photos",
            "local_path": "/volume1/photos",
            "remote_path": "Backup/Photos",
            "remote_workspace_id": "0",
            "mode": "copy",
            "duplicate_policy": "replace",
        }
        body = self.request("POST", "/api/jobs", payload)
        self.assertTrue(body.get("ok"), body)
        job = body["job"]
        job_id = job["id"]
        self.assertEqual(job["name"], "Photos")

        body = self.request("GET", "/api/jobs")
        self.assertEqual(len(body["jobs"]), 1)

        body = self.request("PUT", "/api/jobs/%d" % job_id, {"name": "Renamed"})
        self.assertEqual(body["job"]["name"], "Renamed")

        body = self.request("DELETE", "/api/jobs/%d" % job_id)
        self.assertTrue(body.get("ok"))
        body = self.request("GET", "/api/jobs")
        self.assertEqual(len(body["jobs"]), 0)

    def test_07_job_requires_a_local_path(self):
        body = self.request("POST", "/api/jobs", {"name": "broken"})
        self.assertFalse(body.get("ok"))

    def test_08_runs_endpoint(self):
        body = self.request("GET", "/api/runs")
        self.assertTrue(body.get("ok"))
        self.assertIsInstance(body["runs"], list)

    def test_09_manifest_endpoint(self):
        body = self.request("GET", "/api/jobs/1/manifest")
        self.assertTrue(body.get("ok"))
        self.assertIsInstance(body["files"], list)

    def test_10_static_index_is_served(self):
        with urllib.request.urlopen(self.base + "/", timeout=20) as response:
            content = response.read().decode("utf-8", "replace")
        self.assertIn("<html", content.lower())

    def test_11_drime_test_stores_an_inline_token(self):
        """The test button must work without a separate save step."""
        import drimesync.server as server_module

        original = server_module.DrimeClient

        class StubClient(object):
            def __init__(self, token=None, **kwargs):
                self.token = token

            def check_token(self):
                return {"name": "tester", "email": "t@example.com",
                        "workspaces": [{"id": "0", "name": "Default"}]}

        server_module.DrimeClient = StubClient
        try:
            body = self.request("POST", "/api/drime/test",
                                {"drime": {"token": "inline-token-123"}})
        finally:
            server_module.DrimeClient = original

        self.assertTrue(body.get("ok"), body)
        self.assertEqual(body["account"]["name"], "tester")
        self.assertEqual(config.get_token(), "inline-token-123")
        settings = self.request("GET", "/api/settings")
        self.assertTrue(settings["settings"]["drime"]["token_set"])

    def test_12_a_run_can_be_deleted(self):
        run_id = db.start_run(1, trigger="manual")
        db.append_log(run_id, "info", "hello")
        body = self.request("DELETE", "/api/runs/%d" % run_id)
        self.assertTrue(body.get("ok"), body)
        self.assertIsNone(db.get_run(run_id))
        self.assertEqual(db.run_logs(run_id), [])
        body = self.request("GET", "/api/runs/%d" % run_id)
        self.assertFalse(body.get("ok"))

    def test_13_deleting_an_unknown_run_is_rejected(self):
        body = self.request("DELETE", "/api/runs/999999")
        self.assertFalse(body.get("ok"))

    def test_14_late_log_lines_of_a_deleted_run_are_dropped(self):
        run_id = db.start_run(1, trigger="manual")
        db.delete_run(run_id)
        db.append_log(run_id, "info", "late")
        db.append_logs(run_id, [("info", "late too")])
        self.assertEqual(db.run_logs(run_id), [])

    def test_15_a_run_without_a_worker_can_be_stopped(self):
        """A leftover "running" record must not stay "running" for ever.

        The service was restarted, so nothing is running behind the record
        any more - pressing "stop" has to close it right away.
        """
        run_id = db.start_run(1, trigger="manual")
        body = self.request("POST", "/api/runs/%d/stop" % run_id)
        self.assertTrue(body.get("ok"), body)
        self.assertTrue(body.get("stopped"))
        self.assertFalse(body.get("pending"))
        run = db.get_run(run_id)
        self.assertEqual(run["status"], "cancelled")
        self.assertIsNotNone(run["finished_at"])

    def test_16_stopping_a_finished_run_is_reported(self):
        run_id = db.start_run(1, trigger="manual")
        db.finish_run(run_id, "success", "done")
        body = self.request("POST", "/api/runs/%d/stop" % run_id)
        self.assertTrue(body.get("ok"))
        self.assertFalse(body.get("stopped"))
        self.assertEqual(db.get_run(run_id)["status"], "success")

    def test_17_stopping_an_unknown_run_is_rejected(self):
        body = self.request("POST", "/api/runs/999999/stop")
        self.assertFalse(body.get("ok"))

    def test_18_runs_left_behind_are_closed_on_startup(self):
        run_id = db.start_run(1, trigger="manual")
        self.assertEqual(db.get_run(run_id)["status"], "running")
        closed = db.recover_stale_runs()
        self.assertGreaterEqual(closed, 1)
        run = db.get_run(run_id)
        self.assertEqual(run["status"], "failed")
        self.assertIsNotNone(run["finished_at"])

    def test_19_starting_a_job_returns_the_run_id(self):
        created = self.request("POST", "/api/jobs", {
            "name": "Runner",
            "local_path": "/volume1/runner",
            "remote_path": "Backup/Runner",
            "remote_workspace_id": "0",
        })
        self.assertTrue(created.get("ok"), created)
        body = self.request("POST", "/api/jobs/%d/run" % created["job"]["id"])
        self.assertTrue(body.get("ok"), body)
        self.assertIsInstance(body.get("run_id"), int)
        self.assertIn("queued", body)

    def test_20_the_concurrency_limit_is_part_of_the_settings(self):
        body = self.request("GET", "/api/settings")
        self.assertTrue(body["settings"]["transfer"]["max_concurrent_jobs"] >= 1)

    def test_21_the_concurrency_limit_can_be_changed(self):
        body = self.request("PUT", "/api/settings",
                            {"transfer": {"max_concurrent_jobs": 3}})
        self.assertTrue(body.get("ok"), body)
        self.assertEqual(body["settings"]["transfer"]["max_concurrent_jobs"], 3)
        body = self.request("PUT", "/api/settings",
                            {"transfer": {"max_concurrent_jobs": 1}})
        self.assertEqual(body["settings"]["transfer"]["max_concurrent_jobs"], 1)

    def test_22_a_queued_run_can_be_stopped(self):
        run_id = db.start_run(1, trigger="manual", status="queued")
        body = self.request("POST", "/api/runs/%d/stop" % run_id)
        self.assertTrue(body.get("ok"), body)
        self.assertTrue(body.get("stopped"))
        self.assertEqual(db.get_run(run_id)["status"], "cancelled")


if __name__ == "__main__":
    unittest.main()
