# -*- coding: utf-8 -*-
"""page_truth.py — 真实扫描页的「按页真值」评分（方案 §6 的算分器，不含真值本身）

背景：现有 e2e 是合成页、验链路，无法回答「真实建筑书这页有没有漏行、图注配错、章首页偏移」。
本工具只负责「拿人工真值去量同一版本」，真值必须人标（`docs/PAGE-TRUTH.md` 是标注规程）；
没标的样本直接报错退出，**绝不把缺失真值当成 0 误差**。

真值文件（JSON）：
    {
      "version": 1,
      "samples": [{
        "id": "H-古建史-p120",
        "book": "中国古代建筑史（第二版）…",   # books/ 下的目录名
        "page": 120,                            # 书内页码（book.json 的 page）
        "layout": "horizontal|vertical|two-column|figure-mixed",
        "annotatedBy": "A+B", "annotatedAt": "2026-12-01",
        "lines": ["…", "…"],                    # 人工判读的每一行（含该页标题行）
        "chars": 342,                           # 人工数出的字符数（去空白）
        "chapterHead": "第3章 隋唐五代" ,        # 该页是章首页时填章标题，否则 null
        "figures": [{"bbox": [x0,y0,x1,y1], "caption": "图 3-5 …"}]  # 无图填空数组
      }]
    }

评分口径（全部按「同一本书、同一页」对 book.json 现算）：
    cel_per_page   字符错误率 = 编辑距离 / 真值字符数（都去空白、标点保留）
    line_recall    真值行被某个块覆盖的比例（行内容 6-gram 覆盖率 ≥ 0.8 记为命中）
    order_errors   真值相邻行命中块的顺序倒置次数
    chapter_delta  章首页偏差：该页被 pipeline 标成的章起点页 − 真值页（0 为对）
    figure_missed  真值有、块里没有的图（按 bbox IoU ≥ 0.5 配对）
    figure_extra   块里有、真值没有的图
    caption_bad    配上了但图注文字不一致（去空白后不完全相等）

用法：
    python tools/page_truth.py --truth truth.json --root /path/to/library
    python tools/page_truth.py --truth truth.json --list      # 只看标注完成度
退出码：0 全部可评；3 有样本未标注；4 真值/Schema 有问题。
"""
import argparse
import json
import os
import sys

NORM_DROP = " \t\r\n\u3000"


def norm(text):
    return "".join(ch for ch in (text or "") if ch not in NORM_DROP)


def char_count(text):
    return len(norm(text))


def levenshtein(a, b):
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def grams(text, n=6):
    t = norm(text)
    if len(t) <= n:
        return {t} if t else set()
    return {t[i:i + n] for i in range(len(t) - n + 1)}


def coverage(truth_line, block_text, n=6):
    """真值行有多大比例被这个块覆盖（块可能把多行并成一段，所以按真值算覆盖率）。"""
    g = grams(truth_line, n)
    if not g:
        return 0.0
    return len(g & grams(block_text, n)) / float(len(g))


def iou(a, b):
    ax0, ay0, ax1, ay1 = a
    bx0, by0, bx1, by1 = b
    ix = max(0.0, min(ax1, bx1) - max(ax0, bx0))
    iy = max(0.0, min(ay1, by1) - max(ay0, by0))
    inter = ix * iy
    area_a = max(0.0, ax1 - ax0) * max(0.0, ay1 - ay0)
    area_b = max(0.0, bx1 - bx0) * max(0.0, by1 - by0)
    union = area_a + area_b - inter
    return inter / union if union > 0 else 0.0


def box_of(block):
    """figure 的 box 在书稿里可能是 list，也可能是字符串形式的 list（实测两种都有）。"""
    b = block.get("box")
    if isinstance(b, str):
        try:
            b = json.loads(b.replace("'", '"'))
        except ValueError:
            return None
    return b if isinstance(b, list) and len(b) == 4 else None


def page_blocks(book, page):
    """页码在书稿里是字符串（"12"），真值里是整数，比较前统一。"""
    want = str(page).strip()
    return [b for b in (book.get("blocks") or [])
            if isinstance(b, dict) and str(b.get("page")).strip() == want]


