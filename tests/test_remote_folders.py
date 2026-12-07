"""Tests for the remote folder structure that is created before the upload."""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app"))

from drimesync import remote_folders  # noqa: E402
from drimesync.drime_client import DrimeError  # noqa: E402


class FakeClient(object):
    """Minimal stand-in for the Drime API client."""

    def __init__(self, existing=None, fail_on=None):
        self.existing = list(existing or [])
        self.created = []
        self.fail_on = fail_on
        self._next_id = 100

    def folders(self, workspace_id="0"):
        return list(self.existing)

    def create_folder(self, name, parent_id=None, workspace_id="0"):
        if self.fail_on and self.fail_on in name:
            raise DrimeError("boom")
        self.created.append((name, parent_id))
        self._next_id += 1
        folder = {"id": self._next_id, "name": name, "parent_id": parent_id}
        self.existing.append(folder)
        return {"folder": folder}


class LocalDirectoriesTest(unittest.TestCase):
    def test_every_parent_directory_is_listed(self):
        dirs = remote_folders.local_directories(
            ["a/b/c.txt", "a/d.txt", "e.txt"]
        )
        self.assertEqual(dirs, ["a", "a/b"])

    def test_empty_input(self):
        self.assertEqual(remote_folders.local_directories([]), [])
        self.assertEqual(remote_folders.local_directories(None), [])


class CreateStructureTest(unittest.TestCase):
    def test_existing_folders_are_reused(self):
        client = FakeClient([{"id": 1, "name": "Backup", "parent_id": None}])
        created = remote_folders.create_structure(
            client, remote_path="Backup", rel_paths=["photo.jpg"]
        )
        self.assertEqual(created, 0)
        self.assertEqual(client.created, [])

    def test_missing_folders_are_created(self):
        client = FakeClient()
        created = remote_folders.create_structure(
            client, remote_path="Backup/NAS", rel_paths=["2024/01/a.jpg"]
        )
        self.assertEqual(created, 4)
        self.assertEqual(
            [name for name, _ in client.created], ["Backup", "NAS", "2024", "01"]
        )

    def test_sibling_folders_share_the_same_parent(self):
        client = FakeClient()
        remote_folders.create_structure(
            client, remote_path="NAS", rel_paths=["2024/01/a.jpg", "2024/02/b.jpg"]
        )
        names = [name for name, _ in client.created]
        self.assertEqual(names, ["NAS", "2024", "01", "02"])
        # "01" and "02" must not become children of each other.
        by_name = {name: parent for name, parent in client.created}
        self.assertEqual(by_name["01"], by_name["02"])

    def test_the_target_path_is_the_parent_of_the_local_structure(self):
        client = FakeClient()
        remote_folders.create_structure(
            client, remote_path="Backup/NAS", rel_paths=["2024/a.jpg"]
        )
        by_name = {name: parent for name, parent in client.created}
        nas_id = client.existing[1]["id"]      # the folder named "NAS"
        self.assertEqual(by_name["2024"], nas_id)

    def test_a_failing_creation_is_reported_and_stops_the_walk(self):
        client = FakeClient(fail_on="NAS")
        messages = []
        created = remote_folders.create_structure(
            client,
            remote_path="Backup/NAS",
            rel_paths=["2024/a.jpg"],
            log=lambda level, message: messages.append((level, message)),
        )
        self.assertEqual(created, 1)
        self.assertTrue(any(level == "warn" for level, _ in messages))

    def test_a_failing_folder_list_does_not_stop_the_run(self):
        class BrokenClient(FakeClient):
            def folders(self, workspace_id="0"):
                raise DrimeError("no access")

        client = BrokenClient()
        messages = []
        created = remote_folders.create_structure(
            client,
            remote_path="NAS",
            rel_paths=["a.jpg"],
            log=lambda level, message: messages.append((level, message)),
        )
        self.assertEqual(created, 1)
        self.assertTrue(any(level == "warn" for level, _ in messages))


if __name__ == "__main__":
    unittest.main()
