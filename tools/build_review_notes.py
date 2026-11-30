# -*- coding: utf-8 -*-
"""Render the review catalog and book notes for the bookshelf and offline export.

分页说明（2026-11-25 加）：
- 以 H2（章）为页边界；某章超过 PAGE_LIMIT 时在 H3 边界处续页，页题标「· 2/3」。
- 分页只影响呈现：每页一个 <section class="rev-sheet">，JS 未执行时全部平铺，内容不丢。
- 书签、书签夹、进度记忆都在 public/review/notes.js 里，存 localStorage，按 slug 隔离。
"""
import json
import re
from html import escape
from itertools import groupby
from pathlib import Path
from urllib.parse import quote


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "复习资料"
STYLE = ROOT / "public" / "review" / "notes.css"
SCRIPT = ROOT / "public" / "review" / "notes.js"
PAGE_LIMIT = 20000  # 每页 HTML 字符上限（约合 1.1–1.3 万汉字），超过就在下一个 H3 处续页


def inline(text):
    safe = escape(text)
    safe = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", safe)
    return re.sub(r"\x60([^\x60]+)\x60", r"<code>\1</code>", safe)


def line_indent(line):
    return len(line) - len(line.lstrip(" "))


def line_kind(line):
    if line.startswith("|") and line.endswith("|"):
        return "table"
    body = line.lstrip(" ")
    if re.match(r"\d+\. ", body):
        return "ordered"
    if body.startswith("- "):
        return "bullets"
    return "text"


def render_list(lines, ordered=False):
    """Render one list, keeping indented sub-items at any depth."""
    tag = "ol" if ordered else "ul"
    items = [(line_indent(line), line.lstrip(" ").split(" ", 1)[1]) for line in lines]
    # 缩进量归一成连续的层号：2 空格、4 空格、6 空格…都行，跳级也不出错
    rank = {d: k for k, d in enumerate(sorted({d for d, _ in items}))}
    items = [(rank[d], text) for d, text in items]

    def build(start, depth):
        out, i = [], start
        while i < len(items) and items[i][0] >= depth:
            text = items[i][1]
            j = i + 1
            inner = ""
            if j < len(items) and items[j][0] > depth:
                sub, j = build(j, depth + 1)
                inner = f"<ul>{sub}</ul>"
            out.append(f"<li>{inline(text)}{inner}</li>")
            i = j
        return "".join(out), i

    return f"<{tag}>{build(0, 0)[0]}</{tag}>"


def render_table(lines):
    rows = [[cell.strip() for cell in line[1:-1].split("|")] for line in lines]
    if len(rows) < 2 or len({len(row) for row in rows}) != 1 or not all(
        re.fullmatch(r":?-{3,}:?", cell) for cell in rows[1]
    ):
        raise ValueError("复习笔记表格需包含表头和等列数的分隔行。")
    header = "".join(f'<th scope="col">{inline(cell)}</th>' for cell in rows[0])
    data = "".join(
        "<tr>" + "".join(f"<td>{inline(cell)}</td>" for cell in row) + "</tr>"
        for row in rows[2:]
    )
    return (
        '<div class="review-table" tabindex="0" role="region" aria-label="复习要点对照表">'
        f"<table><thead><tr>{header}</tr></thead><tbody>{data}</tbody></table></div>"
    )


def render_note(markdown):
    """把 Markdown 拆成有序块：(kind, anchor, 纯文本标题, html)。

    kind 取 h2 / h3 / body 三种；anchor 只在标题块上有值。
    """
    title, _, markdown = markdown.partition("\n")
    if not title.startswith("# "):
        raise ValueError("复习笔记必须以一级标题开始。")
    blocks = []
    outline = []
    for block in re.split(r"\n\s*\n", markdown.strip()):
        for kind, grouped in groupby(block.splitlines(), line_kind):
            lines = list(grouped)
            if kind == "table":
                blocks.append(("body", None, "", render_table(lines)))
            elif kind in {"ordered", "bullets"}:
                blocks.append(("body", None, "", render_list(lines, ordered=kind == "ordered")))
            else:
                for line in lines:
                    heading = re.fullmatch(r"(#{2,3}) (.+)", line)
                    if heading:
                        level = len(heading[1])
                        label = inline(heading[2])
                        anchor = f"part-{len(outline) + 1}"
                        outline.append((anchor, label, level))
                        blocks.append((f"h{level}", anchor, heading[2], f'<h{level} id="{anchor}">{label}</h{level}>'))
                    else:
                        blocks.append(("body", None, "", f"<p>{inline(line)}</p>"))
    return title[2:], outline, blocks


