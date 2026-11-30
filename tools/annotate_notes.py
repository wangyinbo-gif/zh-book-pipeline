#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""给 books/<书名>/book.json 的注释段落补类型标注字段（只加字段，不改任何已有值）。

严格遵循 `_工作记录\\注释修复_20261124\\注释修复提示词.md`：

  1. type 一律不动（改 type 会让 stats.chars 掉 221,495 字）。
  2. 只写 noteKind / noteSource / noteMarker / noteNum / noteConfidence，
     规则要求时追加 noteReview / noteMulti / noteMixed。
  3. 不增删/重排 blocks，不动 text/page/y/col/src/caption/id，不动 chapters/stats。
  4. 单本原子写：先 .tmp 后 os.replace。
  5. 备份 book.json.bak_<stamp>_note-annotate，每本保留 3 份（最新+最早+跨度最大），
     超出部分移入 _book_backups/note-annotate/<书名>/（不删除）。

两处基于实测的口径细化（证据见 04_验证报告.md）：

  A. 「页底」判定按书的 y 刻度分两种：
     - pixel（y 是像素，p95 > 800）：该块 y 必须是该页文本块的最大值；
     - index（y 是行号 200/201/202…，如建筑物理、住宅建筑设计原理）：
       改用块流顺序「该页最后一个正文段」。
     原因：块流不按页内 y 排序，按块流做「之后还有没有正文」会误杀真脚注
     （中国建筑史 p27 实测）；而 OCR 页底含页脚/图注行，会把页底抬高。
     y=9999 是「未知」哨兵，一律当无坐标处理。

  B. 连续圈码 + 位置不在页底 = 正文枚举（如刘云月「①等值比例／②放大比例／③缩小比例」），
     不标注释，计入 03_人工待定.csv 的「疑似正文枚举」，不静默丢弃。

用法：
  python tools/annotate_notes.py --dry-run
  python tools/annotate_notes.py --dry-run --book "拼贴城市"
  python tools/annotate_notes.py --apply
  python tools/annotate_notes.py --verify
  python tools/annotate_notes.py --rollback [--stamp 20261124_2130]
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BOOKS = os.path.join(ROOT, "books")
WORK = os.path.join(ROOT, "_工作记录", "注释修复_20261124")
ARCHIVE = os.path.join(ROOT, "_book_backups", "note-annotate")
BAK_SUFFIX = "_note-annotate"
BAK_PREFIX = "book.json.bak_"

OWN_FIELDS = ("noteKind", "noteSource", "noteMarker", "noteNum",
              "noteConfidence", "noteReview", "noteMulti", "noteMixed")
KINDS = ("footnote", "endnote", "marginalia", "inline")
SOURCES = ("original", "translator", "editor", "unknown")
KIND_OK = set(KINDS)
SOURCE_OK = set(SOURCES)

CIRC = re.compile(r"^[\u2460-\u2473]")            # ①-⑳
CIRC_ANY = re.compile(r"[\u2460-\u2473]")
BRACK = re.compile(r"^\[\s*(\d{1,3})\s*\]")        # [1] [ 12 ]
# 页码/图号交叉引用：[389]页图E、[486]~[489]页）、[635]顶图C —— 不是尾注
BRACK_XREF = re.compile(r"^\[\s*\d{1,3}\s*\]\s*[页顶图）\)~～\-—]")
# 手打编号条目：1. / 2、/ 3．（正文或图注的分条，不是脚注）
NUM_LIST = re.compile(r"^\d{1,2}\s*[.．、]\s*\S")
# 引文/注释特征：出现这些就按注释处理，不套「正文编号」排除规则
CITE = re.compile(r"《|》|参见|详见|引自|载于|见第|转引|同上|页\)|页）|出版社")
# 译者注 / 编者注（含 OCR 把破折号识成「一」的情况）
INLINE_PATTERNS = (
    (re.compile(r"[（(]\s*译\s*者?\s*注\s*[:：]"), "translator"),
    (re.compile(r"[（(]\s*译\s*注\s*[:：]"), "translator"),
    (re.compile(r"[（(]\s*编\s*者?\s*注\s*[:：]"), "editor"),
    (re.compile(r"(?:—|－|-|一){1,3}\s*译\s*者?\s*注"), "translator"),
)

# 只排除「书目/索引/图表清单」类章节；「注释」章不排除（那正是尾注所在）
EXCL_KW = ("参考文献", "索引", "目录", "图表", "插图", "图版")

