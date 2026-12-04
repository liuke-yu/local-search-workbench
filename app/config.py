"""全局配置与路径。"""
import sys
from pathlib import Path

# 打包成 exe 后：资源在临时解包目录，数据写在 exe 同目录（便携）
_FROZEN = getattr(sys, "frozen", False)
if _FROZEN:
    APP_DIR = Path(sys.executable).resolve().parent
    RES_DIR = Path(getattr(sys, "_MEIPASS", APP_DIR))
else:
    APP_DIR = Path(__file__).resolve().parent.parent
    RES_DIR = APP_DIR

DATA_DIR = APP_DIR / "data"
WEB_DIR = RES_DIR / "web"
LOG_DIR = APP_DIR / "logs"
CONVERT_DIR = DATA_DIR / "converted"

for _d in (DATA_DIR, LOG_DIR, CONVERT_DIR):
    _d.mkdir(parents=True, exist_ok=True)

DB_PATH = DATA_DIR / "index.db"
PORT = 8765

# 可提取正文的类型
TEXT_EXTS = {".pdf", ".docx", ".xlsx", ".pptx", ".txt", ".md", ".htm", ".html", ".csv", ".rtf"}
# 需要先转换的旧格式
LEGACY_EXTS = {".doc", ".xls", ".ppt"}
# 只索引文件名（不解析内容）
NAME_ONLY_EXTS = {
    ".dwg", ".dxf", ".zip", ".rar", ".7z", ".png", ".jpg", ".jpeg", ".gif", ".bmp",
    ".mp4", ".mp3", ".exe", ".dll", ".dat", ".pak", ".shx", ".ctb", ".db-encryp",
    ".ztml", ".js", ".css", ".woff", ".ttf", ".eot", ".ico", ".bak", ".tmp",
}

# 跳过的目录名。
# 注意：只放"任何情况下都没有检索价值"的目录。
# 早期版本把 data / logs / .venv 也放进来，导致用户资料里同名的业务目录
# （例如 建标库/Data）被整目录跳过，索引因此缺文件——已移除。
SKIP_DIRS = {
    ".git", ".svn", ".hg",
    "System Volume Information", "$RECYCLE.BIN",
    "node_modules", "__pycache__",
    ".idea", ".vscode",
}

# 文件名含这些词且大开幅无文字层时，仍按扫描件处理（规范也常是大开幅扫描件）
TEXTUAL_NAME_HINTS = (
    "规范", "标准", "规程", "导则", "手册", "细则", "办法", "条例",
    "规定", "指南", "技术要求", "验收", "说明书", "报告", "通知",
)

# 判定阈值
DENSITY_TEXT = 120      # 字/页 >= 此值为文字版
DENSITY_MIXED = 20      # 20~120 为混合，<20 视为图片页
DRAWING_MAX_DENSITY = 50  # 平均低于此值且页数多，判为图纸
DRAWING_MIN_PAGES = 50

MAX_PAGES = 8000
MAX_FILE_MB = 1024     # 单文件大小上限；图纸/扫描件靠密度与页数上限另行排除
MAX_WORKERS = 4
