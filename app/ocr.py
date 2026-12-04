"""扫描件 OCR：优先用 Windows 系统 OCR（快），可选回退 RapidOCR。"""
from __future__ import annotations

import asyncio
import threading
import time
from typing import Callable

import numpy as np
import pypdfium2 as pdfium

_win_engine = None
_win_error = None
_rapid_engine = None

OCR_DPI = 200          # 实测 200 DPI 在清晰度与速度间最平衡（约 0.15 秒/页）
_engine_name = None


def engine_name() -> str:
    global _engine_name
    if _engine_name is None:
        _engine_name = "windows" if _get_win_engine() else ("rapidocr" if _get_rapid() else "none")
    return _engine_name


# ------------------------------------------------------------------ Windows OCR
def _get_win_engine():
    global _win_engine, _win_error
    if _win_engine is not None or _win_error is not None:
        return _win_engine
    try:
        from winrt.windows.globalization import Language
        from winrt.windows.media.ocr import OcrEngine

        eng = OcrEngine.try_create_from_language(Language("zh-Hans-CN"))
        if eng is None:
            eng = OcrEngine.try_create_from_user_profile_languages()
        _win_engine = eng
    except Exception as e:      # 系统没有中文 OCR 语言包
        _win_error = f"{type(e).__name__}: {e}"
        _win_engine = None
    return _win_engine


def _to_bitmap(arr: np.ndarray):
    from winrt.windows.graphics.imaging import BitmapPixelFormat, SoftwareBitmap
    from winrt.windows.storage.streams import DataWriter

    h, w = arr.shape[:2]
    writer = DataWriter()
    writer.write_bytes(np.ascontiguousarray(arr).tobytes())
    buf = writer.detach_buffer()
    return SoftwareBitmap.create_copy_from_buffer(buf, BitmapPixelFormat.GRAY8, w, h)


async def _win_recognize(engine, arr: np.ndarray):
    """返回 (文本, 行框列表)。行框用于在扫描件预览里画高亮。"""
    bmp = _to_bitmap(arr)
    result = await engine.recognize_async(bmp)
    parts = []
    boxes = []
    cursor = 0
    for line in result.lines:
        # 系统 OCR 会在汉字之间插空格，去掉后与正文一致
        t = "".join(line.text.split())
        if not t:
            continue
        x0 = y0 = 1e9
        x1 = y1 = -1e9
        for w in line.words:
            r = w.bounding_rect
            x0 = min(x0, r.x)
            y0 = min(y0, r.y)
            x1 = max(x1, r.x + r.width)
            y1 = max(y1, r.y + r.height)
        if x1 < x0:
            continue
        parts.append(t)
        boxes.append({"s": cursor, "e": cursor + len(t),
                      "x": float(x0), "y": float(y0),
                      "w": float(x1 - x0), "h": float(y1 - y0)})
        cursor += len(t)
    return "".join(parts), boxes


# ------------------------------------------------------------------ RapidOCR 回退
def _get_rapid():
    global _rapid_engine
    if _rapid_engine is not None:
        return _rapid_engine
    try:
        import importlib

        mod = importlib.import_module("rapidocr_onnxruntime")
        _rapid_engine = mod.RapidOCR(use_cls=False)
    except Exception:
        _rapid_engine = None
    return _rapid_engine


def _rapid_recognize(engine, arr: np.ndarray) -> str:
    res, _ = engine(arr)
    if not res:
        return ""
    return "".join("".join(x[1].split()) for x in res)


# ------------------------------------------------------------------ 对外
def render_page_gray(path: str, page_index: int, dpi: int = OCR_DPI) -> np.ndarray:
    doc = pdfium.PdfDocument(path)
    try:
        page = doc[page_index]
        bmp = page.render(scale=dpi / 72)
        pil = bmp.to_pil().convert("L")
    finally:
        doc.close()
    # 扫描件普遍偏灰，先拉对比度再识别，实测能救回一部分模糊字
    from PIL import ImageOps

    pil = ImageOps.autocontrast(pil, cutoff=2)
    return np.array(pil)


