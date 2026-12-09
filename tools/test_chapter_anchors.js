'use strict';
/**
 * P0-1 章锚点回归测试（零依赖，Node 18+）
 *   node tools/test_chapter_anchors.js
 *
 * 覆盖：
 *   1) public/chapter-anchors.js 与 tests/chapter_anchors/cases.json 的共用用例
 *      （同一份用例也被 tools/test_chapter_anchors.py 读取，两端实现漂移会同时挂）
 *   2) 起真实 server.js（BOOKROOT=独立临时库），验证内置网页和书库 API。
 *      /api/search 覆盖
 *      旧块 id 锚点、整数锚点、无法解析的锚点三种书，核对章标签/页/块坐标
 */
const fs = require('fs');
const os = require('os');
const path = require('path');
const net = require('net');
const { spawn } = require('child_process');

const ROOT = path.resolve(__dirname, '..');
const SERVER_JS = path.join(ROOT, 'server.js');
const ANCHORS = require(path.join(ROOT, 'public', 'chapter-anchors.js'));
const CASES = JSON.parse(fs.readFileSync(path.join(ROOT, 'tests', 'chapter_anchors', 'cases.json'), 'utf8'));

let pass = 0, fail = 0;
function check(name, cond, detail) {
  if (cond) { pass++; console.log('PASS', name); }
  else { fail++; console.log('FAIL', name, detail === undefined ? '' : String(detail).slice(0, 220)); }
}
const j = (v) => JSON.stringify(v);

/* ---------------- 1) 共用用例 ---------------- */
function runCases() {
  for (const c of CASES.cases) {
    const r = ANCHORS.resolveChapterStarts(c.blocks, c.chapters);
    check(c.name + ' starts', j(r.starts) === j(c.expect.starts), j(r.starts));
    check(c.name + ' anomalies', j(r.anomalies) === j(c.expect.anomalies), j(r.anomalies));
    const got = c.blocks.map((_, i) => ANCHORS.chapterAt(r.starts, i));
    check(c.name + ' chapterAt', j(got) === j(c.expect.chapterAt), j(got));
  }
}

/* ---------------- 2) 真实服务端行为 ---------------- */
function mkBook(name, blocks, chapters) {
  return {
    bookId: name, bookTitle: name, title: name, pages: 3,
    chapters, blocks,
    stats: { pages: 3, chars: 10, paragraphs: 1, figures: 0, tables: 0, captions: 0 }
  };
}
const LEGACY_BLOCKS = [
  { id: 'b1', type: 'heading', level: 1, text: '第1章 甲', page: 1 },
  { id: 'b2', type: 'paragraph', text: '甲段含阿尔法关键词', page: 1 },
  { id: 'b3', type: 'heading', level: 1, text: '第2章 乙', page: 2 },
  { id: 'b4', type: 'paragraph', text: '乙段含贝塔关键词', page: 2 }
];
const INT_BLOCKS = LEGACY_BLOCKS;
const BROKEN_BLOCKS = [
  { id: 'z1', type: 'paragraph', text: '伽马关键词落在无章界块', page: 1 }
];

function mkRoot(books) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'zh-anchor-'));
  fs.mkdirSync(path.join(root, 'data'), { recursive: true });
  fs.mkdirSync(path.join(root, '题库'), { recursive: true });
  fs.mkdirSync(path.join(root, 'books'), { recursive: true });
  for (const [name, book] of Object.entries(books)) {
    const d = path.join(root, 'books', name);
    fs.mkdirSync(d, { recursive: true });
    fs.writeFileSync(path.join(d, 'book.json'), JSON.stringify(book, null, 1), 'utf8');
  }
  return root;
}

function freePort() {
  return new Promise((resolve, reject) => {
    const srv = net.createServer();
    srv.on('error', reject);
    srv.listen(0, '127.0.0.1', () => {
      const p = srv.address().port;
      srv.close(() => resolve(p));
    });
  });
}
const kids = [];
function startServer(port, root) {
  const env = { ...process.env, PORT: String(port), HOST: '127.0.0.1', BOOKROOT: root, AUTH_TOKEN: '' };
  const child = spawn(process.execPath, [SERVER_JS], { cwd: ROOT, env, stdio: ['ignore', 'pipe', 'pipe'] });
  child.out = ''; child.err = '';
  child.stdout.on('data', (d) => { child.out += d; });
  child.stderr.on('data', (d) => { child.err += d; });
  kids.push(child);
  return child;
}
async function waitHealth(base, tries = 80) {
  for (let i = 0; i < tries; i++) {
    try {
      const r = await fetch(base + '/api/health');
      if (r.status === 200) return;
    } catch (e) {}
    await new Promise((res) => setTimeout(res, 100));
  }
  throw new Error('服务器未在 8 秒内就绪：' + base);
}
async function search(base, q, book) {
  const suffix = book ? '&book=' + encodeURIComponent(book) : '';
  const r = await fetch(base + '/api/search?q=' + encodeURIComponent(q) + '&limit=10' + suffix);
  const body = await r.json();
  if (!body.ok) throw new Error('检索失败：' + j(body));
  return body.data;
}

