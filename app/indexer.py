"""目录扫描、增量索引与进度状态。"""
from __future__ import annotations

import os
import threading
import time
from datetime import datetime
from pathlib import Path

from . import extract as ex
from .config import (
    LEGACY_EXTS, MAX_FILE_MB, NAME_ONLY_EXTS, SKIP_DIRS, TEXT_EXTS,
)
from .db import connect
from .textutil import make_body

_lock = threading.Lock()
STATE = {
    "root_id": None,
    "phase": "idle",       # idle / scanning / indexing / done / error / paused
    "total": 0,
    "done": 0,
    "skipped": 0,
    "errors": 0,
    "current": "",
    "started_at": None,
    "finished_at": None,
    "message": "",
}


def state_snapshot() -> dict:
    with _lock:
        return dict(STATE)


def _set(**kw):
    with _lock:
        STATE.update(kw)


def _bump(done=0, errors=0, skipped=0, current=None):
    with _lock:
        if done:
            STATE["done"] += done
        if errors:
            STATE["errors"] += errors
        if skipped:
            STATE["skipped"] += skipped
        if current is not None:
            STATE["current"] = current


def walk_files(root_path: str, max_file_mb: int = MAX_FILE_MB, errors: list | None = None):
    """遍历目录，产出 (abs, rel, name, ext, size, mtime, oversize)。

    超过大小上限的文件仍然收录（只索引文件名），不静默丢弃——
    否则 392MB 的图纸会像不存在一样搜不到。

    跳过规则只针对"绝对没有检索价值"的目录；本程序自己的 data/logs
    用精确路径排除，避免误杀用户资料里的同名目录。
    """
    from .config import DATA_DIR, LOG_DIR

    root_path = os.path.abspath(root_path)
    limit = max_file_mb * 1024 * 1024
    own_dirs = {os.path.normcase(str(DATA_DIR)), os.path.normcase(str(LOG_DIR))}

    def _onerror(err):
        if errors is not None:
            errors.append(f"{getattr(err, 'filename', '')}: {err.strerror or err}")

    for dirpath, dirnames, filenames in os.walk(root_path, onerror=_onerror):
        keep = []
        for d in dirnames:
            full = os.path.normcase(os.path.join(dirpath, d))
            if d in SKIP_DIRS or d.startswith("~$") or full in own_dirs:
                continue
            keep.append(d)
        dirnames[:] = keep
        for fn in filenames:
            if fn.startswith("~$") or fn.startswith("."):
                continue
            abs_p = os.path.join(dirpath, fn)
            try:
                st = os.stat(abs_p)
            except OSError as e:
                if errors is not None:
                    errors.append(f"{abs_p}: {e.strerror or e}")
                continue
            if st.st_size == 0:
                continue
            rel = os.path.relpath(abs_p, root_path)
            yield abs_p, rel, fn, Path(fn).suffix.lower(), st.st_size, st.st_mtime, st.st_size > limit


def _wipe_units(conn, file_id: int):
    ids = [r["id"] for r in conn.execute("SELECT id FROM units WHERE file_id=?", (file_id,))]
    for uid in ids:
        conn.execute("DELETE FROM units_fts WHERE rowid=?", (uid,))
    conn.execute("DELETE FROM units WHERE file_id=?", (file_id,))


