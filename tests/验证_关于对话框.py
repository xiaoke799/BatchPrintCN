# -*- coding: utf-8 -*-
"""「关于」对话框自测：版权信息 + 赞赏码。

验证内容：
  1. 版权/许可/作者/反馈 四项都在，且版权字符串与 config 一致
  2. 赞赏码图片在时：赞赏区块出现，二维码 2 张
  3. 赞赏码图片不在时：**整个赞赏区块隐藏**，不报错、不留空白裂图
  4. 点缩略图能弹出放大窗
  5. 两种主题各截一张图，供人工核对（数据/输出/关于对话框*.png）

不碰网络、不碰打印机。
"""
from __future__ import annotations

import ctypes
import os
import shutil
import sys
import time
from ctypes import wintypes
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
os.chdir(str(BASE))

import tkinter as tk                                            # noqa: E402

from app.config import (APP_AUTHOR, APP_COPYRIGHT, APP_EMAIL,   # noqa: E402
                        APP_GITHUB, APP_LICENSE, APP_NAME, APP_QQ_GROUP,
                        APP_VERSION, IMAGES_DIR)
from app.ui_dialogs import AboutDialog                          # noqa: E402
from app.ui_main import THEMES                                  # noqa: E402

OUT = BASE / "数据" / "输出"
u32 = ctypes.windll.user32
u32.SetProcessDPIAware()

PASS = FAIL = 0


