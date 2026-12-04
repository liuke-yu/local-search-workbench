"""各类型文件的正文提取，统一产出 unit 列表。"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pypdfium2 as pdfium

from .config import (
    CONVERT_DIR, DENSITY_MIXED, DENSITY_TEXT, DRAWING_MAX_DENSITY,
    DRAWING_MIN_PAGES, LEGACY_EXTS, MAX_PAGES, TEXTUAL_NAME_HINTS,
)

WSC = re.compile(r"\s+")


def _density(text: str) -> int:
    return len(WSC.sub("", text or ""))


# ---------------------------------------------------------------- PDF
def extract_pdf(path: str, index_drawings: bool = False):
    """返回 (doc_kind, units, pages)。

    分类依据：文字密度 + 页面开幅。
      - 无文字层 + 大开幅（A3/A2/A1） → drawing（图集、施工图），不提取正文
      - 无文字层 + 常规开幅（A4/A5）   → scanned（扫描书/报告），待 OCR
    units: [(kind, no, label, text, meta)]
    """
    doc = pdfium.PdfDocument(path)
    total = min(len(doc), MAX_PAGES)

    probe_n = min(total, 8)
    probe_chars = 0
    big_side = 0.0
    for i in range(probe_n):
        try:
            page = doc[i]
            w, h = page.get_size()
            big_side = max(big_side, max(w, h))
            probe_chars += _density(page.get_textpage().get_text_range())
        except Exception:
            pass
    probe_avg = probe_chars / max(probe_n, 1)
    large_format = big_side > 900          # A3 及以上视为图纸开幅

    if probe_avg < DENSITY_MIXED:
        # 没有文字层：图纸还是扫描件？
        # 大开幅一般意味着图纸，但"规范/规程/手册"这类文件也可能是大开幅扫描件，
        # 早期一律判图纸，导致这些文件既没正文也没 OCR，关键词完全搜不到。
        name = os.path.basename(path)
        textual = any(h in name for h in TEXTUAL_NAME_HINTS)
        if large_format and not textual and not index_drawings:
            return "drawing", [], total
        return "scanned", [], total

    if large_format and probe_avg < DENSITY_TEXT and not index_drawings:
        name = os.path.basename(path)
        if not any(h in name for h in TEXTUAL_NAME_HINTS):
            return "drawing", [], total

    units = []
    chars_total = 0
    for i in range(total):
        try:
            txt = doc[i].get_textpage().get_text_range()
        except Exception:
            txt = ""
        chars_total += _density(txt)
        units.append(("page", i + 1, f"第 {i + 1} 页", txt, None))

    avg = chars_total / max(len(units), 1)
    if avg >= DENSITY_TEXT:
        kind = "text"
    elif avg >= DENSITY_MIXED:
        kind = "mixed"
    else:
        kind = "scanned"
    return kind, units, total


# ---------------------------------------------------------------- DOCX
def _docx_xml_fallback(path: str):
    """python-docx 在表格网格损坏时会抛异常，这里直接读 XML 兜底。"""
    import zipfile

    units = []
    try:
        with zipfile.ZipFile(path) as z:
            xml = z.read("word/document.xml").decode("utf-8", "ignore")
    except Exception:
        return units
    paras = re.findall(r"<w:p[ >].*?</w:p>", xml, flags=re.S)
    idx = 0
    for p in paras:
        texts = re.findall(r"<w:t[^>]*>(.*?)</w:t>", p, flags=re.S)
        t = "".join(texts)
        t = (t.replace("&amp;", "&").replace("&lt;", "<")
              .replace("&gt;", ">").replace("&quot;", '"'))
        if _density(t) < 2:
            continue
        idx += 1
        units.append(("para", idx, f"第 {idx} 段", t, None))
    return units


def extract_docx(path: str):
    import docx

    units = []
    try:
        d = docx.Document(path)
        idx = 0
        for p in d.paragraphs:
            t = p.text
            if _density(t) < 2:
                continue
            idx += 1
            units.append(("para", idx, f"第 {idx} 段", t, None))
        for ti, table in enumerate(d.tables, 1):
            try:
                for ri, row in enumerate(table.rows, 1):
                    cells = [c.text.strip() for c in row.cells]
                    t = " | ".join([c for c in cells if c])
                    if _density(t) < 2:
                        continue
                    idx += 1
                    units.append(("para", idx, f"表{ti} 第{ri}行", t, None))
            except Exception:
                continue   # 单张表结构损坏不影响其余部分
    except Exception:
        units = _docx_xml_fallback(path)
    return ("text" if units else "binary"), units, len(units)


# ---------------------------------------------------------------- XLSX
def extract_xlsx(path: str, max_cells: int = 400_000):
    import openpyxl

    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    units = []
    total_cells = 0
    try:
        for sheet_no, ws in enumerate(wb.worksheets, 1):
            parts = []
            spans = []
            cursor = 0
            for row in ws.iter_rows():
                for cell in row:
                    v = cell.value
                    if v is None:
                        continue
                    s = str(v).strip()
                    if not s:
                        continue
                    total_cells += 1
                    if total_cells > max_cells:
                        break
                    spans.append({"ref": f"{ws.title}!{cell.coordinate}", "start": cursor, "len": len(s)})
                    parts.append(s)
                    cursor += len(s) + 1
                if total_cells > max_cells:
                    break
            if parts:
                text = "\n".join(parts)
                units.append(("sheet", sheet_no, f"工作表 {ws.title}", text, {"spans": spans}))
            if total_cells > max_cells:
                break
    finally:
        wb.close()
    return ("text" if units else "binary"), units, len(units)


# ---------------------------------------------------------------- PPTX
def extract_pptx(path: str):
    from pptx import Presentation

    prs = Presentation(path)
    units = []
    for i, slide in enumerate(prs.slides, 1):
        texts = []
        for shape in slide.shapes:
            if shape.has_text_frame:
                t = shape.text_frame.text
                if t.strip():
                    texts.append(t)
            if getattr(shape, "has_table", False):
                for row in shape.table.rows:
                    texts.append(" | ".join(c.text for c in row.cells))
        text = "\n".join(texts)
        if _density(text) < 2:
            continue
        units.append(("slide", i, f"第 {i} 页幻灯片", text, None))
    return ("text" if units else "binary"), units, len(units)


# ---------------------------------------------------------------- 纯文本
def extract_text(path: str):
    raw = Path(path).read_bytes()
    for enc in ("utf-8", "gb18030", "utf-16"):
        try:
            txt = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        txt = raw.decode("utf-8", "ignore")
    if path.lower().endswith((".htm", ".html")):
        txt = re.sub(r"<script.*?</script>|<style.*?</style>", " ", txt, flags=re.S | re.I)
        txt = re.sub(r"<[^>]+>", " ", txt)
        txt = re.sub(r"&nbsp;?", " ", txt)
    txt = WSC.sub(" ", txt)
    # 过长文本按 200 行切块，便于定位
    units = []
    chunk = 4000
    for i in range(0, len(txt), chunk):
        seg = txt[i:i + chunk]
        n = len(units) + 1
        units.append(("chunk", n, f"第 {n} 段", seg, {"offset": i}))
    return ("text" if units else "binary"), units, len(units)


# ---------------------------------------------------------------- 旧格式转换
CONVERT_SCRIPT = r"""
import sys, win32com.client as w
src, dst, kind = sys.argv[1], sys.argv[2], sys.argv[3]
app = None
try:
    if kind == 'doc':
        app = w.Dispatch('KWPS.Application')
        app.Visible = False
        doc = app.Documents.Open(src, ReadOnly=True, AddToRecentFiles=False)
        doc.SaveAs2(dst, FileFormat=16)   # docx
        doc.Close(False)
    else:
        app = w.Dispatch('KET.Application')
        app.Visible = False
        wb = app.Workbooks.Open(src, ReadOnly=True)
        wb.SaveAs(dst, FileFormat=51)     # xlsx
        wb.Close(False)
