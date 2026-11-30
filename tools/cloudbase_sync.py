# -*- coding: utf-8 -*-
"""把本地目录增量同步到 CloudBase 静态托管（站点根）。

设计要点（都是踩过的坑，别改）：
  1. 绝不使用 tcb hosting deploy --prune —— 远端有 __auth/* 与 cloud-admin/index.html
     六个系统文件，--prune 会把它们一起删掉（拆登录页/管理后台）。
     删除由本脚本按文件逐个调用 `hosting delete` 完成，并有保护前缀与数量上限。
  2. deploy --verify 在万级文件的 bucket 上不可信（报 missing 几乎全部）。
     字节级校验走 HTTP GET + sha256（带 ?v= 绕 CDN），按样本或全量。
  3. 上传只上传「新增 + 修改」：把它们硬链接进临时目录再一次 deploy，
     避免 17,714 个文件全量重传（全量约 24 分钟，增量通常几十秒）。
  4. 站点访问路径 = 对象 key。key 一律相对路径、正斜杠、无前导斜杠。
     目录结构与站点路径不一致会整站破图（图片靠 __ASSET_DIR__ 拼 books/<hash>/）。
  5. 差异判定优先用 MD5 vs 远端 ETag（COS 单段上传的 ETag 就是内容 MD5），
     体积相同但内容改了也能抓到。ETag 不可信时（大面积对不上）自动退回比体积并告警。
     本地 MD5 存在 state 里按 (size, mtime) 复用，重复跑不会反复读 2.3 GB。

用法：
    python tools\\cloudbase_sync.py                       # 演练：只算差异、出清单
    python tools\\cloudbase_sync.py --apply --yes          # 真执行（含删除）
    python tools\\cloudbase_sync.py --delete off --apply   # 只加不删
    python tools\\cloudbase_sync.py --self-test            # 不联网自检

默认是「演练」：不加 --apply 只输出变更清单，不写远端。
"""

import argparse
import fnmatch
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

CONFIG_NAME = "cloudbase_sync.local.json"


def _local_config():
    """读取运行方自己的配置（环境 ID、源目录、站点地址）。

    优先级：环境变量 > `tools/cloudbase_sync.local.json` > 空。
    该 json 不入公仓（见 .gitignore 的 `tools/*.local.json`），这样同一份代码在私库与公仓一致，
    而具体环境不写进源码。
    """
    cfg = {}
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), CONFIG_NAME)
    if os.path.isfile(path):
        try:
            with open(path, encoding="utf-8-sig") as f:
                cfg = json.load(f) or {}
        except (OSError, ValueError) as exc:
            raise SystemExit("STOP 读不了 %s：%s" % (path, exc))
    return cfg


_CFG = _local_config()

DEFAULT_TCB = os.environ.get("CLOUDBASE_TCB") or os.path.expanduser(
    r"~\.workbuddy\binaries\node\cli-connector-packages\tcb.cmd")
DEFAULT_ENV = os.environ.get("CLOUDBASE_ENV") or str(_CFG.get("env") or "")
DEFAULT_SRC = os.environ.get("SYNC_SRC") or str(
    _CFG.get("src") or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                    "_dist", "离线版"))
DEFAULT_BASE = os.environ.get("CLOUDBASE_BASE_URL") or str(_CFG.get("baseUrl") or "")
WORK_DIR = os.environ.get("SYNC_WORK_DIR") or str(
    _CFG.get("workDir") or os.path.join(tempfile.gettempdir(), "cloudbase-sync"))

# 远端系统文件：只读，不删、不覆盖
PROTECT = ("__auth/", "cloud-admin/")

# 默认忽略（本地噪声，永远不该上站）
IGNORE = [
    ".DS_Store", "Thumbs.db", "desktop.ini",
    "*.tmp", "*.log", "*.bak", "*.bak_*", "~$*", "*.swp",
    ".git/", ".gitignore", "node_modules/", "__pycache__/", "*.pyc",
]

MD5_RE = re.compile(r"^[0-9a-f]{32}$")
# 体积相同也要比内容的扩展名（小、贵在漏判）；图/字体等二进制不走这条路
TEXT_EXT = (".html", ".htm", ".js", ".css", ".json", ".txt", ".md", ".xml", ".svg")
ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
BLOCK_MARK = "PROGRAM BLOCKED BY SECURITY POLICY"


# ---------------------------------------------------------------- 工具

def h_now():
    return time.strftime("%Y%m%d_%H%M%S")


def sha256_file(path, chunk=1 << 20):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(chunk)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def md5_file(path, chunk=1 << 20):
    """COS 的 ETag 对单段上传就是内容 MD5，用它和远端对账。"""
    h = hashlib.md5()
    with open(path, "rb") as f:
        while True:
            b = f.read(chunk)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def norm_key(rel):
    return rel.replace("\\", "/").lstrip("/")


def human(n):
    n = float(n)
    for u in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or u == "TB":
            return "%d B" % n if u == "B" else "%.1f %s" % (n, u)
        n /= 1024.0


class AuthError(RuntimeError):
    """CLI 登录态缺失，需要人工在浏览器授权。"""


class CliBlocked(RuntimeError):
    """CLI 进程被安全策略/环境挡住，起不来。"""


# ---------------------------------------------------------------- 忽略规则