def check(cond, msg, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [通过] {msg}" + (f" —— {extra}" if extra else ""))
    else:
        FAIL += 1
        print(f"  [失败] {msg}" + (f" —— {extra}" if extra else ""))


def walk(widget):
    """深度遍历所有子控件。"""
    for w in widget.winfo_children():
        yield w
        yield from walk(w)


def all_texts(win) -> list[str]:
    out = []
    for w in walk(win):
        try:
            t = w.cget("text")
            if t:
                out.append(str(t))
        except Exception:
            pass
    return out


class RECT(ctypes.Structure):
    _fields_ = [("l", ctypes.c_long), ("t", ctypes.c_long),
                ("r", ctypes.c_long), ("b", ctypes.c_long)]


class BIH(ctypes.Structure):
    _fields_ = [("biSize", ctypes.c_uint32), ("biWidth", ctypes.c_int32),
                ("biHeight", ctypes.c_int32), ("biPlanes", ctypes.c_uint16),
                ("biBitCount", ctypes.c_uint16), ("biCompression", ctypes.c_uint32),
                ("biSizeImage", ctypes.c_uint32), ("biXPelsPerMeter", ctypes.c_int32),
                ("biYPelsPerMeter", ctypes.c_int32), ("biClrUsed", ctypes.c_uint32),
                ("biClrImportant", ctypes.c_uint32)]


def capture(hwnd, path: Path):
    """用 PrintWindow 抓窗口自己画的像素（被别的窗口挡住也不影响）。"""
    from PIL import Image
    gdi = ctypes.windll.gdi32
    rc = RECT()
    u32.GetWindowRect(hwnd, ctypes.byref(rc))
    w, h = max(1, rc.r - rc.l), max(1, rc.b - rc.t)
    hdc = u32.GetWindowDC(hwnd)
    mfc = gdi.CreateCompatibleDC(hdc)
    bmp = gdi.CreateCompatibleBitmap(hdc, w, h)
    gdi.SelectObject(mfc, bmp)
    if not u32.PrintWindow(hwnd, mfc, 2):
        u32.PrintWindow(hwnd, mfc, 0)
    bi = BIH()
    bi.biSize = ctypes.sizeof(BIH)
    bi.biWidth, bi.biHeight, bi.biPlanes, bi.biBitCount = w, -h, 1, 32
    buf = ctypes.create_string_buffer(w * h * 4)
    gdi.GetDIBits(mfc, bmp, 0, h, buf, ctypes.byref(bi), 0)
    img = Image.frombuffer("RGBA", (w, h), buf.raw, "raw", "BGRA", 0, 1).convert("RGB")
    img.save(str(path))
    return img


def hwnd_of(win) -> int:
    win.update_idletasks()
    return int(win.winfo_id())


def root_of(win) -> int:
    h = hwnd_of(win)
    return int(u32.GetAncestor(h, 2)) or h


def run_case(theme_name: str, theme: dict, tag: str, hide_images: bool):
    print(f"\n=== 主题「{theme_name}」{'（隐藏收款码）' if hide_images else ''} ===")
    stash = None
    if hide_images:
        stash = IMAGES_DIR.with_name("images__hidden")
        if stash.exists():
            shutil.rmtree(stash, ignore_errors=True)
        os.rename(str(IMAGES_DIR), str(stash))

    root = tk.Tk()
    root.withdraw()
    dlg = None
    try:
        dlg = AboutDialog(root, APP_VERSION, theme)
        dlg.update()
        dlg.deiconify()
        dlg.update()
        time.sleep(0.6)

        texts = all_texts(dlg)
        joined = "\n".join(texts)

        if not hide_images:
            check(APP_COPYRIGHT in joined, "版权信息在「关于」里", APP_COPYRIGHT)
            check(APP_LICENSE in joined, "许可协议名在「关于」里", APP_LICENSE)
            check(APP_AUTHOR in joined, "作者名在「关于」里", APP_AUTHOR)
            check(APP_EMAIL in joined and APP_GITHUB in joined and APP_QQ_GROUP in joined,
                  "反馈方式（邮箱/GitHub/QQ群）都在")
            check(APP_NAME in joined, "应用名在「关于」里", APP_NAME)
            check("赞赏" in joined, "有「赞赏」区块标题")
            qr = [k for k in dlg._photos if k.startswith("thumb_")]
            check(len(qr) == 2, "两张收款码缩略图都加载了", str(qr))

            # 点缩略图应该弹放大窗
            before = len([w for w in walk(root) if isinstance(w, tk.Toplevel)])
            dlg._show_big(Path(IMAGES_DIR) / "donation_wechat.png", "微信赞赏码",
                          "打开微信「扫一扫」")
            dlg.update()
            after = len([w for w in walk(root) if isinstance(w, tk.Toplevel)])
            check(after > before, "点图片能弹出放大窗", f"{before} -> {after}")
            for w in list(walk(root)):
                if isinstance(w, tk.Toplevel) and w is not dlg:
                    w.destroy()
            dlg.update()

            h = root_of(dlg)
            img = capture(h, OUT / f"关于对话框_{tag}.png")
            check(img.width > 300 and img.height > 300, "截图成功",
                  f"{img.width}x{img.height} -> 关于对话框_{tag}.png")
            # 窗口里应该有色块（二维码是深色图）
            px = list(img.convert("L").getdata())
            dark = sum(1 for v in px if v < 100) / max(1, len(px))
            check(dark > 0.02, "界面里能看到二维码的深色像素", f"深色占比 {dark*100:.1f}%")
        else:
            check("赞赏" not in joined, "图不在时「赞赏」区块已隐藏（不留裂图）")
            check(APP_COPYRIGHT in joined, "版权信息照常在")
            check(len([k for k in dlg._photos if k.startswith("thumb_")]) == 0,
                  "没有加载任何缩略图")
            # 关掉也不该抛异常
            dlg.destroy()
            dlg = None
            check(True, "图不在时构造/销毁都没有异常")
    finally:
        if dlg is not None:
            try:
                dlg.destroy()
            except Exception:
                pass
        try:
            root.destroy()
        except Exception:
            pass
        if stash is not None and stash.exists():
            os.rename(str(stash), str(IMAGES_DIR))


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    print("收款码目录:", IMAGES_DIR, "存在:", IMAGES_DIR.exists())
    run_case("浅色", THEMES["浅色"], "浅色", hide_images=False)
    run_case("深色", THEMES["深色"], "深色", hide_images=False)
    run_case("浅色", THEMES["浅色"], "浅色", hide_images=True)
    print(f"\n关于对话框自测结束：通过 {PASS} 项，失败 {FAIL} 项")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
