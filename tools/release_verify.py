# -*- coding: utf-8 -*-
"""release_verify.py — 发版前的同提交验证记录（先验后发，SHA 对得上才放行）

为什么要这个：v1.1.1 那次标签 E2E 比 Release 晚 47 秒完成，用户可能在验证结束前就拿到发布版；
且当时只看了 main 的运行列表，漏了标签运行。这里把「验证对象」固定成一条具体 SHA，
把每个检查的返回码、耗时、证据摘要落成 JSON，发版记录引用它即可追溯。

做四件事：
  1. git：取 HEAD 全 SHA 与工作区状态（脏工作区记为 warn，不阻断，但记录在案）
  2. 静态：tools/*.py 全量 compile（与 CI 的语法检查同款）
  3. 回归：Python 单测（discover）+ Node 安全回归 + 章锚回归
  4. 样书：--demo 干净导出一份，verify_offline 校验，并给产物做树指纹（路径+SHA-256 全量）

用法：
    python tools/release_verify.py                       # 全跑，写 reports/release-verify-<sha>.json
    python tools/release_verify.py --skip-node           # 没有 node 的环境
    python tools/release_verify.py --out /tmp/x.json

退出码：0 = 全部通过；2 = 有检查失败（记录仍然写出）；3 = 环境缺工具（记录写出，标 skip）
"""
from paths import REPORTS, ROOT  # 目录归档后统一
import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import time

TOOLS = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(TOOLS)


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


VOLATILE = {"导出报告.json", "版本.txt", "使用说明.txt"}


def tree_digest(base):
    """路径 + 内容哈希的稳定指纹。

    跳过导出时点/路径会变的三个根级元数据件（写进导出报告的时间戳与 out 路径每次都不同），
    只对真正的产物做指纹——否则同一个 SHA 在两次运行里指纹必然不同。
    """
    rows = []
    for dp, dns, fns in os.walk(base):
        dns.sort()
        for f in sorted(fns):
            p = os.path.join(dp, f)
            rel = os.path.relpath(p, base).replace(os.sep, "/")
            if rel in VOLATILE:
                continue
            rows.append((rel, sha256_file(p)))
    h = hashlib.sha256()
    for rel, dig in rows:
        h.update(("%s\0%s\n" % (rel, dig)).encode("utf-8"))
    return {"files": len(rows), "bytes": sum(os.path.getsize(os.path.join(base, r[0].replace("/", os.sep)))
                                             for r in rows), "digest": h.hexdigest()}


def verdict(steps):
    """rc=0 通过；rc=None 记跳过；其余一律失败。"""
    failed = [s for s in steps if s.get("rc") not in (0, None)]
    skipped = [s for s in steps if s.get("rc") is None]
    return ("PASS" if not failed else "FAIL"), failed, skipped


def run(name, cmd, cwd=ROOT, timeout=1800, tail=1200, env=None):
    t0 = time.time()
    try:
        proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, env=env,
                              encoding="utf-8", errors="replace", timeout=timeout)
        out = (proc.stdout or "") + (proc.stderr or "")
        return {"name": name, "cmd": cmd, "rc": proc.returncode,
                "seconds": round(time.time() - t0, 1), "tail": out.strip()[-tail:]}
    except FileNotFoundError as e:
        return {"name": name, "cmd": cmd, "rc": None, "seconds": round(time.time() - t0, 1),
                "skip": "missing: %s" % e, "tail": ""}
    except subprocess.TimeoutExpired:
        return {"name": name, "cmd": cmd, "rc": 124, "seconds": round(time.time() - t0, 1),
                "tail": "timeout after %ss" % timeout}


def git(*args):
    p = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    return p.returncode, p.stdout.strip(), p.stderr.strip()


