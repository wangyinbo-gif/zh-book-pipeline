/* 筑学 · 刷题 */
(function () {
  var params = new URLSearchParams(location.search);
  var bookId = params.get('book');
  /* 统一出口：有 auth-client.js 就走 zhuxueFetch（session 模式自动补 X-CSRF-Token、401 跳登录），
     否则退回原生 fetch —— open 模式行为与改造前逐字一致。 */
  function api(u, o) {
    if (typeof window.zhuxueFetch === 'function') return window.zhuxueFetch(u, o);
    return window.fetch(u, o);
  }
  var els = {
    title: document.getElementById('qbTitle'),
    chapterSel: document.getElementById('chapterSel'),
    typeSel: document.getElementById('typeSel'),
    modeSel: document.getElementById('modeSel'),
    wrongBtn: document.getElementById('wrongBtn'),
    wrongCount: document.getElementById('wrongCount'),
    resetBtn: document.getElementById('resetBtn'),
    qBarFill: document.getElementById('qBarFill'),
    qMeta: document.getElementById('qMeta'),
    qType: document.getElementById('qType'),
    qCard: document.getElementById('qCard'),
    qChapter: document.getElementById('qChapter'),
    qDiff: document.getElementById('qDiff'),
    qStem: document.getElementById('qStem'),
    qBody: document.getElementById('qBody'),
    qFeedback: document.getElementById('qFeedback'),
    qActions: document.getElementById('qActions'),
    prevBtn: document.getElementById('prevBtn'),
    nextBtn: document.getElementById('nextBtn'),
    qCounter: document.getElementById('qCounter'),
    srcSummary: document.getElementById('srcSummary'),
    wrongPanel: document.getElementById('wrongPanel'),
    wrongList: document.getElementById('wrongList'),
    wpClose: document.getElementById('wpClose'),
    redoWrongBtn: document.getElementById('redoWrongBtn'),
    exportMdBtn: document.getElementById('exportMdBtn'),
    exportPdfBtn: document.getElementById('exportPdfBtn'),
    wrongPrintSheet: document.getElementById('wrongPrintSheet')
  };

  var bank = null;
  var questions = [];
  var chapters = [];
  var answerMap = {};
  var redoSet = Object.create(null); // qid -> 1（处于单题/本轮空白重做态，不提前删错题）
  var view = [];
  var idx = 0;
  var submitted = false;
  var selected = '';
  var blankInputs = [];
  var checkMap = {};        // qid -> {v:'g'|'a'|'r', r:题干与原文段的 2-gram 重合率}
  var checkState = 'idle';  // idle | loading | done | failed
  var onlySuspect = false;
  var SRC_KEY = 'zhuxue-src-check:';

  var TYPE_NAME = { choice: '选择题', multi: '多选题', judge: '判断题', blank: '填空题', term: '名词解释', short: '简答题' };
  var TYPE_ORDER = ['choice', 'multi', 'judge', 'blank', 'term', 'short'];

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function norm(s) {
    return String(s == null ? '' : s)
      .replace(/\s+/g, '')
      .replace(/[，。、；：！？（）()「」“”‘’"'’,.;:!?\-—…]/g, '')
      .toLowerCase();
  }
  function toast(msg) {
    var t = document.querySelector('.toast');
    if (!t) { t = document.createElement('div'); t.className = 'toast'; document.body.appendChild(t); }
    t.textContent = msg;
    t.classList.add('show');
    clearTimeout(toast._t);
    toast._t = setTimeout(function () { t.classList.remove('show'); }, 1600);
  }

  function load() {
    if (!bookId) {
      document.body.innerHTML = '<div class="loading">没有指定书。请从书架或阅读器进入。</div>';
      return;
    }
    els.title.textContent = '加载中…';
    Promise.all([
      api('/api/questions/' + encodeURIComponent(bookId)),
      api('/api/practice')
    ]).then(function (rs) {
      if (!rs[0].ok) throw new Error('这本书还没有题库');
      return Promise.all([rs[0].json(), rs[1].json().catch(function () { return { data: {} }; })]);
    }).then(function (js2) {
      bank = js2[0].data;
      questions = bank.questions || [];
      chapters = bank.chapters || [];
      var db = js2[1].data || {};
      var rec = (db.books || {})[bookId];
      answerMap = (rec && rec.answered) || {};
      if (!questions.length) throw new Error('题库是空的');
      els.title.textContent = '《' + (bank.bookTitle || bank.bookId || bookId) + '》· ' + questions.length + ' 题';
      buildFilters();
      bindEvents();
      rebuild(true);
      renderWrong();
      verifySources();
    }).catch(function (e) {
      document.body.innerHTML = '<div class="loading">加载失败：' + esc(e.message) + '</div>';
    });
  }

  function buildFilters() {
    var usedChapters = {};
    questions.forEach(function (q) { usedChapters[q.chapter] = (usedChapters[q.chapter] || 0) + 1; });
    var chOpts = ['<option value="">全部章节</option>'];
    chapters.forEach(function (c) {
      if (!usedChapters[c.id]) return;
      chOpts.push('<option value="' + esc(c.id) + '">' + esc(c.title) + '（' + usedChapters[c.id] + '）</option>');
    });
    els.chapterSel.innerHTML = chOpts.join('');
    var tOpts = ['<option value="">全部题型</option>'];
    TYPE_ORDER.forEach(function (t) {
      var n = questions.filter(function (q) { return q.type === t; }).length;
      if (n) tOpts.push('<option value="' + t + '">' + TYPE_NAME[t] + '（' + n + '）</option>');
    });
    els.typeSel.innerHTML = tOpts.join('');
  }

  function bindEvents() {
    els.chapterSel.addEventListener('change', function () { rebuild(true); });
    els.typeSel.addEventListener('change', function () { rebuild(true); });
    els.modeSel.addEventListener('change', function () { rebuild(true); });
    els.resetBtn.addEventListener('click', function () {
      if (!confirm('清空这本书的全部作答记录？')) return;
      var qids = Object.keys(answerMap);
      qids.forEach(function (qid) {
        api('/api/practice/' + encodeURIComponent(qid) + '?bookId=' + encodeURIComponent(bookId), { method: 'DELETE' }).catch(function () {});
      });
      answerMap = {};
      redoSet = Object.create(null);
      renderWrong();
      rebuild(true);
    });
    els.wrongBtn.addEventListener('click', function () { els.wrongPanel.classList.toggle('hidden'); renderWrong(); });
    els.wpClose.addEventListener('click', function () { els.wrongPanel.classList.add('hidden'); });
    if (els.redoWrongBtn) els.redoWrongBtn.addEventListener('click', startWrongRedoSession);
    if (els.exportMdBtn) els.exportMdBtn.addEventListener('click', exportWrongMarkdown);
    if (els.exportPdfBtn) els.exportPdfBtn.addEventListener('click', exportWrongPdf);
    els.prevBtn.addEventListener('click', function () { go(idx - 1); });
    els.nextBtn.addEventListener('click', function () { go(idx + 1); });
    document.addEventListener('keydown', function (e) {
      if (e.target && /INPUT|TEXTAREA|SELECT/.test(e.target.tagName)) {
        if (e.key === 'Enter' && e.target.classList.contains('blank-input')) {
          e.preventDefault();
          if (submitted) go(idx + 1); else submitCurrent();
        }
        return;
      }
      if (e.key === 'ArrowLeft') { e.preventDefault(); go(idx - 1); }
      if (e.key === 'ArrowRight') { e.preventDefault(); go(idx + 1); }
      if (e.key === 'Enter') { e.preventDefault(); if (submitted) go(idx + 1); else submitCurrent(); }
      if (!submitted && /^[1-6]$/.test(e.key)) {
        var q = view[idx];
        if (q && q.type === 'choice' && Number(e.key) <= (q.options || []).length) selectOption('ABCDEF'[Number(e.key) - 1]);
        else if (q && q.type === 'multi' && Number(e.key) <= (q.options || []).length) toggleMulti('ABCDEF'[Number(e.key) - 1]);
        else if (q && q.type === 'judge' && e.key === '1') selectJudge('√');
        else if (q && q.type === 'judge' && e.key === '2') selectJudge('×');
      }
    });
  }

  function rebuild(resetIndex) {
    var ch = els.chapterSel.value;
    var ty = els.typeSel.value;
    var mode = els.modeSel.value;
    view = questions.filter(function (q) {
      if (onlySuspect && !(checkMap[q.id] && checkMap[q.id].v === 'r')) return false;
      if (ch && q.chapter !== ch) return false;
      if (ty && q.type !== ty) return false;
      var rec = answerMap[q.id];
      if (mode === 'todo' && rec) return false;
      if (mode === 'wrong' && !(rec && !rec.correct)) return false;
      return true;
    });
    if (resetIndex) {
      idx = 0;
      redoSet = Object.create(null);
      if (mode === 'wrong') {
        view.forEach(function (q) { redoSet[q.id] = 1; });
      }
    }
    if (idx >= view.length) idx = Math.max(0, view.length - 1);
    render();
  }

  function startRedo(q) {
    if (!q) return;
    redoSet[q.id] = 1;
    render();
  }

  function cancelRedo(q) {
    if (!q) return;
    delete redoSet[q.id];
    render();
  }

  function startWrongRedoSession() {
    var hasWrong = questions.some(function (q) { return answerMap[q.id] && !answerMap[q.id].correct; });
    if (!hasWrong) { toast('还没有错题可重做'); return; }
    onlySuspect = false;
    els.chapterSel.value = '';
    els.typeSel.value = '';
    els.modeSel.value = 'wrong';
    els.wrongPanel.classList.add('hidden');
    rebuild(true);
  }

  function go(n) {
    if (!view.length) return;
    idx = Math.max(0, Math.min(view.length - 1, n));
    render();
  }

  function render() {
    submitted = false;
    selected = '';
    blankInputs = [];
    els.qFeedback.classList.add('hidden');
    els.qFeedback.innerHTML = '';
    els.qBody.innerHTML = '';
    els.qActions.innerHTML = '';
    updateStats();
    renderSummary();

    if (!view.length) {
      els.qMeta.textContent = '没有符合条件的题目';
      els.qStem.textContent = els.modeSel.value === 'wrong' ? '还没有错题，继续保持。' : '换个筛选条件试试。';
      els.qType.textContent = '';
      els.qChapter.textContent = '';
      els.qDiff.textContent = '';
      els.qCounter.textContent = '';
      return;
    }

    var q = view[idx];
    var chTitle = '';
    chapters.forEach(function (c) { if (c.id === q.chapter) chTitle = c.title; });
    els.qType.textContent = TYPE_NAME[q.type] || q.type;
    els.qChapter.textContent = chTitle + (q.section ? ' · ' + q.section : '');
    els.qDiff.textContent = ['', '难度 1', '难度 2', '难度 3'][q.difficulty || 0] || '';
    els.qStem.textContent = q.stem;
    els.qCounter.textContent = (idx + 1) + ' / ' + view.length;
    renderSourceBadge(q);

    var prev = answerMap[q.id];
    var effectivePrev = (prev && !redoSet[q.id]) ? prev : null;
    submitted = !!effectivePrev;
    if (q.type === 'choice') renderChoice(q, effectivePrev);
    else if (q.type === 'multi') renderMulti(q, effectivePrev);
    else if (q.type === 'judge') renderJudge(q, effectivePrev);
    else if (q.type === 'blank') renderBlank(q, effectivePrev);
    else renderOpen(q, effectivePrev);
    if (effectivePrev) showFeedback(q, !!effectivePrev.correct, effectivePrev.chosen);
    renderActions(q, effectivePrev, !!prev);
    updateStats();
  }

  function renderChoice(q, prev) {
    var box = document.createElement('div');
    box.className = 'q-options';
    (q.options || []).forEach(function (opt, i) {
      var letter = 'ABCDEF'[i];
      var b = document.createElement('button');
      b.className = 'q-option';
      b.dataset.key = letter;
      b.innerHTML = '<span class="opt-key">' + letter + '</span><span class="opt-text">' + esc(String(opt).replace(/^[A-Fa-f][.、．]\s*/, '')) + '</span>';
      b.addEventListener('click', function () { if (!submitted) selectOption(letter); });
      box.appendChild(b);
    });
    els.qBody.appendChild(box);
    if (prev) {
      selected = String(prev.chosen || '');
      markChoice(selected, q.answer);
    }
  }

  function selectOption(letter) {
    selected = letter;
    markChoice(letter, null);
  }
  function markChoice(chosen, answer) {
    Array.prototype.forEach.call(els.qBody.querySelectorAll('.q-option'), function (b) {
      b.classList.toggle('is-selected', b.dataset.key === chosen);
      b.classList.remove('is-right', 'is-wrong');
      if (answer) {
        if (b.dataset.key === answer) b.classList.add('is-right');
        else if (b.dataset.key === chosen) b.classList.add('is-wrong');
      }
    });
  }

  /* ---- 多选题 ---- */
  function renderMulti(q, prev) {
    var box = document.createElement('div');
    box.className = 'q-options';
    var opts = q.options || [];
    (opts).forEach(function (opt, i) {
      var letter = 'ABCDEF'[i];
      var b = document.createElement('button');
      b.className = 'q-option';
      b.dataset.key = letter;
      b.innerHTML = '<span class="opt-key">' + letter + '</span><span class="opt-text">' + esc(String(opt).replace(/^[A-Fa-f][.、．]\s*/, '')) + '</span>';
      b.addEventListener('click', function () { if (!submitted) toggleMulti(letter); });
      box.appendChild(b);
    });
    els.qBody.appendChild(box);
    if (prev) {
      selected = String(prev.chosen || '');
      markMulti(selected, q.answer);
    }
  }
  function toggleMulti(letter) {
    var set = selected ? selected.split('') : [];
    var i = set.indexOf(letter);
    if (i >= 0) set.splice(i, 1); else { set.push(letter); set.sort(); }
    selected = set.join('');
    markMulti(selected, null);
  }
  function markMulti(chosen, answer) {
    var set = String(chosen || '').split('');
    Array.prototype.forEach.call(els.qBody.querySelectorAll('.q-option'), function (b) {
      b.classList.toggle('is-selected', set.indexOf(b.dataset.key) >= 0);
      b.classList.remove('is-right', 'is-wrong');
      if (answer) {
        if (String(answer).indexOf(b.dataset.key) >= 0) b.classList.add('is-right');
        else if (set.indexOf(b.dataset.key) >= 0) b.classList.add('is-wrong');
      }
    });
  }

  /* ---- 判断题 ---- */
  function renderJudge(q, prev) {
    var box = document.createElement('div');
    box.className = 'q-options';
    [['√', '正确'], ['×', '错误']].forEach(function (p) {
      var b = document.createElement('button');
      b.className = 'q-option';
      b.dataset.key = p[0];
      b.innerHTML = '<span class="opt-key">' + p[0] + '</span><span class="opt-text">' + p[1] + '</span>';
      b.addEventListener('click', function () { if (!submitted) selectJudge(p[0]); });
      box.appendChild(b);
    });
    els.qBody.appendChild(box);
    if (prev) {
      selected = String(prev.chosen || '');
      markJudge(selected, q.answer);
    }
  }
  function selectJudge(v) {
    selected = v;
    markJudge(v, null);
  }
  function markJudge(chosen, answer) {
    Array.prototype.forEach.call(els.qBody.querySelectorAll('.q-option'), function (b) {
      b.classList.toggle('is-selected', b.dataset.key === chosen);
      b.classList.remove('is-right', 'is-wrong');
      if (answer) {
        if (b.dataset.key === answer) b.classList.add('is-right');
        else if (b.dataset.key === chosen) b.classList.add('is-wrong');
      }
    });
  }

  function blankCount(q) {
    var m = String(q.stem || '').match(/_{2,}/g);
    var n = m ? m.length : 0;
    return n || (Array.isArray(q.answer) ? q.answer.length : 1);
  }

  function renderBlank(q, prev) {
    var n = blankCount(q);
    var vals = null;
    if (prev && Array.isArray(prev.chosen)) {
      vals = prev.chosen;
    } else if (prev && typeof prev.chosen === 'string' && prev.chosen) {
      if (n > 1) {
        var sp = prev.chosen.split(',');
        vals = sp.length === n ? sp : [prev.chosen];
      } else {
        vals = [prev.chosen];
      }
    }
    var box = document.createElement('div');
    box.className = 'q-blanks';
    for (var i = 0; i < n; i++) {
      var row = document.createElement('div');
      row.className = 'blank-row';
      row.innerHTML = '<span class="blank-no">第 ' + (i + 1) + ' 空</span>';
      var inp = document.createElement('input');
      inp.className = 'blank-input';
      inp.type = 'text';
      inp.autocomplete = 'off';
      inp.placeholder = '填这里';
      if (vals && vals[i] != null) inp.value = vals[i];
      if (prev) inp.readOnly = true;
      row.appendChild(inp);
      blankInputs.push(inp);
      box.appendChild(row);
    }
    els.qBody.appendChild(box);
  }

  function renderOpen(q, prev) {
    var box = document.createElement('textarea');
    box.className = 'q-notes';
    box.rows = 4;
    box.placeholder = '可以先在这里写自己的答案，再点「看答案」对照（不判分，自评）';
    if (prev && typeof prev.chosen === 'string') box.value = prev.chosen;
    if (prev) box.readOnly = true;
    els.qBody.appendChild(box);
  }

  function renderActions(q, prev, hasHistory) {
    els.qActions.innerHTML = '';
    var open = q.type === 'term' || q.type === 'short';
    if (!prev) {
      var b = document.createElement('button');
      b.className = 'btn primary';
      b.type = 'button';
      b.textContent = open ? '看答案 · 自评' : '提交答案';
      b.addEventListener('click', function () { open ? revealAndGrade(q) : submitCurrent(); });
      els.qActions.appendChild(b);
      if (hasHistory) {
        var c = document.createElement('button');
        c.className = 'btn';
        c.id = 'cancelRedoBtn';
        c.type = 'button';
        c.textContent = '取消重做';
        c.addEventListener('click', function () { cancelRedo(q); });
        els.qActions.appendChild(c);
      }
    } else {
      var r = document.createElement('button');
      r.className = 'btn';
      r.id = 'redoBtn';
      r.type = 'button';
      r.textContent = '重做本题';
      r.addEventListener('click', function () { startRedo(q); });
      els.qActions.appendChild(r);
      if (!sourceNeedsReview(q)) {
        var w = document.createElement('a');
        w.className = 'btn';
        w.href = sourceUrl(q);
        w.target = '_blank';
        w.rel = 'noopener';
        w.textContent = '看原文';
        els.qActions.appendChild(w);
      }
      var n = document.createElement('button');
      n.className = 'btn primary';
      n.type = 'button';
      n.textContent = idx + 1 < view.length ? '下一题 →' : '已是最后一题';
      n.disabled = idx + 1 >= view.length;
      n.addEventListener('click', function () { go(idx + 1); });
      els.qActions.appendChild(n);
    }
  }

  function sourceNeedsReview(q) {
    return q.source && q.source.verdict === 'x';
  }

  function sourceUrl(q) {
    var u = readerHref(q);
    if (checkMap[q.id]) {
      var st = { g: 'green', a: 'amber', r: 'red' }[checkMap[q.id].v];
      if (st) u += (u.indexOf('?') >= 0 ? '&' : '?') + 'check=' + st;
    }
    return u;
  }

  function readerHref(q) {
    if (typeof window.__READER_HREF__ === 'function') {
      var h = window.__READER_HREF__(bookId, q.page || 1, q.block, quoteOf(q), altOf(q));
      if (h) return h;
    }
    var u = 'reader.html?book=' + encodeURIComponent(bookId) + '&page=' + (q.page || 1);
    if (q.block != null) u += '&block=' + q.block;
    var qt = quoteOf(q);
    if (qt) u += '&quote=' + encodeURIComponent(qt);
    var al = altOf(q);
    if (al) u += '&alt=' + encodeURIComponent(al);
    return u;
  }

  // 逐字引文：复核时写进 source.quote，阅读器拿它决定落点页与高亮范围
  function quoteOf(q) {
    var s = q && q.source;
    var t = s && s.quote ? String(s.quote) : '';
    return t.length > 300 ? t.slice(0, 300) : t;
  }

  // 没有引文时的兜底：选择题用正确选项原文、填空题用答案词，判断题与主观题不兜
  function altOf(q) {
    if (!q) return '';
    var t = '';
    if (q.type === 'choice') {
      var i = 'ABCDEF'.indexOf(String(q.answer || ''));
      t = String((q.options || [])[i] || '').replace(/^[A-Fa-f][.、．]\s*/, '');
    } else if (q.type === 'blank') {
      var a = Array.isArray(q.answer) ? q.answer[0] : q.answer;
      t = String(a == null ? '' : a);
    }
    t = t.trim();
    if (t.length < 8) return '';
    return t.length > 160 ? t.slice(0, 160) : t;
  }

  /* ---------------- 出处核验：题干 ↔ 原文段（与离线脚本 _b_expected.py 同一套规则） ---------------- */
  function srcNorm(s) {
    return String(s == null ? '' : s)
      .replace(/\s+/g, '')
      .replace(/[，。、；：！？（）()「」“”‘’"'’,.;:!?\-—…]/g, '')
      .toLowerCase();
  }
  function srcBigrams(s) {
    var o = {};
    for (var i = 0; i + 1 < s.length; i++) o[s.substr(i, 2)] = 1;
    return o;
  }
  function srcLcs(a, b) {
    var max = Math.min(8, a.length);
    for (var L = max; L >= 4; L--) {
      for (var i = 0; i + L <= a.length; i++) {
        if (b.indexOf(a.substr(i, L)) >= 0) return L;
      }
    }
    return 0;
  }
  function blockWindow(blocks, b) {
    var s = '';
    for (var k = Math.max(0, b - 2); k <= Math.min(blocks.length - 1, b + 2); k++) s += blocks[k].text || '';
    return s;
  }
  function judgeSource(q, blocks, heads) {
    if (sourceNeedsReview(q)) return { v: 'r', r: 0 };
    var stem = srcNorm(q.stem || '');
    var b = q.block;
    if (!stem || typeof b !== 'number' || b < 0 || b >= blocks.length) return { v: 'r', r: 0 };
    var win = srcNorm(blockWindow(blocks, b));
    if (!win) return { v: 'r', r: 0 };
    var sg = srcBigrams(stem);
    var wg = srcBigrams(win);
    var hit = 0, total = 0, k;
    for (k in sg) { if (sg.hasOwnProperty(k)) { total++; if (wg[k]) hit++; } }
    var rw = total ? hit / total : 0;
    var term = stem.length >= 2 && (win.indexOf(stem) >= 0 || heads.indexOf(stem) >= 0);
    var l = srcLcs(stem, win);
    var v = (term || rw >= 0.30 || l >= 6) ? 'g' : (rw >= 0.15 || l >= 4) ? 'a' : 'r';
    return { v: v, r: Math.round(rw * 100) / 100 };
  }

  function verifySources() {
    if (!questions.length) return;
    var key = SRC_KEY + bookId;
    try {
      var cached = JSON.parse(sessionStorage.getItem(key) || 'null');
      if (cached && cached.v === 2 && cached.n === questions.length && cached.map) {
        checkMap = cached.map;
        checkState = 'done';
        applyChecks();
        return;
      }
    } catch (e) {}
    checkState = 'loading';
    renderSummary();
    api('/api/books/' + encodeURIComponent(bookId)).then(function (r) {
      if (!r.ok) throw new Error('no book');
      return r.json();
    }).then(function (j) {
      var blocks = (j.data && j.data.blocks) || [];
      if (!blocks.length) throw new Error('empty book');
      var heads = '';
      blocks.forEach(function (b) { if (b.type === 'heading') heads += b.text || ''; });
      heads = srcNorm(heads);
      var map = {};
      questions.forEach(function (q) { map[q.id] = judgeSource(q, blocks, heads); });
      checkMap = map;
      checkState = 'done';
      try {
        sessionStorage.setItem(key, JSON.stringify({ n: questions.length, v: 2, map: map }));
      } catch (e) {}
      applyChecks();
    }).catch(function () {
      checkState = 'failed';
      renderSummary();
      if (view.length) renderSourceBadge(view[idx]);
    });
  }

  function applyChecks() {
    renderSummary();
    if (onlySuspect) { rebuild(false); return; }
    if (view.length) renderSourceBadge(view[idx]);
  }

  function renderSummary() {
    if (!els.srcSummary) return;
    if (checkState === 'idle') { els.srcSummary.classList.add('hidden'); return; }
    els.srcSummary.classList.remove('hidden');
    if (checkState === 'loading') {
      els.srcSummary.innerHTML = '<span class="q-src-tip">出处核验中…</span>';
      return;
    }
    if (checkState === 'failed') {
      els.srcSummary.innerHTML = '<span class="q-src-tip">核验不可用：没找到这本书的正文，徽标只做跳转</span>';
      return;
    }
    var g = 0, a = 0, r = 0;
    questions.forEach(function (q) {
      var c = checkMap[q.id];
      if (!c) return;
      if (c.v === 'g') g++; else if (c.v === 'a') a++; else r++;
    });
    var html = '<span class="q-src-tip">出处核验：</span>' +
      '<span class="q-src-chip ok">已核 ' + g + '</span>' +
      '<span class="q-src-chip warn">弱 ' + a + '</span>';
    if (r) {
      html += '<button type="button" class="q-src-chip bad' + (onlySuspect ? ' is-active' : '') +
        '" id="srcSuspectBtn">可疑 ' + r + (onlySuspect ? '（取消筛选）' : '（点此只看可疑）') + '</button>';
    } else {
      html += '<span class="q-src-chip bad">可疑 0</span>';
    }
    els.srcSummary.innerHTML = html;
    var sb = document.getElementById('srcSuspectBtn');
    if (sb) sb.addEventListener('click', function () {
      if (checkState !== 'done') { toast('核验还没完成'); return; }
      onlySuspect = !onlySuspect;
      rebuild(true);
    });
  }

  /* 出处徽标：题干上方常驻；核验完按档位上色，答题前就能点去原文 */
  function renderSourceBadge(q) {
    var old = els.qCard.querySelector('.q-source-btn');
    if (old) old.parentNode.removeChild(old);
    var btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'q-source-btn';
    if (sourceNeedsReview(q)) {
      btn.textContent = '教材出处待核';
      btn.disabled = true;
      btn.title = '这道外部题源题尚未核定教材出处';
      els.qDiff.insertAdjacentElement('afterend', btn);
      return;
    }
    var hasPage = q.page != null && q.page !== '';
    var hasBlock = q.block != null && q.block !== '';
    if (!hasPage && !hasBlock) {
      btn.textContent = '出处 · 未标注';
      btn.disabled = true;
      btn.title = '这道题没有记录页码/段号';
      els.qDiff.insertAdjacentElement('afterend', btn);
      return;
    }
    var parts = [];
    if (hasPage) parts.push('第 ' + q.page + ' 页');
    if (hasBlock) parts.push('段 ' + q.block);
    var loc = parts.join(' · ');
    var ck = checkMap[q.id];
    var prefix = '出处 · ';
    if (ck) {
      if (ck.v === 'g') { prefix = '出处已核 · '; btn.classList.add('is-green'); }
      else if (ck.v === 'a') { prefix = '弱匹配 · '; btn.classList.add('is-amber'); }
      else { prefix = '出处可疑 · '; btn.classList.add('is-red'); }
      btn.title = '题干与该段关键词重合 ' + Math.round((ck.r || 0) * 100) + '%' +
        (ck.v === 'g' ? '（对得上）' : ck.v === 'a' ? '（大致对上）' : '（对不上，可能页码或段号偏移）');
    } else {
      btn.classList.add('is-pending');
      btn.title = checkState === 'loading' ? '出处核验中…' :
        (checkState === 'failed' ? '核验不可用，点开看原文' : '跳到原文出处');
    }
    btn.textContent = prefix + loc;
    btn.addEventListener('click', function () {
      window.open(sourceUrl(q), '_blank', 'noopener');
    });
    els.qDiff.insertAdjacentElement('afterend', btn);
  }

  function submitCurrent() {
    var q = view[idx];
    if (!q || submitted) return;
    if (q.type === 'choice') {
      if (!selected) { toast('先选一个选项'); return; }
      var ok = selected === q.answer;
      finish(q, ok, selected);
    } else if (q.type === 'multi') {
      if (!selected) { toast('至少选一个选项'); return; }
      var want = String(q.answer || '').split('').sort().join('');
      var got = selected.split('').sort().join('');
      finish(q, got === want, selected);
    } else if (q.type === 'judge') {
      if (!selected) { toast('先选「正确」或「错误」'); return; }
      finish(q, selected === q.answer, selected);
    } else if (q.type === 'blank') {
      var answers = Array.isArray(q.answer) ? q.answer : [q.answer];
      var chosen = blankInputs.map(function (i) { return i.value; });
      var allOk = answers.every(function (a, i) {
        var ua = norm(chosen[i]);
        var aa = norm(a);
        return !!ua && (ua === aa || (aa.length >= 2 && ua.indexOf(aa) >= 0));
      });
      finish(q, allOk, chosen);
    }
  }

  function revealAndGrade(q) {
    var notes = els.qBody.querySelector('.q-notes');
    var chosen = notes ? notes.value : '';
    els.qFeedback.classList.remove('hidden');
    els.qFeedback.innerHTML = '<div class="fb-title">参考答案</div><div class="fb-answer">' + esc(answerText(q)) + '</div>' +
      '<div class="fb-explain"><b>解析：</b>' + esc(q.explain || '') + '</div>' +
      '<div class="fb-grade"><span>对照一下，你答对了吗？</span>' +
      '<button class="btn" data-grade="1">答对了</button><button class="btn" data-grade="0">没答对</button></div>';
    els.qFeedback.querySelectorAll('[data-grade]').forEach(function (btn) {
      btn.addEventListener('click', function () {
        finish(q, btn.dataset.grade === '1', chosen);
      });
    });
    els.qActions.innerHTML = '';
  }

  function finish(q, ok, chosen) {
    submitted = true;
    delete redoSet[q.id];
    answerMap[q.id] = { correct: !!ok, chosen: chosen, at: Date.now() };
    api('/api/practice', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ bookId: bookId, questionId: q.id, type: q.type, correct: !!ok, chosen: chosen })
    }).catch(function () {});
    if (q.type === 'choice' && ok !== undefined) markChoice(String(chosen || ''), q.answer);
    else if (q.type === 'multi' && ok !== undefined) markMulti(String(chosen || ''), q.answer);
    else if (q.type === 'judge' && ok !== undefined) markJudge(String(chosen || ''), q.answer);
    else if (q.type === 'blank') blankInputs.forEach(function (inp) { inp.readOnly = true; });
    else {
      var notes = els.qBody.querySelector('.q-notes');
      if (notes) notes.readOnly = true;
    }
    showFeedback(q, !!ok, chosen);
    renderActions(q, answerMap[q.id], true);
    renderWrong();
    updateStats();
  }

  function answerText(q) {
    if (q.type === 'choice') {
      var i = 'ABCDEF'.indexOf(String(q.answer || ''));
      var opt = (q.options || [])[i] || '';
      return String(q.answer) + '. ' + String(opt).replace(/^[A-Fa-f][.、．]\s*/, '');
    }
    if (q.type === 'multi') {
      return String(q.answer || '').split('').map(function (c) {
        var j = 'ABCDEF'.indexOf(c);
        var opt = (q.options || [])[j] || '';
        return c + '. ' + String(opt).replace(/^[A-Fa-f][.、．]\s*/, '');
      }).join('　');
    }
    if (q.type === 'judge') return q.answer === '√' ? '√（正确）' : '×（错误）';
    if (q.type === 'blank') return (Array.isArray(q.answer) ? q.answer : [q.answer]).map(function (a, i) { return '第' + (i + 1) + '空：' + a; }).join('　');
    return q.answer || '';
  }

  function showFeedback(q, ok, chosen) {
    var head = ok ? '✓ 答对了' : '✗ 答错了';
    var chosenLine = '';
    if (q.type === 'choice' && chosen) {
      chosenLine = '<div class="fb-chosen">你的选择：' + esc(chosen) + '</div>';
    } else if (q.type === 'multi' && chosen) {
      chosenLine = '<div class="fb-chosen">你的选择：' + esc(String(chosen).split('').join('、')) + '</div>';
    } else if (q.type === 'judge' && chosen) {
      chosenLine = '<div class="fb-chosen">你的判断：' + (chosen === '√' ? '正确' : '错误') + '</div>';
    }
    els.qFeedback.classList.remove('hidden');
    els.qFeedback.innerHTML = '<div class="fb-line ' + (ok ? 'ok' : 'bad') + '">' + head + '</div>' +
      chosenLine +
      '<div class="fb-answer"><b>答案：</b>' + esc(answerText(q)) + '</div>' +
      '<div class="fb-explain"><b>解析：</b>' + esc(q.explain || '') + '</div>';
  }

  function updateStats() {
    var done = view.filter(function (q) { return answerMap[q.id] && !redoSet[q.id]; }).length;
    var pct = view.length ? Math.round((done / view.length) * 100) : 0;
    els.qBarFill.style.width = pct + '%';
    var right = view.filter(function (q) { return (answerMap[q.id] || {}).correct && !redoSet[q.id]; }).length;
    els.qMeta.textContent = '本组 ' + view.length + ' 题 · 已做 ' + done + ' · 正确 ' + right + (done ? '（' + Math.round((right / done) * 100) + '%）' : '');
    els.prevBtn.disabled = idx <= 0;
    els.nextBtn.disabled = idx >= view.length - 1;
  }

  function renderWrong() {
    var wrong = questions.filter(function (q) { return answerMap[q.id] && !answerMap[q.id].correct; });
    els.wrongCount.textContent = String(wrong.length);
    var noWrong = !wrong.length;
    if (els.redoWrongBtn) {
      els.redoWrongBtn.disabled = noWrong;
      els.redoWrongBtn.title = noWrong ? '暂无错题可重做' : '把当前书全部错题单独拿出来空白重做';
    }
    if (els.exportMdBtn) {
      els.exportMdBtn.disabled = noWrong;
      els.exportMdBtn.title = noWrong ? '暂无错题可导出' : '导出当前书全部错题为 Markdown 文件';
    }
    if (els.exportPdfBtn) {
      els.exportPdfBtn.disabled = noWrong;
      els.exportPdfBtn.title = noWrong ? '暂无错题可导出' : '用打印排版另存当前书全部错题为 PDF';
    }
    if (noWrong) {
      els.wrongList.innerHTML = '<div class="wp-empty">还没有错题。做错的题会自动进来。</div>';
      return;
    }
    els.wrongList.innerHTML = wrong.map(function (q) {
      var chTitle = '';
      chapters.forEach(function (c) { if (c.id === q.chapter) chTitle = c.title; });
      return '<div class="wp-item" data-qid="' + esc(q.id) + '">' +
        '<span class="wp-type">' + esc(TYPE_NAME[q.type] || q.type) + '</span>' +
        '<span class="wp-stem">' + esc(String(q.stem).slice(0, 46)) + '</span>' +
        '<span class="wp-ch">' + esc(chTitle) + '</span></div>';
    }).join('');
    els.wrongList.querySelectorAll('[data-qid]').forEach(function (el) {
      el.addEventListener('click', function () {
        var qid = el.dataset.qid;
        var target = view.findIndex(function (q) { return q.id === qid; });
        if (target < 0) {
          els.chapterSel.value = '';
          els.typeSel.value = '';
          els.modeSel.value = 'all';
          rebuild(false);
          target = view.findIndex(function (q) { return q.id === qid; });
        }
        if (target >= 0) { idx = target; els.wrongPanel.classList.add('hidden'); render(); }
      });
    });
  }

  /* ---------------- 错题本导出（Markdown / PDF） ---------------- */
  var activePrintCleanup = null;

  function pad2(n) {
    return n < 10 ? '0' + n : String(n);
  }

  function formatDate(d) {
    var dt = (d instanceof Date && !isNaN(d.getTime())) ? d : new Date();
    return dt.getFullYear() + '-' + pad2(dt.getMonth() + 1) + '-' + pad2(dt.getDate());
  }

  function bookDisplayTitle(b) {
    var title = (b && (b.bookTitle || b.bookId)) || bookId || '未命名书目';
    var author = b && b.author ? String(b.author).trim() : '';
    return author ? (title + '（' + author + '）') : title;
  }

  function sanitizeFilename(name) {
    var s = String(name == null ? '' : name)
      .trim()
      .replace(/[\\/:*?"<>|\u0000-\u001f]/g, '_')
      .replace(/^[. ]+|[. ]+$/g, '')
      .slice(0, 80)
      .replace(/[. ]+$/g, '');
    return s || '未命名书目';
  }

  function buildExportFilename(b, ext, d) {
    var safeTitle = sanitizeFilename(bookDisplayTitle(b));
    var base = '《' + safeTitle + '》-错题本-' + formatDate(d);
    return ext ? (base + '.' + String(ext).replace(/^\./, '')) : base;
  }

  function collectWrongGroups(qs, chs, ansMap) {
    var buckets = [];
    var byId = Object.create(null);
    (chs || []).forEach(function (c) {
      if (!c || c.id == null || c.id === '') return;
      var id = String(c.id);
      if (Object.prototype.hasOwnProperty.call(byId, id)) return;
      var bucket = { id: id, title: c.title || id, items: [] };
      byId[id] = bucket;
      buckets.push(bucket);
    });
    var ungrouped = { id: '', title: '未分章', items: [] };
    var byType = {};
    var total = 0;
    (qs || []).forEach(function (q) {
      var rec = ansMap && ansMap[q.id];
      if (!rec || rec.correct) return;
      total++;
      byType[q.type] = (byType[q.type] || 0) + 1;
      var key = q.chapter == null ? '' : String(q.chapter);
      var target = (key && Object.prototype.hasOwnProperty.call(byId, key)) ? byId[key] : ungrouped;
      target.items.push({ q: q, rec: rec });
    });
    var groups = buckets.filter(function (g) { return g.items.length > 0; });
    if (ungrouped.items.length) groups.push(ungrouped);
    return { total: total, byType: byType, groups: groups };
  }

  function formatTypeSummary(byType) {
    var parts = [];
    var seen = Object.create(null);
    TYPE_ORDER.forEach(function (t) {
      if (byType && byType[t]) {
        parts.push((TYPE_NAME[t] || t) + ' ' + byType[t]);
        seen[t] = 1;
      }
    });
    Object.keys(byType || {}).forEach(function (t) {
      if (!seen[t] && byType[t]) parts.push((TYPE_NAME[t] || t) + ' ' + byType[t]);
    });
    return parts.join(' · ');
  }

  function formatChosen(q, rec) {
    var chosen = rec ? rec.chosen : '';
    if (q.type === 'choice') {
      var c = String(chosen == null ? '' : chosen).trim();
      return c || '未填写';
    }
    if (q.type === 'multi') {
      var m = String(chosen == null ? '' : chosen).trim();
      return m ? m.split('').join('、') : '未填写';
    }
    if (q.type === 'judge') {
      if (chosen === '√') return '√（正确）';
      if (chosen === '×') return '×（错误）';
      return '未填写';
    }
    if (q.type === 'blank') {
      var n = blankCount(q);
      var parts = null;
      if (Array.isArray(chosen)) {
        parts = chosen;
      } else if (chosen != null) {
        var raw = String(chosen);
        if (!raw.trim()) return '未填写';
        if (n > 1) {
          var sp = raw.split(',');
          if (sp.length === n) parts = sp;
        }
        if (!parts) return raw;
      }
      if (!parts || !parts.length) return '未填写';
      var any = parts.some(function (v) { return String(v == null ? '' : v).trim() !== ''; });
      if (!any) return '未填写';
      return parts.map(function (v, i) {
        var s = String(v == null ? '' : v).trim();
        return '第' + (i + 1) + '空：' + (s || '（未填）');
      }).join('　');
    }
    var txt = String(chosen == null ? '' : chosen).trim();
    return txt || '未填写';
  }

  function formatSource(q) {
    if (sourceNeedsReview(q)) return { label: '教材出处待核', quote: '' };
    var pageNum = Number(q.page);
    var hasPage = q.page != null && q.page !== '' && (!isNaN(pageNum) ? pageNum > 0 : String(q.page).trim() !== '0');
    var blockNum = Number(q.block);
    var hasBlock = q.block != null && q.block !== '' && (!isNaN(blockNum) ? (hasPage ? blockNum >= 0 : blockNum > 0) : true);
    var parts = [];
    if (hasPage) parts.push('第 ' + q.page + ' 页');
    if (hasBlock) parts.push('段 ' + q.block);
    var label = parts.length ? parts.join(' · ') : '未标注';
    var rawQuote = q.source && q.source.quote ? String(q.source.quote).trim() : '';
    var quote = rawQuote.length > 260 ? (rawQuote.slice(0, 260) + '…') : rawQuote;
    return { label: label, quote: quote };
  }

  function formatOptionsList(q) {
    if (q.type === 'choice' || q.type === 'multi') {
      return (q.options || []).map(function (opt, i) {
        return {
          prefix: ('ABCDEF'[i] || String(i + 1)) + '.',
          text: String(opt).replace(/^[A-Fa-f][.、．]\s*/, '')
        };
      });
    }
    if (q.type === 'judge') {
      return [{ prefix: '√', text: '正确' }, { prefix: '×', text: '错误' }];
    }
    return [];
  }

  function mdSafeStem(q) {
    var s = String(q.stem || '');
    if (q.type === 'blank') {
      s = s.replace(/_{2,}/g, function (m) {
        return new Array(m.length + 1).join('＿');
      });
    }
    return s;
  }

  function mdQuoteItem(label, text) {
    return String(text == null ? '' : text)
      .replace(/\r\n/g, '\n')
      .split('\n')
      .map(function (line, i) {
        if (i === 0) return '> - ' + label + '：' + line;
        return line ? ('>   ' + line) : '>';
      })
      .join('\n');
  }

  function mdIndentLines(text) {
    return String(text == null ? '' : text)
      .replace(/\r\n/g, '\n')
      .split('\n')
      .map(function (line, i) { return i === 0 ? line : (line ? '  ' + line : ''); })
      .join('\n');
  }

  function buildWrongMarkdown(b, qs, chs, ansMap, now) {
    var data = collectWrongGroups(qs, chs, ansMap);
    var typeSummary = formatTypeSummary(data.byType);
    var lines = [
      '# 《' + bookDisplayTitle(b) + '》错题本',
      '',
      '- 导出日期：' + formatDate(now),
      '- 错题数量：共 ' + data.total + ' 题' + (typeSummary ? '（' + typeSummary + '）' : ''),
      ''
    ];
    var no = 0;
    data.groups.forEach(function (g) {
      lines.push('## ' + g.title + '（' + g.items.length + ' 题）');
      lines.push('');
      g.items.forEach(function (item) {
        no++;
        var q = item.q;
        var head = '### ' + no + '. [' + (TYPE_NAME[q.type] || q.type) + ']';
        if (q.section) head += ' ' + q.section;
        if (q.difficulty) head += ' · 难度 ' + q.difficulty;
        lines.push(head);
        lines.push('');
        lines.push(mdSafeStem(q));
        var opts = formatOptionsList(q);
        if (opts.length) {
          lines.push('');
          opts.forEach(function (o) {
            lines.push('- ' + o.prefix + ' ' + mdIndentLines(o.text));
          });
        }
        lines.push('');
        lines.push(mdQuoteItem('你的作答', formatChosen(q, item.rec)));
        lines.push(mdQuoteItem('参考答案', answerText(q)));
        if (q.explain) lines.push(mdQuoteItem('解析', q.explain));
        var src = formatSource(q);
        lines.push(mdQuoteItem('教材出处', src.label));
        if (src.quote) lines.push(mdQuoteItem('原文依据', src.quote));
        lines.push('');
      });
    });
    return lines.join('\n');
  }

  function buildWrongPrintHtml(b, qs, chs, ansMap, now) {
    var data = collectWrongGroups(qs, chs, ansMap);
    var typeSummary = formatTypeSummary(data.byType);
    var out = [
      '<header class="wp-print-header">',
      '  <h1 class="wp-print-title">《' + esc(bookDisplayTitle(b)) + '》错题本</h1>',
      '  <div class="wp-print-meta">',
      '    <span>导出日期：' + esc(formatDate(now)) + '</span>',
      '    <span>共 ' + data.total + ' 题' + (typeSummary ? '（' + esc(typeSummary) + '）' : '') + '</span>',
      '  </div>',
      '</header>'
    ];
    var no = 0;
    data.groups.forEach(function (g) {
      out.push('<section class="wp-print-chapter">');
      out.push('  <h2 class="wp-print-chapter-title">' + esc(g.title) + '（' + g.items.length + ' 题）</h2>');
      g.items.forEach(function (item) {
        no++;
        var q = item.q;
        var opts = formatOptionsList(q);
        var src = formatSource(q);
        out.push('  <article class="wp-print-q">');
        out.push('    <div class="wp-print-q-meta">' +
          '<span class="wp-print-no">#' + no + '</span>' +
          '<span class="wp-print-type">' + esc(TYPE_NAME[q.type] || q.type) + '</span>' +
          (q.section ? '<span class="wp-print-sec">' + esc(q.section) + '</span>' : '') +
          (q.difficulty ? '<span class="wp-print-diff">难度 ' + esc(q.difficulty) + '</span>' : '') +
          '</div>');
        out.push('    <div class="wp-print-stem">' + esc(q.stem || '') + '</div>');
        if (opts.length) {
          out.push('    <ul class="wp-print-opts">');
          opts.forEach(function (o) {
            out.push('      <li><strong>' + esc(o.prefix) + '</strong> ' + esc(o.text) + '</li>');
          });
          out.push('    </ul>');
        }
        out.push('    <div class="wp-print-detail">');
        out.push('      <div class="wp-print-row wp-print-chosen"><strong>你的作答：</strong>' + esc(formatChosen(q, item.rec)) + '</div>');
        out.push('      <div class="wp-print-row wp-print-answer"><strong>参考答案：</strong>' + esc(answerText(q)) + '</div>');
        if (q.explain) {
          out.push('      <div class="wp-print-row wp-print-explain"><strong>解析：</strong>' + esc(q.explain) + '</div>');
        }
        out.push('      <div class="wp-print-source"><strong>教材出处：</strong>' + esc(src.label) + '</div>');
        if (src.quote) {
          out.push('      <blockquote class="wp-print-quote">原文依据：' + esc(src.quote) + '</blockquote>');
        }
        out.push('    </div>');
        out.push('  </article>');
      });
      out.push('</section>');
    });
    return out.join('\n');
  }

  function exportWrongMarkdown() {
    var data = collectWrongGroups(questions, chapters, answerMap);
    if (!data.total) { toast('还没有错题可导出'); return; }
    var now = new Date();
    var md = buildWrongMarkdown(bank, questions, chapters, answerMap, now);
    var filename = buildExportFilename(bank, 'md', now);
    var blob = new Blob([md], { type: 'text/markdown;charset=utf-8' });
    var url = URL.createObjectURL(blob);
    var a = document.createElement('a');
    a.href = url;
    a.download = filename;
    a.style.display = 'none';
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    setTimeout(function () { URL.revokeObjectURL(url); }, 1000);
    toast('已导出 Markdown 错题本（' + data.total + ' 题）');
  }

  function exportWrongPdf() {
    var data = collectWrongGroups(questions, chapters, answerMap);
    if (!data.total) { toast('还没有错题可导出'); return; }
    if (!els.wrongPrintSheet) { toast('页面缺少打印区域'); return; }
    if (activePrintCleanup) activePrintCleanup();
    var now = new Date();
    var prevTitle = document.title;
    var cleaned = false;
    function cleanup() {
      if (cleaned) return;
      cleaned = true;
      window.removeEventListener('afterprint', cleanup);
      document.title = prevTitle;
      document.documentElement.classList.remove('is-printing-wrong');
      document.body.classList.remove('is-printing-wrong');
      els.wrongPrintSheet.innerHTML = '';
      els.wrongPrintSheet.setAttribute('aria-hidden', 'true');
      if (activePrintCleanup === cleanup) activePrintCleanup = null;
    }
    activePrintCleanup = cleanup;
    els.wrongPrintSheet.innerHTML = buildWrongPrintHtml(bank, questions, chapters, answerMap, now);
    els.wrongPrintSheet.setAttribute('aria-hidden', 'false');
    document.title = buildExportFilename(bank, '', now);
    document.documentElement.classList.add('is-printing-wrong');
    document.body.classList.add('is-printing-wrong');
    window.addEventListener('afterprint', cleanup);
    try {
      window.print();
    } catch (e) {
      cleanup();
      toast('无法打开打印窗口');
    }
  }

  window.__WRONG_EXPORT__ = {
    sanitizeFilename: sanitizeFilename,
    formatDate: formatDate,
    buildExportFilename: buildExportFilename,
    collectWrongGroups: collectWrongGroups,
    formatChosen: formatChosen,
    formatSource: formatSource,
    buildWrongMarkdown: buildWrongMarkdown,
    buildWrongPrintHtml: buildWrongPrintHtml
  };

  load();
})();