class Ignorer:
    """gitignore 风格的最小实现：注释 / 空行 / ! 反选 / 目录尾斜杠 / fnmatch。"""

    def __init__(self, patterns):
        self.rules = []
        for raw in patterns:
            p = raw.strip()
            if not p or p.startswith("#"):
                continue
            neg = p.startswith("!")
            if neg:
                p = p[1:].strip()
            dironly = p.endswith("/")
            p = p.rstrip("/")
            self.rules.append((p, neg, dironly))

    def match(self, key):
        ignored = False
        parts = key.split("/")
        for pat, neg, dironly in self.rules:
            hit = False
            if "/" in pat:
                hit = fnmatch.fnmatchcase(key, pat) or fnmatch.fnmatchcase(key, pat + "/*")
            else:
                for i, seg in enumerate(parts):
                    if fnmatch.fnmatchcase(seg, pat):
                        if dironly and i == len(parts) - 1:
                            continue  # 目录规则不匹配同名文件
                        hit = True
                        break
            if hit:
                ignored = not neg
        return ignored


def load_ignore(args):
    pats = list(IGNORE)
    if args.ignore:
        pats += [p for p in args.ignore.split(",") if p.strip()]
    if args.ignore_file and os.path.exists(args.ignore_file):
        with open(args.ignore_file, encoding="utf-8-sig") as f:
            pats += f.read().splitlines()
    return Ignorer(pats)


# ---------------------------------------------------------------- 清单

def walk_local(src, prefix, ign):
    """返回 (managed, present)。

    managed：符合忽略规则、参与同步的文件。
    present：目录里实际存在的全部文件（含被忽略的）。
    删除判定必须用 present —— 忽略的语义是「不管理」，不是「删掉」。
    """
    managed, present = {}, {}
    src = os.path.abspath(src)
    for dp, dns, fns in os.walk(src):
        dns[:] = [d for d in dns
                  if not ign.match(norm_key(os.path.relpath(os.path.join(dp, d), src)) + "/")]
        for fn in fns:
            full = os.path.join(dp, fn)
            rel = norm_key(os.path.relpath(full, src))
            try:
                st = os.stat(full)
            except OSError:
                continue
            key = (prefix + rel) if prefix else rel
            rec = {"size": st.st_size, "mtime": int(st.st_mtime), "path": full}
            present[key] = rec
            if not ign.match(rel):
                managed[key] = rec
    return managed, present


def parse_remote_json(text):
    """兼容几种可能的 --json 形状：顶层数组 / {files|data|list|items|Contents}。"""
    text = (text or "").strip()
    if not text:
        return None
    starts = [p for p in (text.find("["), text.find("{")) if p >= 0]
    if not starts:
        return None
    try:
        data, _ = json.JSONDecoder().raw_decode(text[min(starts):])
    except Exception:
        return None
    items = data
    if isinstance(data, dict):
        for k in ("files", "data", "list", "items", "FileList", "Contents"):
            v = data.get(k)
            if isinstance(v, list):
                items = v
                break
            if isinstance(v, dict):
                for k2 in ("files", "list", "items", "Contents"):
                    if isinstance(v.get(k2), list):
                        items = v[k2]
                        break
    if not isinstance(items, list):
        return None
    out = {}
    for it in items:
        if not isinstance(it, dict):
            continue
        key = it.get("key") or it.get("Key") or it.get("name") or it.get("path")
        if not key:
            continue
        key = norm_key(str(key))
        size = it.get("size", it.get("Size"))
        etag = it.get("eTag") or it.get("etag") or it.get("ETag") or it.get("md5")
        mtime = it.get("lastModified") or it.get("LastModified") or it.get("mtime")
        try:
            size = int(size) if size is not None else -1
        except (TypeError, ValueError):
            size = -1
        out[key] = {"size": size, "etag": (str(etag).strip('"').lower() if etag else ""),
                    "mtime": str(mtime or "")}
    return out


def parse_table_log(text):
    """解析 `tcb hosting list` 的表格输出（含 ANSI 颜色码）。"""
    out = {}
    for line in ANSI_RE.sub("", text).splitlines():
        if not line.startswith("│"):
            continue
        cols = [c.strip() for c in line.strip("│").split("│")]
        if len(cols) < 5 or not cols[0].isdigit():
            continue
        key = norm_key(cols[1])
        etag = cols[3].strip('"').lower()
        try:
            kb = float(cols[4])
            size = int(round(kb * 1024))
        except ValueError:
            size = -1
        out[key] = {"size": size, "etag": etag, "mtime": cols[2], "approx": True}
    return out


def run_cli(args, cmd, timeout=None):
    """流式跑 tcb 并把关键行实时打出来。

    设备授权是人工环节：tcb 会在几分钟里静静等着人点浏览器。
    一次性 capture_output 的话用户看不到链接，只能去翻 stderr 文件。
    这里把 cli-auth 链接、成功标记、错误行实时 echo 出来。
    """
    timeout = timeout or args.cli_timeout
    print("→ %s" % " ".join(cmd))
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         text=True, encoding="utf-8", errors="replace", bufsize=1)
    buf, t0, shown = [], time.time(), False
    while True:
        line = p.stdout.readline()
        if not line:
            break
        buf.append(line)
        s = line.rstrip()
        if "cli-auth" in s:
            print("\n  ┌─ 需要人工授权 ─────────────────────────────")
            print("  │ 浏览器打开：%s" % s.replace("Open this authorization URL in your browser:", "").strip())
            print("  └────────────────────────────────────────────\n")
            shown = True
        elif s.startswith(("√", "×", "Error", "error")) or "LIST_FILE_FAILED" in s:
            print("   | %s" % s)
        if time.time() - t0 > timeout:
            p.kill()
            buf.append("\n[超时] CLI 超过 %d 秒未结束（大概率停在设备授权页没人点）\n" % timeout)
            break
    p.wait()
    if shown:
        print("   （授权后本次命令会自动继续；超时则重跑本脚本）")
    return p.returncode, "".join(buf)


