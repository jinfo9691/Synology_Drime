"""Tests for the initial Web UI password."""

import os
import shutil
import sys
import tempfile
import unittest

APP_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app")
sys.path.insert(0, APP_DIR)

TEMP_HOME = tempfile.mkdtemp(prefix="drimesync-mainhome-")

from drimesync import config  # noqa: E402
from drimesync.server import verify_password  # noqa: E402

import main  # noqa: E402


class FakeLogger(object):
    def __init__(self):
        self.messages = []

    def _log(self, level, message, *args):
        self.messages.append((level, message % args if args else message))

    def info(self, message, *args):
        self._log("info", message, *args)

    def warning(self, message, *args):
        self._log("warning", message, *args)

    def error(self, message, *args):
        self._log("error", message, *args)


class InitialPasswordTest(unittest.TestCase):
    def setUp(self):
        self._previous_home = os.environ.get("DRIMESYNC_HOME")
        os.environ["DRIMESYNC_HOME"] = TEMP_HOME
        self._config_path = os.path.join(TEMP_HOME, "config.json")
        if os.path.exists(self._config_path):
            os.remove(self._config_path)
        self._password_file = os.path.join(TEMP_HOME, "INITIAL_PASSWORD.txt")
        if os.path.exists(self._password_file):
            os.remove(self._password_file)

    def tearDown(self):
        for path in (self._config_path, self._password_file):
            if os.path.exists(path):
                os.remove(path)
        if self._previous_home is None:
            os.environ.pop("DRIMESYNC_HOME", None)
        else:
            os.environ["DRIMESYNC_HOME"] = self._previous_home

    def test_the_first_start_uses_the_default_password(self):
        logger = FakeLogger()
        password = main.ensure_admin_password(logger)
        self.assertEqual(password, "admin123")
        auth = config.load()["auth"]
        self.assertTrue(verify_password("admin123", auth["password_hash"],
                                        auth["password_salt"]))
        self.assertEqual(auth["username"], "admin")

    def test_the_password_file_is_written(self):
        main.ensure_admin_password(FakeLogger())
        with open(self._password_file, encoding="utf-8") as handle:
            content = handle.read()
        self.assertIn("user: admin", content)
        self.assertIn("password: admin123", content)

    def test_an_existing_password_is_never_overwritten(self):
        from drimesync.server import hash_password
        digest, salt = hash_password("something-else")
        config.save({"auth": {"username": "admin", "password_hash": digest,
                              "password_salt": salt}})
        self.assertIsNone(main.ensure_admin_password(FakeLogger()))
        auth = config.load()["auth"]
        self.assertTrue(verify_password("something-else", auth["password_hash"],
                                        auth["password_salt"]))
        self.assertFalse(verify_password("admin123", auth["password_hash"],
                                         auth["password_salt"]))

    def test_the_second_start_does_not_change_anything(self):
        main.ensure_admin_password(FakeLogger())
        self.assertIsNone(main.ensure_admin_password(FakeLogger()))

    def tearDownClass():
        shutil.rmtree(TEMP_HOME, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
