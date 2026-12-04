"""SQLite 连接与表结构。"""
import sqlite3
import threading

from .config import DB_PATH

_local = threading.local()

SCHEMA = """
CREATE TABLE IF NOT EXISTS roots (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    label          TEXT NOT NULL,
    path           TEXT NOT NULL UNIQUE,
    enabled        INTEGER NOT NULL DEFAULT 1,
    index_drawings INTEGER NOT NULL DEFAULT 0,
    max_file_mb    INTEGER NOT NULL DEFAULT 1024,
    status         TEXT NOT NULL DEFAULT 'idle',
    last_scan_at   TEXT,
    created_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS files (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    root_id   INTEGER NOT NULL,
    rel_path  TEXT NOT NULL,
    name      TEXT NOT NULL,
    ext       TEXT NOT NULL,
    size      INTEGER NOT NULL DEFAULT 0,
    mtime     REAL NOT NULL DEFAULT 0,
    pages     INTEGER NOT NULL DEFAULT 0,
    chars     INTEGER NOT NULL DEFAULT 0,
    doc_kind  TEXT NOT NULL DEFAULT 'binary',
    ocr_state TEXT NOT NULL DEFAULT 'none',
    indexed_at TEXT,
    error     TEXT,
    UNIQUE (root_id, rel_path)
);
CREATE INDEX IF NOT EXISTS idx_files_root ON files(root_id);
CREATE INDEX IF NOT EXISTS idx_files_name ON files(name);

CREATE TABLE IF NOT EXISTS units (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    file_id INTEGER NOT NULL,
    kind    TEXT NOT NULL,
    no      INTEGER NOT NULL,
    label   TEXT NOT NULL,
    text    TEXT NOT NULL,
    chars   INTEGER NOT NULL DEFAULT 0,
    meta    TEXT
);
CREATE INDEX IF NOT EXISTS idx_units_file ON units(file_id);

CREATE VIRTUAL TABLE IF NOT EXISTS units_fts USING fts5(
    body,
    units_id UNINDEXED,
    file_id  UNINDEXED,
    tokenize = 'unicode61'
);

CREATE TABLE IF NOT EXISTS meta (
    k TEXT PRIMARY KEY,
    v TEXT
);
"""


def connect() -> sqlite3.Connection:
    """每个线程一个连接。"""
    conn = getattr(_local, "conn", None)
    if conn is None:
        conn = sqlite3.connect(DB_PATH, timeout=30.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA temp_store=MEMORY")
        conn.execute("PRAGMA cache_size=-64000")
        _local.conn = conn
    return conn


def init_db() -> None:
    conn = connect()
    conn.executescript(SCHEMA)
    # 轻量迁移：老库补字段
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(files)")}
    if "ocr_quality" not in cols:
        conn.execute("ALTER TABLE files ADD COLUMN ocr_quality INTEGER")
    conn.commit()


def get_meta(k: str, default=None):
    row = connect().execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
    return row["v"] if row else default


def set_meta(k: str, v) -> None:
    conn = connect()
    conn.execute(
        "INSERT INTO meta(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
        (k, str(v)),
    )
    conn.commit()
