"""Tests for the incremental sync planner.

The planner is the heart of the package: Drime neither stores modification
times nor content hashes, so the decision what to upload has to be made
locally. The critical case is a file that changed *without* changing its
size - rclone would consider it unchanged, we must not.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app"))

from drimesync import planner, scanner  # noqa: E402


def entry(rel_path, size, mtime):
    return {"rel_path": rel_path, "abs_path": "/tmp/" + rel_path, "size": size,
            "mtime": mtime}


def manifest(rel_path, size, mtime, status="uploaded"):
    return {rel_path: {"rel_path": rel_path, "remote_path": rel_path, "size": size,
                       "mtime": mtime, "status": status}}


class PlannerTest(unittest.TestCase):
    def test_new_file_is_uploaded(self):
        result = scanner.ScanResult()
        result.files = [entry("a.txt", 10, 1000)]
        plan = planner.build(result, {}, remote_files={})
        self.assertEqual(len(plan.upload), 1)
        self.assertEqual(len(plan.skip), 0)
        self.assertEqual(plan.upload[0].reason, "new")

    def test_unchanged_file_is_skipped(self):
        result = scanner.ScanResult()
        result.files = [entry("a.txt", 10, 1000)]
        known = manifest("a.txt", 10, 1000)
        plan = planner.build(result, known, remote_files={"a.txt": 10})
        self.assertEqual(len(plan.skip), 1)
        self.assertEqual(len(plan.upload), 0)
        self.assertEqual(len(plan.replace), 0)

    def test_same_size_but_new_mtime_is_re_uploaded(self):
        """The case rclone alone would silently miss."""
        result = scanner.ScanResult()
        result.files = [entry("a.txt", 10, 2000)]
        known = manifest("a.txt", 10, 1000)
        plan = planner.build(result, known, remote_files={"a.txt": 10})
        self.assertEqual(len(plan.replace), 1)
        self.assertEqual(plan.replace[0].reason, "changed")
        self.assertTrue(plan.replace[0].needs_replace)

    def test_changed_size_is_re_uploaded(self):
        result = scanner.ScanResult()
        result.files = [entry("a.txt", 20, 1000)]
        known = manifest("a.txt", 10, 1000)
        plan = planner.build(result, known, remote_files={"a.txt": 10})
        self.assertEqual(len(plan.replace), 1)

    def test_failed_file_is_retried(self):
        result = scanner.ScanResult()
        result.files = [entry("a.txt", 10, 1000)]
        known = manifest("a.txt", 10, 1000, status="failed")
        plan = planner.build(result, known, remote_files={"a.txt": 10})
        self.assertEqual(len(plan.replace), 1)
        self.assertEqual(plan.replace[0].reason, "retry")

    def test_removed_local_file_is_reported(self):
        result = scanner.ScanResult()
        result.files = []
        known = manifest("gone.txt", 10, 1000)
        plan = planner.build(result, known, remote_files={"gone.txt": 10})
        self.assertEqual(plan.removed, ["gone.txt"])

    def test_conflict_replace_policy(self):
        result = scanner.ScanResult()
        result.files = [entry("a.txt", 10, 1000)]
        plan = planner.build(result, {}, remote_files={"a.txt": 99},
                             duplicate_policy="replace")
        self.assertEqual(len(plan.replace), 1)
        self.assertEqual(len(plan.conflicts), 1)
        self.assertEqual(plan.replace[0].remote_name, "a.txt")

    def test_conflict_skip_policy(self):
        result = scanner.ScanResult()
        result.files = [entry("a.txt", 10, 1000)]
        plan = planner.build(result, {}, remote_files={"a.txt": 99},
                             duplicate_policy="skip")
        self.assertEqual(len(plan.upload), 0)
        self.assertEqual(len(plan.replace), 0)
        self.assertEqual(len(plan.skip), 1)

    def test_conflict_rename_policy(self):
        result = scanner.ScanResult()
        result.files = [entry("a.txt", 10, 1000)]
        plan = planner.build(result, {}, remote_files={"a.txt": 99},
                             duplicate_policy="rename")
        self.assertEqual(len(plan.replace), 1)
        self.assertEqual(plan.replace[0].remote_name, "a1.txt")

    def test_rename_policy_picks_a_free_name(self):
        result = scanner.ScanResult()
        result.files = [entry("sub/a.txt", 10, 1000)]
        plan = planner.build(result, {},
                             remote_files={"sub/a.txt": 1, "sub/a1.txt": 2},
                             duplicate_policy="rename")
        self.assertEqual(plan.replace[0].remote_name, "sub/a2.txt")

    def test_totals(self):
        result = scanner.ScanResult()
        result.files = [entry("a.txt", 10, 1000), entry("b.txt", 20, 1000)]
        known = manifest("b.txt", 20, 1000)
        plan = planner.build(result, known, remote_files={"b.txt": 20})
        self.assertEqual(plan.total, 2)
        summary = plan.as_dict()
        self.assertEqual(summary["upload_count"], 1)
        self.assertEqual(summary["skip_count"], 1)
        self.assertEqual(summary["total_bytes"], 10)


if __name__ == "__main__":
    unittest.main()
