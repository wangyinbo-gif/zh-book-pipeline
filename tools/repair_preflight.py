"""Review exact local page-surgery changes and refuse releases with unresolved books."""
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from pipeline import block_text, count_chars
from paths import ROOT as _PROJECT_ROOT
from realign_chapters import detect_json_format, dump_json_preserving

# 2026-12-03 归档后 tools 在 <root>\06_程序与配置\tools 下，parents[1] 只到 06_程序与配置，
# 不再是项目根 —— 统一取 paths.ROOT（它能自适应分组/扁平布局）。
ROOT = Path(_PROJECT_ROOT)
#: 台账相对路径（相对项目根）。2026-12-03 归档后 _工作记录 移到 05_工作记录与文档\ 下，
#: 但公仓/扁平布局仍可能是 <root>/_工作记录 —— 解析时按「分组优先、扁平回退」两处都试。
HOLD_REL = "_工作记录/20261127_1635_P0收口/待核轮次.json"
HOLD_FILE = Path("05_工作记录与文档") / HOLD_REL
ROLES = ("note", "table", "heading", "caption", "figure")


def digest(data):
    return sha256(data).hexdigest()


def encoded_book(book, raw):
    layout = detect_json_format(raw)
    newline = layout["newline"].encode("ascii")
    bom = b"\xef\xbb\xbf"
    return ((bom if raw.startswith(bom) else b"") +
            dump_json_preserving(book, layout).encode("utf-8") +
            (newline if raw.endswith(newline) else b""))


def is_live(book_dir):
    folder = Path(book_dir).resolve()
    return folder.parent == (ROOT / "books").resolve()


def roles(book):
    counts = Counter(b.get("type") for b in book["blocks"])
    counts["caption"] += sum(b.get("type") == "figure" and bool((b.get("caption") or "").strip())
                             for b in book["blocks"])
    return {k: counts[k] for k in ROLES}


def metrics(book):
    counts = roles(book)
    return {"chars": count_chars(book), "chapters": len(book.get("chapters") or []),
            "figures": counts["figure"], "captions": counts["caption"]}


def body_characters(book):
    return Counter(ch for b in book["blocks"] if b["type"] not in ("figure", "caption")
                   for ch in block_text(b) if not ch.isspace())


def block_pages(block, book):
    listed = block.get("pages")
    candidates = [block.get("page"), *(listed if isinstance(listed, list) else [])]
    pages = {p for p in candidates if type(p) is int and p > 0}
    if not pages:
        raise ValueError(f"{book}: an affected block lacks source-page attribution")
    return pages


def heading_fingerprint(block):
    return digest(json.dumps(block, sort_keys=True, ensure_ascii=False).encode("utf-8"))


def check_heading_removal(before, after, retained, declaration, book_name):
    """误标题删除的守卫：必须唯一命中一个源 heading、且不许顺带改别的标题文字或数量。"""
    if (not isinstance(declaration, dict) or set(declaration) != {"page", "sha256"}
            or type(declaration["page"]) is not int or declaration["page"] <= 0):
        raise ValueError("heading removal must identify one source page and block hash")
    headings = {i: block for i, block in enumerate(before["blocks"])
                if block.get("type") == "heading"}
    matches = [i for i, block in headings.items()
               if block.get("page") == declaration["page"]
               and block_pages(block, book_name) == {declaration["page"]}
               and heading_fingerprint(block) == declaration["sha256"]]
    if len(matches) != 1 or matches[0] in retained:
        raise ValueError("heading removal does not match one replaced source heading")
    expected = Counter(block_text(block) for i, block in headings.items() if i != matches[0])
    actual = Counter(block_text(block) for block in after["blocks"]
                     if block.get("type") == "heading")
    if expected != actual:
        raise ValueError("heading removal would also change other heading text or counts")


