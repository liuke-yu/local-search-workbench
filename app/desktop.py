"""桌面客户端：内嵌 WebView2 窗口，不依赖浏览器。"""
from __future__ import annotations

import os
import socket
import sys
import threading
import time
import traceback

from app.config import APP_DIR, LOG_DIR, PORT

LOG_FILE = LOG_DIR / "startup.log"


def log(msg: str):
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}\n")
    except Exception:
        pass


def show_error(title: str, text: str):
    """无控制台时也要让用户看到错误，而不是闪退。"""
    log(f"{title}: {text}")
    try:
        import ctypes

        ctypes.windll.user32.MessageBoxW(
            None, f"{text}\n\n详细信息已写入：\n{LOG_FILE}", title, 0x10)
    except Exception:
        pass
    try:
        print(f"{title}: {text}", file=sys.stderr)
    except Exception:
        pass


def find_port(start: int = PORT) -> int:
    for port in range(start, start + 20):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise RuntimeError("端口 8765~8785 都被占用，无法启动服务")


def _is_our_server(port: int) -> bool:
    """判断该端口上跑的是不是本程序（同一份数据目录），用于二次双击时复用。"""
    import json
    import urllib.request

    # 先用裸 socket 快速判断有没有人监听，避免走系统代理白等超时
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.15):
            pass
    except OSError:
        return False

    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"http://127.0.0.1:{port}/api/status", timeout=1.0) as r:
            data = json.load(r)
    except Exception:
        return False
    if not isinstance(data, dict) or data.get("app") != "local-search-workbench":
        return False
    # 只有数据目录一致才算同一个实例，避免复用到别的副本
    return os.path.normcase(data.get("data_dir", "")) == os.path.normcase(str(APP_DIR / "data"))


def find_existing() -> int | None:
    for port in range(PORT, PORT + 20):
        if _is_our_server(port):
            return port
    return None


def _activate_existing(port: int) -> bool:
    """让已运行的实例把自己的窗口拉到前台，成功则本进程直接退出。"""
    import json
    import urllib.request

    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        req = urllib.request.Request(f"http://127.0.0.1:{port}/api/activate", method="POST")
        with opener.open(req, timeout=3) as r:
            data = json.load(r)
        return bool(data.get("ok"))
    except Exception:
        return False


def wait_server(port: int, timeout: float = 25.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.4):
                return True
        except OSError:
            time.sleep(0.2)
    return False


def _serve(port: int):
    import uvicorn

    from app.main import app

    try:
        # log_config=None：不用 uvicorn 的默认日志配置。
        # 窗口程序没有控制台时 sys.stderr 可能无效，默认配置会直接抛
        # ValueError: Unable to configure formatter 'default'，导致服务起不来。
        uvicorn.run(app, host="127.0.0.1", port=port,
                    log_config=None, access_log=False, log_level="critical")
    except Exception:
        log("服务线程异常:\n" + traceback.format_exc())


def run_selftest(port: int, url: str) -> int:
    """打包后自检：开窗口 → 读 DOM → 关闭，用于验证客户端真的渲染出来了。"""
    import webview

    result = {"ok": False}

    def probe():
        win = webview.windows[0]
        try:
            time.sleep(3.5)
            title = win.evaluate_js("document.title")
            has_box = win.evaluate_js("!!document.getElementById('q')")
            has_root = win.evaluate_js("!!document.getElementById('rootBtn')")
            print(f"[selftest] title={title!r} 搜索框={has_box} 根目录按钮={has_root}", flush=True)
            log(f"[selftest] title={title!r} 搜索框={has_box} 根目录按钮={has_root}")
            result["ok"] = bool(has_box and has_root)
        except Exception as e:
            print(f"[selftest] DOM 读取失败: {e}", flush=True)
            log(f"[selftest] DOM 读取失败: {e}")
        finally:
            win.destroy()

    webview.create_window("自检", url, width=900, height=600)
    webview.start(probe)
    return 0 if result["ok"] else 1


