# -*- coding: utf-8 -*-
"""错题本导出功能（Markdown / PDF）单元与无头浏览器端到端测试。

运行方式：
    python 06_程序与配置/tools/test_wrong_export.py

覆盖：
  1) window.__WRONG_EXPORT__ 纯函数：文件名清洗、6 种题型、填空数组/逗号串双形态、
     重复章 ID 去重、未分章归组、verdict='x' 不泄旧出处、page=0 防护、长引文截断、
     Markdown 填空下划线保护、HTML/XSS 转义；
  2) HTTP 本地服务形态：首屏同步错题数与按钮禁用、筛选不影响导出全书错题、
     真实 .md 下载校验、PDF 打印态（隐藏刷题 UI / 解除 overflow:hidden / 多页输出 /
     afterprint 复原）、答对移出后按钮重新禁用与错题跳转无回归；
  3) file:// 离线静态包形态（经 export_offline.render_practice 生成）：localStorage 作答
     记录正常导出 .md 与渲染打印区。
"""
import functools
import http.server
import json
import os
import re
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
from paths import PUBLIC, QBANK  # noqa: E402


SAMPLE_BOOK_ID = '测试建筑学:导论/第一版?'


def make_sample_bank(extra_wrong=0):
    """构造覆盖全部 6 种题型与边界条件的题库夹具。"""
    long_quote = '建筑空间组织与功能流线是公共建筑设计的核心原则。' * 18  # > 360 chars
    questions = [
        {
            'id': 'q-choice',
            'type': 'choice',
            'chapter': 'ch-1',
            'section': '1.1 空间组合',
            'difficulty': 1,
            'page': 12,
            'block': 34,
            'stem': '建筑三要素通常包括功能、技术与什么？',
            'options': ['A. 建筑形象', 'B. 建筑成本', 'C. 建筑层数', 'D. 建筑施工'],
            'answer': 'A',
            'explain': '维特鲁威与现代建筑概论均强调功能、技术、形象（美观）三者统一。',
            'source': {'page': 12, 'block': 34, 'quote': long_quote, 'verdict': 'g'},
        },
        {
            'id': 'q-multi',
            'type': 'multi',
            'chapter': 'ch-1',
            'section': '1.2 比例与尺度',
            'difficulty': 2,
            'page': 18,
            'block': 52,
            'stem': '下列属于常见空间组合形式的有：',
            'options': ['A. 分隔式', 'B. 连续式', 'C. 观演式', 'D. 广厅式'],
            'answer': 'ABD',
            'explain': '教材将典型空间组合归纳为分隔式、连续式、广厅式与综合式。\n注意区分具体建筑类型与空间组合方式。',
        },
        {
            'id': 'q-judge',
            'type': 'judge',
            'chapter': 'ch-2',
            'section': '2.1 采光',
            'difficulty': 1,
            'page': 0,
            'block': 0,
            'stem': '天然采光只需要考虑窗户面积，无需考虑窗地比与朝向。',
            'answer': '×',
            'explain': '采光效果受窗地比、朝向、遮挡及室内表面反射比共同影响。',
        },
        {
            'id': 'q-blank',
            'type': 'blank',
            'chapter': 'ch-2',
            'section': '2.2 声学',
            'difficulty': 2,
            'page': 45,
            'block': 108,
            'stem': '建筑声学控制的两大方面是____与____。',
            'answer': ['吸声降噪', '音质设计'],
            'explain': '室内声环境兼顾噪声控制（吸声隔声）与厅堂音质设计。',
        },
        {
            'id': 'q-term',
            'type': 'term',
            'chapter': 'ch-2',
            'section': '',
            'difficulty': 3,
            'page': 56,
            'block': 140,
            'stem': '混响时间',
            'answer': '声源停止发声后，室内声压级衰减 60 dB 所需的时间。',
            'explain': '通常记为 T60，是衡量厅堂音质最基础的客观指标。',
            'source': {
                'page': 56,
                'block': 140,
                'quote': '这段未核定旧引文绝不应出现在导出结果里',
                'verdict': 'x',
            },
        },
        {
            'id': 'q-short',
            'type': 'short',
            'chapter': 'ch-missing',
            'section': '补充',
            'difficulty': 3,
            'stem': '简述公共建筑人流疏散的基本原则（含 <script>alert(1)</script> 测试）。',
            'answer': '安全、快捷、清晰流线 <img src=x onerror=alert(1)>。',
            'explain': '疏散路线应简明直接，避免交叉回流。\n必要时设双方向出口。',
        },
        {
            'id': 'q-right',
            'type': 'choice',
            'chapter': 'ch-1',
            'section': '1.1',
            'difficulty': 1,
            'page': 10,
            'block': 20,
            'stem': '已答对的题不应进入错题本',
            'options': ['A. 正确项', 'B. 干扰项'],
            'answer': 'A',
            'explain': '此题已答对。',
        },
        {
            'id': 'q-todo',
            'type': 'choice',
            'chapter': 'ch-1',
            'section': '1.1',
            'difficulty': 1,
            'page': 11,
            'block': 22,
            'stem': '未作答的题不应进入错题本',
            'options': ['A. 正确项', 'B. 干扰项'],
            'answer': 'A',
            'explain': '此题未作答。',
        },
    ]

    for i in range(extra_wrong):
        questions.append({
            'id': f'q-extra-{i}',
            'type': 'short',
            'chapter': 'ch-2',
            'section': f'2.3 扩展 {i + 1}',
            'difficulty': 2,
            'page': 60 + i,
            'block': 200 + i,
            'stem': f'扩展错题 {i + 1}：说明建筑节能围护结构的热工设计要点与常见构造措施。',
            'answer': '提高外墙与屋面保温性能、减少热桥、合理控制窗墙比并选用低传热门窗。',
            'explain': '外围护结构保温隔热直接决定采暖与空调能耗。' * 4,
        })

    return {
        'version': 1,
        'bookId': SAMPLE_BOOK_ID,
        'bookTitle': '测试建筑学:导论/第一版?',
        'author': '测试作者',
        'chapters': [
            {'id': 'ch-1', 'title': '第一章 总论'},
            {'id': 'ch-1', 'title': '第一章 总论（重复章ID）'},  # 模拟习概/中建史重复 chapter.id
            {'id': 'ch-2', 'title': '第二章 建筑物理'},
            {'id': 'ch-empty', 'title': '第三章 无错题章节'},
        ],
        'questions': questions,
    }