def score_sample(sample, book, root):
    """返回该样本的指标；真值不全时抛 ValueError（由上层转成「未标注」）。"""
    lines = sample.get("lines") or []
    chars = sample.get("chars")
    if not lines or not chars:
        raise ValueError("样本 %s 未标注（lines/chars 为空）" % sample.get("id"))

    blocks = page_blocks(book, sample["page"])
    texts = [b.get("text") or "" for b in blocks if b.get("type") in ("paragraph", "heading", "list")]
    figs = [b for b in blocks if b.get("type") == "figure"]

    pipeline_text = "".join(texts)
    truth_text = "".join(lines)
    truth_len = len(norm(truth_text))
    dist = levenshtein(norm(truth_text), norm(pipeline_text))
    cer = dist / float(truth_len or 1)
    # 人工数的字符数与「标注行拼起来」的长度应当一致；不一致说明标注漏了行或多数了字
    chars_mismatch = truth_len - int(chars)

    # 行召回 + 顺序：每个真值行找覆盖最高的块
    hits, matched_idx = 0, []
    for ln in lines:
        best, best_i = 0.0, -1
        for i, t in enumerate(texts):
            c = coverage(ln, t)
            if c > best:
                best, best_i = c, i
        if best >= 0.8:
            hits += 1
            matched_idx.append(best_i)
    order_errors = sum(1 for i in range(1, len(matched_idx)) if matched_idx[i] < matched_idx[i - 1])

    # 章首页：该页是否被标成某章的起点
    ch_delta = None
    if sample.get("chapterHead"):
        starts = [c for c in (book.get("chapters") or [])
                  if str(c.get("startPage")).strip() == str(sample["page"]).strip()]
        ch_delta = 0 if starts else -1  # -1＝该页没有被标成章起点

    # 图：先按图注文字配（真值最可靠的锚），配不上再看 bbox 重叠（bbox 可选）
    truth_figs = sample.get("figures") or []
    used, missed, caption_bad = set(), 0, 0
    for tf in truth_figs:
        cap = norm(tf.get("caption") or "")
        best_j, mismatch = -1, False
        for j, f in enumerate(figs):
            if j in used:
                continue
            fcap = norm(f.get("caption") or "")
            if cap and fcap and (cap == fcap or cap in fcap or fcap in cap):
                best_j = j
                break
        if best_j < 0:
            for j, f in enumerate(figs):
                if j in used:
                    continue
                fcap = norm(f.get("caption") or "")
                if cap and fcap and coverage(cap, fcap) >= 0.8:
                    best_j, mismatch = j, True
                    break
        if best_j < 0 and tf.get("bbox"):
            best, cand = 0.0, -1
            for j, f in enumerate(figs):
                if j in used:
                    continue
                s = iou(tf["bbox"], box_of(f) or [0, 0, 0, 0])
                if s > best:
                    best, cand = s, j
            if cand >= 0 and best >= 0.5:
                best_j, mismatch = cand, True
        if best_j >= 0:
            used.add(best_j)
            if mismatch or cap != norm(figs[best_j].get("caption") or ""):
                caption_bad += 1
        else:
            missed += 1
    extra = len(figs) - len(used)

    return {
        "id": sample.get("id"), "book": sample.get("book"), "page": sample["page"],
        "layout": sample.get("layout"),
        "cer": round(cer, 4), "charErrors": dist, "truthChars": truth_len,
        "charsMismatch": chars_mismatch,
        "lineRecall": round(hits / float(len(lines)), 4), "lines": len(lines), "linesHit": hits,
        "orderErrors": order_errors,
        "chapterDelta": ch_delta,
        "figureTruth": len(truth_figs), "figureMissed": missed, "figureExtra": extra,
        "captionMismatch": caption_bad,
    }


def load_truth(path):
    with open(path, encoding="utf-8") as f:
        doc = json.load(f)
    if not isinstance(doc, dict) or not isinstance(doc.get("samples"), list):
        raise ValueError("真值文件缺 samples 数组")
    return doc


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--truth", required=True)
    ap.add_argument("--root", default=os.environ.get("BOOKROOT") or os.getcwd())
    ap.add_argument("--out", default=None)
    ap.add_argument("--list", action="store_true", help="只列样本与标注完成度，不算分")
    args = ap.parse_args()

    try:
        doc = load_truth(args.truth)
    except (OSError, ValueError) as e:
        print("STOP 真值文件不可用：%s" % e)
        return 4

    rows, unannotated = [], []
    for s in doc["samples"]:
        if args.list:
            ok = bool(s.get("lines")) and bool(s.get("chars"))
            print("%-28s %-14s p%-4s %s" % (s.get("id"), s.get("layout"), s.get("page"),
                                            "已标" if ok else "缺 lines/chars"))
            continue
        bj = os.path.join(args.root, "books", s.get("book", ""), "book.json")
        if not os.path.isfile(bj):
            print("STOP 找不到书稿：%s" % bj)
            return 4
        with open(bj, encoding="utf-8") as f:
            book = json.load(f)
        try:
            rows.append(score_sample(s, book, args.root))
        except ValueError as e:
            unannotated.append(str(e))

    if args.list:
        return 0 if not unannotated else 3

    if unannotated:
        for msg in unannotated:
            print("未标注：%s" % msg)
        print("有 %d 个样本未标注，拒绝出分（缺真值≠0 误差）" % len(unannotated))
        return 3
    if not rows:
        print("STOP 没有可评样本")
        return 4

    print("%-24s %-13s %6s %8s %7s %6s %5s %5s %5s" % (
        "样本", "版式", "页", "CER", "行召回", "倒置", "章偏", "漏图", "错注"))
    for r in rows:
        print("%-24s %-13s %6s %8.2f%% %7.2f%% %6d %5s %5d %5d" % (
            r["id"], r["layout"], r["page"], r["cer"] * 100, r["lineRecall"] * 100,
            r["orderErrors"], "-" if r["chapterDelta"] is None else r["chapterDelta"],
            r["figureMissed"], r["captionMismatch"]))

    if args.out:
        with open(args.out, "w", encoding="utf-8", newline="\n") as f:
            json.dump({"root": args.root, "rows": rows}, f, ensure_ascii=False, indent=1)
        print("写出 %s" % args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
