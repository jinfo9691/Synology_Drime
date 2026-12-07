"""Unit tests for the backup runner helpers."""

import os
import shutil
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app"))

TEMP_HOME = tempfile.mkdtemp(prefix="drimesync-runner-")

from drimesync import db  # noqa: E402
from drimesync.runner import (  # noqa: E402
    Cancellation, Runner, _remote_folder_missing, copied_file_name)
from drimesync.rclone_engine import RcloneCancelled, RcloneError  # noqa: E402


class RemoteFolderDetectionTest(unittest.TestCase):
    def test_missing_directory_is_detected(self):
        exc = RcloneError(
            "rclone exited with 3 : 2026/12/07 12:03:23 ERROR : error listing: "
            "directory not found"
        )
        self.assertTrue(_remote_folder_missing(exc))

    def test_other_errors_are_not_treated_as_missing(self):
        exc = RcloneError("rclone exited with 3 : 401 Unauthorized")
        self.assertFalse(_remote_folder_missing(exc))

    def test_other_errors_are_not_treated_as_missing_plain_exception(self):
        self.assertFalse(_remote_folder_missing(Exception("connection reset")))


class CopiedFileNameTest(unittest.TestCase):
    def test_classic_format(self):
        line = "2026/12/07 12:05:12 INFO  : photos/2024/img.jpg: Copied (new)"
        self.assertEqual(copied_file_name(line), "photos/2024/img.jpg")

    def test_reversed_format(self):
        line = "2026/12/07 12:05:12 INFO  : Copied (new): photos/2024/img.jpg"
        self.assertEqual(copied_file_name(line), "photos/2024/img.jpg")

    def test_without_timestamp(self):
        self.assertEqual(copied_file_name("a/b.txt: Copied (new)"), "a/b.txt")

    def test_replaced_is_recognised(self):
        line = "2026/12/07 12:05:12 INFO  : a/b.txt: Copied (replaced)"
        self.assertEqual(copied_file_name(line), "a/b.txt")

    def test_other_lines_have_no_file_name(self):
        self.assertIsNone(copied_file_name("2026/12/07 12:05:12 INFO  : Transferred: 1 MiB"))
        self.assertIsNone(copied_file_name(""))


class FakeEngine(object):
    """Stands in for rclone and replays a realistic log output."""

    def __init__(self):
        self.calls = []

    def available(self):
        return True

    def remote_name(self, job_id):
        return "drime-job-%s" % job_id

    def write_config(self, remotes):
        self.calls.append("config")

    def list_files(self, remote_path):
        self.calls.append("list")
        return {}

    def copy(self, source, destination, files_from=None, extra=None,
             timeout=None, on_line=None, cancel=None):
        self.calls.append("copy")
        if on_line:
            on_line("2026/12/07 12:05:12 INFO  : photos/a.jpg: Copied (new)")
            on_line("2026/12/07 12:05:13 INFO  : photos/b.jpg: Copied (new)")
            on_line("2026/12/07 12:05:14 INFO  : Transferred: 1.000 MiB, 2 MiB, 50%")

    def execute_stream(self, args, on_line=None, timeout=None, cancel=None):
        self.calls.append("copyto")
        return ""

    def delete(self, remote_path, files_from=None, extra=None, timeout=None):
        self.calls.append("delete")
        return ""


class CancellingEngine(FakeEngine):
    """Stands in for a transfer that is stopped half way through."""

    def copy(self, source, destination, files_from=None, extra=None,
             timeout=None, on_line=None, cancel=None):
        self.calls.append("copy")
        if on_line:
            on_line("2026/12/07 12:05:12 INFO  : photos/a.jpg: Copied (new)")
        raise RcloneCancelled("the transfer was cancelled")


class SlowEngine(FakeEngine):
    """A transfer that runs until it is cancelled."""

    def __init__(self):
        FakeEngine.__init__(self)
        self.started = threading.Event()

    def copy(self, source, destination, files_from=None, extra=None,
             timeout=None, on_line=None, cancel=None):
        self.calls.append("copy")
        self.started.set()
        while True:
            if cancel is not None and cancel.cancelled():
                raise RcloneCancelled("the transfer was cancelled")
            time.sleep(0.05)