def load_remote(args):
    """远端清单。优先级：--remote-cache > 实时 CLI > --remote-state 兜底。"""
    if args.remote_cache and os.path.exists(args.remote_cache):
        # utf-8-sig：PowerShell 的 Out-File -Encoding utf8 会写 BOM，
        # 带 BOM 时 raw.lstrip() 不以 { 开头，会被误判成「缓存无法解析」。
        with open(args.remote_cache, encoding="utf-8-sig", errors="replace") as f:
            raw = f.read()
        data = parse_remote_json(raw) if raw.lstrip().startswith(("{", "[")) else parse_table_log(raw)
        if data:
            return data, "cache:%s" % os.path.basename(args.remote_cache)
        raise RuntimeError("远端缓存无法解析：%s" % args.remote_cache)

    cmd = [args.tcb, "hosting", "list", "--json", "-e", args.env]
    p_rc, blob = run_cli(args, cmd)

    # 先看有没有拿到清单：拿到了就不该因为输出里出现授权链接而误判
    data = parse_remote_json(blob)
    if data is None:
        data = parse_table_log(blob)
    if data:
        return data, "cli"

    # 没拿到清单 → 归因（顺序有讲究：先具体后笼统）
    if "Authorization login successful" in blob:
        raise AuthError(
            "设备授权已成功，但没等到清单就结束了——多半是 `--cli-timeout` 到点把进程 kill 了。\n"
            "  凭据一般已落盘（`~/.config/.cloudbase/auth.json`，有效期 2 小时），\n"
            "  直接重跑本脚本即可，不会再要求授权；还弹就加 `--cli-timeout 900`。")
    if "LIST_FILE_FAILED" in blob or "No valid identity found" in blob:
        raise AuthError("CLI 报 LIST_FILE_FAILED（登录后未生效，tcb 常见）。\n"
                        "  先跑一次 `tcb login` 完成授权，再单独跑一次本脚本；\n"
                        "  仍是此错就 `tcb hosting detail -e %s` 确认静态托管已开通。\n%s"
                        % (args.env, blob.strip()[-400:]))
    if "cli-auth" in blob or "No valid identity information" in blob:
        url = ""
        for tok in blob.split():
            if tok.startswith("https://") and "cli-auth" in tok:
                url = tok
        raise AuthError("CLI 登录态失效，先在浏览器完成授权再重跑：\n  %s"
                        % (url or blob.strip()[:400]))
    if BLOCK_MARK in blob:
        raise CliBlocked(
            "tcb CLI 启动时被安全策略挡下（reg.exe 在黑名单里），整条命令起不来。\n"
            "  解决：安全中心 → 命令安全 → 程序黑名单，把 reg.exe 移出；\n"
            "        或在普通 PowerShell/CMD 里手动跑一次本脚本。\n"
            "  不影响演练：加 --remote-cache 指向已有清单即可。")
    if args.remote_state and os.path.exists(args.remote_state):
        with open(args.remote_state, encoding="utf-8") as f:
            st = json.load(f).get("files", {})
        fake = {k: {"size": v.get("size", -1), "etag": v.get("etag", ""), "mtime": ""}
                for k, v in st.items()}
        print("   ！实时清单取不到（rc=%d），退用上次 state 近似对账" % p_rc)
        return fake, "state:%s" % os.path.basename(args.remote_state)
    raise CliBlocked("远端清单为空或无法解析（rc=%d）。尾部输出：\n%s"
                     % (p_rc, blob.strip()[-500:]))


# ---------------------------------------------------------------- 摘要

def md5_map(local, state, workers):
    """算本地 MD5，按 (size, mtime) 命中 state 的直接复用。返回 (map, 新算数量)。"""
    md5s, need = {}, []
    for k, v in local.items():
        st = state.get(k) or {}
        if st.get("md5") and st.get("size") == v["size"] and st.get("mtime") == v["mtime"]:
            md5s[k] = st["md5"]
        else:
            need.append(k)
    if need:
        with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
            for k, h in zip(need, ex.map(lambda x: md5_file(local[x]["path"]), need)):
                md5s[k] = h
    return md5s, len(need)


def etag_is_md5(rec):
    return bool(rec and MD5_RE.match(rec.get("etag") or ""))


# ---------------------------------------------------------------- 差异

def _classify(local, remote, state, md5s, use_etag, tol=0):
    add, mod, same, conflict = [], [], [], []
    for key, info in sorted(local.items()):
        r = remote.get(key)
        if r is None:
            add.append(key)
            continue
        if use_etag and etag_is_md5(r) and md5s.get(key):
            equal = (r["etag"] == md5s[key])
        else:
            # 默认严格等比（tol=0）：曾用 ±512 B 容差，结果 index.html 只加了 113 B 的
            # 「复习笔记」入口被判成未变，线上一直没更新。文本小改必须按字节数判。
            equal = (r["size"] >= 0 and abs(r["size"] - info["size"]) <= tol)
            # 体积相等 ≠ 内容相等：版本.txt 就是 666 B 改字后仍是 666 B，靠体积永远抓不到。
            # 文本类总量才 100 MB 出头，宁可每次现算 MD5 也不留这个盲区。
            if equal and use_etag and etag_is_md5(r) and key.lower().endswith(TEXT_EXT):
                h = md5s.get(key) or md5_file(info["path"])
                md5s[key] = h
                equal = (r["etag"] == h)
        if equal:
            same.append(key)
        else:
            mod.append(key)
            st = state.get(key) or {}
            local_changed = bool(st) and (st.get("md5") != md5s.get(key)
                                          or st.get("size") != info["size"])
            remote_changed = bool(st) and bool(st.get("etag")) and r.get("etag") \
                and r["etag"] != st["etag"]
            if local_changed and remote_changed:
                conflict.append({"key": key, "kind": "both-changed",
                                 "note": "本地与远端自上次同步后都变了"})
    return add, mod, same, conflict


