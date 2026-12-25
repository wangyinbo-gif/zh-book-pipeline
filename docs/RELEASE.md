# 发版流程（先验后发）

发版的硬要求只有一条：**发布出去的那个 SHA，必须先有对同一 SHA 的验证记录**。
v1.1.1 的教训是反过来的——标签 E2E 比 GitHub Release 晚 47 秒完成，而且当时只查了 `main`
的运行列表，漏了标签触发的运行；结果「发布版本」在验证结束前就已经可下载。本文件把顺序固定下来。

## 一、顺序

```text
1. 代码进 main（本地提交 → push）
2. 在待发的那个 SHA 上跑本地全量验证，留下 JSON 记录
        python tools/release_verify.py
        → reports/release-verify-<sha12>.json（VERDICT PASS 才继续）
3. 打标签，标签必须指向同一个 SHA（不要指向新提交）
        git tag -a vX.Y.Z -m "..." <sha> && git push origin vX.Y.Z
4. 等这个 tag 的 smoke 与 E2E 全部通过（按完整 SHA 查，不按分支名猜）
5. 把步骤 2 的记录 JSON 作为附件/正文贴进 GitHub Release，再发布
```

第 4 步「按完整 SHA 查」：

```bash
gh run list --commit "$(git rev-parse vX.Y.Z^{commit})" --limit 20
# 或：https://github.com/<owner>/<repo>/actions/runs?query=<sha>
```

`release_verify.py` 记录里已经写了 `sha` 字段，两边对得上才算同一次验证。

## 二、记录里有什么

| 字段 | 含义 |
| --- | --- |
| `sha` / `branch` | 被验证的提交全 SHA 与分支；发版必须引用这个 SHA |
| `worktreeClean` / `worktreeDirty` | 工作区是否干净；脏工作区不算「同 SHA 验证」，记录会留痕 |
| `steps[]` | 每一步：名称、命令、返回码（`null`＝跳过）、耗时、输出尾部 1.2 KB |
| `artifact` | 样书离线包的文件数、字节数、**树指纹**（路径 + 每个文件 SHA-256 的聚合哈希） |
| `verdict` / `failed` / `skipped` | 总判定；失败与跳过分别列出 |
| `env` | Python 版本、Node 路径、平台字符串 |

`verdict=PASS` 的条件：所有步骤 `rc=0`；`rc=null` 只表示「环境缺工具而跳过」（例如没装 Node），
不算失败也不算通过，需要在发版记录里注明。

## 三、本地验证覆盖了什么、没覆盖什么

覆盖（`tools/release_verify.py` 一次跑完）：

1. `tools/*.py` 全量语法检查（与 CI 的 compile 步同款）
2. `python -m unittest discover -s tools -p "test_*.py"`（275 项，skip 13：12 项错题本 E2E（导出 8 + 重做 4）需本地 playwright、1 项既有条件跳过）
3. `node tools/test_server_security.js`（R1–R24，171 断言）
4. `node tools/test_chapter_anchors.js`（章锚 42 断言，含服务端与阅读器同用例）
5. `python tools/export_offline.py --demo` → `verify_offline.py --dir`（干净环境样书 5 项检查）
6. 产物树指纹（用于确认「发布的那份包」与「验过的那份包」同一个）

**没覆盖**：GitHub 侧的 tag workflow（smoke / E2E）只有 push 之后才会跑，本地无法替代；
分支保护里的必需检查只有在仓库设置里配置后才生效。所以第 4 步不能省。

## 四、Windows 上的一个坑

从 Python 派生的 `node` 子进程在 `%TEMP%` 里建目录会被文件沙箱拦成 `EPERM`
（2026-12-01 实测：`mkdtemp` 失败，安全回归直接异常）。`release_verify.py` 因此把子进程的
`TMP`/`TEMP` 指到仓内 `tmp-release/`（已进 `.gitignore`），跑完即删。手工跑 node 测试时若遇到
同类 `EPERM`，照此设置环境变量即可。

## 五、发版前自检清单

- [ ] `git status --porcelain` 为空（或在记录里写明为何不空）
- [ ] `python tools/release_verify.py` → `VERDICT PASS`
- [ ] 记录 JSON 已保存，`sha` 与待发 tag 一致
- [ ] tag 指向同一 SHA（`git rev-parse vX.Y.Z^{commit}`）
- [ ] tag 的 smoke 与 E2E 均 success（按完整 SHA 查过）
- [ ] Release 正文附上记录摘要（SHA、PASS、产物树指纹前 12 位）