def make_sample_answers(extra_wrong=0):
    answered = {
        'q-choice': {'correct': False, 'chosen': 'B', 'type': 'choice', 'at': 1700000001000},
        'q-multi': {'correct': False, 'chosen': 'AC', 'type': 'multi', 'at': 1700000002000},
        'q-judge': {'correct': False, 'chosen': '√', 'type': 'judge', 'at': 1700000003000},
        'q-blank': {'correct': False, 'chosen': '吸声降噪,隔热通风', 'type': 'blank', 'at': 1700000004000},
        'q-term': {'correct': False, 'chosen': '', 'type': 'term', 'at': 1700000005000},
        'q-short': {'correct': False, 'chosen': '只写了安全 <b>标签</b>', 'type': 'short', 'at': 1700000006000},
        'q-right': {'correct': True, 'chosen': 'A', 'type': 'choice', 'at': 1700000007000},
    }
    for i in range(extra_wrong):
        answered[f'q-extra-{i}'] = {
            'correct': False,
            'chosen': f'第 {i + 1} 题草稿答案',
            'type': 'short',
            'at': 1700000010000 + i,
        }
    return {
        'version': 1,
        'books': {
            SAMPLE_BOOK_ID: {
                'answered': answered,
                'updatedAt': 1700000099000,
            }
        },
    }