class FakeClient(object):
    """Stands in for the Drime API client."""

    def __init__(self, token=None):
        self.created = []

    def folders(self, workspace_id="0"):
        return []

    def create_folder(self, name, parent_id=None, workspace_id="0"):
        self.created.append(name)
        return {"folder": {"id": len(self.created) + 1, "name": name}}


class TransferOrderTest(unittest.TestCase):
    """The folders are created before the first file is transferred."""

    @classmethod
    def setUpClass(cls):
        cls._previous_home = os.environ.get("DRIMESYNC_HOME")
        os.environ["DRIMESYNC_HOME"] = TEMP_HOME
        db.init()
        from drimesync import config
        config.save({"drime": {"token": "test-token"}})
        cls.source = tempfile.mkdtemp(prefix="drimesync-source-")
        os.makedirs(os.path.join(cls.source, "photos"))
        for name in ("a.jpg", "b.jpg"):
            with open(os.path.join(cls.source, "photos", name), "wb") as handle:
                handle.write(b"x" * 16)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.source, ignore_errors=True)
        if cls._previous_home is None:
            os.environ.pop("DRIMESYNC_HOME", None)
        else:
            os.environ["DRIMESYNC_HOME"] = cls._previous_home

    def _job(self):
        # A fresh job per test: the manifest of the previous run would
        # otherwise mark the files as "unchanged".
        return db.create_job({
            "name": "Photos",
            "local_path": self.source,
            "remote_path": "Backup/NAS",
            "remote_workspace_id": "0",
        })

    def test_folders_are_created_before_the_upload(self):
        engine = FakeEngine()
        client = FakeClient()
        runner = Runner(engine_factory=lambda: engine, client_factory=lambda token: client)
        run_id = runner.execute(self._job())
        messages = [entry["message"] for entry in db.run_logs(run_id, limit=500)]
        self.assertIn("建立資料夾 Backup", messages)
        self.assertIn("建立資料夾 Backup/NAS", messages)
        self.assertIn("建立資料夾 Backup/NAS/photos", messages)
        self.assertIn("copy", engine.calls)
        self.assertIn("上傳 1/2：photos/a.jpg", messages)
        self.assertIn("上傳 2/2：photos/b.jpg", messages)

    def test_every_transferred_file_is_logged(self):
        engine = FakeEngine()
        runner = Runner(engine_factory=lambda: engine, client_factory=lambda token: FakeClient())
        run_id = runner.execute(self._job())
        messages = [entry["message"] for entry in db.run_logs(run_id, limit=500)]
        logged = [m for m in messages if m.startswith("上傳 ")]
        self.assertEqual(len(logged), 2)

    def test_the_folders_are_created_before_the_copy(self):
        engine = FakeEngine()
        client = FakeClient()
        runner = Runner(engine_factory=lambda: engine, client_factory=lambda token: client)
        run_id = runner.execute(self._job())
        messages = [entry["message"] for entry in db.run_logs(run_id, limit=500)]
        self.assertLess(messages.index("建立資料夾 Backup/NAS/photos"),
                        messages.index("Uploading 2 files"))