async function runApi() {
  const legacy = mkBook('legacy-anchor', LEGACY_BLOCKS, [
    { id: 'c1', title: '第1章 甲', startPage: 1, startBlock: 'b1', endBlock: 'b2' },
    { id: 'c2', title: '第2章 乙', startPage: 2, startBlock: 'b3', endBlock: 'b4' }
  ]);
  const ints = mkBook('int-anchor', INT_BLOCKS, [
    { id: 'c1', title: '第1章 甲', startPage: 1, startBlock: 0, endBlock: 1 },
    { id: 'c2', title: '第2章 乙', startPage: 2, startBlock: 2, endBlock: 3 }
  ]);
  const broken = mkBook('broken-anchor', BROKEN_BLOCKS, [
    { id: 'c1', title: '第1章 甲', startPage: 1, startBlock: 'bX' }
  ]);
  const root = mkRoot({ 'legacy-anchor': legacy, 'int-anchor': ints, 'broken-anchor': broken });
  let child = null;
  try {
    const port = await freePort();
    child = startServer(port, root);
    const base = 'http://127.0.0.1:' + port;
    await waitHealth(base);

    const home = await fetch(base + '/');
    check('独立 BOOKROOT 使用内置书架', home.status === 200 &&
      await home.text() === fs.readFileSync(path.join(ROOT, 'public', 'index.html'), 'utf8'), home.status);
    const script = await fetch(base + '/chapter-anchors.js');
    check('独立 BOOKROOT 可加载内置脚本', script.status === 200 &&
      await script.text() === fs.readFileSync(path.join(ROOT, 'public', 'chapter-anchors.js'), 'utf8'), script.status);

    const l1 = await search(base, '阿尔法', 'legacy-anchor');
    check('legacy: page-1 hit belongs to chapter 1', l1.hits.length === 1 && l1.hits[0].chapter === 1,
      j(l1.hits.map((h) => [h.chapter, h.chapterTitle, h.page, h.block])));
    check('legacy: chapter title follows', l1.hits.length === 1 && l1.hits[0].chapterTitle === '第1章 甲',
      l1.hits.length ? l1.hits[0].chapterTitle : 'no hit');
    const l2 = await search(base, '贝塔', 'legacy-anchor');
    check('legacy: page-2 hit belongs to chapter 2', l2.hits.length === 1 && l2.hits[0].chapter === 2,
      j(l2.hits.map((h) => [h.chapter, h.page])));
    check('legacy: no anchor anomalies', l1.chapterAnomalyTotal === 0 && l2.chapterAnomalyTotal === 0,
      j([l1.chapterAnomalyTotal, l2.chapterAnomalyTotal]));

    const i1 = await search(base, '阿尔法', 'int-anchor');
    const i2 = await search(base, '贝塔', 'int-anchor');
    const i1hit = i1.hits[0];
    const i2hit = i2.hits[0];
    check('integer: chapter 1 / chapter 2 labels', i1hit && i2hit && i1hit.chapter === 1 && i2hit.chapter === 2,
      j([i1hit && i1hit.chapter, i2hit && i2hit.chapter]));

    const b1 = await search(base, '伽马', 'broken-anchor');
    const bhit = b1.hits[0];
    check('broken: chapter label stays empty, page/block kept',
      bhit && bhit.chapter === null && bhit.chapterTitle === '' && bhit.page === 1 && bhit.block === 0,
      j(bhit && [bhit.chapter, bhit.chapterTitle, bhit.page, bhit.block]));
    check('broken: anomaly reported with reason',
      b1.chapterAnomalyTotal === 1 && b1.chapterAnomalies[0].book === 'broken-anchor' &&
      b1.chapterAnomalies[0].chapter === 1 && b1.chapterAnomalies[0].reason === 'unknown-id',
      j(b1.chapterAnomalies));
  } finally {
    if (child) { try { child.kill(); } catch (e) {} }
    fs.rmSync(root, { recursive: true, force: true });
  }
}

(async () => {
  runCases();
  await runApi();
  for (const k of kids) { try { k.kill(); } catch (e) {} }
  console.log('');
  console.log('chapter-anchors:', pass + ' pass / ' + fail + ' fail');
  process.exit(fail ? 1 : 0);
})().catch((e) => {
  for (const k of kids) { try { k.kill(); } catch (_) {} }
  console.error('FATAL', e && e.stack || e);
  process.exit(1);
});
