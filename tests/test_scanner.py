"""Tests for the scanner and its include/exclude patterns."""

import os
import shutil
import tempfile
import unittest

import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app"))

from drimesync import scanner  # noqa: E402


class PatternSetTest(unittest.TestCase):
    def test_basename_pattern_matches_at_any_depth(self):
        patterns = scanner.PatternSet("*.tmp")
        self.assertTrue(patterns.matches("a.tmp"))
        self.assertTrue(patterns.matches("deep/nested/a.tmp"))
        self.assertFalse(patterns.matches("a.tmpx"))

    def test_path_pattern_is_anchored(self):
        patterns = scanner.PatternSet("photos/*.jpg")
        self.assertTrue(patterns.matches("photos/a.jpg"))
        self.assertFalse(patterns.matches("backup/photos/a.jpg"))

    def test_double_star_matches_multiple_levels(self):
        patterns = scanner.PatternSet("**/cache")
        self.assertTrue(patterns.matches("cache"))
        self.assertTrue(patterns.matches("a/b/cache"))

    def test_leading_slash_anchors_the_pattern(self):
        patterns = scanner.PatternSet("/data/report.pdf")
        self.assertTrue(patterns.matches("data/report.pdf"))
        self.assertFalse(patterns.matches("old/data/report.pdf"))

    def test_multiple_patterns_are_comma_separated(self):
        patterns = scanner.PatternSet("*.log, *.bak")
        self.assertTrue(patterns.matches("x.log"))
        self.assertTrue(patterns.matches("x.bak"))
        self.assertFalse(patterns.matches("x.txt"))


class ScanTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="drimesync-scan-")
        self._make("a.txt", "hello")
        self._make("b.log", "log")
        self._make("sub/c.txt", "world")
        self._make("sub/deep/d.txt", "deep")
        self._make("@eaDir/thumb.jpg", "thumb")

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def _make(self, rel, content):
        path = os.path.join(self.root, rel.replace("/", os.sep))
        directory = os.path.dirname(path)
        if directory and not os.path.isdir(directory):
            os.makedirs(directory)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(content)

    def test_scan_finds_expected_files(self):
        result = scanner.scan(self.root)
        names = sorted(item["rel_path"] for item in result.files)
        self.assertEqual(names, ["a.txt", "b.log", "sub/c.txt", "sub/deep/d.txt"])

    def test_default_excludes_skip_ea_dir(self):
        result = scanner.scan(self.root)
        self.assertNotIn("@eaDir/thumb.jpg",
                         [item["rel_path"] for item in result.files])

    def test_exclude_pattern_is_applied(self):
        result = scanner.scan(self.root, exclude_patterns="*.log")
        names = [item["rel_path"] for item in result.files]
        self.assertNotIn("b.log", names)
        self.assertIn("a.txt", names)

    def test_include_pattern_restricts_the_result(self):
        result = scanner.scan(self.root, include_patterns="sub/**")
        names = sorted(item["rel_path"] for item in result.files)
        self.assertEqual(names, ["sub/c.txt", "sub/deep/d.txt"])

    def test_size_limits(self):
        result = scanner.scan(self.root, max_size_mb=0, min_size_kb=1)
        self.assertEqual(result.files, [])
        result = scanner.scan(self.root, min_size_kb=0)
        self.assertEqual(len(result.files), 4)

    def test_mtime_and_size_are_recorded(self):
        result = scanner.scan(self.root)
        entry = [i for i in result.files if i["rel_path"] == "a.txt"][0]
        self.assertEqual(entry["size"], 5)
        self.assertGreater(entry["mtime"], 0)

    def test_missing_directory_is_reported(self):
        result = scanner.scan(os.path.join(self.root, "does-not-exist"))
        self.assertEqual(result.files, [])
        self.assertTrue(result.warnings)


if __name__ == "__main__":
    unittest.main()
