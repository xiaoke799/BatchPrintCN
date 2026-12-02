# -*- coding: utf-8 -*-
"""界面细节样式：目前只有一件事——把「勾选框」画成一眼能看懂的 ✓。

为什么要自己画（2026-10-10 用户反馈：「选项那个叉换成打勾吧，弄大一点点，
要不然感觉像关闭」）：

ttk 的 `Checkbutton` 在 clam 主题下，"已选中"是用主题自带的一张位图画出来的
——一个比文字还小一圈的深色方块，里面画个 **叉**。放大看确实是叉，不是勾：

    ┌──┐
    │✗ │  合并时插入书签（目录）      ← 用户看到的就是这个
    └──┘
    ┌──┐
    │  │  每个文件前插入分隔页
    └──┘

放在「输出选项」里一排开关上，第一眼很容易读成"关闭/取消"。

这里自己用 PIL 画图标：外框跟着主题的 field / border 走，勾用主题新加的 ok（绿）色，
勾线本身画成粗线并做 4 倍超采样再缩小，所以小尺寸下也不毛糙。尺寸按界面基准字体的
行高算，**高分屏（125%/150%）下自动跟着变大**，不会出现"改了还是小"。

对外只有三样东西：
    CHECK_STYLE              给控件用的样式名（ui_main / ui_dialogs 都用它）
    install_check_style(...) 每次应用主题时调一次，按当前配色重画图标
"""
from __future__ import annotations

import tempfile
from pathlib import Path

# 稳定的样式名：主题切换时只换这个样式内部的图标与配色，
# 控件自身不用重新 configure（省掉"漏刷一个就变回叉"的坑）。
CHECK_STYLE = "Xk.TCheckbutton"

# Tk 的 PhotoImage 被 Python 回收后图就没了，所以引用必须留到进程结束。
_IMAGE_REFS: list = []
_seq = 0

# 当前正在用的调色板。对话框（ui_dialogs）拿不到主窗口的 self.theme，
# 但它们又必须跟主题一致，所以这里留一份"现在是什么主题"。
_CURRENT: dict = {}


def set_current_theme(theme: dict) -> None:
    _CURRENT.clear()
    if theme:
        _CURRENT.update(theme)


def current_theme() -> dict:
    return dict(_CURRENT)


def paint_dialog(win) -> None:
    """把对话框顶层窗口的底色刷成当前主题。

    不刷的话 Toplevel 用 Tk 默认的 #f0f0f0：深色主题下对话框四周会露出一圈
    浅灰，跟旁边的主窗口接不上（2026-10-10 主题审计实测 6 个对话框全中）。
    """
    t = current_theme()
    if not t:
        return
    try:
        win.configure(background=t.get("bg", "#f4f6fa"),
                      highlightbackground=t.get("bg", "#f4f6fa"),
                      highlightcolor=t.get("bg", "#f4f6fa"))
    except Exception:
        pass


def _draw_icon(size: int, theme: dict, checked: bool, hover: bool) -> "object":
    """画一个勾选框图标（RGBA 的 PIL 图）。"""
    from PIL import Image, ImageDraw

    ss = 4                                   # 超采样倍数
    n = size * ss
    img = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    field = theme.get("field", "#ffffff")
    if checked:
        border = theme.get("ok", "#16a34a")
    else:
        border = theme.get("accent", "#2563eb") if hover else theme.get("border", "#e2e8f0")
    line_w = max(1, round(n * 0.055))
    radius = max(2, round(n * 0.19))
    inset = line_w / 2 + n * 0.02
    d.rounded_rectangle((inset, inset, n - inset - 1, n - inset - 1),
                        radius=radius, fill=field, outline=border, width=line_w)

    if checked:
        col = theme.get("ok", "#16a34a")
        w = max(2, round(n * 0.125))
        pts = [(n * 0.235, n * 0.525), (n * 0.425, n * 0.715), (n * 0.775, n * 0.295)]
        d.line(pts, fill=col, width=w, joint="curve")
        # 两头补圆点，不然线端是方的，小尺寸下像没画完
        for (x, y) in (pts[0], pts[-1]):
            r = w / 2
            d.ellipse((x - r, y - r, x + r, y + r), fill=col)

    return img.resize((size, size), Image.LANCZOS)


def install_check_style(root, style, theme: dict, font_size: int = 9,
                        font_family: str = "Microsoft YaHei UI") -> str:
    """按当前主题安装/更新勾选框样式，返回样式名。

    失败时返回 CHECK_STYLE 本身（控件会退回到 ttk 默认外观，功能不受影响）。
    """
    global _seq
    set_current_theme(theme)
    try:
        import tkinter as tk
        import tkinter.font as tkfont

        font = tkfont.Font(root=root, family=font_family, size=font_size)
        line = int(font.metrics("linespace") or 18)
        size = max(16, min(32, round(line * 1.05)))       # 比 clam 自带的大一圈

        files = {}
        for key, checked, hover in (("off", False, False), ("on", True, False),
                                    ("off_hover", False, True), ("on_hover", True, True)):
            img = _draw_icon(size, theme, checked, hover)
            p = Path(tempfile.gettempdir()) / f"小可_勾选_{key}_{size}.png"
            img.save(p)
            files[key] = p

        imgs = {}
        for key, p in files.items():
            ph = tk.PhotoImage(master=root, file=str(p))
            _IMAGE_REFS.append(ph)
            imgs[key] = str(ph)

        # 元素名带序号：Tk 的 element_create 对同名元素的行为不保证，
        # 直接每次新建一个，再把样式的 layout 指过去，最稳。
        _seq += 1
        elem = f"XkCheck{_seq}.indicator"
        style.element_create(elem, "image",
                             imgs["off"],
                             ("selected", "active", imgs["on_hover"]),
                             ("selected", imgs["on"]),
                             ("active", imgs["off_hover"]),
                             ("!selected", imgs["off"]))
        style.layout(CHECK_STYLE, [
            ("Checkbutton.padding", {"sticky": "nswe", "children": [
                (elem, {"side": "left", "sticky": ""}),
                ("Checkbutton.focus", {"side": "left", "sticky": "nswe", "children": [
                    ("Checkbutton.label", {"sticky": "nswe"})]}),
            ]}),
        ])
        style.configure(CHECK_STYLE, background=theme.get("bg", "#f4f6fa"),
                        foreground=theme.get("fg", "#1f2937"),
                        padding=(4, 4), font=(font_family, font_size))
        style.map(CHECK_STYLE,
                  background=[("active", theme.get("bg", "#f4f6fa"))],
                  foreground=[("disabled", theme.get("disabled", "#a9b1bf"))])
    except Exception:
        pass
    return CHECK_STYLE
