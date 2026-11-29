# -*- coding: utf-8 -*-
"""P0-1 章锚点 Python 端回归：读与 tools/test_chapter_anchors.js 相同的 tests/chapter_anchors/cases.json。"""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # 允许直接 python tools/test_chapter_anchors.py
import pipeline  # noqa: E402


def load_cases():
    here = os.path.dirname(os.path.abspath(__file__))
    path = os.path.join(here, "..", "tests", "chapter_anchors", "cases.json")
    with open(path, encoding="utf-8") as f:
        return json.load(f)["cases"]


def chapter_at(starts, block_index):
    """与 JS chapterAt 同规则：最后一个已采用且 <= block_index 的章；无则 None（0 起返回 1 起）。"""
    best = None
    for i, s in enumerate(starts):
        if s is None:
            continue
        if s > block_index:
            break
        best = i
    return None if best is None else best + 1


class TestChapterAnchors(unittest.TestCase):
    def test_shared_cases(self):
        cases = load_cases()
        self.assertGreater(len(cases), 0)
        for c in cases:
            with self.subTest(case=c["name"]):
                r = pipeline.chapter_anchor_starts(c["blocks"], c["chapters"])
                self.assertEqual(r["starts"], c["expect"]["starts"], "starts")
                self.assertEqual(r["anomalies"], c["expect"]["anomalies"], "anomalies")
                got = [chapter_at(r["starts"], i) for i in range(len(c["blocks"]))]
                self.assertEqual(got, c["expect"]["chapterAt"], "chapterAt")

    def test_empty_inputs(self):
        self.assertEqual(pipeline.chapter_anchor_starts([], [])["starts"], [])
        self.assertEqual(pipeline.chapter_anchor_starts(None, None)["starts"], [])

    def test_structure_diag_accepts_legacy_block_ids(self):
        blocks = [
            {"id": "b1", "type": "heading", "level": 1, "text": "第1章 甲"},
            {"id": "b2", "type": "paragraph", "text": "正文"},
            {"id": "b3", "type": "heading", "level": 1, "text": "第2章 乙"},
        ]
        book = {"blocks": blocks,
                "chapters": [{"id": "c1", "title": "第1章 甲", "startBlock": "b1"},
                             {"id": "c2", "title": "第2章 乙", "startBlock": "b3"}]}
        sd = pipeline.structure_diag(book)
        self.assertEqual(sd["startUnresolved"], 0, "旧块 id 应能解析")
        self.assertEqual(sd["startNonTitle"], 0, "两个起点都指标题")
        self.assertEqual(sd["chapters"], 2)

    def test_structure_diag_counts_unresolved_without_faking_zero(self):
        blocks = [{"id": "b1", "type": "paragraph", "text": "正文"}]
        book = {"blocks": blocks,
                "chapters": [{"id": "c1", "title": "第1章", "startBlock": "bX"},
                             {"id": "c2", "title": "第2章", "startBlock": 0}]}
        sd = pipeline.structure_diag(book)
        self.assertEqual(sd["startUnresolved"], 1)
        self.assertEqual(sd["startNonTitle"], 1, "0 号块是正文段落且不是标题")
        self.assertEqual(sd["chapters"], 2)


if __name__ == "__main__":
    unittest.main()
