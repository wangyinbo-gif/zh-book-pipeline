# -*- coding: utf-8 -*-
r"""tools/toc_audit.py — 全库『目录误删』审计器（只读，仅输出报告）。

背景：bookfix.detect_toc_pages 旧判据（短行率>=0.6）把营造法式 p74/75 这类『制度』正文
表格页误判为目录页整页删除（_fix.removedTocPages）。同类误删可能在主库中静默存在，
且 gate 看不见（整页删了每页字数照样绿）。本审计对每本书：

  1) 读 pages/*.json（*_ocr2.json 或 *_text.json）取每页 OCR 行的 CJK 行数/字数；
  2) 读 book.json 的 blocks，得到『有块的页』集合，与 _fix.removedTocPages 对比；
  3) 某页在 pages 里有 >=5 行实质文本（每行 >=6 CJK 字）却在 book.json 里零块：
       - 若该页在 removedTocPages -> 用【新判据】复查行集：
             判非目录  -> 『误删实锤』（正文被当目录删了，需拼回）
             判目录但带明显反目录余味 -> 『嫌疑』（人工复核）
       - 不在 removedTocPages -> 『无标记丢失』（非目录删造成的零块，另列）

绝不修改任何书籍数据；只读 books/ 与 公开书测试/books/，只写 _工作记录/toc审计_20261126/。
运行： D:/软件开发/.venv/Scripts/python.exe tools/toc_audit.py
"""
import json
import os
import re
import sys
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
from bookfix import (_page_toc_evidence, _is_anti_toc, _TOC_SHORT_RATIO,  # noqa: E402
                     _TOC_CRAFT_RATIO, _TOC_MARK_RATIO)

try:  # 控制台可能默认 GBK，强制 UTF-8 以免书名/样本行打印崩溃
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

CJK = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf]")
PAGEFILE = re.compile(r"page_(\d+)_(ocr2|text)\.json$")
BT = chr(96)

SUBSTANTIVE_MIN_CJK = 6      # 单行实质文本的 CJK 字下限
LOSS_MIN_LINES = 5           # 触发『内容丢失』的实质行下限
SUSP_CRAFT = 0.20            # 嫌疑边界：craft 落在 [0.20, _TOC_CRAFT_RATIO)
SUSP_LONG = 0.35            # 且 tocmark 低时才计（真目录 tocmark 高）
SUSP_PROSE = 0.45           # 真目录页 prose 实测 <=0.35，超此值视为可疑


def cjk_count(t):
    return len(CJK.findall(t))


def page_lines(path):
    try:
        with open(path, encoding="utf-8") as f:
            arr = json.load(f)
    except Exception:
        return None
    out = []
    if isinstance(arr, list):
        for o in arr:
            t = ((o.get("text") if isinstance(o, dict) else str(o)) or "").strip()
            if t:
                out.append(t)
    elif isinstance(arr, dict):
        if isinstance(arr.get("lines"), list):
            for o in arr["lines"]:
                t = ((o.get("text") if isinstance(o, dict) else str(o)) or "").strip()
                if t:
                    out.append(t)
        else:
            t = (arr.get("text") or "").strip()
            if t:
                out.append(t)
    return out


def classify(lines):
    ev = _page_toc_evidence(lines)
    is_toc = ev["short"] >= _TOC_SHORT_RATIO and not _is_anti_toc(ev)
    return is_toc, _is_anti_toc(ev), ev


def borderline(ev):
    if SUSP_CRAFT <= ev["craft"] < _TOC_CRAFT_RATIO:
        return "craft=%.2f 近阈值" % ev["craft"]
    if ev["prose"] >= SUSP_PROSE:
        return "句式行占比=%.2f 偏高" % ev["prose"]
    if ev["long"] >= SUSP_LONG and ev["tocmark"] < 0.50:
        return "长行占比=%.2f 且页码点线证据偏弱(%.2f)" % (ev["long"], ev["tocmark"])
    return None