def paginate(blocks, limit=PAGE_LIMIT):
    """以 H2 起页，超长则在 H3 处续页；返回 [{items, label, part, parts}]。"""
    pages = []
    cur, cur_len, label = [], 0, ""

    def flush():
        nonlocal cur, cur_len
        if cur:
            pages.append({"items": cur, "label": label})
            cur, cur_len = [], 0

    for b in blocks:
        kind, _anchor, text, html = b
        if kind == "h2":
            flush()
            label = text
            cur, cur_len = [b], len(html)
            continue
        # 只在 H3 前续页，避免把一节从中间切断
        if kind == "h3" and cur_len and cur_len + len(html) > limit:
            flush()
        cur.append(b)
        cur_len += len(html)
    flush()

    # 同一章的续页编号：label 相同且连续
    i = 0
    while i < len(pages):
        j = i
        while j + 1 < len(pages) and pages[j + 1]["label"] == pages[i]["label"]:
            j += 1
        n = j - i + 1
        for k in range(i, j + 1):
            pages[k]["part"] = k - i + 1
            pages[k]["parts"] = n
        i = j + 1
    return pages


def page_shell(title, content, note=False, *, slug=None, paged=False):
    back = '<a href="index.html">笔记目录</a>' if note else ''
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <title>{escape(title)} · 筑学书库</title>
  <link rel="icon" href="data:,">
  <link rel="stylesheet" href="../style.css">
  <link rel="stylesheet" href="notes.css">
</head>
<body class="review-page{' review-paged' if paged else ''}"{f' data-note-slug="{escape(slug)}"' if paged else ''}>
  <nav class="review-nav" aria-label="书库导航"><a href="../index.html">返回书架</a>{back}</nav>
  {content}
