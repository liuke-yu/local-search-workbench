# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置：便携式桌面客户端，不含任何联网组件。"""
from pathlib import Path

from PyInstaller.utils.hooks import (
    collect_data_files, collect_dynamic_libs, collect_submodules,
)

ROOT = Path(SPECPATH).resolve().parent

hiddenimports = [
    "uvicorn.logging", "uvicorn.loops", "uvicorn.loops.auto",
    "uvicorn.protocols", "uvicorn.protocols.http",
    "uvicorn.protocols.http.auto", "uvicorn.protocols.http.h11_impl",
    "uvicorn.protocols.websockets", "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespan", "uvicorn.lifespan.on", "websockets.legacy",
    "winrt.windows.media.ocr", "winrt.windows.globalization",
    "winrt.windows.graphics.imaging", "winrt.windows.storage.streams",
    "winrt.windows.foundation", "winrt.windows.foundation.collections",
    "app.ocr_worker", "app.desktop", "app.folder_picker",
    "clr_loader", "pythonnet", "clr",
    "win32gui", "win32con", "win32api", "win32com.shell",
    "webview.platforms.winforms", "webview.platforms.edgechromium",
]
hiddenimports += collect_submodules("webview")

# 这些体积大且本机不一定用到，不进包（OCR 走系统引擎）
excludes = [
    "matplotlib", "scipy", "pandas", "torch", "onnxruntime",
    "cv2", "rapidocr_onnxruntime", "PyQt5", "PySide6", "IPython",
    "notebook", "pytest", "setuptools", "pip",
]

datas = [
    (str(ROOT / "web"), "web"),
]
datas += collect_data_files("webview")

binaries = collect_dynamic_libs("pythonnet") + collect_dynamic_libs("clr_loader")

a = Analysis(
    [str(ROOT / "run.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="本地检索工作台",
    icon=str(ROOT / "packaging" / "app.ico"),
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,          # 无黑框：双击直接出窗口
    disable_windowed_traceback=False,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="本地检索工作台",
)