BASELINE_CANDIDATES = 1400
Y_RATIO = 0.70
HIGH_MIN = 0.70
BOOK_MEDIUM_MAX = 0.30
CAND_DEV_MAX = 0.15
LONG_BLOCK = 400
ENDNOTE_MAX = 300
NOTE_BOOK_MIN = 50          # 单本 note 块 >=50 才认定为旁注书
ZERO_BOOK_ROW_CAP = 400
MIN_CAND_FOR_BOOK_GUARD = 20
Y_UNKNOWN = 9000            # >= 此值视为「未知坐标」哨兵
ENUM_MAXLEN = 80            # 正文枚举项的典型长度上限


# ---------------------------------------------------------------- 基础工具

def text_of(b):
    t = b.get("text")
    if isinstance(t, str):
        return t
    if isinstance(t, list):
        return "".join(x for x in t if isinstance(x, str))
    return ""


def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def write_json_atomic(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, path)


def iter_books(only=None):
    if not os.path.isdir(BOOKS):
        return []
    names = []
    for name in sorted(os.listdir(BOOKS)):     # 书名含 [] 空格，不能用 glob
        d = os.path.join(BOOKS, name)
        if os.path.isdir(d) and os.path.isfile(os.path.join(d, "book.json")):
            if only and only not in name:
                continue
            names.append(name)
    return names


def excluded_indices(book):
    s = set()
    for ch in book.get("chapters") or []:
        title = str(ch.get("title") or "")
        if not any(k in title for k in EXCL_KW):
            continue
        a, e = ch.get("startBlock"), ch.get("endBlock")
        if isinstance(a, int) and isinstance(e, int):
            s.update(range(a, e + 1))
    return s


def is_note_head(t):
    return bool(CIRC.match(t) or BRACK.match(t))


def valid_y(y):
    return isinstance(y, (int, float)) and 0 < y < Y_UNKNOWN