</body>
</html>
"""


def topbar():
    return (
        '<div class="rev-topbar" role="toolbar" aria-label="分页与书签">'
        '<div class="rev-topbar-inner">'
        '<button class="rev-tb" type="button" data-act="prev" aria-label="上一页" title="上一页（←）">←</button>'
        '<span class="rev-count"><b id="rev-cur">1</b><span class="rev-slash">/</span><span id="rev-total">1</span></span>'
        '<span class="rev-tb-title" id="rev-title"></span>'
        '<button class="rev-tb" type="button" data-act="next" aria-label="下一页" title="下一页（→）">→</button>'
        '<span class="rev-tb-gap"></span>'
        '<button class="rev-tb rev-tb-flag" type="button" data-act="bm" id="rev-bm-btn" aria-pressed="false" title="给当前位置加书签（B）">☆ 书签</button>'
        '<button class="rev-tb" type="button" data-act="bm-list" title="打开书签夹（M）">书签夹 <b id="rev-bm-count">0</b></button>'
        '<button class="rev-tb" type="button" data-act="outline" title="全书目录（O）">目录</button>'
        '<button class="rev-tb" type="button" data-act="all" id="rev-all-btn" aria-pressed="false" title="切换全文／分页">全文</button>'
        '</div></div>'
    )


def drawers(outline_html):
    return (
        '<div class="rev-backdrop" id="rev-backdrop" hidden></div>'
        '<aside class="rev-drawer" id="rev-outline" aria-label="全书目录" aria-hidden="true">'
        '<div class="rev-drawer-head"><h2>全书目录</h2>'
        '<button class="rev-x" type="button" data-close aria-label="关闭">×</button></div>'
        f'<nav class="review-outline rev-outline-flat" aria-label="本篇目录"><ul>{outline_html}</ul></nav>'
        '</aside>'
        '<aside class="rev-drawer" id="rev-bookmarks" aria-label="书签夹" aria-hidden="true">'
        '<div class="rev-drawer-head"><h2>书签夹</h2>'
        '<button class="rev-x" type="button" data-close aria-label="关闭">×</button></div>'
        '<p class="rev-drawer-hint">书签存在这台设备的浏览器里，换设备不同步。点「☆ 书签」收藏当前页与所在小节。</p>'
        '<ol class="rev-bm-list" id="rev-bm-list"></ol>'
        '<div class="rev-drawer-foot"><button class="rev-tb" type="button" data-act="bm-clear">清空本书书签</button></div>'
        '</aside>'
    )


def sheet_html(index, total, page, header_html):
    nav = (
        '<div class="rev-page-nav">'
        f'<button class="rev-tb" type="button" data-act="prev">← 上一页</button>'
        f'<span class="rev-foot-count">第 {index} / {total} 页</span>'
        f'<button class="rev-tb" type="button" data-act="next">下一页 →</button>'
        '</div>'
    )
    body = "".join(b[3] for b in page["items"])
    return (
        f'<section class="rev-sheet" id="page-{index}" data-page="{index}">'
        f"{header_html}{body}{nav}</section>"
    )


def paged_article(title, outline, blocks, reader_link):
    pages = paginate(blocks)
    headings = "".join(
        f'<li class="lv{level}"><a href="#{key}" data-anchor="{key}">{label}</a></li>'
        for key, label, level in outline
    )
    header = (
        '<header class="review-heading">'
        f'<h1>{escape(title)}</h1>'
        f'<div class="review-heading-actions">{reader_link}</div>'
        '</header>'
    )
    sheets = [
        sheet_html(i, len(pages), p, header if i == 1 else "")
        for i, p in enumerate(pages, 1)
    ]
    article = (
        '<article class="review-article review-article-paged">'
        + "".join(sheets)
        + "</article>"
    )
    return (
        topbar()
        + f'<main class="review-main review-main-paged">{article}</main>'
        + drawers(headings)
        + '<script src="notes.js" defer></script>'
    ), len(pages)


def single_article(title, outline, blocks, reader_link):
    headings = "".join(
        f'<li class="lv{level}"><a href="#{key}">{label}</a></li>'
        for key, label, level in outline
    )
    content = "".join(b[3] for b in blocks)
    article = (
        '<article class="review-article">'
        f'<header class="review-heading"><h1>{escape(title)}</h1>{reader_link}</header>'
        f'<nav class="review-outline" aria-label="本篇目录"><ul>{headings}</ul></nav>'
        f"{content}</article>"
    )
    return f'<main class="review-main">{article}</main>', 1


def build_review_notes(output, *, routes=None):
    """Build one directory. With offline routes, link to exported book readers."""
    if not SOURCE.is_dir():
        return 0  # 复习笔记库（复习资料/）不存在：跳过，不影响离线包主体
    entries = json.loads((SOURCE / "目录.json").read_text(encoding="utf-8-sig"))
    rendered = {}
    cards = []
    page_total = 0
    for entry in entries:
        slug = entry["slug"]
        filename = entry["file"]
        book_id = entry["bookId"]
        if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", slug) or slug in rendered:
            raise ValueError(f"复习笔记编号重复或非法：{slug}")
        if "/" in filename or "\\" in filename or not filename.endswith(".md"):
            raise ValueError(f"复习笔记应使用资料目录内的 Markdown 文件名：{filename}")
        if routes is None and not (ROOT / "books" / book_id / "book.json").is_file():
            raise ValueError(f"找不到复习笔记对应的原书：{book_id}")
        title, outline, blocks = render_note((SOURCE / filename).read_text(encoding="utf-8-sig"))
        if routes is None:
            reader = "../reader.html?book=" + quote(book_id, safe="")
        else:
            route = routes.get(book_id)
            # 离线包里阅读器是 reader-<hash>.html，但它按 ?book= 取书名，
            # 少这个参数会落到「没有指定书名，请从书架进入」。
            reader = ("../" + route["reader"] + "?book=" + quote(book_id, safe="")) if route else None
        reader_link = f'<a class="btn" href="{escape(reader)}">打开原书</a>' if reader else ""
        if entry.get("paged", True):
            content, pages = paged_article(title, outline, blocks, reader_link)
            rendered[slug] = page_shell(title, content, note=True, slug=slug, paged=True)
        else:
            content, pages = single_article(title, outline, blocks, reader_link)
            rendered[slug] = page_shell(title, content, note=True)
        page_total += pages
        cards.append(
            f'<a class="book-card review-card" href="{slug}.html">'
            '<div class="card-body">'
            f'<span class="review-category">{escape(entry["category"])}</span>'
            f'<h2>《{escape(entry["title"])}》</h2>'
            f'<p>{escape(entry["edition"])}</p><p>{escape(entry["scope"])}</p>'
            f'<span class="review-open">阅读笔记 →　{pages} 页</span></div></a>'
        )
    index = page_shell("复习笔记", '<main class="review-main"><h1>复习笔记</h1>'
                       '<div class="review-grid">' + "\n".join(cards) + "</div></main>")
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    if output.resolve() != STYLE.parent:
        (output / STYLE.name).write_bytes(STYLE.read_bytes())
        (output / SCRIPT.name).write_bytes(SCRIPT.read_bytes())
    for slug, html in rendered.items():
        (output / f"{slug}.html").write_text(html, encoding="utf-8", newline="\n")
    (output / "index.html").write_text(index, encoding="utf-8", newline="\n")
    return len(rendered)


if __name__ == "__main__":
    count = build_review_notes(STYLE.parent)
    print(f"Generated {count} review notes.")