def index_file(conn, file_id: int, abs_p: str, ext: str,
               size: int, mtime: float, index_drawings: bool):
    """提取并写入单个文件，返回 (doc_kind, pages, chars, error)。"""
    _wipe_units(conn, file_id)
    conn.execute(
        "UPDATE files SET size=?, mtime=?, indexed_at=?, error=NULL WHERE id=?",
        (size, mtime, datetime.now().isoformat(timespec="seconds"), file_id),
    )

    if ext in NAME_ONLY_EXTS or ext not in (TEXT_EXTS | LEGACY_EXTS):
        conn.execute("UPDATE files SET doc_kind='binary', pages=0, chars=0 WHERE id=?", (file_id,))
        return "binary", 0, 0, None

    kind, units, pages, error = ex.extract(abs_p, index_drawings)

    if error:
        conn.execute(
            "UPDATE files SET doc_kind='binary', pages=?, chars=0, error=? WHERE id=?",
            (pages, error, file_id),
        )
        return "binary", pages, 0, error

    total_chars = 0
    for (ukind, no, label, text, meta) in units:
        n = len(text or "")
        if n == 0:
            continue
        total_chars += n
        cur = conn.execute(
            "INSERT INTO units(file_id,kind,no,label,text,chars,meta) VALUES(?,?,?,?,?,?,?)",
            (file_id, ukind, no, label, text, n,
             None if not meta else __import__("json").dumps(meta, ensure_ascii=False)),
        )
        uid = cur.lastrowid
        body = make_body(text)
        if body:
            conn.execute(
                "INSERT INTO units_fts(rowid, body, units_id, file_id) VALUES(?,?,?,?)",
                (uid, body, uid, file_id),
            )

    conn.execute(
        "UPDATE files SET doc_kind=?, pages=?, chars=? WHERE id=?",
        (kind, pages, total_chars, file_id),
    )
    return kind, pages, total_chars, None


def index_root(root_id: int, full: bool = False):
    """对某个根目录做增量（或全量）索引。阻塞调用，需在后台线程里跑。"""
    conn = connect()
    root = conn.execute("SELECT * FROM roots WHERE id=?", (root_id,)).fetchone()
    if not root:
        _set(phase="error", message="根目录不存在")
        return

    root_path = root["path"]
    if not os.path.isdir(root_path):
        conn.execute("UPDATE roots SET status='offline' WHERE id=?", (root_id,))
        conn.commit()
        _set(phase="error", message=f"路径不可访问：{root_path}")
        return

    _set(root_id=root_id, phase="scanning", total=0, done=0, skipped=0, errors=0,
         current="", started_at=datetime.now().isoformat(timespec="seconds"),
         finished_at=None, message="")

    if full:
        ids = [r["id"] for r in conn.execute("SELECT id FROM files WHERE root_id=?", (root_id,))]
        for fid in ids:
            _wipe_units(conn, fid)
        conn.execute("DELETE FROM files WHERE root_id=?", (root_id,))
        conn.commit()

    existing = {
        r["rel_path"]: r for r in conn.execute("SELECT * FROM files WHERE root_id=?", (root_id,))
    }

    # 先收集文件清单，便于显示总数
    walk_errors: list = []
    files = list(walk_files(root_path, root["max_file_mb"], errors=walk_errors))
    _set(total=len(files), phase="indexing")
    if walk_errors:
        conn.execute("UPDATE roots SET status='ready' WHERE id=?", (root_id,))

    seen = set()
    buf = 0
    for (abs_p, rel, name, ext, size, mtime, oversize) in files:
        seen.add(rel)
        row = existing.get(rel)
        try:
            if row and not full:
                if abs(row["size"] - size) < 1 and abs(row["mtime"] - mtime) < 1e-6:
                    _bump(skipped=1)
                    continue
                file_id = row["id"]
                conn.execute("UPDATE files SET name=? WHERE id=?", (name, file_id))
            else:
                cur = conn.execute(
                    "INSERT INTO files(root_id,rel_path,name,ext,size,mtime,doc_kind)"
                    " VALUES(?,?,?,?,?,?, 'binary')",
                    (root_id, rel, name, ext, size, mtime),
                )
                file_id = cur.lastrowid
            _bump(current=rel)

            if oversize:
                # 超大文件（如图纸 392MB）：只留文件名，不解析正文
                _wipe_units(conn, file_id)
                conn.execute(
                    "UPDATE files SET doc_kind='oversize', pages=0, chars=0,"
                    " error=?, indexed_at=? WHERE id=?",
                    (f"超过 {root['max_file_mb']}MB，仅索引文件名",
                     datetime.now().isoformat(timespec="seconds"), file_id))
                _bump(done=1)
                buf += 1
                if buf >= 20:
                    conn.commit()
                    buf = 0
                continue

            _, pages, chars, error = index_file(
                conn, file_id, abs_p, ext, size, mtime, bool(root["index_drawings"])
            )
            if error:
                _bump(errors=1)
            else:
                _bump(done=1)
            buf += 1
            if buf >= 20:
                conn.commit()
                buf = 0
        except Exception as e:
            conn.rollback()
            _bump(errors=1)
            try:
                conn.execute("UPDATE files SET error=? WHERE root_id=? AND rel_path=?",
                             (f"{type(e).__name__}: {e}", root_id, rel))
                conn.commit()
            except Exception:
                pass

    # 清理已删除的文件
    removed = [rel for rel in existing if rel not in seen]
    for rel in removed:
        fid = existing[rel]["id"]
        _wipe_units(conn, fid)
        conn.execute("DELETE FROM files WHERE id=?", (fid,))

    conn.execute(
        "UPDATE roots SET status='ready', last_scan_at=? WHERE id=?",
        (datetime.now().isoformat(timespec="seconds"), root_id),
    )
    conn.commit()

    st = state_snapshot()
    wait_ocr = conn.execute(
        "SELECT COUNT(*) c FROM files WHERE root_id=? AND doc_kind='scanned' AND ocr_state!='done'",
        (root_id,)).fetchone()["c"]
    msg = (f"新增/更新 {st['done']} 个，跳过 {st['skipped']} 个，"
           f"删除 {len(removed)} 个，失败 {st['errors']} 个")
    if wait_ocr:
        msg += f"；另有 {wait_ocr} 个扫描件待识别文字"
    if walk_errors:
        msg += f"；{len(walk_errors)} 个目录/文件无法访问"
    _set(phase="done", current="", finished_at=datetime.now().isoformat(timespec="seconds"),
         message=msg)


