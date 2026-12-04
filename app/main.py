"""本地文件内容搜索工作台 · HTTP 服务（仅监听 127.0.0.1）。"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import viewer
from .config import WEB_DIR
from .db import connect, get_meta, init_db, set_meta
from .indexer import start_index_thread, start_watcher, state_snapshot
from .search import search as do_search

app = FastAPI(title="本地文件内容搜索工作台", docs_url=None, redoc_url=None)

init_db()
start_watcher()


def _file_row(fid: int):
    conn = connect()
    r = conn.execute(
        "SELECT f.*, r.path AS root_path, r.label AS root_label "
        "FROM files f JOIN roots r ON r.id=f.root_id WHERE f.id=?", (fid,)
    ).fetchone()
    if not r:
        raise HTTPException(404, "文件不存在")
    d = dict(r)
    d["abs_path"] = os.path.join(d["root_path"], d["rel_path"])
    return d


# ------------------------------------------------------------------ 根目录
class RootIn(BaseModel):
    path: str
    label: str | None = None
    index_drawings: bool = False
    index_now: bool = True


class RootPatch(BaseModel):
    label: str | None = None
    index_drawings: bool | None = None
    max_file_mb: int | None = None
    enabled: bool | None = None


@app.get("/api/roots")
def list_roots():
    conn = connect()
    rows = conn.execute("SELECT * FROM roots ORDER BY id").fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["file_count"] = conn.execute(
            "SELECT COUNT(*) c FROM files WHERE root_id=?", (r["id"],)).fetchone()["c"]
        d["indexed_count"] = conn.execute(
            "SELECT COUNT(*) c FROM files WHERE root_id=? AND indexed_at IS NOT NULL",
            (r["id"],)).fetchone()["c"]
        d["exists"] = os.path.isdir(r["path"])
        out.append(d)
    return {"roots": out, "current_root": get_meta("current_root")}


@app.post("/api/roots")
def add_root(body: RootIn):
    path = os.path.abspath(body.path.strip().strip('"'))
    if not os.path.isdir(path):
        raise HTTPException(400, f"目录不存在：{path}")
    # 系统盘整盘索引没有意义，且会拖垮索引
    norm = path.rstrip("\\/").upper()
    if norm in ("C:", "C:\\", "C:\\WINDOWS", "C:\\PROGRAM FILES", "C:\\PROGRAM FILES (X86)"):
        raise HTTPException(400, "C 盘/系统目录不支持整盘索引，请选择具体的资料文件夹")
    label = (body.label or os.path.basename(path.rstrip("\\/")) or path)
    conn = connect()
    try:
        cur = conn.execute(
            "INSERT INTO roots(label,path,index_drawings,status,created_at) VALUES(?,?,?,?,?)",
            (label, path, 1 if body.index_drawings else 0, "idle",
             datetime.now().isoformat(timespec="seconds")))
        conn.commit()
    except Exception as e:
        raise HTTPException(400, f"该目录已存在：{e}")
    rid = cur.lastrowid
    if body.index_now:
        start_index_thread(rid)
    return {"id": rid, "label": label, "path": path}


@app.patch("/api/roots/{rid}")
def patch_root(rid: int, body: RootPatch):
    conn = connect()
    fields, params = [], []
    for k in ("label", "index_drawings", "max_file_mb", "enabled"):
        v = getattr(body, k)
        if v is not None:
            fields.append(f"{k}=?")
            params.append(int(v) if isinstance(v, bool) else v)
    if not fields:
        return {"ok": True}
    params.append(rid)
    conn.execute(f"UPDATE roots SET {','.join(fields)} WHERE id=?", params)
    conn.commit()
    return {"ok": True}


@app.delete("/api/roots/{rid}")
def delete_root(rid: int, purge: int = 1):
    conn = connect()
    rows = conn.execute("SELECT id FROM files WHERE root_id=?", (rid,)).fetchall()
    for r in rows:
        ids = [x["id"] for x in conn.execute("SELECT id FROM units WHERE file_id=?", (r["id"],))]
        for uid in ids:
            conn.execute("DELETE FROM units_fts WHERE rowid=?", (uid,))
        conn.execute("DELETE FROM units WHERE file_id=?", (r["id"],))
    conn.execute("DELETE FROM files WHERE root_id=?", (rid,))
    conn.execute("DELETE FROM roots WHERE id=?", (rid,))
    conn.commit()
    if get_meta("current_root") == str(rid):
        set_meta("current_root", "")
    return {"ok": True, "note": "仅删除索引，未改动任何原始文件"}


@app.post("/api/roots/{rid}/activate")
def activate_root(rid: int):
    conn = connect()
    row = conn.execute("SELECT id FROM roots WHERE id=?", (rid,)).fetchone()
    if not row:
        raise HTTPException(404, "根目录不存在")
    set_meta("current_root", rid)
    return {"ok": True}


@app.post("/api/roots/{rid}/index")
def index_root_api(rid: int, full: int = 0):
    ok = start_index_thread(rid, full=bool(full))
    if not ok:
        raise HTTPException(409, "已有索引任务在进行")
    return {"ok": True}


@app.get("/api/status")
def status():
    from .config import DATA_DIR

    st = state_snapshot()
    st["app"] = "local-search-workbench"
    st["data_dir"] = str(DATA_DIR)
    from .indexer import watcher_alive

    st["watcher"] = watcher_alive()
    return st


@app.post("/api/activate")
def activate_window():
    """把已打开的客户端窗口拉到前台（二次双击时用，避免多开窗口）。"""
    try:
        import win32con
        import win32gui

        found = []

        def _cb(hwnd, _):
            if win32gui.IsWindowVisible(hwnd) and win32gui.GetWindowText(hwnd) == "本地检索工作台":
                found.append(hwnd)

        win32gui.EnumWindows(_cb, None)
        if not found:
            return {"ok": False, "reason": "no-window"}
        hwnd = found[0]
        if win32gui.IsIconic(hwnd):
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        try:
            win32gui.SetForegroundWindow(hwnd)
        except Exception:
            win32gui.BringWindowToTop(hwnd)
        return {"ok": True}
    except Exception as e:
        return {"ok": False, "reason": str(e)}


@app.post("/api/roots/{rid}/ocr-all")
def ocr_all(rid: int, include_drawings: int = 0, max_pages: int = 0):
    """把某个根目录下所有未识别的扫描件排进后台队列（按页数从小到大）。"""
    from .ocr import get_queue

    conn = connect()
    root = conn.execute("SELECT id FROM roots WHERE id=?", (rid,)).fetchone()
    if not root:
        raise HTTPException(404, "根目录不存在")

    kinds = ("scanned", "drawing") if include_drawings else ("scanned",)
    ph = ",".join("?" * len(kinds))
    rows = conn.execute(
        f"SELECT id, pages FROM files WHERE root_id=? AND ext='.pdf'"
        f" AND doc_kind IN ({ph}) AND ocr_state!='done' ORDER BY pages ASC",
        (rid, *kinds)).fetchall()

    q = get_queue()
    queued = 0
    pages = 0
    for r in rows:
        if max_pages and (r["pages"] or 0) > max_pages:
            continue
        if q.submit(r["id"], 5):
            queued += 1
            pages += r["pages"] or 0
    return {"queued": queued, "candidates": len(rows), "pages": pages, **q.status()}


@app.get("/api/drives")
def list_drives():
    """列出本机磁盘，供"添加整个磁盘"使用。"""
    out = []
    try:
        import ctypes
        import string

        mask = ctypes.windll.kernel32.GetLogicalDrives()
        for i, letter in enumerate(string.ascii_uppercase):
            if not (mask >> i) & 1:
                continue
            root = f"{letter}:\\"
            try:
                free, total = 0, 0
                free = ctypes.c_ulonglong(0)
                total = ctypes.c_ulonglong(0)
                ctypes.windll.kernel32.GetDiskFreeSpaceExW(
                    ctypes.c_wchar_p(root), None,
                    ctypes.byref(total), ctypes.byref(free))
                drive_type = ctypes.windll.kernel32.GetDriveTypeW(ctypes.c_wchar_p(root))
                if drive_type not in (2, 3):      # 只要可移动盘与固定盘
                    continue
                out.append({
                    "path": root,
                    "label": f"{letter} 盘",
                    "total_gb": round(total.value / 1024 ** 3, 1),
                    "free_gb": round(free.value / 1024 ** 3, 1),
                    "removable": drive_type == 2,
                })
            except Exception:
                continue
    except Exception:
        pass
    return {"drives": out}


@app.post("/api/pick-folder")
def pick_folder(title: str = "选择要索引的文件夹"):
    """拉起自己的子进程弹原生文件夹选择框，避免阻塞服务、也避免误起新客户端。"""
    import tempfile
    import uuid
    from pathlib import Path as _Path

    from .config import APP_DIR

    out = _Path(tempfile.gettempdir()) / f"pickfolder_{uuid.uuid4().hex}.txt"
    if getattr(sys, "frozen", False):
        cmd = [sys.executable, "--pick-folder", str(out), title]
    else:
        cmd = [sys.executable, str(APP_DIR / "run.py"), "--pick-folder", str(out), title]

    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    try:
        subprocess.run(cmd, timeout=600, creationflags=flags)
        path = out.read_text(encoding="utf-8").strip() if out.exists() else ""
        return {"path": path}
    except Exception as e:
        return {"path": "", "error": str(e)}
    finally:
        try:
            out.unlink(missing_ok=True)
        except Exception:
            pass


# ------------------------------------------------------------------ 检索
@app.get("/api/search")
def api_search(q: str, root: int | None = None, ext: str | None = None,
               limit: int = Query(30, le=200), offset: int = 0):
    if root is None:
        cur = get_meta("current_root")
        root = int(cur) if cur else None
    return do_search(q, root_id=root, ext_filter=ext, limit=limit, offset=offset)


@app.get("/api/file/{fid}")
def api_file(fid: int):
    f = _file_row(fid)
    conn = connect()
    f["unit_count"] = conn.execute(
        "SELECT COUNT(*) c FROM units WHERE file_id=?", (fid,)).fetchone()["c"]
    f.pop("abs_path", None)
    for k in ("root_path",):
        f.pop(k, None)
    return f


@app.get("/api/units/{fid}")
def api_units(fid: int):
    return {"units": viewer.doc_units(fid)}


@app.get("/api/view/{fid}/{unit_no}")
def api_view(fid: int, unit_no: int, scale: float = 1.5, q: str | None = None):
    f = _file_row(fid)
    ext = f["ext"]
    if ext == ".pdf":
        d = viewer.render_pdf_page(f, unit_no, scale, q)
        quads = d["quads"]
        ocr_info = None

        # 文字层没有坐标框时，用 OCR 阶段记录的行框（扫描件）
        if not quads and q:
            u = connect().execute(
                "SELECT text, meta FROM units WHERE file_id=? AND no=? AND kind='page'",
                (fid, unit_no)).fetchone()
            if u and u["meta"]:
                try:
                    meta = json.loads(u["meta"])
                except Exception:
                    meta = {}
                quads = viewer.ocr_quads(u["text"], meta.get("ocr_boxes") or [], q, scale)

        # 扫描件一打开就排到 OCR 队首
        if f["doc_kind"] == "scanned":
            from .ocr import get_queue

            q0 = get_queue()
            queued = q0.submit(fid, 0)
            ocr_info = {"submitted": queued, **q0.status()}
        elif f["doc_kind"] == "scanned_ocr":
            from .ocr import engine_name

            ocr_info = {"submitted": False, "engine": engine_name(), "done": True}

        return {
            "type": "pdf",
            "image_url": f"/api/img/{fid}/{unit_no}?scale={scale}&q={q or ''}",
            "width": d["width"], "height": d["height"],
            "page_w": d["page_w"], "page_h": d["page_h"],
            "quads": quads, "page_count": d["page_count"],
            "text_chars": len(d["text"]),
            "ocr": ocr_info,
        }
    if ext == ".xlsx":
        return {"type": "xlsx", **viewer.xlsx_sheet(f["abs_path"], unit_no)}
    if ext == ".pptx":
        slides = viewer.pptx_slides(f["abs_path"])
        cur = next((s for s in slides if s["no"] == unit_no), {"text": ""})
        return {"type": "pptx", "slide": cur, "slide_count": len(slides)}
    # docx / 纯文本：直接给段落
    units = viewer.doc_units(fid)
    return {"type": "text", "units": units}


@app.get("/api/img/{fid}/{unit_no}")
def api_img(fid: int, unit_no: int, scale: float = 1.5, q: str | None = None):
    f = _file_row(fid)
    if f["ext"] != ".pdf":
        raise HTTPException(400, "只有 PDF 支持页图渲染")
    if not os.path.exists(f["abs_path"]):
        raise HTTPException(404, "原文件不存在")
    d = viewer.render_pdf_page(f, unit_no, scale, q)
    return Response(content=d["png"], media_type="image/png",
                    headers={"Cache-Control": "no-store"})


@app.post("/api/file/{fid}/open")
def api_open(fid: int):
    f = _file_row(fid)
    p = f["abs_path"]
    if not os.path.exists(p):
        raise HTTPException(404, "原文件不存在")
    os.startfile(p)  # noqa: S606
    return {"ok": True}


@app.post("/api/file/{fid}/reveal")
def api_reveal(fid: int):
    f = _file_row(fid)
    p = f["abs_path"]
    if not os.path.exists(p):
        raise HTTPException(404, "原文件不存在")
    subprocess.Popen(["explorer", "/select,", os.path.normpath(p)])
    return {"ok": True}


@app.post("/api/file/{fid}/reindex")
def api_reindex(fid: int):
    from .indexer import index_file
    f = _file_row(fid)
    conn = connect()
    root = conn.execute("SELECT index_drawings FROM roots WHERE id=?", (f["root_id"],)).fetchone()
    kind, pages, chars, err = index_file(
        conn, fid, f["abs_path"], f["ext"], f["size"], f["mtime"],
        bool(root["index_drawings"]))
    conn.commit()
    return {"ok": err is None, "doc_kind": kind, "pages": pages, "chars": chars, "error": err}


# ------------------------------------------------------------------ OCR
@app.get("/api/ocr/status")
def api_ocr_status():
    from .ocr import engine_name, get_queue

    st = get_queue().status()
    st["available"] = engine_name() != "none"
    return st


@app.post("/api/file/{fid}/ocr")
def api_ocr_file(fid: int, priority: int = 0):
    from .ocr import get_queue

    f = _file_row(fid)
    if f["ext"] != ".pdf":
        raise HTTPException(400, "目前只对 PDF 扫描件做 OCR")
    q0 = get_queue()
    q0.submit(fid, priority)
    return {"ok": True, **q0.status()}


# ------------------------------------------------------------------ 静态资源
app.mount("/", StaticFiles(directory=str(WEB_DIR), html=True), name="web")


def run():
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8765, log_level="warning")


if __name__ == "__main__":
    run()
