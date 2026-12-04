"""程序入口：默认打开桌面客户端窗口；--browser 可退回浏览器模式。"""
from __future__ import annotations

import os
import sys
import traceback


def _ensure_stdio():
    """打包成无控制台窗口的程序时，stdout/stderr 可能是 None。
    不禁会影响 OCR 子进程的管道通信，还会让 uvicorn 的日志配置直接报错。"""
    import pathlib

    if sys.stdout is None:
        try:
            sys.stdout = os.fdopen(1, "w", encoding="utf-8", errors="replace", closefd=False)
        except Exception:
            sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        try:
            sys.stderr = os.fdopen(2, "w", encoding="utf-8", errors="replace", closefd=False)
        except Exception:
            try:
                logdir = pathlib.Path(sys.executable).parent / "logs"
                logdir.mkdir(parents=True, exist_ok=True)
                sys.stderr = open(logdir / "stderr.log", "a", encoding="utf-8")
            except Exception:
                sys.stderr = open(os.devnull, "w", encoding="utf-8")


def main() -> int:
    _ensure_stdio()

    # 内部使用：弹原生文件夹选择框（由服务进程拉起，避免阻塞服务）
    if "--pick-folder" in sys.argv:
        i = sys.argv.index("--pick-folder")
        out = sys.argv[i + 1]
        title = sys.argv[i + 2] if len(sys.argv) > i + 2 else "选择要索引的文件夹"
        from app.folder_picker import pick

        pick(out, title)
        return 0

    # 内部使用：OCR 子进程（由主进程拉起，逐页输出 JSONL）
    if "--ocr-worker" in sys.argv:
        from app.ocr_worker import run as ocr_run

        ocr_run(sys.argv[sys.argv.index("--ocr-worker") + 1])
        return 0

    # 诊断：--ocr-test 文件.pdf 页码
    if "--ocr-test" in sys.argv:
        idx = sys.argv.index("--ocr-test")
        path = sys.argv[idx + 1]
        page = int(sys.argv[idx + 2]) if len(sys.argv) > idx + 2 else 1
        from app.ocr import engine_name, ocr_page

        print("engine:", engine_name())
        txt = ocr_page(path, page)
        print("chars:", len(txt))
        print("text:", txt[:200])
        return 0

    # 内部使用：打包后自检（开窗口读 DOM 再关闭）
    if "--desktop-selftest" in sys.argv:
        from app.desktop import find_port, run_selftest, wait_server
        import threading

        port = find_port()
        from app.desktop import _serve

        threading.Thread(target=_serve, args=(port,), daemon=True).start()
        if not wait_server(port):
            print("服务未就绪", file=sys.stderr)
            return 1
        return run_selftest(port, f"http://127.0.0.1:{port}")

    try:
        from app.desktop import run_desktop

        return run_desktop()
    except Exception:
        from app.desktop import show_error

        show_error("本地检索工作台启动失败", traceback.format_exc())
        return 1


if __name__ == "__main__":
    sys.exit(main())