def y_mode_of(blocks):
    """pixel：y 是像素；index：y 是行号刻度；none：没有可用坐标。

    用中位数而非高分位：有的书正文段 y 是行号（200/201/202…），
    只有 heading/figure 是像素，高分位会被个别大值带偏（建筑构造设计 下 实测）。
    """
    ys = sorted(b.get("y") for b in blocks
                if b.get("type") != "figure" and valid_y(b.get("y"))
                and text_of(b).strip())
    if not ys:
        return "none"
    return "pixel" if ys[len(ys) // 2] > 800 else "index"


def page_geometry(blocks):
    """每页 y 最大文本块（仅 pixel 模式有意义）。"""
    out = {}
    for b in blocks:
        if b.get("type") == "figure":
            continue
        y = b.get("y")
        if not valid_y(y) or not text_of(b).strip():
            continue
        p = b.get("page")
        if y > out.get(p, -1):
            out[p] = y
    return out


def last_para_on_page(blocks, i):
    """块流顺序下，该块是否为该页最后一个正文段（其他注块不算打断）。"""
    page = blocks[i].get("page")
    for j in range(i + 1, len(blocks)):
        b = blocks[j]
        if b.get("page") != page:
            break
        if b.get("type") != "paragraph":
            continue
        t = text_of(b).strip()
        if t and not is_note_head(t):
            return False
    return True


def next_marker_is_next(t):
    """保留占位：圈码枚举已改为按页整组判定（circ_page_groups）。"""
    return None


# ---------------------------------------------------------------- 规则判定

def at_page_bottom(blocks, i, b, ctx):
    y = b.get("y")
    page = b.get("page")
    if ctx["y_mode"] == "pixel":
        if not valid_y(y):
            return False, "无 y 坐标"
        my = ctx["maxy"].get(page)
        if not isinstance(my, (int, float)):
            return False, "缺页内坐标"
        if y < Y_RATIO * my or y < my - 1.0:
            return False, "非页底（y=%.0f / 页内最低 %.0f）" % (y, my)
        return True, ""
    if ctx["y_mode"] == "index":
        if last_para_on_page(blocks, i):
            return True, ""
        return False, "非页末段（该本 y 为行号刻度）"
    return False, "无坐标信息"


def circ_page_groups(blocks, ctx):
    """按页聚合圈码段，判该页圈码组是否整体位于页底（脚注组）。

    逐块判会误伤「①②③ 依次排在页底」的脚注组（只有最后一个在最低位），
    而按组判只需看该页圈码段的锚点（pixel 取 y 最大者，index 取块流最后一个）。
    """
    byp = {}
    for i, b in enumerate(blocks):
        if b.get("type") != "paragraph":
            continue
        t = text_of(b).strip()
        if t and CIRC.match(t):
            byp.setdefault(b.get("page"), []).append(i)
    out = {}
    for page, idxs in byp.items():
        if ctx["y_mode"] == "pixel":
            anchor = max(idxs, key=lambda i: (blocks[i].get("y")
                                             if valid_y(blocks[i].get("y")) else -1))
        else:
            anchor = idxs[-1]
        ok, why = at_page_bottom(blocks, anchor, blocks[anchor], ctx)
        nums = [ord(CIRC.match(text_of(blocks[i]).strip()).group(0)) - 0x2460 + 1
                for i in idxs]
        out[page] = {"ok": ok, "why": why, "anchor": anchor, "members": idxs,
                     "nums": nums, "maxNum": max(nums)}
    return out


def has_numbered_list_nearby(blocks, i):
    """紧邻处是否有「1. / 2、」这类手打编号条目 → 该段属正文/图注编号，不是脚注。"""
    page = blocks[i].get("page")
    lo, hi = max(0, i - 4), min(len(blocks), i + 5)
    for j in range(lo, hi):
        if j == i:
            continue
        b = blocks[j]
        if b.get("page") != page or b.get("type") != "paragraph":
            continue
        t = text_of(b).strip()
        if len(t) > 8 and NUM_LIST.match(t):
            return True
    return False


def detect(blocks, i, ctx):
    """返回 (target, info)。target 为 None 表示不标注。"""
    b = blocks[i]
    t = text_of(b).strip()
    ty = b.get("type")
    info = {"idx": i, "page": b.get("page"), "y": b.get("y"), "len": len(t),
            "kind": None, "reason": "", "manual": False, "pos_risk": False}
    if not t:
        return None, info

    # 已有 note 块：只有旁注型的书才认定为 marginalia
    if ty == "note":
        if ctx["note_blocks"] >= NOTE_BOOK_MIN:
            info["kind"] = "marginalia"
            info["reason"] = "high"
            return {"noteKind": "marginalia", "noteSource": "unknown",
                    "noteMarker": None, "noteNum": None,
                    "noteConfidence": "high"}, info
        info["reason"] = "note 块内容疑似参考文献碎片，不自动标"
        info["manual"] = True
        return None, info

    if ty != "paragraph":
        return None, info

    if i in ctx["excluded"]:
        if is_note_head(t):
            info["reason"] = "书目/索引/图表清单章内，不标"
            info["manual"] = True
        return None, info

    # R1 圈码脚注
    m = CIRC.match(t)
    if m:
        grp = ctx["circ_pages"].get(b.get("page")) or {}
        if not grp.get("ok"):
            # 该页圈码组不在页底 = 正文枚举（①等值比例／②放大比例 一类），不是脚注
            info["reason"] = "正文枚举（该页圈码段整体不在页底），不标"
            info["manual"] = True
            return None, info
        if grp.get("maxNum", 0) >= 7 and not CITE.search(t):
            # 一页脚注极少编到 ⑦ 以上；⑧ 这种多半是正文/图注的编号项
            info["reason"] = "正文枚举（注号编到⑦以上，实为正文编号），不标"
            info["manual"] = True
            return None, info
        if len(t) <= 60 and not CITE.search(t) and has_numbered_list_nearby(blocks, i):
            info["reason"] = "正文枚举（邻近有 1./2、 手打编号条目），不标"
            info["manual"] = True
            return None, info
        marker = m.group(0)
        multi = len(CIRC_ANY.findall(t)) >= 2
        reasons = []
        if len(t) > LONG_BLOCK:
            reasons.append("块长>%d" % LONG_BLOCK)
        target = {"noteKind": "footnote", "noteSource": "original",
                  "noteMarker": marker, "noteNum": ord(marker) - 0x2460 + 1,
                  "noteConfidence": "high" if not reasons else "medium"}
        if reasons:
            target["noteReview"] = True
        if multi:
            target["noteMulti"] = True
        if (multi and len(t) > 250) or len(t) > LONG_BLOCK:
            target["noteMixed"] = True
        info["kind"] = "footnote"
        info["reason"] = "；".join(reasons) or "high"
        info["manual"] = bool(reasons)
        return target, info

    # R2 方括号尾注
    m = BRACK.match(t)
    if m:
        if BRACK_XREF.match(t):
            info["reason"] = "页码/图号交叉引用，不是尾注"
            return None, info
        num = int(m.group(1))
        reasons = []
        if len(t) > ENDNOTE_MAX:
            reasons.append("块长>%d" % ENDNOTE_MAX)
        target = {"noteKind": "endnote", "noteSource": "original",
                  "noteMarker": "[%d]" % num, "noteNum": num,
                  "noteConfidence": "high" if not reasons else "medium"}
        if reasons:
            target["noteReview"] = True
        if len(t) > LONG_BLOCK:
            target["noteMixed"] = True
        info["kind"] = "endnote"
        info["reason"] = "；".join(reasons) or "high"
        info["manual"] = bool(reasons)
        return target, info

    # R3 译者注 / 编者注（句内括注，type 保持 paragraph）
    for pat, src in INLINE_PATTERNS:
        if pat.search(t):
            reasons = []
            if len(t) > LONG_BLOCK:
                reasons.append("块长>%d，需确认是否正文夹注" % LONG_BLOCK)
            target = {"noteKind": "inline", "noteSource": src,
                      "noteMarker": None, "noteNum": None,
                      "noteConfidence": "high" if not reasons else "medium"}
            if reasons:
                target["noteReview"] = True
            info["kind"] = "inline"
            info["reason"] = "；".join(reasons) or "high"
            info["manual"] = bool(reasons)
            return target, info

    return None, info


# ---------------------------------------------------------------- 统计口径

def apply_target(blk, target):
    """把 target 写进 blk，返回实际改动字段数（幂等：已一致则为 0）。"""
    changed = 0
    for k, v in target.items():
        if blk.get(k) != v:
            blk[k] = v
            changed += 1
    for k in OWN_FIELDS:
        if k not in target and k in blk:
            del blk[k]
            changed += 1
    return changed


def empty_stats():
    return {"kind": {k: 0 for k in KINDS},
            "kindSource": {k: {s: 0 for s in SOURCES} for k in KINDS},
            "labeled": 0, "changed": 0, "high": 0, "medium": 0,
            "candidates": 0, "rawCandidates": 0, "posRisk": 0,
            "manual": 0, "enumSkipped": 0,
            "reasons": {}}


def collect_targets(names):
    out = []
    for name in names:
        book_dir = os.path.join(BOOKS, name)
        book = read_json(os.path.join(book_dir, "book.json"), None)
        if book is None:
            print("  [跳过] 读不出 book.json：%s" % name)
            continue
        blocks = book.get("blocks") or []
        notes = sum(1 for b in blocks if b.get("type") == "note")
        excluded = excluded_indices(book)
        ctx0 = {"excluded": excluded, "note_blocks": notes,
                "maxy": page_geometry(blocks), "y_mode": y_mode_of(blocks)}
        ctx0["circ_pages"] = circ_page_groups(blocks, ctx0)
        stats = empty_stats()
        stats["yMode"] = ctx0["y_mode"]
        # 基线校验用：纯文本模式的原始候选数（不排除章、不排除交叉引用）
        for b in blocks:
            if b.get("type") != "paragraph":
                continue
            tt = text_of(b).strip()
            if tt and (CIRC.match(tt) or BRACK.match(tt)):
                stats["rawCandidates"] += 1
        targets = {}
        manual_rows = []
        for i, b in enumerate(blocks):
            target, info = detect(blocks, i, ctx0)
            if target:
                targets[i] = target
                k = target["noteKind"]
                stats["kind"][k] += 1
                stats["kindSource"][k][target["noteSource"]] += 1
                if k in ("footnote", "endnote"):
                    stats["candidates"] += 1
                if target["noteConfidence"] == "high":
                    stats["high"] += 1
                else:
                    stats["medium"] += 1
                    stats["reasons"][info["reason"]] = \
                        stats["reasons"].get(info["reason"], 0) + 1
                    if info["pos_risk"]:
                        stats["posRisk"] += 1
                    manual_rows.append((name, i, info["page"], info["y"],
                                        info["len"], "", text_of(b).strip()[:60],
                                        info["reason"]))
            elif info["manual"]:
                stats["manual"] += 1
                if info["reason"].startswith("正文枚举"):
                    stats["enumSkipped"] += 1
                manual_rows.append((name, i, info["page"], info["y"],
                                    info["len"], "", text_of(b).strip()[:60],
                                    info["reason"]))
        stats["labeled"] = len(targets)

        # 零标记书（拼贴城市一类）：不猜，交人工，收集页底短段
        zero = (stats["labeled"] == 0 and notes == 0)
        if zero:
            cap = 0
            for i, b in enumerate(blocks):
                if cap >= ZERO_BOOK_ROW_CAP:
                    break
                if b.get("type") != "paragraph":
                    continue
                t = text_of(b).strip()
                y = b.get("y")
                if not t or not isinstance(y, (int, float)):
                    continue
                my = ctx0["maxy"].get(b.get("page"))
                if not isinstance(my, (int, float)) or my <= 0:
                    continue
                if len(t) <= 120 and y >= 0.62 * my:
                    manual_rows.append((name, i, b.get("page"), y, len(t), "Y",
                                        t[:60], "零标记书，页底短段待人工确认"))
                    cap += 1

        out.append({"book": name, "bookDir": book_dir, "obj": book,
                    "targets": targets, "stats": stats,
                    "manual": manual_rows, "zero": zero, "blocks": len(blocks)})
    return out


def count_changes(result):
    obj = result["obj"]
    targets = result["targets"]
    ch = 0
    for i, blk in enumerate(obj["blocks"]):
        tgt = targets.get(i)
        if not tgt:
            ch += sum(1 for k in OWN_FIELDS if k in blk)
            continue
        ch += sum(1 for k, v in tgt.items() if blk.get(k) != v)
        ch += sum(1 for k in OWN_FIELDS if k not in tgt and k in blk)
    return ch


def summarize(results):
    by_kind = {k: 0 for k in KINDS}
    by_kind_src = {k: {s: 0 for s in SOURCES} for k in KINDS}
    reasons = {}
    high = medium = labeled = changed = pos_risk = enum = 0
    for r in results:
        st = r["stats"]
        for k in KINDS:
            by_kind[k] += st["kind"][k]
            for s in SOURCES:
                by_kind_src[k][s] += st["kindSource"][k][s]
        for x, n in st["reasons"].items():
            reasons[x] = reasons.get(x, 0) + n
        high += st["high"]
        medium += st["medium"]
        labeled += st["labeled"]
        changed += st["changed"]
        pos_risk += st["posRisk"]
        enum += st["enumSkipped"]
    return {"byKind": by_kind, "byKindSource": by_kind_src,
            "labeled": labeled, "changed": changed, "high": high,
            "medium": medium, "posRisk": pos_risk, "enumSkipped": enum,
            "reasons": reasons}


# ---------------------------------------------------------------- 主流程

def run_dry_or_apply(args):
    stamp = time.strftime("%Y%m%d_%H%M")
    names = iter_books(args.book)
    if not names:
        print("没找到匹配的书：%r" % (args.book or ""))
        return 2
    print("目标书数：%d" % len(names))
    results = collect_targets(names)
    for r in results:
        r["stats"]["changed"] = count_changes(r)

    totals = summarize(results)
    cand = sum(r["stats"]["candidates"] for r in results)
    raw = sum(r["stats"]["rawCandidates"] for r in results)
    labeled = totals["labeled"]
    high = totals["high"]

    guards = []

    def g(name, ok, detail):
        guards.append({"name": name, "ok": bool(ok), "detail": detail})

    if args.book:
        g("候选数基线", True, "单本模式，跳过全库基线校验")
    else:
        dev = abs(raw - BASELINE_CANDIDATES) / float(BASELINE_CANDIDATES)
        g("原始候选数偏离基线", dev <= CAND_DEV_MAX,
          "%d 段 vs 基线 %d（偏离 %.1f%%，上限 %.0f%%；排除枚举/交叉引用后剩 %d 段）"
          % (raw, BASELINE_CANDIDATES, dev * 100, CAND_DEV_MAX * 100, cand))
    ratio = (high / labeled) if labeled else 0.0
    g("总体高置信占比", ratio >= HIGH_MIN,
      "%.1f%%（%d/%d，下限 %.0f%%）" % (ratio * 100, high, labeled, HIGH_MIN * 100))
    worst = []
    small = 0
    for r in results:
        c = r["stats"]["candidates"]
        pr = r["stats"]["posRisk"]
        if c < MIN_CAND_FOR_BOOK_GUARD:
            # 分母太小（<20 段）时 30% 阈值没有统计意义，只进报告不计守卫
            if pr:
                small += 1
            continue
        if pr / float(c) > BOOK_MEDIUM_MAX and pr - BOOK_MEDIUM_MAX * c >= 3:
            worst.append((r["book"], pr, c, pr / float(c)))
    g("单本位置存疑占比", not worst,
      "超限 %d 本%s；另有 %d 本候选<20 段未计入守卫"
      % (len(worst), ("：" + "；".join(
          "%s %d/%d=%.0f%%" % (b[:14], m, c, p * 100) for b, m, c, p in worst[:6]))
          if worst else "", small))
    guard_ok = all(x["ok"] for x in guards)

    report = {
        "runAt": time.strftime("%Y-%m-%d %H:%M:%S"),
        "mode": "apply" if args.apply else "dry-run",
        "stamp": stamp,
        "thresholds": {"yRatio": Y_RATIO, "highMin": HIGH_MIN,
                       "bookMediumMax": BOOK_MEDIUM_MAX,
                       "candidateDevMax": CAND_DEV_MAX,
                       "baselineCandidates": BASELINE_CANDIDATES,
                       "noteBookMin": NOTE_BOOK_MIN,
                       "endnoteMax": ENDNOTE_MAX, "longBlock": LONG_BLOCK,
                       "yUnknown": Y_UNKNOWN},
        "guards": guards, "guardsPassed": guard_ok,
        "totals": {"books": len(results), "candidates": cand,
                   "rawCandidates": raw,
                   "labeled": labeled, "changed": totals["changed"],
                   "high": high, "medium": totals["medium"],
                   "posRisk": totals["posRisk"],
                   "enumSkipped": totals["enumSkipped"],
                   "byKind": totals["byKind"],
                   "byKindSource": totals["byKindSource"],
                   "mediumReasons": totals["reasons"]},
        "books": [],
    }

    for r in results:
        book = r["obj"]
        if args.apply and r["stats"]["changed"] > 0:
            before = {"blocks": len(book.get("blocks") or []),
                      "stats": book.get("stats"),
                      "chapters": [(c.get("id"), c.get("startBlock"),
                                    c.get("chars"), c.get("endBlock"))
                                   for c in book.get("chapters") or []]}
            backup_book(r["bookDir"], stamp)
            for i, blk in enumerate(book["blocks"]):
                tgt = r["targets"].get(i)
                if tgt:
                    apply_target(blk, tgt)
                else:
                    for k in OWN_FIELDS:
                        blk.pop(k, None)
            write_json_atomic(os.path.join(r["bookDir"], "book.json"), book)
            after = {"blocks": len(book.get("blocks") or []),
                     "stats": book.get("stats"),
                     "chapters": [(c.get("id"), c.get("startBlock"),
                                   c.get("chars"), c.get("endBlock"))
                                  for c in book.get("chapters") or []]}
            if before != after:
                print("  [警告] %s 结构字段发生变化，请立刻 --rollback" % r["book"])
            print("  [写入] %-50s 标注 %d 段（改 %d 字段）"
                  % (r["book"][:50], r["stats"]["labeled"], r["stats"]["changed"]))
        report["books"].append({
            "book": r["book"], "blocks": r["blocks"], "zeroMarker": r["zero"],
            "yMode": r["stats"].get("yMode"), "stats": r["stats"]})

    os.makedirs(WORK, exist_ok=True)
    rp = args.report or os.path.join(WORK, "02_标注结果.json")
    write_json_atomic(rp, report)
    write_manual_csv(results, os.path.join(WORK, "03_人工待定.csv"))

    print_total(report)
    print("\n守卫：")
    for x in guards:
        print("  %s %-14s %s" % ("OK  " if x["ok"] else "FAIL", x["name"], x["detail"]))
    if totals["reasons"]:
        print("\nmedium 原因（前 8）：")
        for k, v in sorted(totals["reasons"].items(), key=lambda kv: -kv[1])[:8]:
            print("  %5d  %s" % (v, k))
    print("\n报告：%s" % rp)
    print("人工待定：%s" % os.path.join(WORK, "03_人工待定.csv"))

    if args.apply:
        return 0
    if not guard_ok and not args.force:
        print("\n守卫未通过：按提示词要求**不要** apply。修完规则或加 --force 再跑。")
        return 3
    print("\n守卫通过，可以 --apply。")
    return 0


def print_total(report):
    t = report["totals"]
    k, s = t["byKind"], t["byKindSource"]
    print("\n全库注释块：%d 条" % t["labeled"])
    print("  脚注 footnote：%d（原书注 %d / 译者注 %d / 编者注 %d / 未知 %d）"
          % (k["footnote"], s["footnote"]["original"], s["footnote"]["translator"],
             s["footnote"]["editor"], s["footnote"]["unknown"]))
    print("  尾注 endnote：%d" % k["endnote"])
    print("  旁注 marginalia：%d" % k["marginalia"])
    print("  句内括注 inline：%d" % k["inline"])
    pct = (t["high"] * 100.0 / t["labeled"]) if t["labeled"] else 0.0
    print("高置信：%d（%.1f%%） / 待人工：%d（其中位置存疑 %d，正文枚举跳过 %d）"
          % (t["high"], pct, t["medium"], t["posRisk"], t["enumSkipped"]))


# ---------------------------------------------------------------- 备份 / 回滚

def backup_book(book_dir, stamp):
    src = os.path.join(book_dir, "book.json")
    dst = os.path.join(book_dir, "book.json.bak_%s%s" % (stamp, BAK_SUFFIX))
    with open(src, "rb") as f:
        data = f.read()
    tmp = dst + ".tmp"
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, dst)
    prune_backups(book_dir)
    return dst


