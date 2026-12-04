"""OCR 子进程：逐页识别，把结果按 JSONL 打到标准输出。

独立进程运行有两个好处：
  1. OCR 引擎（系统 OCR 的 COM/WinRT）一旦异常，只死子进程，服务不受影响；
  2. 父进程可以边读边入库，界面能实时显示"第几页/共几页"。
"""
from __future__ import annotations

import json
import os
import sys


def run(pdf_path: str):
    from .ocr import ocr_page_ex

    import pypdfium2 as pdfium

    # 输出统一走 UTF-8，且 JSON 用 ASCII 转义：
    # 中文 Windows 控制台默认 GBK，直接输出中文会被父进程解成乱码。
    # 无控制台（打包成窗口程序）时 stdout 可能是 None，需要挂到管道 fd 上。
    try:
        if sys.stdout is None:
            sys.stdout = os.fdopen(1, "w", encoding="utf-8", errors="replace",
                                   closefd=False)
        else:
            sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

    doc = pdfium.PdfDocument(pdf_path)
    total = len(doc)
    doc.close()

    print(json.dumps({"type": "meta", "pages": total}, ensure_ascii=True), flush=True)
    for page_no in range(1, total + 1):
        try:
            text, boxes = ocr_page_ex(pdf_path, page_no)
        except Exception as e:
            print(json.dumps({"type": "error", "page": page_no, "chars": 0,
                              "msg": f"{type(e).__name__}: {e}"}, ensure_ascii=True), flush=True)
            continue
        print(json.dumps({"type": "page", "no": page_no, "text": text,
                          "boxes": boxes}, ensure_ascii=True), flush=True)
    print(json.dumps({"type": "done"}, ensure_ascii=True), flush=True)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(json.dumps({"type": "error", "msg": "缺少 PDF 路径"}), flush=True)
        sys.exit(2)
    run(sys.argv[1])
