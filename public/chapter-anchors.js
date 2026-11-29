/* 章锚点解析 v1（2026-11-29，P0「统一章节锚点」）
 *
 * 唯一口径：chapters[].startBlock 表示 blocks[] 的零基整数下标（新生成书稿）。
 * 旧书稿可能写块 id 字符串（如 "b1"）；字符串只在全书 id 唯一时换算成下标。
 *
 * 规则（服务端检索与浏览器阅读器必须同一套）：
 *   1. 数字：Number.isInteger 且 0 <= v < blocks.length → 直接采用；
 *      越界（负数 / >= 长度 / 非整数）记 out-of-range，起点置空。
 *   2. 字符串：trim 后空 → missing；在 blocks[].id 中唯一匹配 → 采用；
 *      0 个匹配 → unknown-id；多个匹配 → duplicate-id。
 *   3. 其它类型 → missing。
 *   4. 采用后按章序严格递增：等于上一采用起点 → duplicate-boundary，小于 → out-of-order，
 *      该章起点置空（后续章继续与前一个"已采用"起点比较）。
 *
 * 起点为空的章，调用方必须把章标签留空：不得按标题相似度、出现位置或默认 0 号块补造。
 * 块下标小于第一章已采用起点时同样无法归属 → chapterAt 返回 null。
 *
 * 用法：
 *   Node：const A = require('./public/chapter-anchors.js');
 *   浏览器：<script src="chapter-anchors.js"></script> 后 window.ZHChapterAnchors
 */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.ZHChapterAnchors = factory();
})(typeof self !== 'undefined' ? self : this, function () {
  function resolveChapterStarts(blocks, chapters) {
    var bl = Array.isArray(blocks) ? blocks : [];
    var chs = Array.isArray(chapters) ? chapters : [];
    var byId = Object.create(null); // id → { count, index }
    for (var i = 0; i < bl.length; i++) {
      var b = bl[i];
      if (!b || typeof b !== 'object' || b.id === undefined || b.id === null) continue;
      var key = String(b.id);
      if (!Object.prototype.hasOwnProperty.call(byId, key)) byId[key] = { count: 0, index: i };
      byId[key].count++;
    }
    var starts = [];
    var anomalies = [];
    var lastStart = null;
    for (var ci = 0; ci < chs.length; ci++) {
      var c = chs[ci] && typeof chs[ci] === 'object' ? chs[ci] : {};
      var raw = c.startBlock;
      var idx = null;
      var why = '';
      if (typeof raw === 'number') {
        if (Number.isInteger(raw) && raw >= 0 && raw < bl.length) idx = raw;
        else why = 'out-of-range';
      } else if (typeof raw === 'string') {
        var id = raw.trim();
        if (!id) why = 'missing';
        else if (!Object.prototype.hasOwnProperty.call(byId, id)) why = 'unknown-id';
        else if (byId[id].count > 1) why = 'duplicate-id';
        else idx = byId[id].index;
      } else {
        why = 'missing';
      }
      if (idx !== null && lastStart !== null) {
        if (idx === lastStart) {
          why = 'duplicate-boundary';
          idx = null;
        } else if (idx < lastStart) {
          why = 'out-of-order';
          idx = null;
        }
      }
      if (idx === null) {
        starts.push(null);
        anomalies.push({ chapter: ci + 1, reason: why || 'missing' });
      } else {
        starts.push(idx);
        lastStart = idx;
      }
    }
    return { starts: starts, anomalies: anomalies };
  }

  /* 块下标 → 章序号（1 起）；无法归属（早于第一章起点或章界全空）返回 null */
  function chapterAt(starts, blockIndex) {
    if (!Array.isArray(starts) || typeof blockIndex !== 'number') return null;
    var best = null;
    for (var i = 0; i < starts.length; i++) {
      var s = starts[i];
      if (s === null || s === undefined) continue;
      if (s > blockIndex) break; // 已采用起点严格递增
      best = i;
    }
    return best === null ? null : best + 1;
  }

  /* 章序号（1 起）→ 起点块下标；未定返回 null */
  function firstBlockOf(starts, chapterNumber) {
    if (!Array.isArray(starts) || !Number.isInteger(chapterNumber)) return null;
    var i = chapterNumber - 1;
    if (i < 0 || i >= starts.length) return null;
    return starts[i] === undefined ? null : starts[i];
  }

  return { resolveChapterStarts: resolveChapterStarts, chapterAt: chapterAt, firstBlockOf: firstBlockOf };
});
