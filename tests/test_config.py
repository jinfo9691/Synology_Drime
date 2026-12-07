"""Tests for the settings store and the password handling."""

import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app"))

TEMP_HOME = tempfile.mkdtemp(prefix="drimesync-home-")

from drimesync import config  # noqa: E402
from drimesync.server import hash_password, verify_password  # noqa: E402


class ConfigTest(unittest.TestCase):
    def setUp(self):
        self._previous_home = os.environ.get("DRIMESYNC_HOME")
        os.environ["DRIMESYNC_HOME"] = TEMP_HOME
        path = os.path.join(TEMP_HOME, "config.json")
        if os.path.exists(path):
            os.remove(path)

    def tearDown(self):
        path = os.path.join(TEMP_HOME, "config.json")
        if os.path.exists(path):
            os.remove(path)
        if self._previous_home is None:
            os.environ.pop("DRIMESYNC_HOME", None)
        else:
            os.environ["DRIMESYNC_HOME"] = self._previous_home

    def test_defaults_are_returned_when_nothing_is_stored(self):
        settings = config.load()
        self.assertEqual(settings["drime"]["token"], "")
        self.assertEqual(settings["server"]["port"], 5055)

    def test_save_and_load_roundtrip(self):
        config.save({"drime": {"token": "secret-token"}, "server": {"port": 6000}})
        settings = config.load()
        self.assertEqual(settings["drime"]["token"], "secret-token")
        self.assertEqual(settings["server"]["port"], 6000)
        # untouched keys keep their default
        self.assertEqual(settings["defaults"]["mode"], "copy")

    def test_update_merges_instead_of_replacing(self):
        config.save({"drime": {"token": "abc"}})
        config.update({"server": {"port": 7000}})
        settings = config.load()
        self.assertEqual(settings["drime"]["token"], "abc")
        self.assertEqual(settings["server"]["port"], 7000)

    def test_public_view_hides_the_token(self):
        config.save({"drime": {"token": "abcdefghijklmnop"}})
        view = config.public_view()
        self.assertNotIn("token", view["drime"])
        self.assertTrue(view["drime"]["token_set"])
        self.assertNotIn("abcdefghijklmnop", str(view))

    def test_public_view_marks_missing_token(self):
        view = config.public_view()
        self.assertFalse(view["drime"]["token_set"])


class PasswordTest(unittest.TestCase):
    def test_hash_and_verify(self):
        digest, salt = hash_password("s3cret")
        self.assertTrue(verify_password("s3cret", digest, salt))
        self.assertFalse(verify_password("wrong", digest, salt))

    def test_salt_is_random(self):
        digest_a, salt_a = hash_password("s3cret")
        digest_b, salt_b = hash_password("s3cret")
        self.assertNotEqual(salt_a, salt_b)
        self.assertNotEqual(digest_a, digest_b)

    def test_empty_password_never_verifies(self):
        self.assertFalse(verify_password("", "", ""))


if __name__ == "__main__":
    unittest.main()
