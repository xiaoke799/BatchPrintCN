# -*- coding: utf-8 -*-
"""Windows 原生窗口装饰的少量定制：标题栏配色 + 窗口图标。

这里**只重着色，不动窗口边框本身**。保留原生边框是有意的：
拖到屏幕边缘自动分屏（Aero Snap）、Win11 悬停最大化按钮的贴靠布局、
边缘拖拽缩放、系统阴影、任务栏按钮、窗口动画——这些全都是免费且不出 bug 的。
自绘标题栏（overrideredirect）虽然能把按钮画得更好看，但上面这些会一起丢掉，
缩放还得自己写八个方向的命中测试，对一个办公打印工具来说不划算。

用到的 DWM 属性（见 dwmapi.h）：
    34  DWMWA_BORDER_COLOR              窗口边框颜色     Win11 22000+
    35  DWMWA_CAPTION_COLOR             标题栏底色       Win11 22000+
    36  DWMWA_TEXT_COLOR                标题栏文字颜色   Win11 22000+
    20  DWMWA_USE_IMMERSIVE_DARK_MODE   深色标题栏       Win10 20H1+
                                                   （更早的版本编号是 19）
Win11 上真正决定「关闭/最小化/最大化」那三个按钮图标是黑是白的，是第 20 号属性；
34/35/36 只改底色、字色和边框。所以深色主题必须同时把 20 设成 1。
"""

from __future__ import annotations

import ctypes
import os
import sys
from ctypes import wintypes

DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_USE_IMMERSIVE_DARK_MODE_OLD = 19
DWMWA_BORDER_COLOR = 34
DWMWA_CAPTION_COLOR = 35
DWMWA_TEXT_COLOR = 36
DWMWA_COLOR_DEFAULT = 0xFFFFFFFF
GA_ROOT = 2


def is_windows() -> bool:
    return sys.platform == "win32"


def hex_to_colorref(color: str) -> int:
    """'#RRGGBB' -> COLORREF(0x00BBGGRR)。

    DWM 要的是 BGR 顺序，直接塞 RGB 会得到红蓝互换的标题栏——很容易写反，
    所以单独拎出来当一个可测的函数。
    """
    s = (color or "").strip().lstrip("#")
    if len(s) != 6:
        return DWMWA_COLOR_DEFAULT
    try:
        r = int(s[0:2], 16)
        g = int(s[2:4], 16)
        b = int(s[4:6], 16)
    except ValueError:
        return DWMWA_COLOR_DEFAULT
    return (b << 16) | (g << 8) | r


def top_level_hwnd(window) -> int:
    """拿到**真正带标题栏的那个顶层窗口**句柄。

    Tk 的 winfo_id() 给的是 Tk 自己创建的子窗口，拿它去设 DWM 属性是没效果的
    （调用会成功返回，但标题栏纹丝不动，很容易误以为代码生效了）。
    必须用 GetAncestor(GA_ROOT) 走到最外层。
    """
    if not is_windows():
        return 0
    try:
        hwnd = int(window.winfo_id())
    except Exception:
        return 0
    if not hwnd:
        return 0
    try:
        user32 = ctypes.windll.user32
        user32.GetAncestor.restype = wintypes.HWND
        user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        root = user32.GetAncestor(wintypes.HWND(hwnd), GA_ROOT)
        if root:
            return int(root)
    except Exception:
        pass
    return hwnd


def _dwm_set(hwnd: int, attr: int, value: int) -> bool:
    try:
        dwm = ctypes.windll.dwmapi
        v = ctypes.c_int(value)
        rc = dwm.DwmSetWindowAttribute(
            wintypes.HWND(hwnd),
            ctypes.c_uint(attr),
            ctypes.byref(v),
            ctypes.sizeof(v),
        )
        return rc == 0
    except Exception:
        return False


def apply_titlebar_theme(window, theme: dict, dark: bool) -> dict:
    """把标题栏配色改成跟界面主题一致。返回每个属性是否设置成功（方便自测断言）。

    单独一个属性失败不影响其它：Win10 上 34/35/36 会返回 E_INVALIDARG，
    但 20 号（深色标题栏）通常是有效的，那种情况下至少明暗是对的。
    """
    out = {}
    if not is_windows():
        return out
    hwnd = top_level_hwnd(window)
    if not hwnd:
        return out
    out["hwnd"] = hwnd
    want_dark = 1 if dark else 0
    ok = _dwm_set(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE, want_dark)
    if not ok:
        ok = _dwm_set(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE_OLD, want_dark)
    out["dark_mode"] = ok
    out["caption"] = _dwm_set(
        hwnd, DWMWA_CAPTION_COLOR, hex_to_colorref(theme.get("head", "#eef2f8")))
    out["text"] = _dwm_set(
        hwnd, DWMWA_TEXT_COLOR, hex_to_colorref(theme.get("fg", "#1f2937")))
    out["border"] = _dwm_set(
        hwnd, DWMWA_BORDER_COLOR, hex_to_colorref(theme.get("border", "#e2e8f0")))
    return out


def icon_file() -> str | None:
    """运行时能拿到的 icon.ico 路径。

    打包成 exe 后代码在 _MEIPASS 里，所以必须在 build_exe.py 里
    用 --add-data 把 app/icon.ico 一起打进去，否则这里找不到文件，
    对话框就只能顶着 Tk 的默认羽毛图标。
    """
    try:
        from .config import BASE_DIR
    except Exception:
        return None
    p = BASE_DIR / "app" / "icon.ico"
    return str(p) if os.path.exists(p) else None


def set_window_icon(window, path: str | None = None) -> bool:
    """给窗口设图标。默认那个还要顺手设成 Tk 的全局默认，这样后面弹出的
    对话框（关于 / 使用说明 / 文件参数…）也会自动带上，不用一个个设。
    """
    p = path or icon_file()
    if not p or not os.path.exists(p):
        return False
    ok = False
    try:
        window.iconbitmap(p)
        ok = True
    except Exception:
        pass
    try:
        window.iconbitmap(default=p)
        ok = True
    except Exception:
        pass
    return ok