def compile_all():
    bad = []
    d = os.path.join(TOOLS)
    for fn in sorted(os.listdir(d)):
        if not fn.endswith(".py"):
            continue
        p = os.path.join(d, fn)
        try:
            compile(open(p, encoding="utf-8").read(), p, "exec")
        except SyntaxError as e:
            bad.append("%s: %s" % (fn, e))
    return bad


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=None)
    ap.add_argument("--skip-node", action="store_true")
    ap.add_argument("--skip-demo", action="store_true")
    args = ap.parse_args()

    rc, head, err = git("rev-parse", "HEAD")
    if rc != 0:
        print("STOP 不是 git 工作区：%s" % err)
        return 2
    rc, dirty_txt, _ = git("status", "--porcelain")
    _, branch, _ = git("rev-parse", "--abbrev-ref", "HEAD")

    steps = []
    t_start = time.time()

    # 子进程的临时目录统一放到仓内：Windows 上从 Python 派生的 node 在 %TEMP% 建目录会被
    # 文件沙箱拦成 EPERM（2026-12-01 实测），换到工作区内即可正常跑安全回归。
    tmproot = os.path.join(ROOT, "tmp-release")
    os.makedirs(tmproot, exist_ok=True)
    env = dict(os.environ, TMP=tmproot, TEMP=tmproot)

    bad = compile_all()
    steps.append({"name": "compile tools/*.py", "cmd": [], "rc": 0 if not bad else 1,
                  "seconds": 0.0, "tail": "ok" if not bad else "\n".join(bad)})

    steps.append(run("python unittest discover", [sys.executable, "-m", "unittest", "discover",
                                                  "-s", "tools", "-p", "test_*.py"], env=env))
    if args.skip_node:
        steps.append({"name": "node 回归", "cmd": [], "rc": None, "skip": "--skip-node", "seconds": 0.0, "tail": ""})
    else:
        node = shutil.which("node")
        if not node:
            steps.append({"name": "node 回归", "cmd": [], "rc": None, "skip": "node 不在 PATH",
                          "seconds": 0.0, "tail": ""})
        else:
            steps.append(run("node 安全回归", [node, os.path.join(TOOLS, "test_server_security.js")], env=env))
            steps.append(run("node 章锚回归", [node, os.path.join(TOOLS, "test_chapter_anchors.js")], env=env))

    artifact = None
    if args.skip_demo:
        steps.append({"name": "样书导出与校验", "cmd": [], "rc": None, "skip": "--skip-demo",
                      "seconds": 0.0, "tail": ""})
    else:
        tmp = tempfile.mkdtemp(prefix="release-demo-")
        try:
            out = os.path.join(tmp, "demo")
            e = run("样书 --demo 导出", [sys.executable, os.path.join(TOOLS, "export_offline.py"),
                                        "--demo", "--out", out, "--copy"], env=env)
            steps.append(e)
            if e["rc"] == 0 and os.path.isdir(out):
                v = run("样书 verify_offline", [sys.executable, os.path.join(TOOLS, "verify_offline.py"),
                                                "--dir", out], env=env)
                steps.append(v)
                artifact = {"out": out, **tree_digest(out)}
                artifact.pop("out", None)
            else:
                steps.append({"name": "样书 verify_offline", "cmd": [], "rc": 2,
                              "seconds": 0.0, "tail": "导出失败，未校验"})
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
            shutil.rmtree(tmproot, ignore_errors=True)

    v, failed, skipped = verdict(steps)
    record = {
        "schema": "release-verify/1",
        "generatedAt": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "sha": head,
        "branch": branch,
        "worktreeClean": dirty_txt == "",
        "worktreeDirty": dirty_txt.splitlines()[:20],
        "env": {"python": sys.version.split()[0], "platform": platform.platform(),
                "node": shutil.which("node") or ""},
        "steps": steps,
        "artifact": artifact,
        "elapsedSec": round(time.time() - t_start, 1),
        "verdict": v,
        "failed": [s["name"] for s in failed],
        "skipped": [s.get("name") for s in skipped],
    }
    out_path = args.out or os.path.join(REPORTS, "release-verify-%s.json" % head[:12])
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(record, f, ensure_ascii=False, indent=1)

    for s in steps:
        flag = "SKIP" if s.get("rc") is None else ("PASS" if s["rc"] == 0 else "FAIL")
        print("%-4s %-26s %6.1fs  %s" % (flag, s["name"], s.get("seconds") or 0,
                                         (s.get("skip") or "")))
    print("SHA %s  工作区%s  产物 %s" % (head[:12], "干净" if record["worktreeClean"] else "有改动",
                                       artifact and ("%d 文件/%d B" % (artifact["files"], artifact["bytes"]))))
    print("记录写入 %s" % out_path)
    print("VERDICT %s" % record["verdict"])
    if failed:
        return 2
    if skipped and len(skipped) == len(steps):
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