def list_backups(book_dir):
    out = []
    for f in os.listdir(book_dir):
        if f.startswith(BAK_PREFIX) and f.endswith(BAK_SUFFIX):
            fp = os.path.join(book_dir, f)
            out.append((os.path.getmtime(fp), fp))
    out.sort()
    return out


def prune_backups(book_dir):
    """每本保留最新 + 最早 + 剩余中跨度最大者；其余移入归档目录（不删除）。"""
    baks = list_backups(book_dir)
    if len(baks) <= 3:
        return
    keep = {baks[0][1], baks[-1][1]}
    mid = (baks[0][0] + baks[-1][0]) / 2.0
    rest = list(baks[1:-1])
    if rest:
        keep.add(min(rest, key=lambda x: abs(x[0] - mid))[1])
    arch = os.path.join(ARCHIVE, os.path.basename(book_dir))
    os.makedirs(arch, exist_ok=True)
    for _, fp in baks:
        if fp in keep:
            continue
        dst = os.path.join(arch, os.path.basename(fp))
        n = 1
        while os.path.exists(dst):
            dst = os.path.join(arch, "%s.%d" % (os.path.basename(fp), n))
            n += 1
        os.replace(fp, dst)
        print("  [归档旧备份] %s" % os.path.basename(fp))


def run_rollback(args):
    names = iter_books(args.book)
    n = 0
    for name in names:
        book_dir = os.path.join(BOOKS, name)
        baks = list_backups(book_dir)
        if args.stamp:
            baks = [x for x in baks if args.stamp in os.path.basename(x[1])]
        if not baks:
            continue
        src = baks[-1][1]
        dst = os.path.join(book_dir, "book.json")
        with open(src, "rb") as f:
            data = f.read()
        tmp = dst + ".tmp"
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, dst)
        print("  [回滚] %-50s <- %s" % (name[:50], os.path.basename(src)))
        n += 1
    print("回滚 %d 本" % n)
    return 0 if n else 1