class MockPracticeServer:
    """用真实 public/ 静态文件 + 内存题库/作答 API 启临时 HTTP 服务。"""

    def __init__(self, bank, practice_db):
        self.bank = bank
        self.practice_db = practice_db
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
                parsed = urlparse(self.path)
                p = unquote(parsed.path)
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
                parsed = urlparse(self.path)
                p = unquote(parsed.path)
                length = int(self.headers.get('Content-Length', '0') or '0')
                raw = self.rfile.read(length).decode('utf-8') if length else '{}'
                body = json.loads(raw or '{}')
                if p == '/api/practice':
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
                parsed = urlparse(self.path)
                p = unquote(parsed.path)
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
class WrongExportTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._pw = sync_playwright().start()
        cls._browser = cls._pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls._browser.close()
        cls._pw.stop()

    def _open_page(self, bank, practice_db):
        srv = MockPracticeServer(bank, practice_db).start()
        self.addCleanup(srv.stop)
        ctx = self._browser.new_context(accept_downloads=True)
        self.addCleanup(ctx.close)
        page = ctx.new_page()
        page.set_default_timeout(4000)
        errors = []
        page.on('pageerror', lambda e: errors.append(str(e)))
        page.goto(srv.url, wait_until='networkidle')
        page.wait_for_selector('#qbTitle')
        return page, errors

    def test_pure_helpers_and_edge_cases(self):
        bank = make_sample_bank()
        answers = make_sample_answers()
        page, errors = self._open_page(bank, answers)

        has_api = page.evaluate('() => Boolean(window.__WRONG_EXPORT__)')
        self.assertTrue(has_api, '缺少 window.__WRONG_EXPORT__ 导出接口')

        res = page.evaluate(
            """({ bank, answerMap }) => {
              const api = window.__WRONG_EXPORT__;
              const fixedDate = new Date(2026, 11, 24); // 2026-12-24
              const fname = api.buildExportFilename(bank, 'md', fixedDate);
              const fnameNoExt = api.buildExportFilename({ bookTitle: '  bad<>:"/\\\\|?*name...  ' }, '', fixedDate);
              const grouped = api.collectWrongGroups(bank.questions, bank.chapters, answerMap);
              const blankArrayChosen = api.formatChosen(
                { type: 'blank', stem: '一____二____', answer: ['甲', '乙'] },
                { chosen: ['甲', ''] }
              );
              const blankSingleComma = api.formatChosen(
                { type: 'blank', stem: '单个空____', answer: ['热,光'] },
                { chosen: '热,光' }
              );
              const md = api.buildWrongMarkdown(bank, bank.questions, bank.chapters, answerMap, fixedDate);
              const html = api.buildWrongPrintHtml(bank, bank.questions, bank.chapters, answerMap, fixedDate);
              return { fname, fnameNoExt, grouped, blankArrayChosen, blankSingleComma, md, html };
            }""",
            {'bank': bank, 'answerMap': answers['books'][SAMPLE_BOOK_ID]['answered']},
        )

        # 文件名清洗与格式
        self.assertEqual(res['fname'], '《测试建筑学_导论_第一版_（测试作者）》-错题本-2026-12-24.md')
        self.assertFalse(re.search(r'[\\/:*?"<>|]', res['fname']))
        self.assertEqual(res['fnameNoExt'], '《bad_________name》-错题本-2026-12-24')

        # 重复章 ID 去重、未分章兜底、空章剔除、正确/未做排除
        grouped = res['grouped']
        self.assertEqual(grouped['total'], 6)
        self.assertEqual([g['title'] for g in grouped['groups']], ['第一章 总论', '第二章 建筑物理', '未分章'])
        flat_ids = [item['q']['id'] for g in grouped['groups'] for item in g['items']]
        self.assertEqual(flat_ids, ['q-choice', 'q-multi', 'q-judge', 'q-blank', 'q-term', 'q-short'])
        self.assertEqual(len(flat_ids), len(set(flat_ids)), '重复章 ID 不应导致错题重复')

        # 填空作答双形态
        self.assertEqual(res['blankArrayChosen'], '第1空：甲　第2空：（未填）')
        self.assertEqual(res['blankSingleComma'], '热,光')

        # Markdown 内容全面断言
        md = res['md']
        self.assertFalse(md.startswith('\ufeff'), 'Markdown 不应带 UTF-8 BOM')
        self.assertIn('# 《测试建筑学:导论/第一版?（测试作者）》错题本', md)
        self.assertIn('2026-12-24', md)
        self.assertIn('共 6 题', md)
        self.assertIn('## 第一章 总论', md)
        self.assertIn('## 第二章 建筑物理', md)
        self.assertIn('## 未分章', md)
        self.assertNotIn('第三章 无错题章节', md)
        self.assertNotIn('已答对的题不应进入错题本', md)
        self.assertNotIn('未作答的题不应进入错题本', md)
        # 填空下划线转为全角避免 Markdown 粗体误解析
        self.assertIn('建筑声学控制的两大方面是＿＿＿＿与＿＿＿＿。', md)
        self.assertIn('第1空：吸声降噪　第2空：隔热通风', md)
        # 待核出处不泄露旧引文/旧页码
        self.assertIn('教材出处待核', md)
        self.assertNotIn('这段未核定旧引文绝不应出现在导出结果里', md)
        # page=0 不得出现“第 0 页”
        self.assertNotIn('第 0 页', md)
        # 长引文截断加省略号
        self.assertIn('…', md)
        # 主观题空作答标未填写
        self.assertIn('未填写', md)
        # 多选/判断/单选答案与解析均完整
        self.assertIn('> - 你的作答：B', md)
        self.assertIn('> - 你的作答：A、C', md)
        self.assertIn('> - 你的作答：√（正确）', md)
        self.assertIn('- √ 正确', md)
        self.assertNotIn('- √. 正确', md)
        self.assertIn('A. 建筑形象', md)
        self.assertIn('×（错误）', md)

        # Print HTML 严防 XSS
        xss_check = page.evaluate(
            """(html) => {
              const box = document.createElement('div');
              box.innerHTML = html;
              return {
                scripts: box.querySelectorAll('script').length,
                imgs: box.querySelectorAll('img').length,
                bolds: box.querySelectorAll('b').length,
                text: box.textContent
              };
            }""",
            res['html'],
        )
        self.assertEqual(xss_check['scripts'], 0)
        self.assertEqual(xss_check['imgs'], 0)
        self.assertIn('<script>alert(1)</script>', xss_check['text'])
        self.assertIn('<img src=x onerror=alert(1)>', xss_check['text'])
        self.assertIn('只写了安全 <b>标签</b>', xss_check['text'])
        self.assertEqual(errors, [])

    def test_empty_wrong_state_disables_export(self):
        bank = make_sample_bank()
        empty_db = {'version': 1, 'books': {}}
        page, errors = self._open_page(bank, empty_db)

        self.assertEqual(page.locator('#wrongCount').text_content(), '0')
        page.click('#wrongBtn')
        # 先检查导出按钮已存在于 DOM
        self.assertEqual(page.locator('#exportMdBtn').count(), 1, '缺少 #exportMdBtn')
        self.assertEqual(page.locator('#exportPdfBtn').count(), 1, '缺少 #exportPdfBtn')
        self.assertTrue(page.locator('#exportMdBtn').is_disabled())
        self.assertTrue(page.locator('#exportPdfBtn').is_disabled())
        self.assertEqual(errors, [])

    def test_initial_load_syncs_wrong_count_and_md_download_ignores_filters(self):
        bank = make_sample_bank()
        answers = make_sample_answers()
        page, errors = self._open_page(bank, answers)

        # 首屏无需点开错题本就应显示真实错题数
        self.assertEqual(page.locator('#wrongCount').text_content(), '6')

        # 顶栏缩窄筛选到仅第一章选择题，仍应导出全书 6 道错题
        page.select_option('#chapterSel', 'ch-1')
        page.select_option('#typeSel', 'choice')
        page.click('#wrongBtn')
        self.assertFalse(page.locator('#exportMdBtn').is_disabled())
        self.assertFalse(page.locator('#exportPdfBtn').is_disabled())

        with page.expect_download() as dl_info:
            page.click('#exportMdBtn')
        dl = dl_info.value
        self.assertRegex(dl.suggested_filename, r'^《测试建筑学_导论_第一版_（测试作者）》-错题本-\d{4}-\d{2}-\d{2}\.md$')

        tmp_path = Path(tempfile.mkdtemp()) / 'out.md'
        self.addCleanup(lambda: shutil.rmtree(tmp_path.parent, ignore_errors=True))
        dl.save_as(str(tmp_path))
        content = tmp_path.read_bytes().decode('utf-8')
        self.assertFalse(content.startswith('\ufeff'))
        self.assertIn('共 6 题', content)
        self.assertIn('建筑三要素通常包括功能、技术与什么？', content)
        self.assertIn('简述公共建筑人流疏散的基本原则', content)
        self.assertNotIn('已答对的题不应进入错题本', content)
        self.assertEqual(errors, [])

    def test_pdf_print_flow_multipage_and_cleanup(self):
        # 6 + 18 = 24 道错题，确保真实 A4 PDF 必然超过 1 页，验证未因 overflow:hidden 被裁切
        bank = make_sample_bank(extra_wrong=18)
        answers = make_sample_answers(extra_wrong=18)
        page, errors = self._open_page(bank, answers)

        orig_title = page.title()
        page.click('#wrongBtn')

        # 拦截 window.print，把打印中状态冻住供我们做打印样式与真实 PDF 校验
        page.evaluate(
            """() => {
              window.__printCalled = 0;
              window.__midPrint = null;
              window.print = function () {
                window.__printCalled++;
                window.__midPrint = {
                  title: document.title,
                  htmlHasClass: document.documentElement.classList.contains('is-printing-wrong'),
                  bodyHasClass: document.body.classList.contains('is-printing-wrong'),
                  ariaHidden: document.getElementById('wrongPrintSheet').getAttribute('aria-hidden'),
                  qCount: document.querySelectorAll('#wrongPrintSheet .wp-print-q').length
                };
              };
            }"""
        )

        page.click('#exportPdfBtn')
        mid = page.evaluate('() => ({ called: window.__printCalled, mid: window.__midPrint })')
        self.assertEqual(mid['called'], 1)
        self.assertRegex(mid['mid']['title'], r'^《测试建筑学_导论_第一版_（测试作者）》-错题本-\d{4}-\d{2}-\d{2}$')
        self.assertTrue(mid['mid']['htmlHasClass'])
        self.assertTrue(mid['mid']['bodyHasClass'])
        self.assertEqual(mid['mid']['ariaHidden'], 'false')
        self.assertEqual(mid['mid']['qCount'], 24)

        # 切到真实 print 媒体，核对样式和真实多页 PDF 产出
        page.emulate_media(media='print')
        styles = page.evaluate(
            """() => {
              const cs = (sel) => getComputedStyle(document.querySelector(sel));
              return {
                headDisplay: cs('.practice-head').display,
                bodyDisplay: cs('.practice-body').display,
                sheetDisplay: cs('#wrongPrintSheet').display,
                htmlOverflow: getComputedStyle(document.documentElement).overflow,
                bodyOverflow: getComputedStyle(document.body).overflow,
                sheetHeight: document.getElementById('wrongPrintSheet').scrollHeight
              };
            }"""
        )
        self.assertEqual(styles['headDisplay'], 'none')
        self.assertEqual(styles['bodyDisplay'], 'none')
        self.assertEqual(styles['sheetDisplay'], 'block')
        self.assertEqual(styles['htmlOverflow'], 'visible')
        self.assertEqual(styles['bodyOverflow'], 'visible')
        self.assertGreater(styles['sheetHeight'], 1500)

        pdf_bytes = page.pdf(format='A4', print_background=True)
        self.assertTrue(pdf_bytes.startswith(b'%PDF-'))
        page_count = len(re.findall(rb'/Type\s*/Page\b', pdf_bytes))
        self.assertGreaterEqual(page_count, 2, f'24 道错题应产出多页 PDF，实际仅 {page_count} 页')

        # 模拟浏览器结束打印，触发 afterprint，验证标题与 DOM 完整恢复
        page.emulate_media(media='screen')
        page.evaluate('() => window.dispatchEvent(new Event("afterprint"))')
        after = page.evaluate(
            """() => ({
              title: document.title,
              htmlHasClass: document.documentElement.classList.contains('is-printing-wrong'),
              bodyHasClass: document.body.classList.contains('is-printing-wrong'),
              ariaHidden: document.getElementById('wrongPrintSheet').getAttribute('aria-hidden'),
              innerLen: document.getElementById('wrongPrintSheet').innerHTML.length
            })"""
        )
        self.assertEqual(after['title'], orig_title)
        self.assertFalse(after['htmlHasClass'])
        self.assertFalse(after['bodyHasClass'])
        self.assertEqual(after['ariaHidden'], 'true')
        self.assertEqual(after['innerLen'], 0)
        self.assertEqual(errors, [])

    def test_regression_wrong_jump_and_clear_to_zero(self):
        bank = make_sample_bank()
        only_one_wrong = {
            'version': 1,
            'books': {
                SAMPLE_BOOK_ID: {
                    'answered': {
                        'q-judge': {'correct': False, 'chosen': '√', 'type': 'judge', 'at': 1700000003000},
                    }
                }
            },
        }
        page, errors = self._open_page(bank, only_one_wrong)
        self.assertEqual(page.locator('#wrongCount').text_content(), '1')

        # 点击错题列表项跳到该题
        page.click('#wrongBtn')
        self.assertFalse(page.locator('#exportMdBtn').is_disabled())
        page.click('#wrongList .wp-item')
        self.assertIn('天然采光只需要考虑窗户面积', page.locator('#qStem').text_content())

        # 重来清空记录后，错题数归零、导出按钮自动禁用
        page.on('dialog', lambda d: d.accept())
        page.click('#resetBtn')
        self.assertEqual(page.locator('#wrongCount').text_content(), '0')
        page.click('#wrongBtn')
        # 先检查导出按钮已存在于 DOM
        self.assertEqual(page.locator('#exportMdBtn').count(), 1, '缺少 #exportMdBtn')
        self.assertEqual(page.locator('#exportPdfBtn').count(), 1, '缺少 #exportPdfBtn')
        self.assertTrue(page.locator('#exportMdBtn').is_disabled())
        self.assertTrue(page.locator('#exportPdfBtn').is_disabled())
        self.assertEqual(errors, [])

    def test_file_protocol_offline_mode(self):
        bank = make_sample_bank()
        tmp = Path(tempfile.mkdtemp(prefix='zh-offline-export-'))
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        (tmp / 'data').mkdir()
        for fn in ('style.css', 'practice.css', 'practice.js', 'offline-api.js', 'auth-client.js'):
            shutil.copy2(Path(PUBLIC) / fn, tmp / fn)

        routes = {SAMPLE_BOOK_ID: {'hash': 'deadbeef', 'reader': 'reader-deadbeef.html', 'practice': 'practice-deadbeef.html'}}
        (tmp / 'data' / 'routes.js').write_text(
            'window.__BOOK_ROUTES__=' + export_offline.embed_json(routes) + ';\n'
            'window.__QBANK_INDEX__=[];\n',
            encoding='utf-8',
        )
        template = (Path(PUBLIC) / 'practice.html').read_text(encoding='utf-8')
        html = export_offline.render_practice(template, SAMPLE_BOOK_ID, bank, book_blob={'bookId': SAMPLE_BOOK_ID, 'title': bank['bookTitle'], 'blocks': []})
        practice_file = tmp / 'practice-deadbeef.html'
        practice_file.write_text(html, encoding='utf-8')

        ctx = self._browser.new_context(accept_downloads=True)
        self.addCleanup(ctx.close)
        page = ctx.new_page()
        page.set_default_timeout(4000)
        errors = []
        page.on('pageerror', lambda e: errors.append(str(e)))
        file_url = practice_file.as_uri() + '?book=' + SAMPLE_BOOK_ID

        # 先写入 localStorage 模拟离线错题记录，再刷新加载
        page.goto(file_url, wait_until='load')
        page.evaluate(
            '(db) => localStorage.setItem("zhuxue-offline-practice", JSON.stringify(db))',
            make_sample_answers(),
        )
        page.reload(wait_until='load')

        self.assertEqual(page.locator('#wrongCount').text_content(), '6')
        page.click('#wrongBtn')
        with page.expect_download() as dl_info:
            page.click('#exportMdBtn')
        dl = dl_info.value
        out_md = tmp / 'offline.md'
        dl.save_as(str(out_md))
        text = out_md.read_text(encoding='utf-8')
        self.assertIn('共 6 题', text)
        self.assertIn('教材出处待核', text)

        page.evaluate('() => { window.__printed = false; window.print = () => { window.__printed = true; }; }')
        page.click('#exportPdfBtn')
        self.assertTrue(page.evaluate('() => window.__printed'))
        self.assertEqual(page.locator('#wrongPrintSheet .wp-print-q').count(), 6)
        self.assertEqual(errors, [])

    def test_live_answering_in_memory_blank_array_exports_cleanly(self):
        bank = make_sample_bank()
        empty_db = {'version': 1, 'books': {}}
        page, errors = self._open_page(bank, empty_db)

        # 现场答错第 1 题（单选）
        page.click('.q-option[data-key="B"]')
        page.click('#qActions .btn.primary')
        self.assertEqual(page.locator('#wrongCount').text_content(), '1')

        # 切到填空题现场答错（内存态 chosen 为数组）
        page.select_option('#typeSel', 'blank')
        inputs = page.locator('.blank-input')
        inputs.nth(0).fill('错误一')
        inputs.nth(1).fill('')
        page.click('#qActions .btn.primary')
        self.assertEqual(page.locator('#wrongCount').text_content(), '2')

        page.click('#wrongBtn')
        with page.expect_download() as dl_info:
            page.click('#exportMdBtn')
        dl = dl_info.value
        tmp_path = Path(tempfile.mkdtemp()) / 'live.md'
        self.addCleanup(lambda: shutil.rmtree(tmp_path.parent, ignore_errors=True))
        dl.save_as(str(tmp_path))
        md = tmp_path.read_text(encoding='utf-8')
        self.assertIn('共 2 题', md)
        self.assertIn('你的作答：B', md)
        self.assertIn('你的作答：第1空：错误一　第2空：（未填）', md)
        self.assertEqual(errors, [])

    def test_real_qbank_smoke_mayuan_and_xigai(self):
        qbank_dir = Path(QBANK)
        xigai_path = qbank_dir / '习近平新时代中国特色社会主义思想概论.json'
        mayuan_matches = list(qbank_dir.glob('马克思主义基本原理*.json'))
        if not xigai_path.is_file() or not mayuan_matches:
            self.skipTest('本地未找到真实习概/马原题库')

        xigai = json.loads(xigai_path.read_text(encoding='utf-8'))
        mayuan = json.loads(mayuan_matches[0].read_text(encoding='utf-8'))

        # 用现有页面加载纯函数，喂入真实题库片段做冒烟校验
        bank = make_sample_bank()
        page, errors = self._open_page(bank, {'version': 1, 'books': {}})

        # 习概：选 6 题（含 ch-0，验证重复章 ID 不重复输出）
        xg_qs = xigai['questions'][:6]
        xg_ans = {q['id']: {'correct': False, 'chosen': 'B'} for q in xg_qs}
        xg_res = page.evaluate(
            """({ bank, qs, ans }) => {
              const api = window.__WRONG_EXPORT__;
              const g = api.collectWrongGroups(qs, bank.chapters, ans);
              const md = api.buildWrongMarkdown(bank, qs, bank.chapters, ans, new Date(2026, 11, 24));
              return { total: g.total, flatCount: g.groups.reduce((s, x) => s + x.items.length, 0), md };
            }""",
            {'bank': {'bookTitle': xigai.get('bookTitle'), 'author': xigai.get('author'), 'chapters': xigai.get('chapters')}, 'qs': xg_qs, 'ans': xg_ans},
        )
        self.assertEqual(xg_res['total'], 6)
        self.assertEqual(xg_res['flatCount'], 6)
        self.assertIn('# 《习近平新时代中国特色社会主义思想概论》错题本', xg_res['md'])

        # 马原：抽 3 道 verdict='g' 与 3 道 verdict='x'，验证待核题绝不泄露旧 quote
        my_g = [q for q in mayuan['questions'] if (q.get('source') or {}).get('verdict') == 'g' and (q.get('source') or {}).get('quote')][:3]
        my_x = [q for q in mayuan['questions'] if (q.get('source') or {}).get('verdict') == 'x' and (q.get('source') or {}).get('quote')][:3]
        my_qs = my_g + my_x
        my_ans = {q['id']: {'correct': False, 'chosen': 'A'} for q in my_qs}
        my_md = page.evaluate(
            """({ bank, qs, ans }) => window.__WRONG_EXPORT__.buildWrongMarkdown(bank, qs, bank.chapters, ans, new Date(2026, 11, 24))""",
            {'bank': {'bookTitle': mayuan.get('bookTitle'), 'author': mayuan.get('author'), 'chapters': mayuan.get('chapters')}, 'qs': my_qs, 'ans': my_ans},
        )
        self.assertIn('共 6 题', my_md)
        self.assertIn('教材出处待核', my_md)
        for q in my_x:
            leaked = (q['source']['quote'] or '').strip()[:30]
            if leaked:
                self.assertNotIn(leaked, my_md)
        self.assertEqual(errors, [])


if __name__ == '__main__':
    unittest.main(verbosity=2)
