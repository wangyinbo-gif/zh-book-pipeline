# -*- coding: utf-8 -*-
"""project_stats.py / check_stats.py 统计口径回归测试。

用临时目录造假库，不依赖真实 books/，可反复重跑（无副作用、无第三方依赖）。
运行：python -m unittest tools.test_project_stats   或   python tools/test_project_stats.py
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import project_stats as ps  # noqa: E402
import check_stats as cs    # noqa: E402


def wj(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(json.dumps(obj, ensure_ascii=False))


def wf(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def rf(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def make_lib(root):
    """A 书：stats.chapters=2 但 chapters 数组=3（模拟《城市意象》分叉）；B 书一致。
    题库：A 正式件 5 题 + 备份件 99 题（旧口径会误吞备份）；B 只有备份件。
    配注：A 的 stats.paired 故意写 99（伪图注已清但字段未回写），块级实际 10；
    B 字段 2 = 块级 2。权威 12 应来自 figure 块 caption 实数，不是 101。"""
    wj(os.path.join(root, "books", "A", "book.json"), {
        "bookTitle": "A", "shelfCategory": "教材",
        "stats": {"pages": 100, "chars": 5000, "chapters": 2, "figures": 10, "paired": 99},
        "chapters": [{"title": "第1章"}, {"title": "第2章"}, {"title": "附录"}],
        "blocks": ([{"type": "paragraph", "text": "正文"}] +
                   [{"type": "figure", "caption": "图%d" % (i + 1)} for i in range(10)]),
    })
    wj(os.path.join(root, "books", "A", "质检.json"), {"checkedAt": "2026-01-01 10:00", "gate": {"ok": True}})
    wj(os.path.join(root, "books", "B", "book.json"), {
        "bookTitle": "B", "shelfCategory": "扩展",
        "stats": {"pages": 50, "chars": 2000, "chapters": 3, "figures": 4, "paired": 2},
        "chapters": [{"title": "x"}, {"title": "y"}, {"title": "z"}],
        "blocks": [{"type": "figure", "caption": "图1"}, {"type": "figure", "caption": " "},
                   {"type": "figure", "caption": "图2"}, {"type": "figure", "caption": ""}],
    })
    wj(os.path.join(root, "books", "B", "质检.json"), {"checkedAt": "2026-01-02 09:00", "gate": {"ok": False}})
    wj(os.path.join(root, "题库", "A.json"), {"bookId": "A", "questions": [{"q": i} for i in range(5)]})
    wj(os.path.join(root, "题库", "_backups", "A.json"), {"bookId": "A", "questions": [{"q": i} for i in range(99)]})
    wj(os.path.join(root, "题库", "_backups", "B.json"), {"bookId": "B", "questions": [{"q": i} for i in range(7)]})


def check(rpath, root):
    """复用 check_stats 的比较逻辑（绕开 argv）。返回 0=一致 / 1=不一致。"""
    block, _reason = cs.extract_block(rf(rpath))
    if block is None:
        return 1
    exp = ps.data_dict(ps.compute(root))
    for k in cs.CHECK_FIELDS:
        if block.get(k, "<missing>") != exp.get(k):
            return 1
    return 0


class ProjectStatsTest(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = d.name
        make_lib(self.root)
        self.stats = ps.compute(self.root)

    def test_chapters_authoritative_is_stats_field(self):
        # 权威 = Σ stats.chapters = 2+3 = 5，不是数组和 3+3=6
        self.assertEqual(self.stats["chapters"], 5)
        self.assertEqual(self.stats["diagnostics"]["chapters_array_sum"], 6)
        self.assertEqual(self.stats["diagnostics"]["chapters_stats_vs_array_delta"], 1)
        self.assertEqual(self.stats["diagnostics"]["chapters_field_mismatch_books"], ["A"])

    def test_bank_excludes_backups(self):
        # A 只认正式件 5 题（不被备份 99 污染）；B 只有备份件 → 不计入
        self.assertEqual(self.stats["questions"], 5)
        self.assertEqual(self.stats["question_sets"], 1)

    def test_books_pages_chars_figures(self):
        self.assertEqual(self.stats["books"], 2)
        self.assertEqual(self.stats["pages"], 150)
        self.assertEqual(self.stats["characters"], 7000)
        self.assertEqual(self.stats["figures"], 14)
        self.assertEqual(self.stats["paired_figures"], 12)

    def test_paired_from_blocks_not_stats_field(self):
        # 配注以 figure 块 caption 实数为源：A 块级 10（字段故意 99）、B 块级 2
        self.assertEqual(self.stats["paired_figures"], 12)
        self.assertEqual(self.stats["diagnostics"]["paired_field_sum"], 101)
        self.assertEqual(self.stats["diagnostics"]["paired_field_vs_blocks_mismatch_books"], ["A"])
        self.assertIn("paired_rule", self.stats)

    def test_gate_summary(self):
        gs = self.stats["gate_status_summary"]
        self.assertEqual(gs["pass"], 1)          # 只有 A 绿
        self.assertEqual(gs["total_with_qc"], 2)
        self.assertFalse(gs["all_pass"])
        self.assertEqual(gs["latest_checked"], "2026-01-02 09:00")

    def test_schema_fields_present(self):
        for k in ("generated_at", "stats_schema_version", "rule_version", "rule",
                  "books", "pages", "characters", "chapters", "figures",
                  "paired_figures", "questions", "gate_status_summary"):
            self.assertIn(k, self.stats)
        self.assertEqual(self.stats["stats_schema_version"], "1.0")

    def test_idempotent(self):
        a = dict(self.stats)
        b = dict(ps.compute(self.root))
        a.pop("generated_at")
        b.pop("generated_at")
        self.assertEqual(a, b)

    def test_readme_bootstrap_roundtrip(self):
        rp = os.path.join(self.root, "README.md")
        wf(rp, "# 标题\n实盘规模（旧）：**0 本**。\n结尾\n")
        op, changed = ps.apply_readme(rp, self.stats, bootstrap=True)
        self.assertEqual(op, "bootstrap")
        self.assertTrue(changed)
        text = rf(rp)
        self.assertIn(ps.BEGIN, text)
        self.assertIn(ps.END, text)
        self.assertNotIn("实盘规模（旧）", text)   # 旧自由文本行被整块替换
        self.assertEqual(check(rp, self.root), 0)  # check_stats 判一致
        # 二次跑（已带锚点）= replace 且无变化（幂等）
        op2, changed2 = ps.apply_readme(rp, self.stats)
        self.assertEqual(op2, "replace")
        self.assertFalse(changed2)

    def test_apply_without_anchor_or_legacy_raises(self):
        rp = os.path.join(self.root, "R2.md")
        wf(rp, "这是一个完全没有锚点、也没有旧统计行的文件\n")
        with self.assertRaises(SystemExit):        # 无锚点、无 bootstrap
            ps.apply_readme(rp, self.stats)
        with self.assertRaises(SystemExit):        # 有 bootstrap 但找不到「实盘规模」旧行
            ps.apply_readme(rp, self.stats, bootstrap=True)

    def test_check_detects_mismatch(self):
        rp = os.path.join(self.root, "README.md")
        wf(rp, "实盘规模（旧）：x\n")
        ps.apply_readme(rp, self.stats, bootstrap=True)
        bad = rf(rp).replace('"chapters": 5', '"chapters": 9')
        wf(rp, bad)
        self.assertEqual(check(rp, self.root), 1)

    def test_snapshot_refuses_overwrite(self):
        fp = ps.write_snapshot(self.root, "vT", self.stats)
        self.assertTrue(os.path.exists(fp))
        with self.assertRaises(SystemExit):
            ps.write_snapshot(self.root, "vT", self.stats)   # 已存在 → 拒绝覆盖


class StatusDocTest(unittest.TestCase):
    """§三-2 单一权威现状页（交接文档/现状.md）：生成、幂等、漂移必 FAIL。"""

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = d.name
        make_lib(self.root)
        self.stats = ps.compute(self.root)
        self.sp = os.path.join(self.root, "交接文档", "现状.md")

    def test_create_from_skeleton_and_check_consistent(self):
        op, changed = ps.apply_status(self.sp, self.stats)
        self.assertEqual(op, "create")
        self.assertTrue(changed)
        text = rf(self.sp)
        self.assertIn(ps.BEGIN, text)
        self.assertIn(ps.END, text)
        self.assertIn("STATS-DATA", text)
        self.assertIn(u"单一权威现状页", text)
        self.assertEqual(check(self.sp, self.root), 0)      # STATS-DATA 与现算一致
        self.assertEqual(cs.check_status_doc(self.root, self.stats), [])
        # 现状段数字也进既有文档判据：DEFAULT_DOCS 必须含现状页
        self.assertIn(cs.STATUS_DOC, cs.DEFAULT_DOCS)
        self.assertIn("status", cs.DEFAULT_KINDS)

    def test_replace_is_idempotent(self):
        ps.apply_status(self.sp, self.stats)
        h1 = rf(self.sp)
        op2, changed2 = ps.apply_status(self.sp, self.stats)
        self.assertEqual(op2, "replace")
        self.assertFalse(changed2)                          # 二次跑零写入
        self.assertEqual(h1, rf(self.sp))
        # 书稿真的变了（加一本）→ 现算变 → 重跑必更新且校验仍一致
        wj(os.path.join(self.root, "books", "C", "book.json"), {
            "bookTitle": "C", "shelfCategory": "扩展",
            "stats": {"pages": 10, "chars": 100, "chapters": 1, "figures": 0, "paired": 0},
            "chapters": [{"title": "第1章"}],
        })
        wj(os.path.join(self.root, "books", "C", "质检.json"),
           {"checkedAt": "2026-01-03 09:00", "gate": {"ok": True}})
        new_stats = ps.compute(self.root)
        op3, changed3 = ps.apply_status(self.sp, new_stats)
        self.assertEqual(op3, "replace")
        self.assertTrue(changed3)
        self.assertIn("3 本", rf(self.sp))
        self.assertEqual(check(self.sp, self.root), 0)

    def test_drift_must_fail(self):
        ps.apply_status(self.sp, self.stats)
        bad = rf(self.sp).replace('"chapters": 5', '"chapters": 9')
        wf(self.sp, bad)
        self.assertEqual(check(self.sp, self.root), 1)      # STATS-DATA 比对不过
        fs = cs.check_status_doc(self.root, self.stats)
        self.assertTrue([f for f in fs if f["severity"] == "fail"])
        self.assertTrue(any(f["key"] == "chapters" for f in fs))

    def test_missing_and_anchorless_status_doc_fail(self):
        fs = cs.check_status_doc(self.root, self.stats)
        self.assertTrue([f for f in fs if f["severity"] == "fail" and "不存在" in f["msg"]])
        wf(self.sp, "# 现状\n\n手写了一段没有锚点的东西\n")
        with self.assertRaises(SystemExit):
            ps.apply_status(self.sp, self.stats)            # 无锚点 → 报错不臆改
        fs2 = cs.check_status_doc(self.root, self.stats)
        self.assertTrue([f for f in fs2 if "no-anchors" in f["msg"]])

    def test_skeleton_has_no_handwritten_numbers(self):
        """骨架本身不写统计数字（全篇数字只能由生成器写入）。"""
        import re
        raw = ps.STATUS_SKELETON.replace("{{BLOCK}}", "")
        self.assertIsNone(re.search(r"\d{1,3}(?:,\d{3}){2,}", raw))
        for pat in (u"\\d+\\s*本", u"\\d+\\s*页", u"\\d+\\s*章", u"\\d+\\s*图", u"配注\\s*\\d", u"gate\\s*\\d"):
            self.assertIsNone(re.search(pat, raw), "骨架里出现了手写数字: %s" % pat)

    def test_cli_readme_auto_also_writes_status(self):
        """--readme auto 同时/可重复地生成现状页；README 行为保持原样。"""
        rp = os.path.join(self.root, "README.md")
        wf(rp, "# 标题\n实盘规模（旧）：x\n结尾\n")
        ps.apply_readme(rp, self.stats, bootstrap=True)
        py = sys.executable
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "project_stats.py")
        r = subprocess.run([py, "-X", "utf8", script, "--root", self.root, "--readme", "auto"],
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("现状页 create:", r.stdout)
        self.assertTrue(os.path.exists(self.sp))
        self.assertEqual(check(self.sp, self.root), 0)
        r2 = subprocess.run([py, "-X", "utf8", script, "--root", self.root, "--readme", "auto"],
                            capture_output=True, text=True, encoding="utf-8",
                            errors="replace", env=env)
        self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
        self.assertIn("现状页 replace:", r2.stdout)
        self.assertIn(u"无变化", r2.stdout)
        # --no-status 保持旧行为（只动 README，不动现状页）
        sp2 = os.path.join(self.root, "交接文档", "现状2.md")
        r3 = subprocess.run([py, "-X", "utf8", script, "--root", self.root, "--readme", "auto",
                             "--status", sp2], capture_output=True, text=True,
                            encoding="utf-8", errors="replace", env=env)
        self.assertEqual(r3.returncode, 0, r3.stdout + r3.stderr)
        self.assertTrue(os.path.exists(sp2))


if __name__ == "__main__":
    unittest.main(verbosity=2)
