# -*- coding: utf-8 -*-
"""错题单题刷新与集中重做功能端到端测试。

运行方式：
    python 06_程序与配置/tools/test_wrong_redo.py

覆盖：
  1) 6 种题型（单选/多选/判断/填空/名词解释/简答）单题点击「重做本题」干净刷新成空白态、
     「取消重做」恢复上次记录且 0 次 DELETE、重答答错保留并可再刷、答对自动移出错题本；
  2) 查看态防误改与快捷键语义（查看态按 1-6 不篡改、Enter 进下一题；重做态可按 1-6 选答、Enter 提交）；
  3) 错题本面板「重做错题」一键切入空白错题流（重置筛选、进度条 0% 起算、答对减计数但稳停本页、
     下一题顺接空白态、中途刷新页面未重做错题不丢、0 错题时按钮禁用）；
  4) 与错题本 MD 导出联动（攻克后导出不含该题）及 file:// 离线包形态持久化闭环。
"""
import functools
import http.server
import json
import shutil
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.parse import unquote, urlparse

try:  # 本地端到端依赖（无头 Chromium）；CI 基础镜像不装 playwright → 整类跳过而非导入失败
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))

import export_offline  # noqa: E402
from paths import PUBLIC  # noqa: E402
from test_wrong_export import SAMPLE_BOOK_ID, make_sample_answers, make_sample_bank  # noqa: E402


