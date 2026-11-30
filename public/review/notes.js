/* 筑学 · 复习笔记分页 / 书签 / 书签夹
   纯前端，无依赖，file:// 与 http:// 都能用；数据存 localStorage，按笔记 slug 隔离。
   ------------------------------------------------------------------ */
(function () {
  "use strict";

  var body = document.body;
  if (!body || !body.classList.contains("review-paged")) return;

  var slug = body.getAttribute("data-note-slug") || location.pathname;
  var sheets = Array.prototype.slice.call(document.querySelectorAll(".rev-sheet"));
  if (!sheets.length) return;

  var POS_KEY = "zhuxue-review:pos:" + slug;
  var BM_KEY = "zhuxue-review:bm:" + slug;

  var els = {
    cur: document.getElementById("rev-cur"),
    total: document.getElementById("rev-total"),
    title: document.getElementById("rev-title"),
    bmBtn: document.getElementById("rev-bm-btn"),
    bmCount: document.getElementById("rev-bm-count"),
    bmList: document.getElementById("rev-bm-list"),
    allBtn: document.getElementById("rev-all-btn"),
    outline: document.getElementById("rev-outline"),
    bookmarks: document.getElementById("rev-bookmarks"),
    backdrop: document.getElementById("rev-backdrop")
  };
  if (!els.cur || !els.bmList) return;

  document.documentElement.classList.add("rev-js");
  if ("scrollRestoration" in history) {
    try { history.scrollRestoration = "manual"; } catch (e) {}
  }

  var TOP_OFFSET = 16;   // 视口顶端到内容的安全距离，启动后按工具栏高度校正
  var state = { page: 1, all: false };
  var suppressHash = false;
  var scrollTimer = 0;

  /* ---------------- 存储 ---------------- */
  function read(key, fallback) {
    try {
      var raw = localStorage.getItem(key);
      return raw ? JSON.parse(raw) : fallback;
    } catch (e) {
      return fallback;
    }
  }
  function write(key, value) {
    try {
      localStorage.setItem(key, JSON.stringify(value));
    } catch (e) {
      /* 隐私模式或被禁用时静默失败，阅读不受影响 */
    }
  }

  var bookmarks = read(BM_KEY, []);
  if (!Array.isArray(bookmarks)) bookmarks = [];
  bookmarks = bookmarks.filter(function (b) {
    return b && typeof b.page === "number" && b.page >= 1 && b.page <= sheets.length;
  });

  /* ---------------- 页标题 ---------------- */
  function chapterTitle(i) {
    for (var k = i; k >= 1; k--) {
      var h = sheets[k - 1].querySelector("h2");
      if (h) return h.textContent.replace(/\s+/g, " ").trim();
    }
    return "";
  }

  function pageLabel(i) {
    var own = sheets[i - 1].querySelector("h2");
    return chapterTitle(i) + (own ? "" : " · 续");
  }

  /* ---------------- 位置 ---------------- */
  function sheetTop(i) {
    return sheets[i - 1].getBoundingClientRect().top + window.scrollY;
  }

  function currentSpot() {
    var page = state.all ? pageFromScroll() : state.page;
    var sheet = sheets[page - 1];
    if (!sheet) return { page: page, anchor: "", label: "", ratio: 0 };
    var heads = sheet.querySelectorAll("h2, h3");
    var anchor = "";
    var label = pageLabel(page);
    for (var i = 0; i < heads.length; i++) {
      if (heads[i].getBoundingClientRect().top <= TOP_OFFSET + 70) {
        anchor = heads[i].id;
        label = heads[i].textContent.replace(/\s+/g, " ").trim();
      }
    }
    if (!anchor && heads.length) {
      anchor = heads[0].id;
      label = heads[0].textContent.replace(/\s+/g, " ").trim();
    }
    var rect = sheet.getBoundingClientRect();
    var ratio = (TOP_OFFSET + 50 - rect.top) / Math.max(1, rect.height);
    return { page: page, anchor: anchor, label: label, ratio: Math.max(0, Math.min(1, ratio)) };
  }

  function pageFromScroll() {
    var y = window.scrollY + TOP_OFFSET + 90;
    for (var i = sheets.length - 1; i >= 0; i--) {
      if (sheets[i].getBoundingClientRect().top + window.scrollY <= y) return i + 1;
    }
    return 1;
  }

  function savePos() {
    var spot = currentSpot();
    write(POS_KEY, { page: state.page, ratio: spot.ratio, ts: Date.now() });
  }

  /* ---------------- 翻页 ---------------- */
  function setHash(hash) {
    if (location.hash === "#" + hash) return;
    suppressHash = true;
    try {
      history.replaceState(null, "", "#" + hash);
    } catch (e) {
      location.hash = hash;
    }
    setTimeout(function () {
      suppressHash = false;
    }, 0);
  }

  function goto(n, opts) {
    opts = opts || {};
    n = Math.max(1, Math.min(sheets.length, n));
    if (state.all && opts.keepAll !== true) {
      state.all = false;
      body.classList.remove("rev-all");
      els.allBtn.setAttribute("aria-pressed", "false");
      els.allBtn.textContent = "全文";
    }
    state.page = n;
    sheets.forEach(function (s, i) {
      s.classList.toggle("is-current", i === n - 1);
    });
    els.cur.textContent = n;
    els.total.textContent = sheets.length;
    els.title.textContent = pageLabel(n);
    els.title.setAttribute("title", pageLabel(n));
    if (opts.scroll !== false) {
      var y = sheetTop(n) - TOP_OFFSET;
      window.scrollTo({ top: Math.max(0, y), behavior: opts.smooth ? "smooth" : "auto" });
    }
    if (!state.all) setHash("p" + n);
    savePos();
    syncBmBtn();
  }

  /* 全文模式下滚动时只更新页码与节名，不重排、不写 hash */
  function syncCounter(n) {
    if (n === state.page) return;
    state.page = n;
    els.cur.textContent = n;
    els.title.textContent = pageLabel(n);
    els.title.setAttribute("title", pageLabel(n));
    syncBmBtn();
  }

  function toggleAll() {
    if (!state.all) {
      // 分页 → 全文：保持当前视野
      var y = window.scrollY;
      state.all = true;
      body.classList.add("rev-all");
      els.allBtn.setAttribute("aria-pressed", "true");
      els.allBtn.textContent = "分页";
      setHash("all");
      window.scrollTo(0, y);
      return;
    }
    // 全文 → 分页：先趁所有页还可见时算出当前页，再收起来
    var n = pageFromScroll();
    state.all = false;
    body.classList.remove("rev-all");
    els.allBtn.setAttribute("aria-pressed", "false");
    els.allBtn.textContent = "全文";
    goto(n, { scroll: false });
    window.scrollTo(0, Math.max(0, sheetTop(n) - TOP_OFFSET));
  }

  /* ---------------- 书签 ---------------- */
  function persist() {
    write(BM_KEY, bookmarks);
  }

  function byId(id) {
    for (var i = 0; i < bookmarks.length; i++) {
      if (bookmarks[i].id === id) return bookmarks[i];
    }
    return null;
  }

  function sameSpot(b, spot) {
    return b.page === spot.page && (b.anchor || "") === (spot.anchor || "");
  }

  function addBookmark() {
    var spot = currentSpot();
    var exist = null;
    for (var i = 0; i < bookmarks.length; i++) {
      if (sameSpot(bookmarks[i], spot)) exist = bookmarks[i];
    }
    if (exist) {
      removeBookmark(exist.id, true);
      return;
    }
    bookmarks.push({
      id: "b" + Date.now().toString(36) + Math.random().toString(36).slice(2, 6),
      page: spot.page,
      anchor: spot.anchor,
      label: spot.label,
      ratio: spot.ratio,
      ts: Date.now()
    });
    bookmarks.sort(function (a, b) {
      return a.page - b.page || (a.ratio || 0) - (b.ratio || 0);
    });
    persist();
    renderBm();
    syncBmBtn();
    toast("已加书签：第 " + spot.page + " 页 · " + spot.label);
  }

  function removeBookmark(id, quiet) {
    var n = bookmarks.length;
    bookmarks = bookmarks.filter(function (b) {
      return b.id !== id;
    });
    if (bookmarks.length === n) return;
    persist();
    renderBm();
    syncBmBtn();
    if (!quiet) toast("已删除书签");
  }

  function jumpTo(b) {
    if (!b) return;
    closeDrawers();
    goto(b.page, { scroll: false });
    requestAnimationFrame(function () {
      var rect = sheets[b.page - 1].getBoundingClientRect();
      var y = rect.top + window.scrollY + (b.ratio || 0) * rect.height - TOP_OFFSET - 40;
      window.scrollTo(0, Math.max(0, y));
    });
  }

  function fmt(ts) {
    var d = new Date(ts);
    if (isNaN(d.getTime())) return "";
    var p = function (n) {
      return n < 10 ? "0" + n : "" + n;
    };
    return d.getMonth() + 1 + "-" + p(d.getDate()) + " " + p(d.getHours()) + ":" + p(d.getMinutes());
  }

  function syncBmBtn() {
    var spot = currentSpot();
    var hit = false;
    for (var i = 0; i < bookmarks.length; i++) {
      if (sameSpot(bookmarks[i], spot)) hit = true;
    }
    els.bmBtn.textContent = hit ? "★ 已书签" : "☆ 书签";
    els.bmBtn.classList.toggle("is-on", hit);
    els.bmBtn.setAttribute("aria-pressed", hit ? "true" : "false");
    els.bmCount.textContent = bookmarks.length;
  }

  function renderBm() {
    var list = els.bmList;
    list.textContent = "";
    if (!bookmarks.length) {
      var empty = document.createElement("li");
      empty.className = "rev-bm-empty";
      empty.textContent = "书签夹是空的。翻到想记住的页，点顶部「☆ 书签」；同一页同一节再点一次即取消。";
      list.appendChild(empty);
      els.bmCount.textContent = "0";
      return;
    }
    bookmarks.forEach(function (b) {
      var li = document.createElement("li");
      li.className = "rev-bm-item";

      var jump = document.createElement("button");
      jump.type = "button";
      jump.className = "rev-bm-jump";
      jump.setAttribute("data-act", "bm-jump");
      jump.setAttribute("data-id", b.id);

      var page = document.createElement("span");
      page.className = "rev-bm-page";
      page.textContent = "第 " + b.page + " 页";

      var label = document.createElement("span");
      label.className = "rev-bm-label";
      label.textContent = b.label || chapterTitle(b.page);

      jump.appendChild(page);
      jump.appendChild(label);

      var meta = document.createElement("span");
      meta.className = "rev-bm-time";
      meta.textContent = fmt(b.ts);

      var del = document.createElement("button");
      del.type = "button";
      del.className = "rev-bm-del";
      del.setAttribute("data-act", "bm-del");
      del.setAttribute("data-id", b.id);
      del.setAttribute("aria-label", "删除这条书签");
      del.textContent = "删除";

      li.appendChild(jump);
      li.appendChild(meta);
      li.appendChild(del);
      list.appendChild(li);
    });
    els.bmCount.textContent = String(bookmarks.length);
  }

  /* ---------------- 抽屉 ---------------- */
  function openDrawer(el) {
    if (!el) return;
    closeDrawers();
    el.classList.add("is-open");
    el.setAttribute("aria-hidden", "false");
    els.backdrop.hidden = false;
    body.classList.add("rev-drawer-open");
    var focusable = el.querySelector("button, a");
    if (focusable) focusable.focus();
  }

  function closeDrawers() {
    [els.outline, els.bookmarks].forEach(function (el) {
      if (!el) return;
      el.classList.remove("is-open");
      el.setAttribute("aria-hidden", "true");
    });
    if (els.backdrop) els.backdrop.hidden = true;
    body.classList.remove("rev-drawer-open");
  }

  /* ---------------- 提示 ---------------- */
  function toast(text) {
    var el = document.createElement("div");
    el.className = "rev-toast";
    el.setAttribute("role", "status");
    el.textContent = text;
    document.body.appendChild(el);
    requestAnimationFrame(function () {
      el.classList.add("is-on");
    });
    setTimeout(function () {
      el.classList.remove("is-on");
      setTimeout(function () {
        if (el.parentNode) el.parentNode.removeChild(el);
      }, 260);
    }, 1900);
  }

  /* ---------------- 路由 ---------------- */
  function jumpToAnchor(id) {
    var el = document.getElementById(id);
    if (!el) return false;
    var sheet = el.closest ? el.closest(".rev-sheet") : null;
    var idx = sheet ? sheets.indexOf(sheet) + 1 : 0;
    if (idx) goto(idx, { scroll: false });
    requestAnimationFrame(function () {
      var y = el.getBoundingClientRect().top + window.scrollY - TOP_OFFSET - 8;
      window.scrollTo(0, Math.max(0, y));
    });
    return true;
  }

  function routeHash() {
    var raw = location.hash.replace(/^#/, "");
    if (!raw) return false;
    var h = decodeURIComponent(raw);
    if (h === "all") {
      if (!state.all) toggleAll();
      return true;
    }
    var m = /^(?:p|page-)(\d+)$/.exec(h);
    if (m) {
      goto(parseInt(m[1], 10), { scroll: true });
      return true;
    }
    return jumpToAnchor(h);
  }

  /* ---------------- 事件 ---------------- */
  document.addEventListener("click", function (ev) {
    var t = ev.target.closest ? ev.target.closest("[data-act], [data-close], a[data-anchor]") : null;
    if (!t) return;

    if (t.hasAttribute("data-close")) {
      closeDrawers();
      return;
    }

    if (t.hasAttribute("data-anchor")) {
      ev.preventDefault();
      closeDrawers();
      jumpToAnchor(t.getAttribute("data-anchor"));
      return;
    }

    var act = t.getAttribute("data-act");
    if (act === "prev") goto(state.page - 1, { smooth: true });
    else if (act === "next") goto(state.page + 1, { smooth: true });
    else if (act === "bm") addBookmark();
    else if (act === "bm-list") openDrawer(els.bookmarks);
    else if (act === "outline") openDrawer(els.outline);
    else if (act === "bm-jump") {
      ev.preventDefault();
      jumpTo(byId(t.getAttribute("data-id")));
    } else if (act === "bm-del") {
      ev.preventDefault();
      removeBookmark(t.getAttribute("data-id"));
    } else if (act === "bm-clear") {
      if (!bookmarks.length) {
        toast("书签夹已经是空的");
      } else if (window.confirm("清空本书的全部 " + bookmarks.length + " 条书签？此操作不可撤销。")) {
        bookmarks = [];
        persist();
        renderBm();
        syncBmBtn();
        toast("已清空本书书签");
      }
    } else if (act === "all") toggleAll();
  });

  if (els.backdrop) els.backdrop.addEventListener("click", closeDrawers);

  document.addEventListener("keydown", function (ev) {
    var el = ev.target;
    var typing = el && (el.tagName === "INPUT" || el.tagName === "TEXTAREA" || el.tagName === "SELECT" || el.isContentEditable);
    if (typing) return;
    if (ev.metaKey || ev.ctrlKey || ev.altKey) return;

    if (ev.key === "Escape") {
      closeDrawers();
      return;
    }
    if (ev.key === "ArrowLeft") {
      ev.preventDefault();
      goto(state.page - 1, { smooth: true });
    } else if (ev.key === "ArrowRight") {
      ev.preventDefault();
      goto(state.page + 1, { smooth: true });
    } else if (ev.key === "b" || ev.key === "B") {
      addBookmark();
    } else if (ev.key === "m" || ev.key === "M") {
      if (els.bookmarks.classList.contains("is-open")) closeDrawers();
      else openDrawer(els.bookmarks);
    } else if (ev.key === "o" || ev.key === "O") {
      if (els.outline.classList.contains("is-open")) closeDrawers();
      else openDrawer(els.outline);
    }
  });

  window.addEventListener("hashchange", function () {
    if (suppressHash) return;
    routeHash();
  });

  window.addEventListener("scroll", function () {
    if (scrollTimer) return;
    scrollTimer = window.setTimeout(function () {
      scrollTimer = 0;
      if (state.all) syncCounter(pageFromScroll());
      savePos();
      syncBmBtn();
    }, 260);
  }, { passive: true });

  /* ---------------- 启动 ---------------- */
  renderBm();

  var bar = document.querySelector(".rev-topbar");
  TOP_OFFSET = (bar ? bar.getBoundingClientRect().height : 0) + 16;

  var restored = routeHash();
  if (!restored) {
    var saved = read(POS_KEY, null);
    if (saved && saved.page >= 1 && saved.page <= sheets.length) {
      goto(saved.page, { scroll: false });
      requestAnimationFrame(function () {
        var rect = sheets[saved.page - 1].getBoundingClientRect();
        var y = rect.top + window.scrollY + (saved.ratio || 0) * rect.height - TOP_OFFSET - 40;
        window.scrollTo(0, Math.max(0, y));
      });
    } else {
      goto(1, { scroll: false });
    }
  }
  syncBmBtn();

  /* 供调试/自测调用 */
  window.__revNotes = {
    goto: goto,
    addBookmark: addBookmark,
    state: state,
    bookmarks: function () {
      return bookmarks.slice();
    },
    total: function () {
      return sheets.length;
    }
  };
})();
