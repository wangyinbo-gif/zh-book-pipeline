# -*- coding: utf-8 -*-
"""集中路径配置。

目录已于 2026-12-02 归档重整为 01_..99_ 分组（见 `交接文档\\目录结构.md`），
本模块是**唯一**的路径真相源：所有工具都从这里的常量拼路径，不要各自写死。

设置环境变量 BOOKROOT 指向项目根目录（其下有 01_书库数据\\ 等分组）；
未设置时默认取本文件所在目录的上两级（tools 在 06_程序与配置\\ 下）。

书稿、程序配置和发布资源均通过下方常量访问，常量同时支持分组和扁平布局。
"""
import os

TOOLS = os.path.dirname(os.path.abspath(__file__))


def _detect_root():
    """定位项目根。三种布局依次判，命中即返回：

    1. **分组布局**（主库）：`<root>\\06_程序与配置\\tools\\`，根在上两级，
       且根下有 `01_书库数据`。判据 = 上两级有该分组目录。
    2. **扁平布局**（公开仓、单测夹具）：`<root>\\tools\\`，根在上一级。
       判据 = tools 的同级有 `books` 或 `README.md`（公仓两者都有）。
    3. 兜底：若上一级目录名是已知的中转目录（如 `GitHub\\`，其下放着多个仓库），
       绝不能把中转目录当根——退到「代码所在仓库的根」，即上一级。

    2026-12-02 修：旧实现写死「都判不出就 up2」，在
    `<...>\\GitHub\\zh-book-pipeline\\tools` 这种结构里会把 `GitHub\\` 当根，
    于是 BOOKS 指向 `GitHub\\01_书库数据\\books`（不存在），公仓跑任何工具都空转。
    """
    up1 = os.path.dirname(TOOLS)            # 扁平布局的根 / 分组布局的 06_程序与配置
    up2 = os.path.dirname(up1)              # 分组布局的根

    if os.path.isdir(os.path.join(up2, "01_书库数据")):
        return up2
    for marker in ("books", "README.md", "tools"):
        if os.path.exists(os.path.join(up1, marker)):
            return up1
    return up2


# tools 位于 <root>\06_程序与配置\tools，故根目录是上两级
_DEFAULT_ROOT = _detect_root()
ROOT = os.environ.get("BOOKROOT") or _DEFAULT_ROOT

#: 主库是否为 01_..99_ 分组布局。公仓与单测夹具是扁平布局（public/ samples/ books/ 都在根下）。
GROUPED = os.path.isdir(os.path.join(ROOT, "01_书库数据"))


def _g(group, sub):
    """分组布局取 <root>/<group>/<sub>；扁平布局直接取 <root>/<sub>。

    这样同一份工具既能服务主库，也能服务公开仓——公仓里没有 01_..99_ 分组，
    但照样有 public/ samples/ books/ reports/ data/ 这些子目录。
    """
    return os.path.join(ROOT, sub) if not GROUPED else os.path.join(ROOT, group, sub)


# ── 分组根 ────────────────────────────────────────────────────────────
DATA_GROUP = os.path.join(ROOT, "01_书库数据")
SOURCE_GROUP = os.path.join(ROOT, "02_源文件与待处理")
DIST_GROUP = os.path.join(ROOT, "03_发布产物")
RESEARCH_GROUP = os.path.join(ROOT, "04_研究资料")
RECORDS_GROUP = os.path.join(ROOT, "05_工作记录与文档")
CODE_GROUP = os.path.join(ROOT, "06_程序与配置")
VCS_GROUP = os.path.join(ROOT, "07_仓库与版本控制")
TEMP_GROUP = os.path.join(ROOT, "99_临时与隔离")

# ── 书库数据（01）────────────────────────────────────────────────────
BOOKS = _g("01_书库数据", "books")
QBANK = _g("01_书库数据", "题库")
DATA = _g("01_书库数据", "data")
BOOK_BACKUPS = _g("01_书库数据", "_book_backups")

# ── 源文件（02）──────────────────────────────────────────────────────
INBOX = _g("02_源文件与待处理", "待转换书籍")
NEEDS_MANUAL = _g("02_源文件与待处理", "需人工处理")
PUBLIC_BOOKS = _g("02_源文件与待处理", "公开书")

# ── 程序与配置（06）──────────────────────────────────────────────────
PIPELINE_CONFIG = _g("06_程序与配置", "pipeline.json")
TESTS = _g("06_程序与配置", "tests")

# ── 发布产物（03）────────────────────────────────────────────────────
DIST = _g("03_发布产物", "_dist")
PUBLIC = _g("03_发布产物", "public")
SAMPLES = _g("03_发布产物", "samples")
REPORTS = _g("03_发布产物", "reports")
LOGS = _g("03_发布产物", "logs")

# ── 研究资料（04）────────────────────────────────────────────────────
CCFA = _g("04_研究资料", "ccfa-workfiles")
PUBLIC_TEST = _g("04_研究资料", "public-test")
REVIEW_MATERIALS = _g("04_研究资料", "复习资料")

# ── 工作记录与文档（05）──────────────────────────────────────────────
WORKLOG = _g("05_工作记录与文档", "_工作记录")
DOCS = _g("05_工作记录与文档", "交接文档")
REVIEW = _g("05_工作记录与文档", "_review")

# ── 版本控制（07）────────────────────────────────────────────────────
GITHUB = _g("07_仓库与版本控制", "GitHub")
RESTORE_POINTS = _g("07_仓库与版本控制", "_恢复点")

# ── 临时（99）────────────────────────────────────────────────────────
TMP = os.path.join(TEMP_GROUP, "_tmp")
TMP_NODE = os.path.join(TEMP_GROUP, "_tmp_node")
QUARANTINE = os.path.join(TEMP_GROUP, "_隔离")
ROOT_SCRAPS = os.path.join(TEMP_GROUP, "根目录散件")

# ── 兼容别名：老代码沿用的写法 ───────────────────────────────────────
DATA_DIR = DATA          # 老代码用 DATA_DIR 指 data/
INBOX_LEGACY = INBOX


def rel(path):
    """打印用：把绝对路径转成相对项目根的 / 分隔形式。"""
    try:
        return os.path.relpath(path, ROOT).replace(os.sep, "/")
    except ValueError:
        return path