SPLASH_HTML = """<!DOCTYPE html><html><head><meta charset="utf-8">
<style>
  html,body{height:100%;margin:0;background:#f6f7f9;color:#1f2329;
    font:14px/1.6 "Microsoft YaHei",system-ui,sans-serif;
    display:flex;align-items:center;justify-content:center;user-select:none}
  .box{text-align:center}
  .dot{width:44px;height:44px;margin:0 auto 18px;border-radius:50%;
    border:4px solid #dbe5f4;border-top-color:#1a6feb;animation:r .9s linear infinite}
  @keyframes r{to{transform:rotate(360deg)}}
  .t{font-size:15px;font-weight:600}
  .s{margin-top:6px;font-size:12px;color:#6b7280}
</style></head><body><div class="box">
<div class="dot"></div>
<div class="t">本地检索工作台</div>
<div class="s">正在启动，请稍候…</div>
</div></body></html>"""


def run_desktop(browser_fallback: bool = False) -> int:
    log("=== 启动 ===")
    log(f"可执行文件: {sys.executable}")
    log(f"APP_DIR={APP_DIR}")

    # 保护一：压缩包没解压就运行（缺 _internal）——直接说清楚，别闪退
    if getattr(sys, "frozen", False) and not (APP_DIR / "_internal").exists():
        show_error("本地检索工作台",
                   "程序目录不完整（缺少 _internal 文件夹）。\n\n"
                   "请不要直接在压缩包里双击运行。\n"
                   "请把压缩包完整解压到一个文件夹后，再双击里面的"
                   "「本地检索工作台.exe」。")
        return 1

    # 保护二：程序所在目录不可写（放 Program Files 会这样）
    try:
        probe = APP_DIR / ".write_test"
        probe.write_text("1", encoding="utf-8")
        probe.unlink()
    except Exception as e:
        show_error("本地检索工作台",
                   f"程序所在目录不可写，无法保存索引数据。\n\n"
                   f"请把整个文件夹移到 D 盘等有写入权限的位置再运行。\n\n{e}")
        return 1

    try:
        (APP_DIR / "data").mkdir(parents=True, exist_ok=True)
    except Exception as e:
        show_error("本地检索工作台", f"无法创建数据目录：{e}")
        return 1

    # 保护三：已经有实例在跑 —— 先把已有窗口拉到前台，再决定要不要开新窗口
    existing = find_existing()
    if existing:
        log(f"检测到已运行的实例，端口 {existing}")
        if _activate_existing(existing):
            log("已激活现有窗口，本次启动退出")
            return 0
        log("激活现有窗口失败，改为复用服务并再开一个窗口")
        port = existing
    else:
        port = find_port()
        threading.Thread(target=_serve, args=(port,), daemon=True, name="http").start()
        log(f"服务线程已启动，端口 {port}（等待就绪）")

    url = f"http://127.0.0.1:{port}"

    if "--browser" in sys.argv or browser_fallback:
        import webbrowser

        wait_server(port, timeout=120)
        webbrowser.open(url)
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            return 0

    try:
        import webview
    except Exception as e:
        log("pywebview 导入失败:\n" + traceback.format_exc())
        show_error("本地检索工作台",
                   f"内嵌窗口组件加载失败，将改用默认浏览器打开。\n\n{e}")
        import webbrowser

        webbrowser.open(url)
        while True:
            time.sleep(3600)

    log("打开客户端窗口（先显示启动提示）")
    window = webview.create_window(
        "本地检索工作台",
        html=SPLASH_HTML,
        width=1440,
        height=940,
        min_size=(1000, 640),
        text_select=True,
        background_color="#f6f7f9",
    )

    def _switch():
        # 服务就绪后把窗口内容换成真正界面
        if wait_server(port, timeout=120):
            try:
                window.load_url(url)
                log("界面已加载")
            except Exception:
                log("界面加载失败:\n" + traceback.format_exc())
        else:
            log("等待服务超时")
            show_error("本地检索工作台",
                       "本地服务启动失败。\n\n"
                       "常见原因：杀毒软件拦截、程序目录不可写、端口被占用。\n"
                       f"可把程序目录加入杀毒软件信任列表后重试。\n\n{LOG_FILE}")

    try:
        webview.start(_switch)
    except Exception:
        log("窗口异常:\n" + traceback.format_exc())
        raise
    log("客户端已关闭")
    return 0
