# -*- coding: utf-8 -*-
"""release_verify.py 的自测：树指纹稳定/可区分，判定规则只认 rc。

不跑真实回归（那由 release_verify 自己跑，CI 与发版记录里各有一份）。
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))

import release_verify as rv  # noqa: E402


class TreeDigestTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "a").mkdir()
        (self.root / "a" / "x.txt").write_text("x", encoding="utf-8")
        (self.root / "b.txt").write_text("b", encoding="utf-8")

    def test_stable_across_calls(self):
        self.assertEqual(rv.tree_digest(str(self.root)), rv.tree_digest(str(self.root)))

    def test_content_change_changes_digest(self):
        before = rv.tree_digest(str(self.root))
        (self.root / "b.txt").write_text("c", encoding="utf-8")
        after = rv.tree_digest(str(self.root))
        self.assertNotEqual(before["digest"], after["digest"])
        self.assertEqual(before["files"], after["files"])

    def test_rename_changes_digest(self):
        before = rv.tree_digest(str(self.root))
        os.rename(self.root / "b.txt", self.root / "bb.txt")
        self.assertNotEqual(before["digest"], rv.tree_digest(str(self.root))["digest"])

    def test_counts_files_and_bytes(self):
        d = rv.tree_digest(str(self.root))
        self.assertEqual(d["files"], 2)
        self.assertEqual(d["bytes"], 2)


class VerdictTest(unittest.TestCase):
    def test_all_pass(self):
        v, failed, skipped = rv.verdict([{"name": "a", "rc": 0}, {"name": "b", "rc": 0}])
        self.assertEqual((v, failed, skipped), ("PASS", [], []))

    def test_any_nonzero_fails(self):
        v, failed, skipped = rv.verdict([{"name": "a", "rc": 0}, {"name": "b", "rc": 2}])
        self.assertEqual(v, "FAIL")
        self.assertEqual([s["name"] for s in failed], ["b"])

    def test_none_means_skipped_not_failed(self):
        v, failed, skipped = rv.verdict([{"name": "a", "rc": 0}, {"name": "b", "rc": None}])
        self.assertEqual(v, "PASS")
        self.assertEqual([s["name"] for s in skipped], ["b"])

    def test_timeout_124_fails(self):
        v, failed, _ = rv.verdict([{"name": "a", "rc": 124}])
        self.assertEqual(v, "FAIL")
        self.assertEqual(len(failed), 1)


if __name__ == "__main__":
    unittest.main()