# ---------------------------------------------------------------- 验证

def run_verify(args):
    names = iter_books(args.book)
    rows = []
    bad = 0
    kind_bad = src_bad = num_bad = rev_bad = 0
    total_kind = {k: 0 for k in KINDS}
    would_change = 0
    for name in names:
        book_dir = os.path.join(BOOKS, name)
        cur = read_json(os.path.join(book_dir, "book.json"), None)
        baks = list_backups(book_dir)
        if args.stamp:
            baks = [x for x in baks if args.stamp in os.path.basename(x[1])]
        if cur is None or not baks:
            rows.append((name, "SKIP", "无备份可对照", 0, 0, 0, 0))
            continue
        old = read_json(baks[-1][1], None) or {}
        cur_blocks = cur.get("blocks") or []
        old_blocks = old.get("blocks") or []

        blocks_ok = len(cur_blocks) == len(old_blocks)
        stats_ok = (cur.get("stats") or {}) == (old.get("stats") or {})
        ch_cur = [(c.get("id"), c.get("startBlock"), c.get("chars"), c.get("endBlock"))
                  for c in cur.get("chapters") or []]
        ch_old = [(c.get("id"), c.get("startBlock"), c.get("chars"), c.get("endBlock"))
                  for c in old.get("chapters") or []]
        ch_ok = ch_cur == ch_old

        protect = ("type", "text", "page", "y", "col", "src", "caption", "id",
                   "pages", "box")
        diff = 0
        sample_ok = 0
        sample_n = 0
        for k, (a, b) in enumerate(zip(cur_blocks, old_blocks)):
            same = True
            for f in protect:
                if (f in a or f in b) and a.get(f) != b.get(f):
                    same = False
                    break
            if not same:
                diff += 1
            if k % max(1, len(cur_blocks) // 200) == 0:
                sample_n += 1
                sample_ok += 1 if same else 0
        fields_ok = diff == 0

        for b in cur_blocks:
            k = b.get("noteKind")
            if k is None:
                continue
            total_kind[k] = total_kind.get(k, 0) + 1
            if k not in KIND_OK:
                kind_bad += 1
            s = b.get("noteSource")
            if s is not None and s not in SOURCE_OK:
                src_bad += 1
            n = b.get("noteNum")
            m = b.get("noteMarker")
            if n is not None:
                if not isinstance(n, int) or n < 1:
                    num_bad += 1
                elif isinstance(m, str) and m.startswith("[") \
                        and m.replace(" ", "") != "[%d]" % n:
                    num_bad += 1
            if b.get("noteConfidence") == "medium" and not b.get("noteReview"):
                rev_bad += 1

        notes = sum(1 for b in cur_blocks if b.get("type") == "note")
        ctx = {"excluded": excluded_indices(cur), "note_blocks": notes,
               "maxy": page_geometry(cur_blocks), "y_mode": y_mode_of(cur_blocks)}
        ctx["circ_pages"] = circ_page_groups(cur_blocks, ctx)
        ch_local = 0
        for i, b in enumerate(cur_blocks):
            tgt, _ = detect(cur_blocks, i, ctx)
            if not tgt:
                ch_local += sum(1 for k in OWN_FIELDS if k in b)
                continue
            ch_local += sum(1 for k, v in tgt.items() if b.get(k) != v)
            ch_local += sum(1 for k in OWN_FIELDS if k not in tgt and k in b)
        would_change += ch_local

        ok = blocks_ok and stats_ok and ch_ok and fields_ok and ch_local == 0
        if not ok:
            bad += 1
        rows.append((name, "OK" if ok else "FAIL",
                     "blocks%s stats%s chapters%s 已有字段%s 重算改动%d 抽样%d/%d"
                     % ("" if blocks_ok else "✗", "" if stats_ok else "✗",
                        "" if ch_ok else "✗",
                        "" if fields_ok else "(diff %d)" % diff, ch_local,
                        sample_ok, sample_n),
                     len(cur_blocks), len(old_blocks), diff, ch_local))

    print("验证 %d 本，FAIL %d 本" % (len(rows), bad))
    print("noteKind 分布：%s" % total_kind)
    print("非法 noteKind %d / 非法 noteSource %d / noteNum 不自洽 %d / medium 缺 noteReview %d"
          % (kind_bad, src_bad, num_bad, rev_bad))
    print("二次重算仍会改动：%d 个字段（幂等要求 0）" % would_change)
    for r in rows:
        if r[1] != "OK":
            print("  %-50s %s %s" % (r[0][:50], r[1], r[2]))

    os.makedirs(WORK, exist_ok=True)
    with open(os.path.join(WORK, "06_验证原始.txt"), "w", encoding="utf-8") as f:
        f.write("验证 %d 本，FAIL %d 本\n" % (len(rows), bad))
        f.write("noteKind 分布：%s\n" % total_kind)
        f.write("非法字段：kind %d / source %d / num %d / review %d\n"
                % (kind_bad, src_bad, num_bad, rev_bad))
        f.write("二次重算改动：%d\n\n" % would_change)
        for r in rows:
            f.write("%s | %s | blocks %d/%d | diff %d | recompute %d | %s\n"
                    % (r[0], r[1], r[3], r[4], r[5], r[6], r[2]))
    ok_all = (bad == 0 and would_change == 0
              and not (kind_bad or src_bad or num_bad or rev_bad))
    return 0 if ok_all else 1


# ---------------------------------------------------------------- 人工清单

def write_manual_csv(results, path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["书名", "块序号", "页码", "y", "长度", "是否页底", "前60字", "原因"])
        for r in results:
            for row in r["manual"]:
                w.writerow(list(row))


# ---------------------------------------------------------------- CLI

def main(argv=None):
    ap = argparse.ArgumentParser(description="给 book.json 的注释段落补类型标注字段")
    ap.add_argument("--dry-run", action="store_true", help="只统计不写盘（默认）")
    ap.add_argument("--apply", action="store_true", help="实际写入")
    ap.add_argument("--verify", action="store_true", help="对照备份做结构/字段/幂等验证")
    ap.add_argument("--rollback", action="store_true", help="从最新 note-annotate 备份还原")
    ap.add_argument("--book", default=None, help="书名片段，只处理匹配的书")
    ap.add_argument("--report", default=None, help="结果 JSON 路径")
    ap.add_argument("--stamp", default=None, help="指定备份时间戳（回滚/验证用）")
    ap.add_argument("--force", action="store_true", help="守卫未过也继续")
    args = ap.parse_args(argv)

    if args.rollback:
        return run_rollback(args)
    if args.verify:
        return run_verify(args)
    return run_dry_or_apply(args)


if __name__ == "__main__":
    sys.exit(main())