finally:
    if app is not None:
        try: app.Quit()
        except Exception: pass
"""


def convert_legacy(path: str) -> str | None:
    """把 .doc/.xls 转成 .docx/.xlsx（经 WPS COM，独立子进程，带超时）。"""
    import hashlib

    ext = Path(path).suffix.lower()
    kind = "doc" if ext in (".doc", ".ppt") else "xls"
    target_ext = ".docx" if kind == "doc" else ".xlsx"
    # 用稳定的哈希做缓存键：内置 hash() 每次进程重启都会变，会导致重复转换
    try:
        st = os.stat(path)
        seed = f"{os.path.abspath(path)}|{int(st.st_size)}|{int(st.st_mtime)}"
    except OSError:
        seed = os.path.abspath(path)
    tag = hashlib.sha1(seed.encode("utf-8")).hexdigest()[:12]
    dst = CONVERT_DIR / (Path(path).stem + "_" + tag + target_ext)
    if dst.exists() and dst.stat().st_size > 0:
        return str(dst)
    try:
        subprocess.run(
            [sys.executable, "-c", CONVERT_SCRIPT, path, str(dst), kind],
            timeout=180, capture_output=True,
        )
    except Exception:
        return None
    return str(dst) if dst.exists() and dst.stat().st_size > 0 else None


# ---------------------------------------------------------------- 分发
def extract(path: str, index_drawings: bool = False):
    """返回 (doc_kind, units, pages, error)。"""
    ext = Path(path).suffix.lower()
    try:
        if ext == ".pdf":
            k, u, p = extract_pdf(path, index_drawings)
            return k, u, p, None
        if ext == ".docx":
            k, u, p = extract_docx(path)
            return k, u, p, None
        if ext == ".xlsx":
            k, u, p = extract_xlsx(path)
            return k, u, p, None
        if ext == ".pptx":
            k, u, p = extract_pptx(path)
            return k, u, p, None
        if ext in LEGACY_EXTS:
            conv = convert_legacy(path)
            if not conv:
                return "binary", [], 0, "旧格式转换失败"
            if conv.endswith(".docx"):
                k, u, p = extract_docx(conv)
            else:
                k, u, p = extract_xlsx(conv)
            return k, u, p, None
        if ext in (".txt", ".md", ".htm", ".html", ".csv", ".rtf"):
            k, u, p = extract_text(path)
            return k, u, p, None
        return "binary", [], 0, None
    except Exception as e:  # 单文件失败不影响整体
        return "binary", [], 0, f"{type(e).__name__}: {e}"
