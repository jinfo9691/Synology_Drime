#!/usr/bin/env python3
"""Tests for the cancellation of a running rclone transfer.

The "stop" button in the web UI has to end the transfer *now*, not after the
last file. That only works when the rclone process is really terminated, so
these tests drive the real :class:`drimesync.rclone_engine.RcloneEngine`
against a stand-in process that would run forever.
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

from drimesync import rclone_engine  # noqa: E402
from drimesync.rclone_engine import RcloneCancelled, RcloneEngine  # noqa: E402

#: A stand-in for rclone: it prints one transfer line and then blocks.
FAKE_RCLONE = """
import sys, time
if "version" in sys.argv:
    print("rclone v0.0.0-fake")
    sys.exit(0)
print("2026/12/07 12:05:12 INFO  : photos/a.jpg: Copied (new)", flush=True)
time.sleep(300)
"""


class CancelFlag(object):
    """The same interface the runner uses."""

    def __init__(self):
        self._event = threading.Event()

    def cancel(self):
        self._event.set()

    def cancelled(self):
        return self._event.is_set()


class FakeProcessEngine(RcloneEngine):
    """Runs the stand-in script instead of the real rclone binary."""

    def __init__(self, script, **kwargs):
        super(FakeProcessEngine, self).__init__(binary="fake", **kwargs)
        self.script = script

    def build_command(self, args):
        return [sys.executable, self.script] + list(args)


class CancelDuringTransferTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="drimesync-cancel-")
        self.script = os.path.join(self.root, "fake_rclone.py")
        with open(self.script, "w", encoding="utf-8") as handle:
            handle.write(FAKE_RCLONE)
        self.config = os.path.join(self.root, "rclone.conf")
        self.engine = FakeProcessEngine(self.script, config_path=self.config)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_a_cancelled_transfer_ends_the_process(self):
        flag = CancelFlag()
        timer = threading.Timer(1.0, flag.cancel)
        timer.start()
        lines = []
        started = time.time()
        try:
            with self.assertRaises(RcloneCancelled):
                self.engine.execute_stream(
                    ["copy", "source", "target"], on_line=lines.append, cancel=flag)
        finally:
            timer.cancel()
        elapsed = time.time() - started
        # The stand-in process sleeps for 300 seconds: finishing this fast
        # proves that it was terminated instead of waited for.
        self.assertLess(elapsed, 20, "the transfer was not interrupted")
        self.assertTrue(lines, "the output before the stop was still delivered")

    def test_copy_forwards_the_cancellation(self):
        flag = CancelFlag()
        timer = threading.Timer(1.0, flag.cancel)
        timer.start()
        started = time.time()
        try:
            with self.assertRaises(RcloneCancelled):
                self.engine.copy(
                    "source", "target", on_line=lambda line: None, cancel=flag)
        finally:
            timer.cancel()
        self.assertLess(time.time() - started, 20)

    def test_a_transfer_without_cancellation_runs_to_the_end(self):
        lines = []
        self.assertIsNone(self.engine.execute_stream(
            ["version"], on_line=lines.append, timeout=30))

    def test_terminate_all_kills_the_running_processes(self):
        """The uninstall path has to leave no rclone behind."""
        errors = []

        def run():
            try:
                self.engine.execute_stream(
                    ["copy", "source", "target"], on_line=lambda line: None)
            except Exception as exc:
                errors.append(exc)

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        for _ in range(50):
            if rclone_engine.active_processes():
                break
            time.sleep(0.1)
        self.assertTrue(rclone_engine.active_processes(),
                        "the stand-in process was never registered")

        killed = rclone_engine.terminate_all()
        thread.join(timeout=15)
        self.assertFalse(thread.is_alive(), "the transfer did not stop")
        self.assertGreaterEqual(killed, 1)
        self.assertFalse(rclone_engine.active_processes())

    def test_terminate_all_without_a_running_process_is_harmless(self):
        self.assertEqual(rclone_engine.terminate_all(), 0)


if __name__ == "__main__":
    unittest.main()