def diff(local, remote, state, prefix, ign, present=None, md5s=None, tol=0):
    present = present if present is not None else local
    md5s = md5s or {}
    add, mod, same, conflict = _classify(local, remote, state, md5s, True, tol)

    # ETag 可靠性探针：体积相同却 MD5 大面积对不上，说明远端 ETag 不是内容 MD5
    pairs = [k for k in local if k in remote and etag_is_md5(remote[k])
             and remote[k]["size"] == local[k]["size"]]
    sample = pairs[::max(1, len(pairs) // 200)][:200] if pairs else []
    bad = sum(1 for k in sample if md5s.get(k) and md5s[k] != remote[k]["etag"])
    etag_reliable = True
    if len(sample) >= 20 and bad / float(len(sample)) > 0.2:
        etag_reliable = False
        add, mod, same, conflict = _classify(local, remote, state, md5s, False, tol)

    # 体积相同、但 state 记录的远端 ETag 变了：远端被人改过，值得提醒
    remote_touched = []
    for key in same:
        st = state.get(key) or {}
        r = remote.get(key) or {}
        if st.get("etag") and r.get("etag") and r["etag"] != st["etag"]:
            remote_touched.append(key)

    dels, ignored_remote = [], []
    for key in sorted(remote.keys()):
        if prefix and not key.startswith(prefix):
            continue
        if any(key == p.rstrip("/") or key.startswith(p) for p in PROTECT):
            continue
        if key in present:
            if key not in local:
                ignored_remote.append(key)   # 本地有但被忽略：不删，只提示
            continue
        dels.append(key)

    return {"add": add, "mod": mod, "same": same, "del": dels,
            "conflict": conflict, "ignored_remote": ignored_remote,
            "remote_touched": remote_touched,
            "etag_reliable": etag_reliable, "etag_probe": (bad, len(sample))}


# ---------------------------------------------------------------- 执行

def make_staging(files, local, prefix, staging_root):
    """把待传文件硬链接进临时目录，保持相对结构；跨卷退化为复制。"""
    if os.path.isdir(staging_root):
        shutil.rmtree(staging_root, ignore_errors=True)
    os.makedirs(staging_root, exist_ok=True)
    linked = copied = 0
    for key in files:
        rel = key[len(prefix):] if prefix and key.startswith(prefix) else key
        dst = os.path.join(staging_root, rel.replace("/", os.sep))
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        src = local[key]["path"]
        try:
            os.link(src, dst)
            linked += 1
        except OSError:
            shutil.copy2(src, dst)
            copied += 1
    return linked, copied


def tcb_deploy(args, staging_root, cloud_path):
    cmd = [args.tcb, "hosting", "deploy", staging_root, cloud_path,
           "-e", args.env, "--concurrency", str(args.concurrency),
           "--retry-count", str(args.retry), "--retry-interval", str(args.retry_interval)]
    print("→ 上传：%s" % " ".join(cmd))
    t0 = time.time()
    p = subprocess.run(cmd, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    out = ((p.stdout or "") + "\n" + (p.stderr or "")).strip()
    return p.returncode, out, time.time() - t0


def tcb_delete(args, key):
    cmd = [args.tcb, "hosting", "delete", key, "-e", args.env, "--json"]
    last = ""
    for i in range(1, args.retry + 1):
        p = subprocess.run(cmd, capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
        if p.returncode == 0:
            return True, ""
        last = ((p.stdout or "") + (p.stderr or "")).strip()[:400]
        time.sleep(max(0.5, args.retry_interval / 1000.0) * i)
    return False, last


def verify_http(args, local, keys, md5s=None):
    """抽样/全量做字节级校验：GET 带 ?v= 绕 CDN，比 sha256。"""
    if not args.base_url or not keys:
        return None
    base = args.base_url.rstrip("/") + "/"
    ok, bad = [0], []
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def one(key):
        url = base + urllib.parse.quote(key) + "?v=%d" % int(time.time())
        req = urllib.request.Request(url, headers={"User-Agent": "cloudbase-sync/1.0",
                                                  "Cache-Control": "no-cache"})
        try:
            with opener.open(req, timeout=60) as r:
                data = r.read()
            if hashlib.sha256(data).hexdigest() == sha256_file(local[key]["path"]):
                return key, True, ""
            return key, False, "hash 不一致（%d vs %d 字节）" % (len(data), local[key]["size"])
        except Exception as e:
            return key, False, str(e)[:120]

    with ThreadPoolExecutor(max_workers=max(1, args.concurrency)) as ex:
        for key, good, why in ex.map(one, keys):
            if good:
                ok[0] += 1
            else:
                bad.append((key, why))
    return {"ok": ok[0], "bad": bad}


# ---------------------------------------------------------------- 报告

def write_report(path, ctx):
    d = ctx["d"]
    L = []
    L.append("# CloudBase 同步报告（%s）\n" % ctx["ts"])
    L.append("| 项 | 值 |\n| --- | --- |")
    L.append("| 源目录 | `%s` |" % ctx["src"])
    L.append("| 目标环境 | `%s` |" % ctx["env"])
    L.append("| 站点前缀 | `%s` |" % (ctx["prefix"] or "/（根）"))
    L.append("| 远端清单来源 | %s |" % ctx["remote_src"])
    L.append("| 模式 | %s |" % ("执行（--apply）" if ctx["apply"] else "演练（dry-run）"))
    L.append("| 本地文件 | %d（%s） |" % (ctx["n_local"], human(ctx["bytes_local"])))
    L.append("| 远端文件 | %d |" % ctx["n_remote"])
    L.append("| 新增 | %d |" % len(d["add"]))
    L.append("| 修改 | %d |" % len(d["mod"]))
    L.append("| 未变 | %d |" % len(d["same"]))
    L.append("| 待删 | %d |" % len(d["del"]))
    L.append("| 冲突 | %d |" % len(d["conflict"]))
    if ctx.get("diff_mode") == "size":
        tol = ctx.get("size_tolerance", 0)
        judge = "体积（±%d B，未读内容）" % tol if tol else "体积（严格等比，未读内容）"
    elif d["etag_reliable"]:
        judge = "MD5 vs 远端 ETag"
    else:
        judge = "体积（ETag 不可信，probe %d/%d 不符）" % d["etag_probe"]
    L.append("| 差异判据 | %s |" % judge)
    L.append("| 判据档位 | %s |" % ctx.get("diff_mode", "auto"))
    L.append("| 保护前缀 | %s |" % "、".join("`%s`" % p for p in PROTECT))
    L.append("")
    if ctx.get("notes"):
        L.append("## 说明\n")
        for n in ctx["notes"]:
            L.append("- %s" % n)
        L.append("")
    if d["conflict"]:
        L.append("## 冲突（按 `--on-conflict %s` 处理）\n" % ctx["on_conflict"])
        for c in d["conflict"][:50]:
            L.append("- `%s` — %s" % (c["key"], c["note"]))
        L.append("")
    if d["del"]:
        L.append("## 待删除（前 50 条）\n")
        for k in d["del"][:50]:
            L.append("- `%s`" % k)
        L.append("\n> 完整清单见 `plan_%s.json`。保护前缀 `__auth/`、`cloud-admin/` 永不删除。\n"
                 % ctx["stamp"])
    if d.get("ignored_remote"):
        L.append("## 被忽略规则挡住、但远端仍存在（不删）\n")
        for k in d["ignored_remote"][:30]:
            L.append("- `%s`" % k)
        L.append("\n> 忽略 = 不管理，不等于删除。要清掉请单独执行 `tcb hosting delete`。\n")
    if len(d["add"]) + len(d["mod"]) > 0:
        L.append("## 待上传（前 50 条）\n")
        for k in (d["add"] + d["mod"])[:50]:
            L.append("- `%s`" % k)
        L.append("")
    if d.get("remote_touched"):
        L.append("## 远端被改过、但本地未变（体积相同，未覆盖）\n")
        for k in d["remote_touched"][:20]:
            L.append("- `%s`" % k)
        L.append("\n> 这些文件远端 ETag 与上次同步时不同。若远端改动需要保留，先备份再决定是否覆盖。\n")
    if ctx.get("result"):
        L.append("## 执行结果\n")
        L.append("| 项 | 值 |\n| --- | --- |")
        for k, v in ctx["result"].items():
            L.append("| %s | %s |" % (k, v))
        L.append("")
    if ctx.get("verify"):
        v = ctx["verify"]
        L.append("## 字节级校验\n")
        L.append("- 通过 %d / 失败 %d" % (v["ok"], len(v["bad"])))
        for k, why in v["bad"][:20]:
            L.append("- ✗ `%s` — %s" % (k, why))
        L.append("")
    if ctx["fail"]:
        L.append("## 失败清单\n")
        for k, why in ctx["fail"][:50]:
            L.append("- `%s` — %s" % (k, why))
        L.append("")
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(L) + "\n")


# ---------------------------------------------------------------- 自检

def self_test():
    """不联网验证：差异分类、保护前缀、忽略语义、质量闸。"""
    ok = [0]

    def chk(name, cond, extra=""):
        print("  %s %s%s" % ("PASS" if cond else "FAIL", name, ("  " + extra) if extra else ""))
        if cond:
            ok[0] += 1
        else:
            raise SystemExit("自检失败：%s" % name)

    root = tempfile.mkdtemp(prefix="cbsync_")
    try:
        write = lambda rel, text: (os.makedirs(os.path.dirname(os.path.join(root, rel)) or root,
                                              exist_ok=True),
                                   open(os.path.join(root, rel), "w", encoding="utf-8").write(text))
        write("index.html", "hello")
        write("books/a/1.webp", "img1")
        write("books/b/gone.webp", "bye")
        write("x/old.bak_20260101", "backup")

        ign = Ignorer(IGNORE)
        local, present = walk_local(root, "", ign)
        chk("忽略规则挡住 .bak_ 备份", "x/old.bak_20260101" in present
            and "x/old.bak_20260101" not in local,
            "managed=%d present=%d" % (len(local), len(present)))

        m1 = md5_file(os.path.join(root, "index.html"))
        remote = {
            "index.html": {"size": 5, "etag": m1, "mtime": ""},                 # 同
            "books/a/1.webp": {"size": 4, "etag": "0" * 32, "mtime": ""},       # 改
            "books/c/2.webp": {"size": 9, "etag": "1" * 32, "mtime": ""},       # 远端多余
            "x/old.bak_20260101": {"size": 6, "etag": "2" * 32, "mtime": ""},   # 本地有但被忽略
            "__auth/login.html": {"size": 1, "etag": "3" * 32, "mtime": ""},    # 受保护
            "cloud-admin/index.html": {"size": 1, "etag": "4" * 32, "mtime": ""},
        }
        md5s, _ = md5_map(local, {}, 4)
        d = diff(local, remote, {}, "", ign, present, md5s)
        chk("内容未变判为 same（体积相同）", "index.html" in d["same"], str(d["same"])[:60])
        chk("内容变了判为 mod（体积同为 4 字节）", "books/a/1.webp" in d["mod"])
        chk("远端多余判为 del", "books/c/2.webp" in d["del"])
        chk("被忽略文件远端残留不删", "x/old.bak_20260101" in d["ignored_remote"]
            and "x/old.bak_20260101" not in d["del"])
        chk("保护前缀不删", not any(k.startswith(PROTECT) for k in d["del"]))
        chk("待删不含受保护项", all(not k.startswith("__auth/") and
                                    not k.startswith("cloud-admin/") for k in d["del"]))

        # 质量闸：删 1 / 远端 5 = 20% > 5%
        ratio = len(d["del"]) / float(len(remote))
        chk("质量闸阈值可算出 >5%", ratio > 0.05, "ratio=%.0f%%" % (ratio * 100))

        # 冲突：state 里记的 etag 与远端不同，且本地也变了
        state = {"books/a/1.webp": {"size": 99, "md5": "f" * 32, "etag": "e" * 32}}
        d2 = diff(local, remote, state, "", ign, present, md5s)
        chk("双边改动识别为冲突", any(c["key"] == "books/a/1.webp" for c in d2["conflict"]))

        # 回归：体积只差几十字节也算改了（曾是 ±512 B 容差，把 index.html 的小改动吃掉）
        write("small.html", "x" * 120)
        remote3 = {"small.html": {"size": 113, "etag": "not-an-md5-value", "mtime": ""}}
        d3 = diff({"small.html": {"path": os.path.join(root, "small.html"),
                                  "size": 120, "mtime": 0}},
                  remote3, {}, "", ign, None, {}, 0)
        chk("体积差 7 B 判为 mod（严格等比）", d3["mod"] == ["small.html"], str(d3["mod"]))
        d4 = diff({"small.html": {"path": os.path.join(root, "small.html"),
                                  "size": 120, "mtime": 0}},
                  remote3, {}, "", ign, None, {}, 512)
        chk("放宽到 512 B 时才判为 same", d4["same"] == ["small.html"], str(d4["same"]))

        # 回归：体积一样、内容改了（版本.txt 666 B → 666 B），必须按 MD5 抓出来
        write("same_size.txt", "AAAA")
        other = hashlib.md5(b"BBBB").hexdigest()
        remote5 = {"same_size.txt": {"size": 4, "etag": other, "mtime": ""}}
        d5 = diff({"same_size.txt": {"path": os.path.join(root, "same_size.txt"),
                                     "size": 4, "mtime": 0}}, remote5, {}, "", ign, None, {}, 0)
        chk("同体积异内容判为 mod（文本类走 MD5）", d5["mod"] == ["same_size.txt"], str(d5["mod"]))
    finally:
        shutil.rmtree(root, ignore_errors=True)

    print("\n自检通过 %d 项。" % ok[0])


# ---------------------------------------------------------------- 主流程

def main():
    ap = argparse.ArgumentParser(description="本地目录 → CloudBase 静态托管：增量同步（默认演练）")
    ap.add_argument("src", nargs="?", default=DEFAULT_SRC, help="源目录（默认 %s）" % DEFAULT_SRC)
    ap.add_argument("--env", default=DEFAULT_ENV, help="CloudBase 环境 ID")
    ap.add_argument("--prefix", default="", help="站点子路径前缀，如 review/（默认根）")
    ap.add_argument("--apply", action="store_true", help="真正执行（不加则只演练）")
    ap.add_argument("--yes", action="store_true", help="跳过删除前的人工确认")
    ap.add_argument("--allow-mass-delete", action="store_true", help="允许删除超过安全阈值")
    ap.add_argument("--delete", choices=("on", "off"), default="on", help="是否删除远端多余文件")
    ap.add_argument("--ignore", default="", help="额外忽略规则，逗号分隔")
    ap.add_argument("--ignore-file", default="", help="忽略规则文件（gitignore 风格）")
    ap.add_argument("--remote-cache", default="", help="离线用：已有远端清单（JSON 或表格日志）")
    ap.add_argument("--remote-state", default="", help="实时清单失败时退用此 state 近似对账")
    ap.add_argument("--state", default=os.path.join(WORK_DIR, "state.json"), help="同步状态文件")
    ap.add_argument("--on-conflict", choices=("local", "skip"), default="local",
                    help="冲突策略：local=本地覆盖，skip=保留远端")
    ap.add_argument("--concurrency", type=int, default=20)
    ap.add_argument("--retry", type=int, default=3)
    ap.add_argument("--retry-interval", type=int, default=2000)
    ap.add_argument("--batch", type=int, default=4000, help="单次上传的文件数上限")
    ap.add_argument("--base-url", default=DEFAULT_BASE,
                    help="站点域名，用于字节级校验；置空则跳过")
    ap.add_argument("--verify", default="5%", help="校验样本：5%% / all / 0（不校验）")
    ap.add_argument("--diff", choices=("auto", "size", "md5"), default="auto",
                    help="差异判据：auto=有缓存用 md5 否则体积；size=只比体积（秒级）；md5=精确（首次慢）")
    ap.add_argument("--size-tolerance", type=int, default=0,
                    help="size 档允许的体积误差字节数（默认 0=严格相等，别随便放宽）")
    ap.add_argument("--tcb", default=DEFAULT_TCB)
    ap.add_argument("--cli-timeout", type=int, default=600,
                    help="单次 tcb 命令最长等待秒数（设备授权需人工点击）")
    ap.add_argument("--self-test", action="store_true", help="不联网自检差异/保护/忽略逻辑")
    args = ap.parse_args()

    sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)   # 流式输出，别让进度卡在缓冲里
    if args.self_test:
        self_test()
        return

    ts = time.strftime("%Y-%m-%d %H:%M:%S")
    stamp = h_now()
    os.makedirs(WORK_DIR, exist_ok=True)
    prefix = (args.prefix or "").strip("/")
    if prefix:
        prefix += "/"

    if not os.path.isdir(args.src):
        sys.exit("源目录不存在：%s" % args.src)

    ign = load_ignore(args)
    print("→ 扫描本地：%s" % args.src)
    local, present = walk_local(args.src, prefix, ign)
    bytes_local = sum(v["size"] for v in local.values())
    print("   本地 %d 文件 / %s（另有 %d 个被忽略，不参与同步也不触发删除）"
          % (len(local), human(bytes_local), len(present) - len(local)))

    state = {}
    if os.path.exists(args.state):
        try:
            with open(args.state, encoding="utf-8") as f:
                state = json.load(f).get("files", {})
        except Exception:
            state = {}

    try:
        remote, remote_src = load_remote(args)
    except (AuthError, CliBlocked) as e:
        print("\n[远端不可用] %s" % e)
        sys.exit(2)
    print("   远端 %d 文件（来源 %s）" % (len(remote), remote_src))

    # 判据分三档：size 秒级（默认兜底）/ md5 精确（首次慢，之后靠缓存）/ auto 自动
    covered = sum(1 for k, v in local.items()
                  if (state.get(k) or {}).get("md5")
                  and state[k].get("size") == v["size"]
                  and state[k].get("mtime") == v["mtime"])
    mode = args.diff
    if mode == "auto":
        mode = "md5" if covered >= 0.9 * max(1, len(local)) else "size"
    t_h = time.time()
    if mode == "md5":
        print("→ 比对内容（MD5 vs 远端 ETag，精确）…")
        md5s, fresh = md5_map(local, state, args.concurrency)
        print("   MD5：复用 %d / 新算 %d（%.1fs）" % (len(md5s) - fresh, fresh, time.time() - t_h))
    else:
        # size 档只能用「缓存可信」的 MD5：state 里 (size, mtime) 与当前文件一致的，
        # 才说明 MD5 就是当前内容的。否则拿旧 MD5 比远端 ETag 会把改动判成未变。
        md5s = {}
        for k in local:
            st = state.get(k) or {}
            if (st.get("md5") and st.get("size") == local[k]["size"]
                    and st.get("mtime") == local[k]["mtime"]):
                md5s[k] = st["md5"]
        print("→ 比对内容（体积 + 文本类 MD5，秒级；缓存覆盖 %d/%d，想精确用 --diff md5）"
              % (covered, len(local)))
    args.diff_mode = mode

    d = diff(local, remote, state, prefix, ign, present, md5s, args.size_tolerance)
    print("   差异：新增 %d / 修改 %d / 未变 %d / 待删 %d / 冲突 %d"
          % (len(d["add"]), len(d["mod"]), len(d["same"]), len(d["del"]), len(d["conflict"])))
    if not d["etag_reliable"]:
        print("   ！远端 ETag 与内容 MD5 对不上（%d/%d），已退回按体积判断"
              % d["etag_probe"])
    if d.get("remote_touched"):
        print("   ！远端被改过、本地未变：%d 个（未覆盖，详见报告）" % len(d["remote_touched"]))

    # 安全闸：待删数量异常说明源目录不完整，默认不执行
    remote_in_scope = [k for k in remote if (not prefix or k.startswith(prefix))]
    del_ratio = len(d["del"]) / max(1, len(remote_in_scope))
    d["del_blocked"] = bool(d["del"]) and del_ratio > 0.05 and not args.allow_mass_delete
    if d["del_blocked"]:
        print("\n[删除被拦] 待删 %d / 远端 %d = %.1f%%，超过 5%% 安全阈值。"
              % (len(d["del"]), len(remote_in_scope), del_ratio * 100))
        print("           源目录可能不完整。确认无误后加 --allow-mass-delete。")

    plan_path = os.path.join(WORK_DIR, "plan_%s.json" % stamp)
    with open(plan_path, "w", encoding="utf-8", newline="\n") as f:
        json.dump({"ts": ts, "src": args.src, "env": args.env, "prefix": prefix,
                   "remote_src": remote_src, "etag_reliable": d["etag_reliable"],
                   "add": d["add"], "mod": d["mod"], "del": d["del"],
                   "conflict": d["conflict"], "ignored_remote": d["ignored_remote"],
                   "del_blocked": d["del_blocked"]},
                  f, ensure_ascii=False, indent=1)
    print("   变更清单：%s" % plan_path)

    ctx = {"ts": ts, "stamp": stamp, "src": args.src, "env": args.env, "prefix": prefix,
           "remote_src": remote_src, "apply": args.apply, "n_local": len(local),
           "bytes_local": bytes_local, "n_remote": len(remote), "d": d,
           "on_conflict": args.on_conflict, "fail": [], "notes": [],
           "size_tolerance": args.size_tolerance,
           "diff_mode": getattr(args, "diff_mode", args.diff)}

    if not args.apply:
        if d["del_blocked"]:
            ctx["notes"].append("演练：删除因超过 5% 阈值被拦，真执行需 `--allow-mass-delete`。")
        report = os.path.join(WORK_DIR, "report_%s.md" % stamp)
        write_report(report, ctx)
        print("\n[演练结束] 未写远端。报告：%s" % report)
        return

    conflict_keys = {c["key"] for c in d["conflict"]}
    todo = list(d["add"]) + [k for k in d["mod"]
                             if k not in conflict_keys or args.on_conflict == "local"]
    skipped = [k for k in d["mod"] if k in conflict_keys and args.on_conflict == "skip"]
    if skipped:
        ctx["notes"].append("按 `--on-conflict skip` 保留远端、未上传 %d 个。" % len(skipped))

    t0 = time.time()
    linked = copied = 0
    uploaded = set()
    if todo:
        for i in range(0, len(todo), args.batch):
            chunk = todo[i:i + args.batch]
            stage = os.path.join(WORK_DIR, "_stage_%s_%d" % (stamp, i // args.batch))
            l, c = make_staging(chunk, local, prefix, stage)
            linked += l
            copied += c
            rc, out, dt = tcb_deploy(args, stage, "/" + prefix)
            print("   批次 %d：%d 文件，rc=%d，%.1fs" % (i // args.batch + 1, len(chunk), rc, dt))
            if rc != 0:
                for k in chunk:
                    ctx["fail"].append((k, "deploy rc=%d" % rc))
                print("   ！该批次失败，尾部输出：%s" % out[-500:])
            else:
                uploaded.update(chunk)
            shutil.rmtree(stage, ignore_errors=True)
        print("   暂存：硬链接 %d / 复制 %d" % (linked, copied))

    deleted = 0
    if args.delete == "on" and d["del"] and not d["del_blocked"]:
        do_delete = True
        if not args.yes:
            if not sys.stdin.isatty():
                do_delete = False
                ctx["notes"].append("删除未执行：非交互环境且未加 `--yes`。")
                print("\n[删除跳过] 非交互环境，需加 --yes 才删。")
            else:
                print("\n将删除远端 %d 个文件（保护前缀 %s 不在其中）。"
                      % (len(d["del"]), ", ".join(PROTECT)))
                for k in d["del"][:10]:
                    print("  - %s" % k)
                if input("确认删除？输入 YES 继续：").strip() != "YES":
                    do_delete = False
                    ctx["notes"].append("删除被人工取消。")
                    print("已跳过删除。")
        if do_delete:
            targets = list(d["del"])
            with ThreadPoolExecutor(max_workers=max(1, min(8, args.concurrency // 4 or 1))) as ex:
                for key, (good, why) in zip(targets, ex.map(lambda k: tcb_delete(args, k), targets)):
                    if good:
                        deleted += 1
                    else:
                        ctx["fail"].append((key, "delete: " + why))
            print("   删除 %d / %d" % (deleted, len(targets)))

    # 状态文件：记录「本次同步后远端应有的样子」（etag 用 MD5，与 COS ETag 同源）
    new_state = {}
    for key, info in local.items():
        if key in uploaded:
            h = md5s.get(key) or md5_file(info["path"])
            new_state[key] = {"size": info["size"], "mtime": info["mtime"], "md5": h}
        else:
            r = remote.get(key) or {}
            same_now = key in d["same"] or key in skipped
            new_state[key] = {"size": info["size"], "mtime": info["mtime"],
                              "md5": md5s.get(key, "") if same_now else "",
                              "etag": r.get("etag", "")}
    with open(args.state, "w", encoding="utf-8", newline="\n") as f:
        json.dump({"ts": ts, "env": args.env, "src": args.src, "prefix": prefix,
                   "files": new_state}, f, ensure_ascii=False, indent=0)

    verify = None
    if args.verify and args.verify != "0" and uploaded and args.base_url:
        n = len(uploaded) if args.verify == "all" else \
            max(3, int(len(uploaded) * float(args.verify.rstrip("%")) / 100))
        seq = sorted(uploaded)
        sample = seq if n >= len(seq) else seq[::max(1, len(seq) // n)][:n]
        print("→ 字节级校验 %d 个文件…" % len(sample))
        verify = verify_http(args, local, sample, md5s)
        print("   通过 %d / 失败 %d" % (verify["ok"], len(verify["bad"])))
        if verify["bad"]:
            ctx["notes"].append("有 %d 个文件 HTTP 校验不一致或不可达（可能是 CDN 缓存未过期）。"
                                % len(verify["bad"]))

    ctx["result"] = {"上传（新增+修改）": len(uploaded), "删除": deleted,
                     "跳过（冲突）": len(skipped),
                     "耗时": "%.1f 分钟" % ((time.time() - t0) / 60.0),
                     "失败": len(ctx["fail"])}
    ctx["verify"] = verify
    report = os.path.join(WORK_DIR, "report_%s.md" % stamp)
    write_report(report, ctx)
    print("\n[完成] 报告：%s" % report)
    if ctx["fail"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