class CancellationTest(unittest.TestCase):
    """A running transfer can be stopped by the user."""

    @classmethod
    def setUpClass(cls):
        cls._previous_home = os.environ.get("DRIMESYNC_HOME")
        os.environ["DRIMESYNC_HOME"] = TEMP_HOME
        db.init()
        from drimesync import config
        config.save({"drime": {"token": "test-token"}})
        cls.source = tempfile.mkdtemp(prefix="drimesync-cancel-")
        os.makedirs(os.path.join(cls.source, "photos"))
        for name in ("a.jpg", "b.jpg"):
            with open(os.path.join(cls.source, "photos", name), "wb") as handle:
                handle.write(b"x" * 16)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.source, ignore_errors=True)
        if cls._previous_home is None:
            os.environ.pop("DRIMESYNC_HOME", None)
        else:
            os.environ["DRIMESYNC_HOME"] = cls._previous_home

    def _job(self):
        return db.create_job({
            "name": "Photos",
            "local_path": self.source,
            "remote_path": "Backup/Cancel",
            "remote_workspace_id": "0",
        })

    def _runner(self, engine):
        return Runner(engine_factory=lambda: engine,
                      client_factory=lambda token: FakeClient())

    def test_a_stopped_transfer_ends_as_cancelled(self):
        runner = self._runner(CancellingEngine())
        run_id = runner.execute(self._job())
        run = db.get_run(run_id)
        self.assertEqual(run["status"], "cancelled")
        self.assertEqual(run["uploaded_files"], 1)
        # Files that were never uploaded are pending, not failed.
        self.assertEqual(run["failed_files"], 0)

    def test_a_stopped_transfer_keeps_the_finished_files(self):
        job = self._job()
        runner = self._runner(CancellingEngine())
        runner.execute(job)
        manifest = db.manifest_for(job["id"])
        self.assertIn("photos/a.jpg", manifest)
        self.assertNotIn("photos/b.jpg", manifest)

    def test_the_stop_is_written_to_the_log(self):
        runner = self._runner(CancellingEngine())
        run_id = runner.execute(self._job())
        messages = [entry["message"] for entry in db.run_logs(run_id, limit=500)]
        self.assertTrue(any(m.startswith("已停止傳輸") for m in messages))
        self.assertIn("執行已停止", messages)

    def test_a_run_that_is_cancelled_before_the_start_does_not_transfer(self):
        engine = CancellingEngine()
        runner = self._runner(engine)
        cancellation = Cancellation()
        cancellation.cancel()
        run_id = runner.execute(self._job(), cancellation=cancellation)
        run = db.get_run(run_id)
        self.assertEqual(run["status"], "cancelled")
        self.assertNotIn("copy", engine.calls)


class ShutdownTest(unittest.TestCase):
    """Stopping the service must not leave a transfer behind."""

    @classmethod
    def setUpClass(cls):
        cls._previous_home = os.environ.get("DRIMESYNC_HOME")
        os.environ["DRIMESYNC_HOME"] = TEMP_HOME
        db.init()
        from drimesync import config
        config.save({"drime": {"token": "test-token"}})
        cls.source = tempfile.mkdtemp(prefix="drimesync-shutdown-")
        os.makedirs(os.path.join(cls.source, "photos"))
        with open(os.path.join(cls.source, "photos", "a.jpg"), "wb") as handle:
            handle.write(b"x" * 16)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.source, ignore_errors=True)
        if cls._previous_home is None:
            os.environ.pop("DRIMESYNC_HOME", None)
        else:
            os.environ["DRIMESYNC_HOME"] = cls._previous_home

    def test_a_running_job_is_stopped_when_the_service_shuts_down(self):
        engine = SlowEngine()
        runner = Runner(engine_factory=lambda: engine,
                        client_factory=lambda token: FakeClient())
        job = db.create_job({
            "name": "Photos",
            "local_path": self.source,
            "remote_path": "Backup/Shutdown",
            "remote_workspace_id": "0",
        })
        runner.start(job["id"])
        for _ in range(100):
            if engine.started.is_set():
                break
            time.sleep(0.05)
        self.assertTrue(engine.started.is_set(), "the transfer never started")

        report = runner.shutdown(timeout=15)
        self.assertGreaterEqual(report["cancelled"], 1)
        self.assertFalse(runner.is_running(job["id"]))

        runs = db.list_runs(job_id=job["id"], limit=1)
        self.assertEqual(runs[0]["status"], "cancelled")

    def test_stopping_an_old_record_leaves_the_current_transfer_alone(self):
        """A leftover record must not interrupt the transfer that is live."""
        engine = SlowEngine()
        runner = Runner(engine_factory=lambda: engine,
                        client_factory=lambda token: FakeClient())
        job = db.create_job({
            "name": "Photos",
            "local_path": self.source,
            "remote_path": "Backup/Shutdown",
            "remote_workspace_id": "0",
        })
        # A record from an earlier session that never finished.
        old_run_id = db.start_run(job["id"], trigger="manual")

        runner.start(job["id"])
        for _ in range(100):
            if engine.started.is_set():
                break
            time.sleep(0.05)
        self.assertTrue(engine.started.is_set())

        live_run_id = db.list_runs(job_id=job["id"], limit=1)[0]["id"]
        self.assertNotEqual(live_run_id, old_run_id)

        self.assertFalse(runner.cancel_run(old_run_id))
        self.assertTrue(runner.cancel_run(live_run_id))
        runner.shutdown(timeout=15)


if __name__ == "__main__":
    unittest.main()
