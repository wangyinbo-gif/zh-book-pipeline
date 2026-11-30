# -*- coding: utf-8 -*-
"""page_truth.py 的自测：指标口径固定住，避免以后「悄悄变宽松」。"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))

import page_truth as pt  # noqa: E402

BOOK = {
    "name": "测试书",
    "blocks": [
        {"type": "heading", "page": 12, "text": "第3章 隋唐五代"},
        {"type": "paragraph", "page": 12, "text": "隋唐之世，长安为天下都会，坊市分明，规制宏阔。"},
        {"type": "paragraph", "page": 12, "text": "佛寺塔庙，遍于州郡，其制多受西域之风。"},
        {"type": "figure", "page": 12, "src": "assets/a.webp", "box": [10, 20, 110, 220],
         "caption": "图 3-5 唐长安城平面"},
    ],
    "chapters": [{"title": "第3章 隋唐五代", "startBlock": 0, "startPage": 12}],
}


def sample(**kw):
    base = {
        "id": "H-测试-p12", "book": "测试书", "page": 12, "layout": "figure-mixed",
        "annotatedBy": "A", "annotatedAt": "2026-12-01",
        "lines": ["第3章 隋唐五代", "隋唐之世，长安为天下都会，坊市分明，规制宏阔。",
                  "佛寺塔庙，遍于州郡，其制多受西域之风。"],
        "chars": 49, "chapterHead": "第3章 隋唐五代",
        "figures": [{"bbox": [10, 20, 110, 220], "caption": "图 3-5 唐长安城平面"}],
    }
    base.update(kw)
    return base


class MetricTest(unittest.TestCase):
    def test_perfect_page(self):
        r = pt.score_sample(sample(), BOOK, ".")
        self.assertEqual(r["cer"], 0.0)
        self.assertEqual(r["lineRecall"], 1.0)
        self.assertEqual(r["orderErrors"], 0)
        self.assertEqual(r["chapterDelta"], 0)
        self.assertEqual(r["figureMissed"], 0)
        self.assertEqual(r["figureExtra"], 0)
        self.assertEqual(r["captionMismatch"], 0)

    def test_missing_line_lowers_recall(self):
        s = sample()
        s["lines"] = s["lines"] + ["这一行书稿里根本没有"]
        r = pt.score_sample(s, BOOK, ".")
        self.assertLess(r["lineRecall"], 1.0)
        self.assertEqual(r["linesHit"], 3)

    def test_char_error_counts(self):
        # 真值多出 2 个错字：编辑距离 2，分母＝标注行拼起来的字数
        s = sample(lines=["第3章 隋唐五代", "隋唐之世，长安为天下都会，坊市分明，规制宏阔XX。",
                          "佛寺塔庙，遍于州郡，其制多受西域之风。"])
        s["chars"] = 51
        r = pt.score_sample(s, BOOK, ".")
        self.assertEqual(r["charErrors"], 2)
        self.assertEqual(r["truthChars"], 51)
        self.assertAlmostEqual(r["cer"], 2 / 51.0, places=4)
        self.assertEqual(r["charsMismatch"], 0)

    def test_chars_field_mismatch_is_reported(self):
        s = sample()
        s["chars"] = 40          # 人工少写 9 个字
        r = pt.score_sample(s, BOOK, ".")
        self.assertEqual(r["charsMismatch"], 9)  # 标注长度 49 − 声明 40

    def test_order_inversion(self):
        s = sample(lines=["佛寺塔庙，遍于州郡，其制多受西域之风。",
                          "隋唐之世，长安为天下都会，坊市分明，规制宏阔。"])
        r = pt.score_sample(s, BOOK, ".")
        self.assertEqual(r["orderErrors"], 1)

    def test_chapter_not_on_page(self):
        s = sample(page=13, chapterHead="第3章 隋唐五代", lines=["随便一行"], chars=4)
        r = pt.score_sample(s, BOOK, ".")
        self.assertEqual(r["chapterDelta"], -1)

    def test_figure_missed_and_extra(self):
        s = sample(figures=[{"bbox": [500, 600, 700, 900], "caption": "图 3-6 某塔"}])
        r = pt.score_sample(s, BOOK, ".")
        self.assertEqual(r["figureMissed"], 1)
        self.assertEqual(r["figureExtra"], 1)

    def test_caption_mismatch(self):
        s = sample(figures=[{"bbox": [10, 20, 110, 220], "caption": "图 3-5 唐长安城平面图"}])
        r = pt.score_sample(s, BOOK, ".")
        self.assertEqual(r["figureMissed"], 0)
        self.assertEqual(r["captionMismatch"], 1)

    def test_unannotated_raises(self):
        with self.assertRaises(ValueError):
            pt.score_sample(sample(lines=[], chars=0), BOOK, ".")


class CliTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "books" / "测试书").mkdir(parents=True)
        (self.root / "books" / "测试书" / "book.json").write_text(
            json.dumps(BOOK, ensure_ascii=False), encoding="utf-8")

    def run_cli(self, truth):
        tp = self.root / "truth.json"
        tp.write_text(json.dumps(truth, ensure_ascii=False), encoding="utf-8")
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        return subprocess.run([sys.executable, str(TOOLS / "page_truth.py"),
                               "--truth", str(tp), "--root", str(self.root)],
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace", env=env)

    def test_scored(self):
        r = self.run_cli({"version": 1, "samples": [sample()]})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("100.00%", r.stdout)

    def test_unannotated_exits_3(self):
        r = self.run_cli({"version": 1, "samples": [sample(lines=[], chars=0)]})
        self.assertEqual(r.returncode, 3)
        self.assertIn("拒绝出分", r.stdout)

    def test_missing_book_exits_4(self):
        r = self.run_cli({"version": 1, "samples": [sample(book="不存在")]})
        self.assertEqual(r.returncode, 4)


BOOK_STR = {
    "bookTitle": "测试书（字符串页码与 box）",
    "blocks": [
        {"type": "heading", "page": "12", "y": "10.5", "text": "第3章 隋唐五代"},
        {"type": "paragraph", "page": "12", "y": "30.0", "text": "隋唐之世，长安为天下都会，坊市分明，规制宏阔。"},
        {"type": "figure", "page": "12", "y": "40", "src": "assets/a.webp",
         "box": "[10, 20, 110, 220]", "caption": "图 3-5 唐长安城平面"},
    ],
    "chapters": [{"title": "第3章 隋唐五代", "startBlock": 0, "startPage": "12"}],
}


class RealShapeTest(unittest.TestCase):
    """书稿实况：page 是字符串、box 是字符串形式的 list、caption 可能是 None。"""

    def test_string_page_and_box(self):
        s = sample(lines=["第3章 隋唐五代"], chars=7, figures=[])
        r = pt.score_sample(s, BOOK_STR, ".")
        self.assertEqual(r["chapterDelta"], 0)
        self.assertEqual(r["lineRecall"], 1.0)
        self.assertEqual(r["figureExtra"], 1)   # 真值没标这张图

    def test_box_parsing(self):
        s = sample(figures=[{"bbox": [10, 20, 110, 220], "caption": "图 3-5 唐长安城平面"}])
        # 让图注完全不匹配，只靠 bbox 配
        s["figures"] = [{"bbox": [10, 20, 110, 220], "caption": "完全不同的图注文字"}]
        r = pt.score_sample(s, BOOK_STR, ".")
        self.assertEqual(r["figureMissed"], 0)
        self.assertEqual(r["figureExtra"], 0)
        self.assertEqual(r["captionMismatch"], 1)

    def test_none_caption_does_not_crash(self):
        book = json.loads(json.dumps(BOOK_STR))
        book["blocks"].append({"type": "figure", "page": "12", "box": "[0, 0, 5, 5]", "caption": None})
        s = sample(lines=["第3章 隋唐五代"], chars=7, figures=[])
        r = pt.score_sample(s, book, ".")
        self.assertEqual(r["figureExtra"], 2)


if __name__ == "__main__":
    unittest.main()
