"""原生文件夹选择框。

为什么不用 tkinter：
  1. 打包时 tkinter 被裁掉了，窗口版里根本没有这个模块；
  2. 早期实现用 `sys.executable -c "tkinter 脚本"` 起子进程，
     而打包后 sys.executable 是 exe 不是 python，`-c` 参数会被当成普通启动，
     结果是**又弹出一个客户端窗口**——这就是"点添加文件夹却冒出个新窗口"的原因。
现在改为：由主程序拉起自己的 `--pick-folder` 子进程，子进程里用 Windows 原生对话框。
"""
from __future__ import annotations

from pathlib import Path


def pick(out_path: str, title: str = "选择要索引的文件夹") -> str:
    path = ""
    try:
        path = _win32_pick(title)
    except Exception:
        try:
            path = _tk_pick(title)
        except Exception:
            path = ""
    try:
        Path(out_path).write_text(path or "", encoding="utf-8")
    except Exception:
        pass
    return path


def _win32_pick(title: str) -> str:
    """直接调 shell32.SHBrowseForFolderW。

    不用 pywin32 的封装：它的参数个数在不同版本里不一致，实测会抛
    TypeError: 'str' object cannot be interpreted as an integer。
    """
    import ctypes
    import ctypes.wintypes as wt

    class BROWSEINFOW(ctypes.Structure):
        _fields_ = [
            ("hwndOwner", wt.HWND),
            ("pidlRoot", ctypes.c_void_p),
            ("pszDisplayName", wt.LPWSTR),
            ("lpszTitle", wt.LPCWSTR),
            ("ulFlags", wt.UINT),
            ("lpfn", ctypes.c_void_p),
            ("lParam", wt.LPARAM),
            ("iImage", ctypes.c_int),
        ]

    ole32 = ctypes.windll.ole32
    shell32 = ctypes.windll.shell32
    user32 = ctypes.windll.user32

    ole32.CoInitialize(None)
    try:
        name_buf = ctypes.create_unicode_buffer(260)
        bi = BROWSEINFOW()
        bi.hwndOwner = user32.GetForegroundWindow()
        bi.pszDisplayName = ctypes.cast(name_buf, wt.LPWSTR)
        bi.lpszTitle = title
        # BIF_RETURNONLYFSDIRS | BIF_NEWDIALOGSTYLE | BIF_EDITBOX
        bi.ulFlags = 0x0001 | 0x0040 | 0x0010

        shell32.SHBrowseForFolderW.restype = ctypes.c_void_p
        pidl = shell32.SHBrowseForFolderW(ctypes.byref(bi))
        if not pidl:
            return ""
        path_buf = ctypes.create_unicode_buffer(1024)
        shell32.SHGetPathFromIDListW.argtypes = [ctypes.c_void_p, wt.LPWSTR]
        ok = shell32.SHGetPathFromIDListW(pidl, path_buf)
        ole32.CoTaskMemFree(ctypes.c_void_p(pidl))
        return path_buf.value if ok else ""
    finally:
        try:
            ole32.CoUninitialize()
        except Exception:
            pass


def _tk_pick(title: str) -> str:
    """兜底：开发环境或系统对话框不可用时。"""
    import tkinter as tk
    from tkinter import filedialog

    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    try:
        return filedialog.askdirectory(title=title) or ""
    finally:
        root.destroy()