class TrackingPracticeServer:
    """复用真实 public/ 静态文件，并记录所有 POST/DELETE 调用以便断言零误删。"""

    def __init__(self, bank, practice_db):
        self.bank = bank
        self.practice_db = practice_db
        self.delete_calls = []
        self.post_calls = []
        self.server = None
        self.thread = None
        self.port = None

    def start(self):
        parent = self

        class Handler(http.server.SimpleHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def _send_json(self, code, payload):
                raw = json.dumps(payload, ensure_ascii=False).encode('utf-8')
                self.send_response(code)
                self.send_header('Content-Type', 'application/json; charset=utf-8')
                self.send_header('Cache-Control', 'no-store')
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                p = unquote(urlparse(self.path).path)
                if p == '/api/auth/status':
                    return self._send_json(200, {'authed': True, 'mode': 'open'})
                if p.startswith('/api/questions/'):
                    return self._send_json(200, {'ok': True, 'data': parent.bank})
                if p == '/api/practice':
                    return self._send_json(200, {'ok': True, 'data': parent.practice_db})
                if p.startswith('/api/books/'):
                    return self._send_json(200, {'ok': True, 'data': {'id': parent.bank['bookId'], 'blocks': []}})
                return super().do_GET()

            def do_POST(self):
                p = unquote(urlparse(self.path).path)
                length = int(self.headers.get('Content-Length', '0') or '0')
                raw = self.rfile.read(length).decode('utf-8') if length else '{}'
                body = json.loads(raw or '{}')
                if p == '/api/practice':
                    parent.post_calls.append(body)
                    bid = body['bookId']
                    qid = body['questionId']
                    rec = parent.practice_db.setdefault('books', {}).setdefault(bid, {'answered': {}})
                    rec['answered'][qid] = {
                        'correct': bool(body.get('correct')),
                        'chosen': '' if body.get('chosen') is None else str(body.get('chosen'))[:200],
                        'type': str(body.get('type') or ''),
                        'at': 1700000999000,
                    }
                    return self._send_json(200, {'ok': True, 'data': rec['answered'][qid]})
                return self._send_json(404, {'ok': False, 'error': 'not found'})

            def do_DELETE(self):
                p = unquote(urlparse(self.path).path)
                parent.delete_calls.append(p)
                if p.startswith('/api/practice/'):
                    qid = p.split('/api/practice/', 1)[1]
                    for b in parent.practice_db.get('books', {}).values():
                        b.get('answered', {}).pop(qid, None)
                    return self._send_json(200, {'ok': True, 'data': {'deleted': qid}})
                return self._send_json(404, {'ok': False, 'error': 'not found'})

        handler = functools.partial(Handler, directory=str(PUBLIC))
        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        return self

    @property
    def url(self):
        return f'http://127.0.0.1:{self.port}/practice.html?book={self.bank["bookId"]}'

    def stop(self):
        if self.server:
            self.server.shutdown()
            self.server.server_close()
            self.server = None


@unittest.skipUnless(sync_playwright is not None, "需要 playwright（本地端到端依赖，CI 不装）")
class WrongRedoTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._pw = sync_playwright().start()
        cls._browser = cls._pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls._browser.close()
        cls._pw.stop()

    def _open_page(self, bank, practice_db):
        srv = TrackingPracticeServer(bank, practice_db).start()
        self.addCleanup(srv.stop)
        ctx = self._browser.new_context(accept_downloads=True)
        self.addCleanup(ctx.close)
        page = ctx.new_page()
        page.set_default_timeout(4000)
        errors = []
        page.on('pageerror', lambda e: errors.append(str(e)))
        page.goto(srv.url, wait_until='networkidle')
        page.wait_for_selector('#qbTitle')
        return page, srv, errors

    def test_single_question_redo_all_six_types_and_cancel(self):
        bank = make_sample_bank()
        answers = make_sample_answers()
        page, srv, errors = self._open_page(bank, answers)

        # 1) 单选题（idx=0, q-choice）：初始在查看态，含答案解析与「重做本题」按钮
        self.assertEqual(page.locator('#wrongCount').text_content(), '6')
        self.assertFalse(page.locator('#qFeedback').evaluate('el => el.classList.contains("hidden")'))
        self.assertEqual(page.locator('#redoBtn').count(), 1, '已答题缺少 #redoBtn 重做本题按钮')

        # 点「重做本题」→ 干净空白态（无选中/对错色、隐藏解析、显示提交与取消重做）
        page.click('#redoBtn')
        self.assertTrue(page.locator('#qFeedback').evaluate('el => el.classList.contains("hidden")'))
        self.assertEqual(page.locator('.q-option.is-selected, .q-option.is-right, .q-option.is-wrong').count(), 0)
        self.assertEqual(page.locator('#cancelRedoBtn').count(), 1, '重做态缺少 #cancelRedoBtn 取消重做按钮')
        # 未提交前不得删错题记录
        self.assertEqual(srv.delete_calls, [])
        self.assertEqual(page.locator('#wrongCount').text_content(), '6')

        # 点「取消重做」→ 回到上次记录
        page.click('#cancelRedoBtn')
        self.assertFalse(page.locator('#qFeedback').evaluate('el => el.classList.contains("hidden")'))
        self.assertIn('你的选择：B', page.locator('#qFeedback').text_content())
        self.assertEqual(srv.delete_calls, [])

        # 再次点「重做本题」→ 先故意再答错（选 C），仍留在错题本且可继续点「重做本题」
        page.click('#redoBtn')
        page.click('.q-option[data-key="C"]')
        page.click('#qActions .btn.primary')
        self.assertIn('答错了', page.locator('#qFeedback').text_content())
        self.assertIn('你的选择：C', page.locator('#qFeedback').text_content())
        self.assertEqual(page.locator('#wrongCount').text_content(), '6')

        # 再刷一次答对（选 A）→ 移出错题本，计数 6 -> 5
        page.click('#redoBtn')
        page.click('.q-option[data-key="A"]')
        page.click('#qActions .btn.primary')
        self.assertIn('答对了', page.locator('#qFeedback').text_content())
        self.assertEqual(page.locator('#wrongCount').text_content(), '5')

        # 2) 多选题（q-multi）
        page.click('#nextBtn')
        page.click('#redoBtn')
        self.assertEqual(page.locator('.q-option.is-selected, .q-option.is-right, .q-option.is-wrong').count(), 0)
        page.click('.q-option[data-key="A"]')
        page.click('.q-option[data-key="B"]')
        page.click('.q-option[data-key="D"]')
        page.click('#qActions .btn.primary')
        self.assertIn('答对了', page.locator('#qFeedback').text_content())
        self.assertEqual(page.locator('#wrongCount').text_content(), '4')

        # 3) 判断题（q-judge）
        page.click('#nextBtn')
        page.click('#redoBtn')
        self.assertEqual(page.locator('.q-option.is-selected, .q-option.is-right, .q-option.is-wrong').count(), 0)
        page.click('.q-option[data-key="×"]')
        page.click('#qActions .btn.primary')
        self.assertIn('答对了', page.locator('#qFeedback').text_content())
        self.assertEqual(page.locator('#wrongCount').text_content(), '3')

        # 4) 填空题（q-blank）：查看态只读，点重做后清空且可编辑，填对移出
        page.click('#nextBtn')
        self.assertTrue(page.locator('.blank-input').nth(0).evaluate('el => el.readOnly'))
        page.click('#redoBtn')
        self.assertFalse(page.locator('.blank-input').nth(0).evaluate('el => el.readOnly'))
        self.assertEqual(page.locator('.blank-input').nth(0).input_value(), '')
        self.assertEqual(page.locator('.blank-input').nth(1).input_value(), '')
        page.locator('.blank-input').nth(0).fill('吸声降噪')
        page.locator('.blank-input').nth(1).fill('音质设计')
        page.click('#qActions .btn.primary')
        self.assertIn('答对了', page.locator('#qFeedback').text_content())
        self.assertEqual(page.locator('#wrongCount').text_content(), '2')

        # 5) 名词解释（q-term）：重做态自评答对移出
        page.click('#nextBtn')
        page.click('#redoBtn')
        self.assertFalse(page.locator('.q-notes').evaluate('el => el.readOnly'))
        self.assertEqual(page.locator('.q-notes').input_value(), '')
        page.locator('.q-notes').fill('声压级衰减60dB所需时间')
        page.click('#qActions .btn.primary')  # 看答案 · 自评
        page.click('[data-grade="1"]')
        self.assertIn('答对了', page.locator('#qFeedback').text_content())
        self.assertEqual(page.locator('#wrongCount').text_content(), '1')

        # 6) 简答题（q-short）：查看态有旧自评内容且只读，点重做清空并可编辑，自评答对后错题本归零
        page.click('#nextBtn')
        self.assertTrue(page.locator('.q-notes').evaluate('el => el.readOnly'))
        self.assertIn('只写了安全', page.locator('.q-notes').input_value())
        page.click('#redoBtn')
        self.assertEqual(page.locator('.q-notes').input_value(), '')
        page.locator('.q-notes').fill('安全快捷清晰')
        page.click('#qActions .btn.primary')
        page.click('[data-grade="1"]')
        self.assertEqual(page.locator('#wrongCount').text_content(), '0')

        # 全部 6 题重做过程零 DELETE 调用
        self.assertEqual(srv.delete_calls, [])
        self.assertEqual(errors, [])

    def test_keyboard_shortcuts_locked_in_view_and_active_in_redo(self):
        bank = make_sample_bank()
        answers = make_sample_answers()
        page, srv, errors = self._open_page(bank, answers)

        # 查看态（q-choice，旧选择 B，正确答案 A）：按数字键 3 不得改选中态
        page.keyboard.press('3')
        self.assertFalse(page.locator('.q-option[data-key="C"]').evaluate('el => el.classList.contains("is-selected")'))
        self.assertTrue(page.locator('.q-option[data-key="B"]').evaluate('el => el.classList.contains("is-wrong")'))
        self.assertEqual(len(srv.post_calls), 0)

        # 查看态按 Enter 应跳下一题（q-multi），而不是重新提交
        page.keyboard.press('Enter')
        self.assertIn('下列属于常见空间组合形式的有', page.locator('#qStem').text_content())
        self.assertEqual(len(srv.post_calls), 0)

        # 回到第 1 题点「重做本题」，用键盘 1 + Enter 提交答对
        page.keyboard.press('ArrowLeft')
        page.click('#redoBtn')
        page.keyboard.press('1')
        self.assertTrue(page.locator('.q-option[data-key="A"]').evaluate('el => el.classList.contains("is-selected")'))
        page.keyboard.press('Enter')
        self.assertIn('答对了', page.locator('#qFeedback').text_content())
        self.assertEqual(page.locator('#wrongCount').text_content(), '5')
        self.assertEqual(srv.delete_calls, [])
        self.assertEqual(errors, [])

    def test_wrong_only_mode_and_panel_redo_button_flow(self):
        bank = make_sample_bank()
        answers = make_sample_answers()
        page, srv, errors = self._open_page(bank, answers)

        # 先把顶栏筛选缩窄到第一章 + 单选，再从错题本点「重做错题」
        page.select_option('#chapterSel', 'ch-1')
        page.select_option('#typeSel', 'choice')
        page.click('#wrongBtn')
        self.assertEqual(page.locator('#redoWrongBtn').count(), 1, '错题本面板缺少 #redoWrongBtn 按钮')
        self.assertFalse(page.locator('#redoWrongBtn').is_disabled())

        page.click('#redoWrongBtn')
        # 应自动收起错题面板、重置筛选为全部、切到只刷做错的、载入全部 6 道错题且第 1 题为空白态
        self.assertTrue(page.locator('#wrongPanel').evaluate('el => el.classList.contains("hidden")'))
        self.assertEqual(page.locator('#modeSel').input_value(), 'wrong')
        self.assertEqual(page.locator('#chapterSel').input_value(), '')
        self.assertEqual(page.locator('#typeSel').input_value(), '')
        self.assertEqual(page.locator('#qCounter').text_content(), '1 / 6')
        self.assertTrue(page.locator('#qFeedback').evaluate('el => el.classList.contains("hidden")'))
        self.assertEqual(page.locator('.q-option.is-selected, .q-option.is-right, .q-option.is-wrong').count(), 0)
        # 进度条从 0% 起算（本轮已做 0）
        self.assertEqual(page.locator('#qBarFill').evaluate('el => el.style.width'), '0%')
        self.assertIn('已做 0', page.locator('#qMeta').text_content())

        # 答对第 1 题：错题计数 6 -> 5，但当前页稳停 1 / 6 显示反馈，不突兀跳题
        page.click('.q-option[data-key="A"]')
        page.click('#qActions .btn.primary')
        self.assertEqual(page.locator('#wrongCount').text_content(), '5')
        self.assertEqual(page.locator('#qCounter').text_content(), '1 / 6')
        self.assertIn('答对了', page.locator('#qFeedback').text_content())
        self.assertIn('已做 1 · 正确 1', page.locator('#qMeta').text_content())

        # 点「下一题 →」顺序进入第 2 题（多选），同样是空白未答态
        page.click('#nextBtn')
        self.assertEqual(page.locator('#qCounter').text_content(), '2 / 6')
        self.assertTrue(page.locator('#qFeedback').evaluate('el => el.classList.contains("hidden")'))
        self.assertEqual(page.locator('.q-option.is-selected, .q-option.is-right, .q-option.is-wrong').count(), 0)

        # 中途直接刷新整个页面，未重做的 5 道错题完整保留，0 次 DELETE
        page.reload(wait_until='networkidle')
        self.assertEqual(page.locator('#wrongCount').text_content(), '5')
        self.assertEqual(srv.delete_calls, [])

        # 空错题库时 #redoWrongBtn 应禁用
        page_empty, _, errors2 = self._open_page(bank, {'version': 1, 'books': {}})
        page_empty.click('#wrongBtn')
        self.assertTrue(page_empty.locator('#redoWrongBtn').is_disabled())
        self.assertEqual(errors, [])
        self.assertEqual(errors2, [])

    def test_redo_removes_question_from_md_export_and_file_offline_persists(self):
        bank = make_sample_bank()

        def make_two_wrong():
            return {
                'version': 1,
                'books': {
                    SAMPLE_BOOK_ID: {
                        'answered': {
                            'q-choice': {'correct': False, 'chosen': 'B', 'type': 'choice', 'at': 1700000001000},
                            'q-judge': {'correct': False, 'chosen': '√', 'type': 'judge', 'at': 1700000003000},
                        }
                    }
                },
            }

        page, srv, errors = self._open_page(bank, make_two_wrong())

        # 重做 q-choice 答对移出 → 导出 MD 只应剩 q-judge
        page.click('#redoBtn')
        page.click('.q-option[data-key="A"]')
        page.click('#qActions .btn.primary')
        self.assertEqual(page.locator('#wrongCount').text_content(), '1')

        page.click('#wrongBtn')
        with page.expect_download() as dl_info:
            page.click('#exportMdBtn')
        tmp_path = Path(tempfile.mkdtemp()) / 'after_redo.md'
        self.addCleanup(lambda: shutil.rmtree(tmp_path.parent, ignore_errors=True))
        dl_info.value.save_as(str(tmp_path))
        md = tmp_path.read_text(encoding='utf-8')
        self.assertIn('共 1 题', md)
        self.assertNotIn('建筑三要素通常包括功能、技术与什么？', md)
        self.assertIn('天然采光只需要考虑窗户面积', md)

        # 点「重做错题」攻克最后一道 q-judge → 错题本归零，面板三按钮全禁用
        page.click('#redoWrongBtn')
        page.click('.q-option[data-key="×"]')
        page.click('#qActions .btn.primary')
        self.assertEqual(page.locator('#wrongCount').text_content(), '0')
        page.click('#wrongBtn')
        self.assertTrue(page.locator('#redoWrongBtn').is_disabled())
        self.assertTrue(page.locator('#exportMdBtn').is_disabled())
        self.assertTrue(page.locator('#exportPdfBtn').is_disabled())
        self.assertEqual(srv.delete_calls, [])
        self.assertEqual(errors, [])

        # file:// 离线包形态：重做答对刷新后仍保持移出
        tmp = Path(tempfile.mkdtemp(prefix='zh-offline-redo-'))
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        (tmp / 'data').mkdir()
        for fn in ('style.css', 'practice.css', 'practice.js', 'offline-api.js', 'auth-client.js'):
            shutil.copy2(Path(PUBLIC) / fn, tmp / fn)
        routes = {SAMPLE_BOOK_ID: {'hash': 'deadbeef', 'reader': 'reader-deadbeef.html', 'practice': 'practice-deadbeef.html'}}
        (tmp / 'data' / 'routes.js').write_text(
            'window.__BOOK_ROUTES__=' + export_offline.embed_json(routes) + ';\nwindow.__QBANK_INDEX__=[];\n',
            encoding='utf-8',
        )
        template = (Path(PUBLIC) / 'practice.html').read_text(encoding='utf-8')
        html = export_offline.render_practice(template, SAMPLE_BOOK_ID, bank, book_blob={'bookId': SAMPLE_BOOK_ID, 'title': bank['bookTitle'], 'blocks': []})
        pf = tmp / 'practice-deadbeef.html'
        pf.write_text(html, encoding='utf-8')

        ctx = self._browser.new_context(accept_downloads=True)
        self.addCleanup(ctx.close)
        op = ctx.new_page()
        op.set_default_timeout(4000)
        o_errs = []
        op.on('pageerror', lambda e: o_errs.append(str(e)))
        f_url = pf.as_uri() + '?book=' + SAMPLE_BOOK_ID
        op.goto(f_url, wait_until='load')
        op.evaluate('(db) => localStorage.setItem("zhuxue-offline-practice", JSON.stringify(db))', make_two_wrong())
        op.reload(wait_until='load')

        self.assertEqual(op.locator('#wrongCount').text_content(), '2')
        op.click('#wrongBtn')
        op.click('#redoWrongBtn')
        op.click('.q-option[data-key="A"]')
        op.click('#qActions .btn.primary')
        self.assertEqual(op.locator('#wrongCount').text_content(), '1')

        op.reload(wait_until='load')
        self.assertEqual(op.locator('#wrongCount').text_content(), '1')
        self.assertEqual(o_errs, [])


if __name__ == '__main__':
    unittest.main(verbosity=2)
