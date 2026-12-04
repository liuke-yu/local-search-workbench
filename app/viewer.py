"""预览渲染：PDF 页图 + 精确高亮坐标；Word/Excel/PPT 结构化数据。"""
from __future__ import annotations

import io, json, os
from collections import OrderedDict
from functools import lru_cache

import pypdfium2 as pdfium

from .db import connect
from .textutil import collapse, normalize_for_index

_img_cache = OrderedDict()
_CACHE_MAX = 16


def _cache_get(key):
    if key in _img_cache:
        _img_cache.move_to_end(key)
        return _img_cache[key]
    return None


def _cache_put(key, val):
    _img_cache[key] = val
    _img_cache.move_to_end(key)
    while len(_img_cache) > _CACHE_MAX:
        _img_cache.popitem(last=False)


def _merge_boxes(boxes, tol=2.0):
    """把同一基线的字符框合并成矩形，减少前端元素数量。"""
    if not boxes:
        return []
    lines = {}
    for (l, b, r, t) in boxes:
        key = round(b / tol)
        lines.setdefault(key, []).append((l, b, r, t))
    rects = []
    for _, group in lines.items():
        group.sort(key=lambda x: x[0])
        cur_l, cur_b, cur_r, cur_t = group[0]
        for (l, b, r, t) in group[1:]:
            if l - cur_r <= 6:      # 同行相邻（容忍字间距）
                cur_r = max(cur_r, r)
                cur_b = min(cur_b, b)
                cur_t = max(cur_t, t)
            else:
                rects.append((cur_l, cur_b, cur_r, cur_t))
                cur_l, cur_b, cur_r, cur_t = l, b, r, t
        rects.append((cur_l, cur_b, cur_r, cur_t))
    return rects


def ocr_quads(text: str, boxes, q: str, scale: float):
    """扫描件没有文字层，用 OCR 阶段记录的行框画高亮。"""
    if not q or not boxes or not text:
        return []
    low_t, low_q = text.lower(), q.lower()
    hits = []
    start = 0
    while True:
        p = low_t.find(low_q, start)
        if p < 0:
            break
        hits.append((p, p + len(low_q)))
        start = p + len(low_q)
    if not hits:
        return []
    out = []
    seen = set()
    for (s, e) in hits:
        for b in boxes:
            if b["e"] <= s or b["s"] >= e:
                continue
            key = (b["x"], b["y"])
            if key in seen:
                continue
            seen.add(key)
            out.append([round(b["x"] * scale, 1), round(b["y"] * scale, 1),
                        round(b["w"] * scale, 1), round(b["h"] * scale, 1)])
    return out


def render_pdf_page(file_row, page_no: int, scale: float = 1.5, q: str | None = None):
    key = (file_row["id"], page_no, scale, q or "")
    cached = _cache_get(key)
    if cached:
        return cached

    doc = pdfium.PdfDocument(file_row["abs_path"])
    try:
        total_pages = len(doc)
        if page_no < 1 or page_no > total_pages:
            page_no = 1
        page = doc[page_no - 1]
        page_w, page_h = page.get_size()

        text = ""
        quads = []
        try:
            tp = page.get_textpage()
            text = tp.get_text_range()
            if q:
                folded, idxmap = collapse(text)
                needle, _ = collapse(q)
                if needle:
                    low_f, low_n = folded.lower(), needle.lower()
                    start = 0
                    all_boxes = []
                    while True:
                        p = low_f.find(low_n, start)
                        if p < 0:
                            break
                        for k in range(p, p + len(needle)):
                            ci = idxmap[k]
                            try:
                                b = tp.get_charbox(ci, loose=True)
                            except Exception:
                                continue
                            if b[2] - b[0] <= 0.1 and b[3] - b[1] <= 0.1:
                                continue
                            all_boxes.append(tuple(b))
                        start = p + len(needle)
                    for (l, b, r, t) in _merge_boxes(all_boxes):
                        x = l * scale
                        y = (page_h - t) * scale
                        quads.append([round(x, 1), round(y, 1),
                                      round((r - l) * scale, 1), round((t - b) * scale, 1)])
        except Exception:
            pass

        bmp = page.render(scale=scale)
        pil = bmp.to_pil()
    finally:
        doc.close()

    buf = io.BytesIO()
    pil.save(buf, format="PNG", optimize=False, compress_level=1)
    png = buf.getvalue()

    result = {
        "png": png,
        "width": pil.width,
        "height": pil.height,
        "page_w": page_w,
        "page_h": page_h,
        "quads": quads,
        "text": text,
        "page_count": total_pages,
    }
    _cache_put(key, result)
    return result


def doc_units(file_id: int):
    conn = connect()
    rows = conn.execute(
        "SELECT id, kind, no, label, text, chars, meta FROM units WHERE file_id=? ORDER BY no",
        (file_id,)).fetchall()
    return [dict(r) for r in rows]


def xlsx_sheet(path: str, sheet_index: int, max_rows: int = 300, max_cols: int = 30):
    import openpyxl

    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        if sheet_index < 1 or sheet_index > len(wb.worksheets):
            sheet_index = 1
        ws = wb.worksheets[sheet_index - 1]
        rows = []
        for ri, row in enumerate(ws.iter_rows(max_row=max_rows, max_col=max_cols), 1):
            cells = []
            for cell in row:
                v = cell.value
                cells.append({"ref": cell.coordinate,
                              "text": "" if v is None else str(v)})
            if all(not c["text"].strip() for c in cells):
                continue
            rows.append({"no": ri, "cells": cells})
        return {"sheet": ws.title, "sheet_count": len(wb.worksheets), "rows": rows}
    finally:
        wb.close()


def pptx_slides(path: str):
    from pptx import Presentation

    prs = Presentation(path)
    out = []
    for i, slide in enumerate(prs.slides, 1):
        texts = []
        for shape in slide.shapes:
            if shape.has_text_frame and shape.text_frame.text.strip():
                texts.append(shape.text_frame.text)
            if getattr(shape, "has_table", False):
                for row in shape.table.rows:
                    texts.append(" | ".join(c.text for c in row.cells))
        out.append({"no": i, "text": "\n".join(texts)})
    return out