def start_index_thread(root_id: int, full: bool = False):
    st = state_snapshot()
    if st["phase"] in ("scanning", "indexing"):
        return False

    def _run():
        try:
            index_root(root_id, full=full)
        except Exception as e:
            _set(phase="error", message=f"{type(e).__name__}: {e}")

    t = threading.Thread(target=_run, name=f"index-{root_id}", daemon=True)
    t.start()
    return True


def after_ocr(file_id: int):
    """OCR 完成后的收尾：记录时间，供界面判断是否需要刷新。"""
    from .db import set_meta

    set_meta("last_ocr_file", file_id)
    set_meta("last_ocr_at", datetime.now().isoformat(timespec="seconds"))


_watch_started = False
_watch_thread = None


def watcher_alive() -> bool:
    return bool(_watch_thread and _watch_thread.is_alive())


def start_watcher(interval_sec: int = 1800, first_delay: int = 60):
    """后台定时增量：新增或修改过的文件自动进索引，不用手动点"重建"。

    早期版本没有这一步，用户把新文件放进目录后不会自动出现在检索结果里，
    表现就是"索引不完整、少了文件"。
    """
    global _watch_started, _watch_thread
    if _watch_started:
        return
    _watch_started = True

    def _loop():
        time.sleep(first_delay)
        while True:
            try:
                st = state_snapshot()
                if st["phase"] not in ("scanning", "indexing"):
                    conn = connect()
                    roots = [r["id"] for r in
                             conn.execute("SELECT id FROM roots WHERE enabled=1 ORDER BY id")]
                    for rid in roots:
                        if state_snapshot()["phase"] in ("scanning", "indexing"):
                            break
                        index_root(rid)
            except Exception:
                pass
            time.sleep(interval_sec)

    _watch_thread = threading.Thread(target=_loop, name="fs-watcher", daemon=True)
    _watch_thread.start()