def block_pages_and_toc(book_json_path):
    try:
        with open(book_json_path, encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return None, None
    covered = set()
    for b in (data.get("blocks") or []):
        pg = b.get("page")
        if pg is not None:
            covered.add(pg)
    toc = set((data.get("_fix") or {}).get("removedTocPages") or [])
    return covered, toc


def page_files(pages_dir):
    m = {}
    if not os.path.isdir(pages_dir):
        return m
    for name in os.listdir(pages_dir):
        mo = PAGEFILE.search(name)
        if not mo:
            continue
        pg = int(mo.group(1))
        kind = mo.group(2)
        prev = m.get(pg)
        if prev is None or (prev[1] == "text" and kind == "ocr2"):
            m[pg] = (os.path.join(pages_dir, name), kind)
    return m


def audit_book(label, book_dir):
    book_json = os.path.join(book_dir, "book.json")
    if not os.path.exists(book_json):
        return {"label": label, "dir": book_dir, "error": "无 book.json", "skipped": True}
    covered, toc_removed = block_pages_and_toc(book_json)
    if covered is None:
        return {"label": label, "dir": book_dir, "error": "book.json 解析失败", "skipped": True}
    files = page_files(os.path.join(book_dir, "pages"))
    definitive, suspicious, unmarked, low_mark = [], [], [], []
    scanned = 0
    for pg, (fp, kind) in files.items():
        if pg in covered:
            continue
        scanned += 1
        lines = page_lines(fp)
        if not lines:
            continue
        subst = [t for t in lines if cjk_count(t) >= SUBSTANTIVE_MIN_CJK]
        if len(subst) < LOSS_MIN_LINES:
            continue
        is_toc, anti, ev = classify(lines)
        rec = {
            "page": pg, "n_lines": len(lines), "n_substantive": len(subst),
            "n_cjk_chars": sum(cjk_count(t) for t in lines),
            "metrics": {"short": round(ev["short"], 3), "long": round(ev["long"], 3),
                        "craft": round(ev["craft"], 3), "tocmark": round(ev["tocmark"], 3),
                        "prose": round(ev["prose"], 3)},
            "new_judge_toc": bool(is_toc),
            "sample_lines": [t for t in (subst or lines)][:12],
        }
        if pg in toc_removed:
            if anti or not is_toc:
                rec["tier"] = "误删实锤"
                definitive.append(rec)
            else:
                bl = borderline(ev)
                if bl:
                    rec["tier"] = "嫌疑"
                    rec["borderline"] = bl
                    suspicious.append(rec)
                elif ev["tocmark"] < _TOC_MARK_RATIO:
                    # 判为目录，但缺页码/点线正面证据：短名词/图注/术语表页最易踩雷，
                    # 附列供人工确认「确系目录/索引，而非正文表或术语条」（不改变三档主结论）
                    rec["tier"] = "低标记录待确认"
                    low_mark.append(rec)
        else:
            rec["tier"] = "无标记丢失"
            unmarked.append(rec)
    definitive.sort(key=lambda r: r["page"])
    suspicious.sort(key=lambda r: r["page"])
    unmarked.sort(key=lambda r: -r["n_cjk_chars"])
    return {"label": label, "dir": book_dir, "skipped": False,
            "page_files": len(files), "covered_pages": len(covered),
            "removed_toc_pages": sorted(toc_removed), "scanned_zero_block_pages": scanned,
            "definitive_wipe": definitive, "suspicious": suspicious, "unmarked_loss": unmarked,
            "low_mark_pending": low_mark,
            "counts": {"definitive": len(definitive), "suspicious": len(suspicious), "unmarked": len(unmarked),
                       "low_mark": len(low_mark)}}


def sanitize(name):
    return re.sub(r"[^\w\u4e00-\u9fff.\-]+", "_", name).strip("_")[:120]


def main():
    out_dir = os.environ.get("TOC_AUDIT_OUT") or os.path.join(ROOT, "_dist", "toc-audit")
    os.makedirs(out_dir, exist_ok=True)
    libs = [("主库", os.path.join(ROOT, "books")), ("公开书测试", os.path.join(ROOT, "公开书测试", "books"))]
    results = []
    t0 = time.time()
    for libname, base in libs:
        if not os.path.isdir(base):
            continue
        for name in sorted(os.listdir(base)):
            d = os.path.join(base, name)
            if not os.path.isdir(d) or not os.path.exists(os.path.join(d, "book.json")):
                continue
            label = "%s/%s" % (libname, name)
            try:
                r = audit_book(label, d)
            except Exception as e:
                r = {"label": label, "dir": d, "error": "异常: %s" % e,
                     "trace": traceback.format_exc()[-800:], "skipped": True}
            results.append(r)
            key = "%s__%s" % (libname, sanitize(name))
            with open(os.path.join(out_dir, key + ".json"), "w", encoding="utf-8") as f:
                json.dump(r, f, ensure_ascii=False, indent=1)
            n = r.get("counts", {})
            print("[%4.0fs] %-6s %-42s 实锤=%s 嫌疑=%s 无标记=%s 低标记=%s%s" % (
                time.time() - t0, libname, name[:42], n.get("definitive", 0),
                n.get("suspicious", 0), n.get("unmarked", 0), n.get("low_mark", 0),
                ("  ERR:" + r.get("error", "")) if r.get("error") else ""), flush=True)
    write_summary(results, out_dir)
    print("DONE books=%d in %.0fs -> %s" % (len(results), time.time() - t0, out_dir), flush=True)
    return results


def write_summary(results, out_dir):
    tier_key = {"误删实锤": "definitive_wipe", "嫌疑": "suspicious", "无标记丢失": "unmarked_loss",
                "附录·低标记目录页(待人工确认·非结论)": "low_mark_pending"}

    def rows(tier):
        out = []
        for r in results:
            if r.get("skipped"):
                continue
            for rec in r.get(tier_key[tier], []):
                out.append((r["label"], rec))
        return out

    L = ["# 全库目录误删审计汇总（20261126）", ""]
    L += ["生成: tools/toc_audit.py（只读）。判据 = 修复后的 bookfix.detect_toc_pages 反目录证据否决。", ""]
    L += ["## 总览", "", "| 书 | 页文件 | 覆盖页 | removedTocPages | 误删实锤 | 嫌疑 | 无标记丢失 | 低标记待确认 |",
          "|---|---|---|---|---|---|---|---|"]
    for r in results:
        if r.get("skipped"):
            L.append("| %s | _跳过: %s_ | | | | | | |" % (r["label"], r.get("error", "")))
            continue
        c = r["counts"]
        rt = ",".join(str(x) for x in r.get("removed_toc_pages", []))
        L.append("| %s | %d | %d | %s | %d | %d | %d | %d |" % (
            r["label"], r["page_files"], r["covered_pages"], rt or "-",
            c["definitive"], c["suspicious"], c["unmarked"], c.get("low_mark", 0)))
    L.append("")
    for tier in ["误删实锤", "嫌疑", "无标记丢失", "附录·低标记目录页(待人工确认·非结论)"]:
        rs = rows(tier)
        L += ["## %s（%d 页）" % (tier, len(rs)), ""]
        if not rs:
            L += ["_无_", ""]
            continue
        for label, rec in rs:
            if tier == "误删实锤":
                tag = "新判据判**非目录**，正文被当目录删 -> 建议拼回。"
            elif tier == "嫌疑":
                tag = "新判据判目录但仍带边界信号(%s) -> 建议人工复核。" % rec.get("borderline", "")
            elif tier.startswith("附录"):
                tag = "判为目录但缺页码/点线正面证据(tocmark<0.30)，多为图注/术语/评注页 -> 确认确系目录/索引而非正文表；存疑勿删。"
            else:
                tag = "非 removedTocPages 的零块页，存在实质文本 -> 疑似其他环节丢页。"
            m = rec["metrics"]
            L.append("### %s - p%s" % (label, rec["page"]))
            L.append("- " + tag)
            L.append("- 实质行 %d / 总行 %d / CJK字 %d | short=%.2f long=%.2f craft=%.2f tocmark=%.2f prose=%.2f" % (
                rec["n_substantive"], rec["n_lines"], rec["n_cjk_chars"],
                m["short"], m["long"], m["craft"], m["tocmark"], m["prose"]))
            L.append("- 行样本:")
            for t in rec["sample_lines"][:10]:
                L.append("  - " + BT + t.replace(BT, "'") + BT)
            L.append("")
    with open(os.path.join(out_dir, "审计汇总.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(L))


if __name__ == "__main__":
    main()