def quality_score(text: str) -> int:
    """粗估识别质量：正常排版文本里，常见汉字/字母/标点应占绝大多数。
    OCR 失败时会大量出现生僻字与乱码符号，可用它给出 0~100 的可信度。"""
    if not text:
        return 0
    good = 0
    for ch in text:
        o = ord(ch)
        if 0x4E00 <= o <= 0x9FFF:            # 常用汉字区
            good += 1
        elif ch.isascii() and (ch.isalnum() or ch in " .,%()[]-/:"):
            good += 1
        elif ch in "，。、；：（）《》【】“”‘’—…·％":
            good += 1
    return round(good / len(text) * 100)


def ocr_page_ex(path: str, page_no: int, dpi: int = OCR_DPI):
    """对 PDF 第 page_no 页做 OCR，返回 (文本, 行框[pt 坐标系])。"""
    arr = render_page_gray(path, page_no - 1, dpi)
    scale = dpi / 72.0
    eng = _get_win_engine()
    if eng is not None:
        try:
            text, boxes = asyncio.run(_win_recognize(eng, arr))
            for b in boxes:      # 像素 → PDF 点
                for k in ("x", "y", "w", "h"):
                    b[k] = round(b[k] / scale, 1)
            return text, boxes
        except Exception:
            pass
    rapid = _get_rapid()
    if rapid is not None:
        try:
            return _rapid_recognize(rapid, arr), []
        except Exception:
            pass
    return "", []


def ocr_page(path: str, page_no: int, dpi: int = OCR_DPI) -> str:
    return ocr_page_ex(path, page_no, dpi)[0]