def describe(folder, raw, before, after, plan_bytes, retained, heading_removal=None):
    folder = Path(folder).resolve()
    touched = set()
    for idx,b in enumerate(before["blocks"]):
        if idx not in retained:
            touched.update(block_pages(b, folder.name))
    kept = set(retained.values())
    for idx,b in enumerate(after["blocks"]):
        if idx not in kept:
            touched.update(block_pages(b, folder.name))
    old, new = metrics(before), metrics(after)
    old_roles, new_roles = roles(before), roles(after)
    vanished = [r for r in ROLES if old_roles[r] and not new_roles[r]]
    if vanished or (heading_removal is None and new_roles["heading"] < old_roles["heading"]):
        raise ValueError(f"role regression: {vanished or ['heading']}")
    receipt = {"book":folder.name, "target":f"books/{folder.name}/book.json", "pages":sorted(touched),
               "before_sha256":digest(raw), "plan_sha256":digest(plan_bytes),
               "after_sha256":digest(encoded_book(after,raw)),
               "metric_deltas":{k:new[k]-old[k] for k in old},
               "removed_body":dict(body_characters(before)-body_characters(after))}
    if heading_removal is not None:
        check_heading_removal(before, after, retained, heading_removal, folder.name)
        receipt["heading_removal"] = heading_removal
    return receipt


def require_approval(path, actual):
    if not path:
        raise ValueError("main-library writes require --approval with the exact plan and change receipt")
    receipt = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if not isinstance(receipt, dict):
        raise ValueError("invalid approval receipt")
    approved_by = receipt.get("approved_by")
    evidence = receipt.get("evidence")
    if not isinstance(approved_by, str) or not approved_by.strip() or not isinstance(evidence,list) or not evidence:
        raise ValueError("approval must identify the reviewer and source evidence")
    if {k:v for k,v in receipt.items() if k not in ("approved_by","evidence")} != actual:
        raise ValueError("approval does not match exact title, hashes, pages, counters or removed content")
    linked = set()
    for row in evidence:
        if not isinstance(row,dict) or set(row)!={"path","sha256","pages"} or not isinstance(row["pages"],list):
            raise ValueError("invalid source evidence declaration")
        p = (ROOT / row["path"]).resolve()
        if not p.is_relative_to(ROOT) or not p.is_file() or digest(p.read_bytes()) != row["sha256"]:
            raise ValueError("source evidence is missing or changed")
        if any(type(n) is not int or n not in actual["pages"] for n in row["pages"]):
            raise ValueError("evidence page outside the approved change")
        linked.update(row["pages"])
    if linked != set(actual["pages"]):
        raise ValueError("every affected source page needs evidence")


def release_holds(root=None, ledger=None):
    """A changed book with an unresolved round must not be included in a new full package.

    台账来源：ledger 显式路径优先（相对路径按当前工作目录解析，符合 CLI 习惯）；
    未给出时用 root/_工作记录/20261127_1635_P0收口/待核轮次.json。
    缺失、读不了、格式错、书目对不上、仍有 held → 抛 OSError/ValueError，调用方按退出 2 处理。
    resolved 只作复核证据：要求是对象列表，不阻断发布。
    返回 {书名: 状态}（仅 held）。
    """
    base = Path(root) if root else ROOT
    if ledger:
        path = Path(ledger)
        if not path.is_absolute():
            path = Path.cwd() / path
    else:
        grouped = base / "05_工作记录与文档" / HOLD_REL
        flat = base / HOLD_REL
        path = grouped if grouped.is_file() or not flat.is_file() else flat
    if not path.is_file():
        raise ValueError("发布台账不存在：%s" % path)
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("发布台账无法解析（%s）：%s" % (path, exc))
    if not isinstance(data, dict):
        raise ValueError("发布台账格式错误（%s）：顶层不是对象" % path)
    held = data.get("held")
    if not isinstance(held, list):
        raise ValueError("发布台账格式错误（%s）：缺少 held 列表" % path)
    resolved = data.get("resolved")
    if resolved is not None and not (isinstance(resolved, list) and all(isinstance(r, dict) for r in resolved)):
        raise ValueError("发布台账格式错误（%s）：resolved 应为对象列表" % path)
    books_dir = base / "books"
    result = {}
    for row in held:
        if not isinstance(row, dict):
            raise ValueError("发布台账 held 条目不是对象：%r" % (row,))
        name = row.get("book")
        status = row.get("status")
        if not isinstance(name, str) or Path(name).name != name or name in result:
            raise ValueError("release hold book does not match a unique book directory: %r" % (name,))
        if not isinstance(status, str) or not status.strip():
            raise ValueError("release hold book lacks a readable status: %r" % (name,))
        if not (books_dir / name / "book.json").is_file():
            raise ValueError("发布台账书目对不上书库目录：%r（在 %s 下）" % (name, books_dir))
        result[name] = status
    return result
