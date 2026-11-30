# -*- coding: utf-8 -*-
"""P0-2 回归：--demo 干净导出 + --hold-ledger 发布台账闸口。

覆盖方案验收的四类台账输入：缺件（不存在）、损坏（非 JSON / 格式错）、挂账（held 命中）、已核清（held 空 → 放行）。
全部用临时目录，不读真实书库、不写仓库 _dist/。
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
ROOT = TOOLS.parent
sys.path.insert(0, str(TOOLS))

import repair_preflight  # noqa: E402
import export_offline  # noqa: E402


def run_export(*args, cwd=ROOT):
    return subprocess.run([sys.executable, str(TOOLS / 'export_offline.py'), *args],
                          cwd=str(cwd), capture_output=True, text=True, encoding='utf-8', timeout=180)


def run_verify(dir_path):
    return subprocess.run([sys.executable, str(TOOLS / 'verify_offline.py'), '--dir', str(dir_path)],
                          cwd=str(ROOT), capture_output=True, text=True, encoding='utf-8', timeout=120)


class DemoExportTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def test_demo_export_is_clean_and_verifies(self):
        out = self.tmp / 'demo'
        proc = run_export('--demo', '--out', str(out), '--copy')
        self.assertEqual(proc.returncode, 0, proc.stderr[-2000:])
        report = json.loads((out / '导出报告.json').read_text(encoding='utf-8'))
        self.assertTrue(report['demo'])
        self.assertEqual(report['books'], 1)
        self.assertEqual(report['qbanks'], 0)
        self.assertEqual(report['assetFiles'], 1)
        self.assertEqual(report['reviewNotes'], 0)
        self.assertEqual(len(list(out.glob('reader-*.html'))), 1)
        self.assertEqual(len(list(out.glob('practice-*.html'))), 0)
        self.assertFalse((out / 'review').exists(), '样书包不得带私库复习笔记')
        self.assertEqual(len(list((out / 'books').glob('*/assets/demo-fig-1.webp'))), 1, '图资产应随包')
        reader_html = next(out.glob('reader-*.html')).read_text(encoding='utf-8')
        self.assertIn('demo-fig-1.webp', reader_html, '阅读页内嵌书稿须带 figure.src')
        self.assertIn('"type":"figure"', reader_html)
        verify = run_verify(out)
        self.assertEqual(verify.returncode, 0, verify.stdout[-2000:] + verify.stderr[-2000:])
        self.assertIn('PASS 5 项检查', verify.stdout)

    def test_demo_ignores_private_data_even_when_present(self):
        # 在临时 cwd 造一个假的 books/ 与 题库/，命令仍只导样书
        bogus = self.tmp / 'fake-root'
        (bogus / 'books' / '私库书').mkdir(parents=True)
        (bogus / 'books' / '私库书' / 'book.json').write_text('{"title":"私库书","blocks":[]}', encoding='utf-8')
        (bogus / '题库').mkdir()
        (bogus / '题库' / '私库书.json').write_text('{"bookId":"私库书","questions":[]}', encoding='utf-8')
        out = self.tmp / 'demo2'
        proc = run_export('--demo', '--out', str(out), cwd=bogus)
        self.assertEqual(proc.returncode, 0, proc.stderr[-2000:])
        report = json.loads((out / '导出报告.json').read_text(encoding='utf-8'))
        self.assertEqual((report['books'], report['qbanks']), (1, 0))


class HoldLedgerGateTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.root = self.tmp / 'lib'
        (self.root / 'books' / '有账书').mkdir(parents=True)
        (self.root / 'books' / '有账书' / 'book.json').write_text('{"blocks":[]}', encoding='utf-8')

    def ledger(self, data, name='ledger.json'):
        p = self.tmp / name
        p.write_text(data if isinstance(data, str) else json.dumps(data, ensure_ascii=False), encoding='utf-8')
        return p

    def test_cleared_ledger_passes(self):
        p = self.ledger({'version': 1, 'held': [], 'resolved': [{'book': '有账书', 'status': '关闭'}]})
        self.assertEqual(repair_preflight.release_holds(root=self.root, ledger=p), {})

    def test_held_ledger_blocks(self):
        p = self.ledger({'version': 1, 'held': [{'book': '有账书', 'status': '待核'}]})
        self.assertEqual(repair_preflight.release_holds(root=self.root, ledger=p), {'有账书': '待核'})

    def test_missing_file_is_error(self):
        with self.assertRaises(ValueError):
            repair_preflight.release_holds(root=self.root, ledger=self.tmp / 'nope.json')

    def test_damaged_json_is_error(self):
        with self.assertRaises(ValueError):
            repair_preflight.release_holds(root=self.root, ledger=self.ledger('{not json', 'broken.json'))

    def test_bad_shape_is_error(self):
        for data in ({'held': 'x'}, {'held': [{'book': '有账书'}]}, {'held': [{'book': '有账书', 'status': ' '}]},
                     {'held': [{'book': '不存在', 'status': '待核'}]}, {'held': [], 'resolved': ['x']}):
            with self.subTest(data=data):
                with self.assertRaises(ValueError):
                    repair_preflight.release_holds(root=self.root, ledger=self.ledger(data, 'shape.json'))


class ReleasePreflightCliTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def test_missing_ledger_exits_2(self):
        proc = run_export('--release-preflight', '--hold-ledger', str(self.tmp / 'nope.json'))
        self.assertEqual(proc.returncode, 2)
        self.assertIn('发布台账', proc.stdout + proc.stderr)

    def test_cleared_ledger_passes(self):
        p = self.tmp / 'cleared.json'
        p.write_text('{"held":[]}', encoding='utf-8')
        proc = run_export('--release-preflight', '--hold-ledger', str(p))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn('PASS', proc.stdout)

    def test_blocked_export_leaves_existing_output_untouched(self):
        out = self.tmp / 'out'
        out.mkdir()
        marker = out / 'marker.txt'
        marker.write_text('keep me', encoding='utf-8')
        broken = self.tmp / 'broken.json'
        broken.write_text('{not json', encoding='utf-8')
        proc = run_export('--out', str(out), '--hold-ledger', str(broken))
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        self.assertTrue(marker.is_file() and marker.read_text(encoding='utf-8') == 'keep me')
        self.assertFalse((out / '导出报告.json').exists())


class FigureAssetGateTest(unittest.TestCase):
    """导出前的源图引用体检（2026-11-29 清理把 281 张在用的图移走的回归闸门）。"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / 'assets').mkdir()
        (self.root / 'assets' / 'ok.webp').write_bytes(b'RIFFxxxxWEBP')

    def book(self, *srcs, root=None):
        blocks = [{'type': 'figure', 'page': i + 1, 'src': s} for i, s in enumerate(srcs)]
        return ('某书', {'blocks': blocks}, str(root or self.root))

    def test_forward_slash_resolves(self):
        self.assertEqual(export_offline.figure_asset_problems([self.book('assets/ok.webp')]), [])

    def test_backslash_src_resolves(self):
        # 真实形态：book.json 原文是 "assets\\\\ok.webp"，json 解析后是单反斜杠
        book = json.loads('{"blocks":[{"type":"figure","page":3,"src":"assets\\\\ok.webp"}]}')
        self.assertEqual(export_offline.figure_asset_problems([('某书', book, str(self.root))]), [])

    def test_missing_file_is_reported(self):
        bad = export_offline.figure_asset_problems([self.book('assets/gone.webp')])
        self.assertEqual(len(bad), 1)
        self.assertEqual(bad[0]['reason'], '文件不存在')
        self.assertEqual((bad[0]['book'], bad[0]['page']), ('某书', 1))

    def test_blank_src_is_reported(self):
        for src in ('', '   ', None, 0):
            with self.subTest(src=src):
                bad = export_offline.figure_asset_problems([self.book(src)])
                self.assertEqual([b['reason'] for b in bad], ['src 缺失'])

    def test_traversal_is_reported(self):
        for src in ('../ok.webp', 'assets/../../ok.webp', '/'):
            with self.subTest(src=src):
                bad = export_offline.figure_asset_problems([self.book(src)])
                self.assertEqual([b['reason'] for b in bad], ['src 不是书内路径'])

    def test_non_figure_blocks_are_ignored(self):
        book = {'blocks': [{'type': 'paragraph', 'text': 'x'}, {'type': 'figure', 'src': 'assets/ok.webp'}]}
        self.assertEqual(export_offline.figure_asset_problems([('某书', book, str(self.root))]), [])


if __name__ == '__main__':
    unittest.main()