# ------------------------------------------------------------------ 队列
class OcrQueue:
    """按需优先的 OCR 队列：前台（用户打开的文件）插队，后台批量靠后。

    多路并行：每个 worker 各起一个子进程，互不干扰。
    单页约 0.13 秒，单线程跑 4 万页要 90 分钟，3 路并行约 30 分钟。
    """

    def __init__(self, on_done: Callable[[int], None], workers: int = 3):
        self.on_done = on_done
        self._jobs: dict[int, int] = {}      # file_id -> priority（越小越优先）
        self._active: dict[int, list] = {}   # file_id -> [已处理页, 总页]
        self._lock = threading.Lock()
        self._cv = threading.Condition(self._lock)
        self._stop = False
        self._threads = []
        for i in range(max(1, workers)):
            t = threading.Thread(target=self._loop, name=f"ocr-{i}", daemon=True)
            t.start()
            self._threads.append(t)

    # ---- 提交
    def submit(self, file_id: int, priority: int = 5) -> bool:
        with self._lock:
            if file_id in self._active:
                return False
            old = self._jobs.get(file_id)
            if old is not None and old <= priority:
                return False
            self._jobs[file_id] = priority
            self._cv.notify()
        return True

    def cancel_all(self):
        with self._lock:
            self._jobs.clear()

    def stop(self):
        with self._lock:
            self._stop = True
            self._cv.notify()

    # ---- 状态
    def status(self) -> dict:
        with self._lock:
            page = sum(v[0] for v in self._active.values())
            total = sum(v[1] for v in self._active.values())
            return {
                "running": next(iter(self._active), None),
                "active": len(self._active),
                "active_ids": list(self._active.keys()),
                "page": page,
                "total": total,
                "pending": len(self._jobs),
                "workers": len(self._threads),
                "engine": engine_name(),
            }

    # ---- 主循环
    def _loop(self):
        while True:
            with self._lock:
                while not self._jobs and not self._stop:
                    self._cv.wait(timeout=2.0)
                if self._stop:
                    return
                if not self._jobs:
                    continue
                fid = min(self._jobs, key=lambda k: (self._jobs[k], k))
                self._jobs.pop(fid, None)
                self._active[fid] = [0, 0]
            try:
                self._process(fid)
            except Exception:
                pass
            finally:
                with self._lock:
                    self._active.pop(fid, None)
            try:
                self.on_done(fid)
            except Exception:
                pass

    def _set_progress(self, file_id: int, page: int | None = None, total: int | None = None):
        with self._lock:
            if file_id not in self._active:
                self._active[file_id] = [0, 0]
            if page is not None:
                self._active[file_id][0] = page
            if total is not None:
                self._active[file_id][1] = total

    def _process(self, file_id: int):
        """在独立子进程里做 OCR，父进程逐页读结果入库。"""
        import json as _json
        import os
        import subprocess
        import sys as _sys

        from .db import connect
        from .textutil import make_body

        conn = connect()
        row = conn.execute(
            "SELECT f.*, r.path AS root_path FROM files f JOIN roots r ON r.id=f.root_id "
            "WHERE f.id=?", (file_id,)).fetchone()
        if not row or row["ext"] != ".pdf":
            return

        path = os.path.join(row["root_path"], row["rel_path"])
        if not os.path.exists(path):
            return

        self.clear_and_reocr(file_id)
        total = row["pages"] or 0
        self._set_progress(file_id, page=0, total=total)

        conn.execute("UPDATE files SET ocr_state='running' WHERE id=?", (file_id,))
        conn.commit()

        if getattr(_sys, "frozen", False):
            cmd = [_sys.executable, "--ocr-worker", path]
        else:
            cmd = [_sys.executable, "-m", "app.ocr_worker", path]

        # 子进程不继承控制台窗口，避免闪黑框
        flags = 0
        if os.name == "nt":
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

        chars_total = 0
        failed = False
        try:
            proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                text=True, encoding="utf-8", errors="ignore",
                bufsize=1, creationflags=flags)
        except Exception:
            conn.execute("UPDATE files SET ocr_state='failed' WHERE id=?", (file_id,))
            conn.commit()
            return

        def finish(state: str):
            qs = None
            conn.execute(
                "UPDATE files SET doc_kind=?, chars=?, ocr_state=?, ocr_quality=?,"
                " indexed_at=datetime('now','localtime') WHERE id=?",
                ("scanned_ocr" if chars_total else "scanned",
                 chars_total, state, qs, file_id))
            conn.commit()

        try:
            for line in proc.stdout:                       # type: ignore[union-attr]
                line = line.strip()
                if not line:
                    continue
                try:
                    msg = _json.loads(line)
                except Exception:
                    continue
                if msg.get("type") == "meta":
                    self._set_progress(file_id, total=msg.get("pages") or total)
                elif msg.get("type") == "page":
                    no = msg["no"]
                    txt = msg.get("text") or ""
                    self._set_progress(file_id, page=no)
                    if not txt:
                        continue
                    chars_total += len(txt)
                    meta = None
                    if msg.get("boxes"):
                        meta = _json.dumps({"ocr_boxes": msg["boxes"]}, ensure_ascii=False)
                    conn.execute(
                        "INSERT INTO units(file_id,kind,no,label,text,chars,meta) "
                        "VALUES(?,?,?,?,?,?,?)",
                        (file_id, "page", no, f"第 {no} 页（OCR）", txt, len(txt), meta))
                    uid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
                    body = make_body(txt)
                    if body:
                        conn.execute(
                            "INSERT INTO units_fts(rowid, body, units_id, file_id) "
                            "VALUES(?,?,?,?)", (uid, body, uid, file_id))
                    if no % 5 == 0:
                        conn.commit()
                elif msg.get("type") == "error":
                    failed = True
            proc.wait(timeout=30)
        except Exception:
            failed = True
            try:
                proc.kill()
            except Exception:
                pass

        finish("failed" if (failed and not chars_total) else "done")

        conn.execute(
            "UPDATE files SET doc_kind='scanned_ocr', chars=?, ocr_state='done',"
            " indexed_at=datetime('now','localtime') WHERE id=?",
            (chars_total, file_id))
        conn.commit()

    def clear_and_reocr(self, file_id: int):
        from .db import connect

        conn = connect()
        ids = [r["id"] for r in conn.execute("SELECT id FROM units WHERE file_id=?", (file_id,))]
        for uid in ids:
            conn.execute("DELETE FROM units_fts WHERE rowid=?", (uid,))
        conn.execute("DELETE FROM units WHERE file_id=?", (file_id,))
        conn.commit()


_queue: OcrQueue | None = None


def get_queue() -> OcrQueue:
    global _queue
    if _queue is None:
        from .indexer import after_ocr

        _queue = OcrQueue(on_done=after_ocr)
    return _queue
