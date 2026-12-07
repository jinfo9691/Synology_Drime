"""Tests for running more than one backup job at the same time.

A NAS is a small machine: two parallel transfers fight over the bandwidth,
the disk and the state database. DrimeSync therefore limits how many jobs
run at the same time and queues the rest. These tests make sure that

* the second job really waits and starts as soon as a slot is free,
* the jobs do not share their rclone configuration (that would make one
  job overwrite the remote of the other one),
* the state database survives parallel writes.
"""

import os
import shutil
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app"))

TEMP_HOME = tempfile.mkdtemp(prefix="drimesync-concurrent-")

from drimesync import db  # noqa: E402
from drimesync.runner import Runner  # noqa: E402
from drimesync.rclone_engine import RcloneCancelled  # noqa: E402


class BlockingEngine(object):
    """Stands in for rclone and blocks until the test lets it through."""

    def __init__(self):
        self.calls = []
        self.started = threading.Event()
        self.release = threading.Event()
        self.config_paths = []

    def available(self):
        return True

    def remote_name(self, job_id):
        return "drime-job-%s" % job_id

    def write_config(self, remotes):
        self.calls.append("config")
        self.config_paths.append(getattr(self, "config_path", None))

    def list_files(self, remote_path):
        self.calls.append("list")
        return {}

    def copy(self, source, destination, files_from=None, extra=None,
             timeout=None, on_line=None, cancel=None):
        self.calls.append("copy")
        self.started.set()
        while True:
            if self.release.is_set():
                return
            if cancel is not None and cancel.cancelled():
                raise RcloneCancelled("the transfer was cancelled")
            time.sleep(0.05)

    def execute_stream(self, args, on_line=None, timeout=None, cancel=None):
        self.calls.append("copyto")
        return ""

    def delete(self, remote_path, files_from=None, extra=None, timeout=None):
        self.calls.append("delete")
        return ""


class FakeClient(object):
    def __init__(self, token=None):
        self.created = []

    def folders(self, workspace_id="0"):
        return []

    def create_folder(self, name, parent_id=None, workspace_id="0"):
        self.created.append(name)
        return {"folder": {"id": len(self.created) + 1, "name": name}}


class EngineFactory(object):
    """Hands out a fresh engine for every job that starts.

    Every engine blocks until its own release is set, so a test can let one
    job finish while the next one is still waiting for its turn.
    """

    def __init__(self):
        self.engines = []
        self._lock = threading.Lock()

    def __call__(self):
        engine = BlockingEngine()
        with self._lock:
            self.engines.append(engine)
        return engine

    def wait_started(self, count=1, timeout=15):
        deadline = time.time() + timeout
        while time.time() < deadline:
            with self._lock:
                engines = list(self.engines)
            if len(engines) >= count and all(
                    engine.started.is_set() for engine in engines[:count]):
                return True
            time.sleep(0.05)
        return False

    def release(self, index):
        with self._lock:
            engines = list(self.engines)
        if index < len(engines):
            engines[index].release.set()


class ConcurrencyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._previous_home = os.environ.get("DRIMESYNC_HOME")
        os.environ["DRIMESYNC_HOME"] = TEMP_HOME
        db.init()
        from drimesync import config
        config.save({"drime": {"token": "test-token"},
                     "transfer": {"max_concurrent_jobs": 1}})
        cls.source = tempfile.mkdtemp(prefix="drimesync-concurrent-src-")
        os.makedirs(os.path.join(cls.source, "photos"))
        for name in ("a.jpg", "b.jpg"):
            with open(os.path.join(cls.source, "photos", name), "wb") as handle:
                handle.write(b"x" * 16)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.source, ignore_errors=True)
        shutil.rmtree(TEMP_HOME, ignore_errors=True)
        if cls._previous_home is None:
            os.environ.pop("DRIMESYNC_HOME", None)
        else:
            os.environ["DRIMESYNC_HOME"] = cls._previous_home

    def _job(self, name):
        return db.create_job({
            "name": name,
            "local_path": self.source,
            "remote_path": "Backup/%s" % name,
            "remote_workspace_id": "0",
        })

    def _runner(self, factory, limit=1):
        return Runner(engine_factory=factory,
                      client_factory=lambda token: FakeClient(),
                      max_concurrent=limit)

    def _wait_for(self, event, timeout=10):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if event.is_set():
                return True
            time.sleep(0.05)
        return False

    def test_the_second_job_waits_for_a_free_slot(self):
        factory = EngineFactory()
        runner = self._runner(factory)
        first = self._job("First")
        second = self._job("Second")

        runner.start(first["id"])
        self.assertTrue(factory.wait_started(1))
        second_run = runner.start(second["id"])

        self.assertTrue(runner.is_running(first["id"]))
        self.assertTrue(runner.is_queued(second["id"]))
        self.assertEqual(db.get_run(second_run)["status"], "queued")
        # Only one transfer is going on.
        self.assertEqual(len(factory.engines), 1)

        factory.release(0)
        runner.shutdown(timeout=10)

    def test_a_queued_job_starts_when_a_slot_is_free(self):
        factory = EngineFactory()
        runner = self._runner(factory)
        first = self._job("First")
        second = self._job("Second")

        runner.start(first["id"])
        self.assertTrue(factory.wait_started(1))
        second_run = runner.start(second["id"])
        self.assertEqual(db.get_run(second_run)["status"], "queued")

        # The first job finishes - the queued one has to take its place.
        factory.release(0)
        deadline = time.time() + 15
        while time.time() < deadline:
            if runner.is_running(second["id"]):
                break
            time.sleep(0.05)
        self.assertTrue(runner.is_running(second["id"]))
        self.assertFalse(runner.is_queued(second["id"]))
        self.assertEqual(db.get_run(second_run)["status"], "running")

        factory.release(1)
        runner.shutdown(timeout=10)

    def test_a_queued_job_can_be_cancelled(self):
        factory = EngineFactory()
        runner = self._runner(factory)
        first = self._job("First")
        second = self._job("Second")

        runner.start(first["id"])
        self.assertTrue(factory.wait_started(1))
        second_run = runner.start(second["id"])
        self.assertEqual(db.get_run(second_run)["status"], "queued")

        self.assertTrue(runner.cancel_run(second_run))
        self.assertFalse(runner.is_queued(second["id"]))
        self.assertEqual(db.get_run(second_run)["status"], "cancelled")

        factory.release(0)
        runner.shutdown(timeout=10)

    def test_every_job_gets_its_own_rclone_config(self):
        """A shared config file would make the jobs overwrite each other."""
        factory = EngineFactory()
        runner = self._runner(factory, limit=2)
        first = self._job("First")
        second = self._job("Second")

        runner.start(first["id"])
        self.assertTrue(factory.wait_started(1))
        runner.start(second["id"])
        self.assertTrue(factory.wait_started(2))

        paths = []
        for engine in factory.engines:
            paths.extend(path for path in engine.config_paths if path)
        self.assertEqual(len(paths), 2)
        self.assertEqual(len(set(paths)), 2, "the jobs share a config file")

        factory.release(0)
        factory.release(1)
        runner.shutdown(timeout=10)

    def test_parallel_writes_to_the_database_survive(self):
        """Two jobs writing their manifest at the same time must not fail."""
        job = self._job("Writers")
        errors = []

        def writer(offset):
            try:
                for round_number in range(20):
                    db.record_files(job["id"], [
                        {"rel_path": "photos/%d-%d.jpg" % (offset, round_number),
                         "size": 16, "mtime": 1000.0, "status": "uploaded"}
                    ])
                    db.append_log(1, "info", "writer %d round %d" % (offset, round_number))
            except Exception as exc:  # pragma: no cover - only on a failure
                errors.append(exc)

        threads = [threading.Thread(target=writer, args=(index,)) for index in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60)

        self.assertEqual(errors, [])
        manifest = db.manifest_for(job["id"])
        self.assertEqual(len(manifest), 80)


if __name__ == "__main__":
    unittest.main()
