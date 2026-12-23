# -*- coding: utf-8 -*-
"""对话框：文件专属参数、PDF 预览、使用说明、关于、历史记录、打印队列。"""

from __future__ import annotations

import os
import queue
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk

import pymupdf

from . import printer
from .i18n import tr
from .config import (APP_AUTHOR, APP_COPYRIGHT, APP_EMAIL, APP_GITHUB, APP_LICENSE,
                     APP_LICENSE_AGGREGATE, APP_NAME, APP_QQ_GROUP, APP_SLOGAN,
                     COLOR_OPTIONS, DUPLEX_OPTIONS, IMAGES_DIR, NUP_OPTIONS,
                     NUP_ORDER_OPTIONS, ORIENT_MODE_OPTIONS, PAPER_SIZES_MM, SCALE_OPTIONS)
from .models import FileItem, PrintSettings
from .uistyle import CHECK_STYLE, current_theme, paint_dialog

try:
    from PIL import Image, ImageTk
    _HAS_PIL = True
except Exception:
    _HAS_PIL = False


# ------------------------------------------------------- 多显示器：摆窗口
def work_area_of(x: int, y: int) -> tuple[int, int, int, int]:
    """包含点 (x, y) 的那台显示器的**可用区域**（已扣掉任务栏）。

    为什么不能只看 `winfo_screenwidth()`：那个值是**主显示器**的尺寸，
    多显示器下拿它当"屏幕"会把窗口摆到主屏去。2026-10-09 实测：
    主窗口拖到副屏后打开 6 个对话框，**6 个全部开在主屏**（连设了 transient 的也是），
    用户在主屏那边看不到、在当前屏上以为"点了没反应"。
    """
    try:
        import ctypes
        from ctypes import wintypes

        class _RECT(ctypes.Structure):
            _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                        ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

        class _MONITORINFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", _RECT),
                        ("rcWork", _RECT), ("dwFlags", wintypes.DWORD)]

        u32 = ctypes.windll.user32
        hmon = u32.MonitorFromPoint(wintypes.POINT(int(x), int(y)), 2)  # NEAREST
        mi = _MONITORINFO()
        mi.cbSize = ctypes.sizeof(_MONITORINFO)
        if u32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
            r = mi.rcWork
            if r.right > r.left and r.bottom > r.top:
                return r.left, r.top, r.right - r.left, r.bottom - r.top
    except Exception:
        pass
    return 0, 0, 0, 0


def place_on_master_monitor(win: tk.Toplevel, master, width: int = 0,
                            height: int = 0) -> None:
    """把对话框摆到**主窗口所在那台显示器**的中央，并保证整窗可见。

    · 目标显示器取"主窗口中心点所在的那台"，所以主窗口在哪块屏，对话框就在哪块屏；
    · 用可用区域（扣掉任务栏）居中，不会被任务栏盖住底部按钮；
    · 窗口比可用区域还大时按可用区域缩下来（小副屏/投影仪也一样能用）。
    """
    try:
        win.update_idletasks()
        w = int(width or win.winfo_reqwidth())
        h = int(height or win.winfo_reqheight())
        mx, my = master.winfo_rootx(), master.winfo_rooty()
        mw, mh = master.winfo_width(), master.winfo_height()
        if mx <= 0 and my <= 0 and mw <= 1:      # 主窗口还没映射，退化为主显示器
            raise RuntimeError("master 未就绪")
        cx, cy = mx + mw // 2, my + mh // 2
    except Exception:
        cx = cy = 0
    left, top, aw, ah = work_area_of(cx, cy)
    if aw <= 0 or ah <= 0:
        left = top = 0
        aw, ah = win.winfo_screenwidth(), win.winfo_screenheight()
    w, h = max(200, min(w, aw)), max(120, min(h, ah))
    win.geometry(f"{w}x{h}+{left + max(0, (aw - w) // 2)}+{top + max(0, (ah - h) // 2)}")


# ------------------------------------------------------------------ 预览
class PreviewWindow(tk.Toplevel):
    def __init__(self, master, pdf_path: str, title: str = "打印预览",
                 theme: dict | None = None):
        super().__init__(master)
        paint_dialog(self)          # 顶层底色跟上主题
        theme = theme or {}          # 没传就用自己的兜底色，别因为少个参数打不开预览
        self.title(f"{title} —— {os.path.basename(pdf_path)}")
        self.geometry("900x760")
        self.transient(master)
        place_on_master_monitor(self, master, 900, 760)
        self.pdf_path = pdf_path
        self.doc = None
        self.page_no = 0
        self.zoom = 1.0
        self._photo = None
        try:
            self.doc = pymupdf.open(pdf_path)
        except Exception as exc:
            ttk.Label(self, text=f"无法打开预览：{exc}").pack(padx=20, pady=20)
            return

        top = ttk.Frame(self)
        top.pack(fill="x", padx=8, pady=6)
        ttk.Button(top, text=tr("上一页"), command=self.prev_page).pack(side="left")
        ttk.Button(top, text=tr("下一页"), command=self.next_page).pack(side="left", padx=4)
        self.page_var = tk.StringVar(value="")
        ttk.Label(top, textvariable=self.page_var).pack(side="left", padx=10)
        ttk.Label(top, text=tr("缩放：")).pack(side="left")
        self.zoom_var = tk.StringVar(value=tr("适应宽度"))
        zbox = ttk.Combobox(top, textvariable=self.zoom_var, width=12, state="readonly",
                            values=[tr("适应宽度"), tr("整页"), "50%", "75%", "100%", "150%", "200%"])
        zbox.pack(side="left")
        zbox.bind("<<ComboboxSelected>>", lambda e: self.render())
        ttk.Button(top, text=tr("关闭"), command=self.destroy).pack(side="right")

        body = ttk.Frame(self)
        body.pack(fill="both", expand=True)
        # 预览底衬走主题：浅色主题下一块纯深灰还行，深色主题下它就比面板还亮、
        # 一块"黑板"很跳（原来写死 #3c3c3c）。两套主题都保持"深色底衬衬托白纸"的思路。
        self.canvas = tk.Canvas(body, bg=theme.get("preview_bg", "#3c3c3c"),
                                highlightthickness=0)
        sb_y = ttk.Scrollbar(body, orient="vertical", command=self.canvas.yview)
        sb_x = ttk.Scrollbar(body, orient="horizontal", command=self.canvas.xview)
        self.canvas.configure(yscrollcommand=sb_y.set, xscrollcommand=sb_x.set)
        sb_y.pack(side="right", fill="y")
        sb_x.pack(side="bottom", fill="x")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.inner = ttk.Frame(self.canvas)
        self.window_id = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self.label = ttk.Label(self.inner)
        self.label.pack()
        self.inner.bind("<Configure>", lambda e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))

        self.bind("<Left>", lambda e: self.prev_page())
        self.bind("<Right>", lambda e: self.next_page())
        self.after(120, self.render)

    def prev_page(self):
        if not self.doc:
            return
        self.page_no = max(0, self.page_no - 1)
        self.render()

    def next_page(self):
        if not self.doc:
            return
        self.page_no = min(self.doc.page_count - 1, self.page_no + 1)
        self.render()

    def render(self):
        if not self.doc or self.doc.page_count == 0:
            return
        self.page_no = min(self.page_no, self.doc.page_count - 1)
        page = self.doc[self.page_no]
        mode = self.zoom_var.get()
        if mode in (tr("适应宽度"), "适应宽度"):
            target_w = max(300, self.canvas.winfo_width() - 30)
            self.zoom = target_w / max(page.rect.width, 1)
        elif mode in (tr("整页"), "整页"):
            w = max(300, self.canvas.winfo_width() - 30)
            h = max(300, self.canvas.winfo_height() - 30)
            self.zoom = min(w / max(page.rect.width, 1), h / max(page.rect.height, 1))
        else:
            try:
                self.zoom = float(mode.strip("%")) / 100.0
            except Exception:
                self.zoom = 1.0
        self.zoom = max(0.1, min(6.0, self.zoom))
        try:
            pix = page.get_pixmap(matrix=pymupdf.Matrix(self.zoom, self.zoom), alpha=False)
        except Exception as exc:
            self.page_var.set(f"渲染失败：{exc}")
            return
        if _HAS_PIL:
            mode_str = "RGB" if pix.n < 4 else "RGBA"
            img = Image.frombytes(mode_str, (pix.width, pix.height), pix.samples)
            self._photo = ImageTk.PhotoImage(img)
            self.label.configure(image=self._photo)
        else:
            self._photo = tk.PhotoImage(data=pix.tobytes("ppm"))
            self.label.configure(image=self._photo)
        self.page_var.set(f"第 {self.page_no + 1} 页 / 共 {self.doc.page_count} 页")
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))

    def destroy(self):
        # 幂等 + 容错（2026-10-11 审计 3-D）：root 销毁时会再挨个销毁子窗口，
        # 已经销毁过的窗口再走一遍 deletecommand 会抛
        # 「TclError: can't delete Tcl command」，把关窗路径整个打断
        # —— 实测堆栈：on_close → root.destroy → 本函数 → super().destroy()。
        if getattr(self, "_destroyed", False):
            return
        self._destroyed = True
        try:
            if self.doc:
                self.doc.close()
        except Exception:
            pass
        try:
            super().destroy()
        except tk.TclError:
            pass          # 已经没了就是删掉了，不必再报


# ------------------------------------------------------------------ 文件专属参数
class FileSettingsDialog(tk.Toplevel):
    """编辑单个文件的打印参数，可切换“跟随全局设置”。"""

    def __init__(self, master, item: FileItem, global_settings: PrintSettings, theme: dict):
        super().__init__(master)
        paint_dialog(self)          # 顶层底色跟上主题
        self.item = item
        # 「取消」和「确定 + 跟随全局」以前都返回 None，调用方分不清，于是
        # "点开看一眼再取消"会把该文件的专属参数静默清掉。用独立哨兵区分。
        self.result = CANCELLED
        self.theme = theme
        self.title(f"文件参数 —— {item.name}")
        # 尺寸跟着 DPI 走：高分屏上 640x560 会小得连"确定"都露不出来
        scale = 1.0
        try:
            scale = max(1.0, min(3.0, self.winfo_fpixels("1i") / 96.0))
        except Exception:
            pass
        self.geometry(f"{int(620 * scale)}x{int(540 * scale)}")
        self.transient(master)
        self.grab_set()
        place_on_master_monitor(self, master, int(620 * scale), int(540 * scale))

        self.follow = tk.BooleanVar(value=item.override is None)
        base = item.override or global_settings.copy()
        self.settings = base.copy()

        top = ttk.Frame(self)
        top.pack(fill="x", padx=10, pady=8)
        ttk.Checkbutton(top, text=tr("跟随全局设置（不单独设置）"), variable=self.follow,
                        style=CHECK_STYLE, command=self._toggle).pack(anchor="w")
        ttk.Label(top, text=f"文件：{item.name}", foreground=theme.get("accent_text", "#4aa3ff")).pack(anchor="w")

        # 按钮行要先占位（side="bottom"），否则参数一多就把"确定 / 取消"挤出窗口
        bottom = ttk.Frame(self)
        bottom.pack(side="bottom", fill="x", padx=10, pady=8)
        ttk.Button(bottom, text=tr("确定"), command=self._ok).pack(side="right", padx=4)
        ttk.Button(bottom, text=tr("取消"), command=self.destroy).pack(side="right")

        # 参数区可滚动：窗口再矮也能翻到底，不会有一截参数永远够不着
        holder = ttk.Frame(self)
        holder.pack(fill="both", expand=True, padx=6, pady=4)
        canvas = tk.Canvas(holder, highlightthickness=0, bd=0,
                           background=theme.get("bg", "#f4f6fa"))
        vsb = ttk.Scrollbar(holder, orient="vertical", command=canvas.yview)
        self.body = ttk.Frame(canvas, padding=4)
        win = canvas.create_window((0, 0), window=self.body, anchor="nw")
        canvas.configure(yscrollcommand=vsb.set)
        vsb.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        self.body.bind("<Configure>",
                       lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda e: canvas.itemconfigure(win, width=e.width))
        # 同 ui_main：离开时别用 unbind_all 把别的窗口的滚轮绑定一起清掉
        _prev_wheel = {"script": None}

        def _enter(e=None):
            try:
                _prev_wheel["script"] = canvas.bind_all("<MouseWheel>")
            except Exception:
                _prev_wheel["script"] = None
            canvas.bind_all(
                "<MouseWheel>",
                lambda ev: canvas.yview_scroll(-1 if ev.delta > 0 else 1, "units"))

        def _leave(e=None):
            if _prev_wheel["script"]:
                canvas.bind_all("<MouseWheel>", _prev_wheel["script"])
            else:
                try:
                    canvas.unbind_all("<MouseWheel>")
                except Exception:
                    pass

        canvas.bind("<Enter>", _enter)
        canvas.bind("<Leave>", _leave)
        self.vars = {}
        self._build_body()
        self._toggle()

    def _toggle(self):
        state = "disabled" if self.follow.get() else "normal"
        for child in self.body.winfo_children():
            try:
                child.configure(state=state)
            except Exception:
                pass
        self._set_tree_state(self.body, state)

    def _set_tree_state(self, parent, state):
        for child in parent.winfo_children():
            try:
                child.configure(state=state)
            except Exception:
                pass
            self._set_tree_state(child, state)

    def _build_body(self):
        s = self.settings
        self._combo_rev: dict[str, dict[str, str]] = {}
        row = 0

        def add_combo(label, key, values):
            nonlocal row
            ttk.Label(self.body, text=tr(label)).grid(row=row, column=0, sticky="w", padx=6, pady=4)
            values = [str(x) for x in values]
            shown = [tr(x) for x in values]
            rev = {tr(x): x for x in values}
            cur = str(s.get(key, ""))
            v = tk.StringVar(value=rev.get(cur, tr(cur)))
            cb = ttk.Combobox(self.body, textvariable=v, values=shown, state="readonly", width=22)
            cb.grid(row=row, column=1, sticky="w", padx=6, pady=4)
            self._combo_rev[key] = rev
            self.vars[key] = v
            row += 1

        def add_int(label, key, minv=0, maxv=9999, width=10):
            nonlocal row
            ttk.Label(self.body, text=tr(label)).grid(row=row, column=0, sticky="w", padx=6, pady=4)
            v = tk.StringVar(value=str(s.get(key, "")))
            sp = ttk.Spinbox(self.body, from_=minv, to=maxv, textvariable=v, width=width)
            sp.grid(row=row, column=1, sticky="w", padx=6, pady=4)
            self.vars[key] = v
            row += 1

        def add_text(label, key, width=26):
            nonlocal row
            ttk.Label(self.body, text=tr(label)).grid(row=row, column=0, sticky="w", padx=6, pady=4)
            v = tk.StringVar(value=str(s.get(key, "")))
            e = ttk.Entry(self.body, textvariable=v, width=width)
            e.grid(row=row, column=1, sticky="w", padx=6, pady=4)
            self.vars[key] = v
            row += 1

        def add_check(label, key):
            nonlocal row
            v = tk.BooleanVar(value=bool(s.get(key, False)))
            ttk.Checkbutton(self.body, text=tr(label), variable=v, style=CHECK_STYLE).grid(
                row=row, column=1, sticky="w", padx=6, pady=4)
            self.vars[key] = v
            row += 1

        add_int("打印份数", "份数", 1, 999)
        add_text("页码范围（如 1-3,5,8-）", "页码范围")
        add_combo("单面 / 双面", "单双面", DUPLEX_OPTIONS)
        add_combo("色彩", "色彩", COLOR_OPTIONS)
        add_combo("纸张", "纸张", list(PAPER_SIZES_MM.keys()))
        add_combo("方向方式", "方向方式", ORIENT_MODE_OPTIONS)
        add_combo("缩放方式", "缩放方式", SCALE_OPTIONS)
        add_int("自定义缩放(%)", "自定义缩放百分比", 1, 400)
        add_combo("每张纸页数", "每张纸页数", [str(x) for x in NUP_OPTIONS])
        add_combo("拼版顺序", "拼版顺序", NUP_ORDER_OPTIONS)
        add_int("旋转角度", "旋转角度", 0, 270)
        add_check("跳过空白页", "跳过空白页")
        add_check("启用水印", "启用水印")
        add_check("启用页眉页脚", "启用页眉页脚")

    def _ok(self):
        if self.follow.get():
            self.result = None
        else:
            for key, var in self.vars.items():
                val = var.get()
                rev = getattr(self, "_combo_rev", {}).get(key)
                if rev is not None:
                    val = rev.get(val, val)
                cur = self.settings.get(key)
                if isinstance(cur, bool):
                    self.settings.set(key, bool(val))
                elif isinstance(cur, int) and not isinstance(cur, bool):
                    try:
                        self.settings.set(key, int(val))
                    except Exception:
                        pass
                elif isinstance(cur, float):
                    try:
                        self.settings.set(key, float(val))
                    except Exception:
                        pass
                else:
                    self.settings.set(key, val)
            self.result = self.settings
        self.destroy()

    def show(self):
        self.wait_window()
        return self.result


# 「用户按了取消 / 直接关窗」的哨兵值。不能用 None —— None 表示
# 「确定，并且跟随全局设置」（把该文件的专属参数清掉）。
CANCELLED = object()


# ------------------------------------------------------------------ 按类型导入
class TypeFilterDialog(tk.Toplevel):
    """导入文件夹时按文件类型筛选。"""

    def __init__(self, master, kinds: list[str]):
        super().__init__(master)
        paint_dialog(self)          # 顶层底色跟上主题
        self.title(tr("按类型导入"))
        # 高度跟着类型个数走：类型变多了（网页、电子文档…），写死高度会把确定按钮挤出去
        self.geometry(f"300x{min(560, 150 + 26 * len(kinds))}")
        self.transient(master)
        self.grab_set()
        place_on_master_monitor(self, master, 300, min(560, 150 + 26 * len(kinds)))
        self.vars: dict[str, tk.BooleanVar] = {}
        ttk.Label(self, text=tr("只导入勾选的类型：")).pack(anchor="w", padx=12, pady=(12, 6))
        for k in kinds:
            v = tk.BooleanVar(value=True)
            ttk.Checkbutton(self, text=k, variable=v, style=CHECK_STYLE).pack(
                anchor="w", padx=20, pady=2)
            self.vars[k] = v
        bar = ttk.Frame(self)
        bar.pack(fill="x", pady=10)
        ttk.Button(bar, text=tr("全选"), command=lambda: [v.set(True) for v in self.vars.values()]).pack(side="left", padx=12)
        ttk.Button(bar, text=tr("全不选"), command=lambda: [v.set(False) for v in self.vars.values()]).pack(side="left")
        ttk.Button(bar, text=tr("确定"), command=self._ok).pack(side="right", padx=12)
        self.result: set = set(kinds)
        self.protocol("WM_DELETE_WINDOW", self._ok)

    def _ok(self):
        self.result = {k for k, v in self.vars.items() if v.get()}
        self.destroy()

    def show(self) -> set:
        self.wait_window()
        return self.result


# ------------------------------------------------------------------ 第三方许可
class NoticesDialog(tk.Toplevel):
    """开源协议查看器：左边列组件，右边显示那份许可证的**全文**。

    为什么要有（法律合规，不是装饰）：本程序内置 PyMuPDF/MuPDF（AGPL-3.0）与
    SumatraPDF（GPLv3），对外分发二进制必须让收件人拿得到许可证全文。文件夹版把
    声明与 licenses\\ 放在程序目录下；做成列表点开看，用户不必自己去翻文件夹。
    数据来自打包时生成的「许可证索引.json」（结构固定，不会因为清单排版变化而解析错）。
    """

    def __init__(self, master):
        super().__init__(master)
        paint_dialog(self)          # 顶层底色跟上主题
        self.title(tr("开源协议与第三方许可"))
        self.transient(master)
        self._base = None
        self._items: list[tuple[str, str]] = []      # (显示名, 相对路径)

        body = ttk.Frame(self)
        body.pack(fill="both", expand=True, padx=10, pady=(10, 0))
        left = ttk.Frame(body)
        left.pack(side="left", fill="y")
        ttk.Label(left, text=tr("点一下即可查看全文：")).pack(anchor="w", pady=(0, 4))
        # 注意：ttk.Treeview 没有 width 选项（那是 Listbox 的），列宽靠 column/字体撑
        self.tree = ttk.Treeview(left, show="tree", height=22)
        self.tree.pack(side="left", fill="y")
        sb = ttk.Scrollbar(left, orient="vertical", command=self.tree.yview)
        sb.pack(side="left", fill="y")
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.bind("<<TreeviewSelect>>", self._on_select)

        right = ttk.Frame(body)
        right.pack(side="left", fill="both", expand=True, padx=(10, 0))
        self.head = ttk.Label(right, text="", anchor="w", justify="left")
        self.head.pack(fill="x")
        self.txt = tk.Text(right, wrap="word", padx=10, pady=8, relief="flat")
        self.txt.pack(fill="both", expand=True, pady=(4, 0))
        self.txt.configure(state="disabled")

        bar = ttk.Frame(self)
        bar.pack(fill="x", padx=10, pady=8)
        ttk.Button(bar, text=tr("打开许可证文件夹"), command=self._open_dir).pack(side="left")
        ttk.Button(bar, text=tr("复制全文"), command=self._copy).pack(side="left", padx=8)
        ttk.Button(bar, text=tr("关闭"), command=self.destroy).pack(side="right")
        place_on_master_monitor(self, master, 980, 700)

        self._build()
        if self.tree.get_children():
            first = self.tree.get_children()[0]
            self.tree.selection_set(first)
            self.tree.focus(first)

    # ---- 数据来源 ---------------------------------------------------------
    @staticmethod
    def _bases() -> list:
        """按可能性列出「声明与 licenses\\ 所在的目录」。"""
        import sys

        from .config import BASE_DIR
        repo = Path(__file__).resolve().parent.parent
        out = []
        mei = getattr(sys, "_MEIPASS", None)
        if mei:
            out.append(Path(mei))
        exe_dir = Path(sys.executable).resolve().parent
        out += [exe_dir, exe_dir / "_internal", Path(BASE_DIR), repo,
                repo / ".devdeps" / "许可声明"]           # 开发期：打包前的暂存位置
        return out

    def _build(self):
        import json
        index = None
        for base in self._bases():
            f = base / "许可证索引.json"
            try:
                if f.is_file():
                    index = json.loads(f.read_text(encoding="utf-8-sig"))
                    self._base = base
                    break
            except Exception:
                continue
        if index:
            app = index.get("app", {})
            self._add("本项目 · 自有代码许可证（Apache-2.0）", app.get("license_file", "LICENSE"))
            self._add("本发行版整体许可（AGPL-3.0 全文）", app.get("agpl_file", "licenses/AGPL-3.0.txt"))
            self._add("第三方组件与许可证（总清单）", index.get("notices", "第三方组件与许可证.txt"))
            self._add("—— 以下为各组件许可证全文 ——", "")
            for c in index.get("components", []):
                label = f"{c.get('name','?')} {c.get('version','')} · {c.get('license','')}"
                self._add(label[:70], c.get("file", ""))
        else:
            # 索引缺失（极少见）：退化成直接列 licenses\ 目录
            for base in self._bases():
                if (base / "licenses").is_dir():
                    self._base = base
                    self._add("第三方组件与许可证（总清单）", "第三方组件与许可证.txt")
                    for f in sorted((base / "licenses").glob("*")):
                        self._add(f.stem, f"licenses/{f.name}")
                    break
        if not self._items:
            self.head.configure(
                text="找不到许可证文件。请使用完整发行包（安装版或文件夹版 zip）；"
                     "只把 exe 单独拷出来会丢掉许可证，那是不合规的分发方式。")

    def _add(self, label: str, rel: str):
        if not rel:
            self.tree.insert("", "end", text=label, open=True)
            self._items.append((label, ""))
            return
        self.tree.insert("", "end", text=label)
        self._items.append((label, rel))

    # ---- 交互 -------------------------------------------------------------
    def _read(self, rel: str) -> str:
        """读某个相对路径的许可证文本：**依次在各候选目录里找**。

        为什么要跨目录找：打包后清单在程序目录、licenses\\ 可能在 _internal 里；
        开发期清单在 .devdeps\\许可声明\\ 而 LICENSE 在仓库根目录。只认一个目录就会
        出现「点开某一项显示读不到」的假故障。
        """
        for base in self._bases():
            p = base / rel
            try:
                if p.is_file():
                    return p.read_text(encoding="utf-8-sig", errors="replace")
            except Exception:
                continue
        return (f"读不到「{rel}」。\n\n"
                "请使用完整发行包（安装版或文件夹版 zip）——\n"
                "只把 exe 单独拷出来会丢掉许可证与声明，那是不合规的分发方式。")

    def _on_select(self, _event=None):
        sel = self.tree.selection()
        if not sel:
            return
        idx = self.tree.index(sel[0])
        if idx >= len(self._items):
            return
        label, rel = self._items[idx]
        if not rel:
            return
        self.head.configure(text=label)
        self.txt.configure(state="normal")
        self.txt.delete("1.0", "end")
        self.txt.insert("1.0", self._read(rel))
        self.txt.configure(state="disabled")
        self.txt.yview_moveto(0.0)

    def _copy(self):
        try:
            self.clipboard_clear()
            self.clipboard_append(self.txt.get("1.0", "end"))
            self.head.configure(text=self.head.cget("text") + "    （已复制到剪贴板）")
        except Exception:
            pass

    def _open_dir(self):
        import os
        target = getattr(self, "_base", None)
        if not target:
            return
        try:
            os.startfile(str(target))       # noqa: S606 - 打开的是本程序自己的目录
        except Exception as exc:                                   # noqa: BLE001
            # 打不开就算了，别让「看许可证」这件事本身弹出报错框。
            # ⚠ 原来这里调的是 errlog.log() —— **errlog 根本没有这个函数**，
            # 抛出的 AttributeError 又被内层 `except: pass` 吃掉，整段是死代码
            # （2026-11-17 静默异常收敛时发现）。改成真正存在的留痕接口。
            from . import errlog
            errlog.note_once("打开许可证文件夹失败", exc)


# ------------------------------------------------------------------ 使用说明
class HelpDialog(tk.Toplevel):
    TEXT = """【小可批量打印助手】使用说明

一、添加文件
1. 点「添加文件」选择一个或多个文件；
2. 点「添加文件夹」把一个文件夹里所有支持的文件一次导入（可多层子目录）；
3. 支持格式（共 100 多种扩展名）：
   · PDF；
   · Word：doc/docx/docm/dot/dotx/rtf/wps/wpt，以及开放文档 odt；
   · Excel：xls/xlsx/xlsm/xlsb/xlt/et/ett、ods，还有 CSV、TSV（程序内置表格渲染）；
   · 演示文稿：ppt/pptx/pptm/pps/pot/dps，以及 odp/odg；
   · 图片：jpg/jpeg/png/bmp/gif/tif/webp/tga/pcx/avif/ico/jp2/psd 等；
   · 矢量图与图元：svg/svgz（转出来还是矢量，放大不糊）、emf/wmf；
   · 网页：html/htm/xhtml（按浏览器那样排版，网页里的本地图片也会带上）；
   · 电子文档：epub/mobi/fb2/cbz（漫画包）/xps，这些不用装 Office 就能转；
   · 文本：txt/md/log/ini/json/xml/yaml/csv 等；
   · CAD：dxf（dwg 需 ODA 或先另存 dxf）；
   · 绘图仪文件：plt/hpgl/hgl/hg（矢量渲染）；
   · 压缩包：zip（内置展开，只取里面支持的文件；有大小/条目上限，防"压缩炸弹"）。
  rar / 7z 需要额外的第三方组件，发行版没有内置，会提示你先用 7-Zip / WinRAR 解开。
   其中 PDF、图片、文本、网页、电子文档是程序自己转的，不依赖本机装没装 Office。

二、调整顺序
选中文件后用「上移 / 下移」调整顺序，也可以直接点列表的列头排序
（再点一次切换升序降序，表头的 ▲ ▼ 就是当前排序方向）。
合并成同一个 PDF 时，文件顺序就是最终页码顺序。

三、设置打印参数
右侧五个页签分别是：
· 基本设置：输出方式、打印机、份数、页码范围、单双面、色彩；
· 页面排版：纸张、方向、缩放、多页合一（2/4/6/9/16 页拼一张纸）、边距、旋转；
· 水印页眉：文字水印（角度/透明度/平铺）、页眉页脚与页码；
· 输出选项：合并书签、分隔页、PDF 标题作者、打开密码、完成后打开等；
· 选中文件：给选中的那一个文件单独设参数。
参数多、窗口小的时候，页签里可以用滚轮上下翻。
双击某个文件，也可单独给它设置一套参数（不跟随全局）。

四、暂停 / 继续
任务进行中点「⏸ 暂停」（或按 F9）可以停下来，「▶ 继续」接着做；
任务栏菜单「任务 → 暂停 / 继续」是一样的。
暂停停在「文件与文件之间」：正在转换 / 正在打印的那一份会先做完，
不会把文件做一半扔在那里。中途要加纸、换纸盒、接个电话都可以用。
「取消」在暂停状态下同样有效。

五、输出到同一个 PDF 文件
输出方式选「合并打印到同一个 PDF 文件」，点「开始任务」，
所有文件会按列表顺序合并成一个 PDF，并自动加上书签。
选「合并为一个 PDF 并打印」则合并后直接送打印机。

六、发送到打印机
选「发送到打印机」后，每个文件按自己的参数分别打印；
打印通过自带的 SumatraPDF 静默完成，不会弹出打印对话框。

六之二、想把全部文件合成**一个**文件（不管选的是哪种打印机）
在「基本设置」页、打印机下面勾上「合并成一个文件输出（不再每个文件一个）」：
  · 真实打印机 —— 先合成一个 PDF（写到「合并输出文件」），再作为**一个**作业送出；
  · 打印到 PDF 这类虚拟打印机 —— 合成结果就是那个文件，不再重复过一遍驱动。
也就是说勾上之后产物固定是一个文件，跟打印机是哪台没关系。
不勾就是原来的行为：每个源文件各自送一次打印机。
注意：合成一份只能用一套参数，给单个文件单独设的参数本次不生效。

七、打印队列监控
菜单「设置 → 打印队列…」打开实时队列窗口：能看到每台打印机正在排队的作业
（文档、状态、页数、大小、提交时间、所有者），支持多选后「暂停 / 恢复 / 取消 /
重新开始」。作业提交出去之后，程序自己的「暂停 / 取消」就管不到了，想中途收手
用这个窗口最方便；它每秒左右自动刷新，某台网络打印机读不出来会提示是哪台失败，
不会卡住界面。

八、打印后处理（移动 / 复制 / 删除源文件）
在「打印后设置」页选了「删除源文件 / 移动到文件夹 / 复制到文件夹」时，
它只在**真正提交过打印**的输出方式下执行（发送到打印机、合并为一个 PDF 并打印）。
输出方式选「合并打印到同一个 PDF 文件」或「每个文件单独输出 PDF」时**不会动源文件** ——
那两种模式只是生成 PDF，日志里会写一句「已跳过打印后处理（源文件未改动）」。
任务中途点「取消」时，归档也会立刻停下：已经打印完的照常处理，剩下的源文件原地保留。

九、加密 PDF
源文件有打开密码时，在「基本设置 → 源 PDF 密码」里填上；预览、合并、打印都会自动解密。
不填或填错会给出明确提示（不会静默失败）。

十、任务运行中的锁定
任务进行中，左侧列表（添加 / 删除 / 清空 / 排序 / 上移下移）和右侧参数都会锁住：
引擎按你点「开始任务」那一刻的参数快照执行，中途改不会生效，锁住免得误会。
要改参数请先点「取消」，或等这一单结束。

十一、其他
· 预览：选中文件后点「预览」可查看转换后的效果；
· 历史：菜单「文件 → 打印历史…」查看以往记录；选中一条可以「重新打印这一批」
  （把那批文件加回列表，确认参数后自己点「开始任务」才会打印，现在不会出纸），
  也可以「清空历史」。旧版本的历史没存文件清单，会显示「清单=无」且不能重打；
· 失败重跑：任务结束如果有失败项，完成弹窗可以直接点「只重跑未成功的 N 个」
  （已成功的不会重打）；错过弹窗也可以随时在菜单「任务 → 重跑未成功项」里补；
· 只开一个窗口：重复双击 exe、或把文件拖到 exe 图标上，文件会交给已经开着的
  那个窗口，不会开出第二个窗口。

十二、打印不出来 / 转换很慢时
· 菜单「帮助 → 打印环境自检…」：一键只读体检，逐项告诉你 SumatraPDF 能不能跑、
  打印后台服务在不在、打印机与默认项、Office / WPS / LibreOffice 转换通道、
  目录能不能写、磁盘空间够不够、依赖与近期错误日志。每项都有结论和一句
  可照做的建议；点「复制报告」把整段发给支持人员即可。它不会真的打印，
  也不会改动系统默认打印机。
· 同一批文件隔天再打会命中「转换结果缓存」，Office 文件不用再转一遍；
  只有源文件内容变了，或 Excel 缩放 / 导出范围变了，才会重新转换。
  提交打印后程序还会自动核对打印队列有没有真的收到作业，没收到会在日志里提醒，
  可以到「设置 → 打印队列…」里亲眼确认。
· 设置会自动保存在「data\\设置.json」中，下次启动自动沿用。
  设置文件要是被改坏了（内容不是设置字典、值读不懂），程序会把它备份成
  「设置.json.损坏备份」并用默认设置启动，同时在日志里说明改了哪些 —— 不会静默丢参数。
· 出错了看哪里：窗口版没有控制台，所以程序会把**完整报错**写到
  「data\\logs\\错误日志.txt」，并尽量弹窗告诉你。反馈问题时把这个文件发出来最有用。
· 中间文件：程序自带的临时目录（系统 temp\\XiaoKeBatchPrint_tmp 或 data\\temp）
  会在每次启动时回收 24 小时前的残留，长时间使用不会越积越多。
· 页码范围：「1-3,5,8-」这种写法；**写错会明确报错**（例如「1-2-3」或超出总页数），
  不会退回成"打全部页" —— 免得你以为只打两页、结果出来一整本。
· 开源协议：本程序自身按 Apache-2.0 发布；内置的第三方组件（PyMuPDF/MuPDF、SumatraPDF 等）
  各有各的许可证。菜单「帮助 → 第三方许可与开源声明」里能看到完整清单与许可证全文，
  程序目录下的「第三方组件与许可证.txt」与「licenses\\」文件夹是同一份内容。

提示：转换 Word / Excel / PPT / ODF 需要本机装有 Microsoft Office、WPS 或 LibreOffice
之一；PDF、图片、矢量图(SVG)、网页(HTML)、电子文档(EPUB/XPS 等)、文本、CSV/TSV、
DXF、绘图仪文件都是程序内置转换，没装 Office 也能正常打印。
"""

    def __init__(self, master):
        super().__init__(master)
        paint_dialog(self)          # 顶层底色跟上主题
        self.title(tr("使用说明"))
        self.geometry("760x620")
        # 多显示器：跟着主窗口走，别跑到另一块屏上（实测不设就会开在主屏）
        self.transient(master)
        place_on_master_monitor(self, master, 760, 620)
        txt = tk.Text(self, wrap="word", padx=12, pady=12, relief="flat")
        txt.insert("1.0", self.TEXT)
        txt.configure(state="disabled")
        txt.pack(fill="both", expand=True)
        ttk.Button(self, text=tr("关闭"), command=self.destroy).pack(pady=8)


class AboutDialog(tk.Toplevel):
    """关于：版本 / 标语 / 版权 / 反馈 / 赞赏。

    赞赏码是从作者另一个开源项目「孕程记」沿用过来的同一套。
    图片不在（比如源码被人删了图）时，整个「赞赏」区块自动隐藏，不会出现裂图。
    """

    QR_THUMB = 132          # 缩略图边长
    QR_BIG = 340            # 点击放大后的边长

    def __init__(self, master, version: str, theme: dict | None = None):
        super().__init__(master)
        paint_dialog(self)          # 顶层底色跟上主题
        t = theme or {}
        self._fg = t.get("fg", "#1f2937")
        self._muted = t.get("muted", "#4b5563")
        self._bg = t.get("bg", "#f4f6fa")
        self._accent = t.get("accent_text", t.get("accent", "#1d4ed8"))

        self.title(tr("关于"))
        self.configure(background=self._bg)
        self.resizable(True, True)
        self._photos = {}          # 必须留着引用，否则 Tk 会把图回收掉变成空白

        ttk.Label(self, text=APP_NAME, font=("Microsoft YaHei UI", 16, "bold")).pack(pady=(18, 2))
        ttk.Label(self, text=f"版本 {version}", foreground=self._muted).pack()
        ttk.Label(self, text=APP_SLOGAN, wraplength=430, justify="left",
                  foreground=self._fg).pack(pady=(8, 2), padx=20)
        ttk.Label(self, text=tr("本地运行，文件不出本机"), foreground=self._muted).pack(pady=(0, 10))

        body = ttk.Frame(self)
        body.pack(fill="both", expand=True, padx=20)

        self._row(body, "版权", APP_COPYRIGHT)
        # 许可这一行要写清「自有代码 Apache-2.0 / 整包 AGPL-3.0」这套安排，
        # 并指明哪里能看全文 —— AGPL 第 0 条与第 5(d) 条要求界面显示适当法律声明。
        self._row(body, "许可",
                  f"自有代码 {APP_LICENSE}；因内置 PyMuPDF/MuPDF，"
                  f"本发行版整体依 {APP_LICENSE_AGGREGATE} 分发。\n"
                  "点下方「查看开源协议」可看全部协议全文（也随包附在 licenses 文件夹）。")
        self._row(body, "第三方",
                  "内置 16 个第三方组件：SumatraPDF（GPLv3）、PyMuPDF/MuPDF（AGPL-3.0）"
                  "以及 Pillow、NumPy、matplotlib 等宽松许可组件，\n"
                  "各自许可证全文随包附带，点下方按钮可直接查看。")
        self._row(body, "担保", tr("本程序不提供任何担保（详见许可证第 15、16 条）。"))
        self._row(body, "作者", APP_AUTHOR)
        self._row(body, "反馈",
                  f"邮箱 {APP_EMAIL}\nGitHub {APP_GITHUB}\nQQ 群 {APP_QQ_GROUP}（{APP_AUTHOR} 开发学习）")
        self._row(body, "源码", "完整对应源码（AGPL 第 6 条）见上述 GitHub 仓库；"
                                f"仓库不可用时发邮件到 {APP_EMAIL} 索取。")

        self._build_donate(body)

        btns = ttk.Frame(self)
        btns.pack(pady=14)
        ttk.Button(btns, text=tr("查看开源协议与第三方许可"),
                   command=lambda: NoticesDialog(self)).pack(side="left", padx=6)
        # 「程序能跑但不对」时的一键回传：日志 + 环境 + 历史 + 设置打成 zip。
        # （程序完全起不来时用程序目录里的「急救_诊断.bat」，那条路更彻底。）
        ttk.Button(btns, text=tr("导出诊断包"),
                   command=self._export_diagnose).pack(side="left", padx=6)
        ttk.Button(btns, text=tr("确定"), command=self.destroy).pack(side="left", padx=6)

        # 按内容定高，但别超过屏幕的 9 成（小屏也能用）
        self.update_idletasks()
        h = min(self.winfo_reqheight(), int(self.winfo_screenheight() * 0.9))
        self.transient(master)
        place_on_master_monitor(self, master, max(480, self.winfo_reqwidth()), h)

    def _export_diagnose(self):
        """导出诊断包（见 app/diagnose.py）。失败也要说清楚，不能静默。"""
        try:
            from .diagnose import build_bundle
            path = build_bundle()
            size_kb = Path(path).stat().st_size / 1024
        except Exception as exc:                                   # noqa: BLE001
            messagebox.showerror(tr("导出诊断包"), f"导出失败：{type(exc).__name__}: {exc}",
                                 parent=self)
            return
        ask = (f"已生成（{size_kb:.0f} KB）：\n{path}\n\n"
               "里面是环境摘要、日志、历史记录和设置 ——\n"
               "不含任何文件内容，但日志里可能出现文件名。\n"
               "把这个 zip 发给开发者即可。\n\n"
               "现在打开它所在的文件夹吗？")
        try:
            if messagebox.askyesno(tr("导出诊断包"), ask, parent=self):
                os.startfile(str(Path(path).parent))
        except Exception:
            messagebox.showinfo(tr("导出诊断包"), f"已生成：\n{path}", parent=self)

    def _row(self, parent, key: str, value: str):
        row = ttk.Frame(parent)
        row.pack(fill="x", pady=3)
        ttk.Label(row, text=key, width=6, foreground=self._muted).pack(side="left", anchor="n")
        ttk.Label(row, text=value, justify="left", foreground=self._fg).pack(side="left",
                                                                            anchor="w")

    def _build_donate(self, parent):
        codes = [
            ("微信赞赏码", "donation_wechat.png", "打开微信「扫一扫」"),
            ("支付宝收款码", "donation_alipay.png", "打开支付宝「扫一扫」"),
        ]
        loaded = []
        for label, fname, tip in codes:
            path = Path(IMAGES_DIR) / fname
            if not path.exists():
                continue
            photo = self._make_photo(path, self.QR_THUMB, f"thumb_{fname}")
            if photo:
                loaded.append((label, path, tip, photo))
        if not loaded:
            return                       # 图不在就整块不显示，不留空白和裂图

        sep = ttk.Separator(parent, orient="horizontal")
        sep.pack(fill="x", pady=(8, 6))

        head = ttk.Frame(parent)
        head.pack(fill="x")
        ttk.Label(head, text=tr("赞赏"), width=6, foreground=self._muted).pack(side="left", anchor="n")
        ttk.Label(head, text=(
            f"{APP_NAME}完全免费，数据也只留在你自己的电脑上。\n"
            "如果它帮到了你，可以请作者喝杯奶茶 ☕"), justify="left",
            foreground=self._fg).pack(side="left", anchor="w")

        box = ttk.Frame(parent)
        box.pack(pady=(8, 2))
        for label, path, tip, photo in loaded:
            cell = ttk.Frame(box)
            cell.pack(side="left", padx=12)
            lbl = tk.Label(cell, image=photo, background=self._bg, cursor="hand2")
            lbl.pack()
            lbl.bind("<Button-1>", lambda _e, p=path, l=label, tp=tip: self._show_big(p, l, tp))
            ttk.Label(cell, text=label, foreground=self._fg).pack(pady=(3, 0))
        ttk.Label(parent, text=tr("点图片可放大，再用手机对应 App 的「扫一扫」"),
                  foreground=self._muted).pack(pady=(4, 0))

    def _make_photo(self, path, box: int, key: str):
        try:
            from PIL import Image, ImageTk
            im = Image.open(str(path))
            im = im.convert("RGB")
            im.thumbnail((box, box), Image.LANCZOS)
            photo = ImageTk.PhotoImage(im)
            self._photos[key] = photo
            return photo
        except Exception:
            return None

    def _show_big(self, path, label: str, tip: str):
        win = tk.Toplevel(self)
        win.title(label)
        win.configure(background=self._bg)
        win.transient(self)                  # 跟「关于」同屏
        place_on_master_monitor(win, self, self.QR_BIG + 40, self.QR_BIG + 90)
        photo = self._make_photo(path, self.QR_BIG, f"big_{label}")
        if photo:
            lbl = tk.Label(win, image=photo, background=self._bg)
            lbl.pack(padx=14, pady=(14, 4))
        ttk.Label(win, text=f"{tip}，或长按图片识别", foreground=self._fg).pack(pady=(0, 12))


class HistoryDialog(tk.Toplevel):
    """打印历史：选中一条可以把那一批文件重新载入主窗口，也可以清空历史。

    「重新打印这一批」不会立刻出纸：只把文件清单交给主窗口替换当前列表，
    参数沿用当前设置，用户确认后自己点「开始任务」。历史里只存源文件路径，
    **不存任何设置/口令**（历史文件会被诊断包收走）。
    """
    def __init__(self, master, history: list, theme: dict | None = None,
                 on_reload=None):
        super().__init__(master)
        paint_dialog(self)          # 顶层底色跟上主题
        t = theme or current_theme()
        self.configure(background=t.get("bg", "#f4f6fa"))
        self.title(tr("打印历史"))
        self.geometry("820x440")
        self.transient(master)
        self._records = [h for h in (history or []) if isinstance(h, dict)]
        self._on_reload = on_reload

        # 按钮行先占位，别被 Treeview 挤出窗口
        btns = ttk.Frame(self)
        btns.pack(side="bottom", fill="x", padx=8, pady=8)
        self._btn_reload = ttk.Button(btns, text=tr("重新打印这一批…"),
                                      command=self._reload, state="disabled")
        self._btn_reload.pack(side="left")
        self._btn_clear = ttk.Button(btns, text=tr("清空历史"), command=self._clear)
        self._btn_clear.pack(side="left", padx=6)
        ttk.Button(btns, text=tr("关闭"), command=self.destroy).pack(side="right")

        cols = ("时间", "输出方式", "文件数", "成功", "失败", "清单", "输出文件")
        self.tree = ttk.Treeview(self, columns=cols, show="headings")
        for c in cols:
            self.tree.heading(c, text=c)
            width = {"时间": 145, "输出方式": 190, "文件数": 60, "成功": 55,
                     "失败": 55, "清单": 60, "输出文件": 230}[c]
            self.tree.column(c, width=width, anchor="w")
        # iid 用原始下标：倒序显示也能准确取回那一条
        for idx in range(len(self._records) - 1, -1, -1):
            h = self._records[idx]
            outs = h.get("输出", []) or []
            self.tree.insert("", "end", iid=str(idx), values=(
                h.get("时间", ""), h.get("输出方式", ""), h.get("文件数", ""),
                h.get("成功", ""), h.get("失败", ""),
                "有" if h.get("文件") else "无",
                outs[0] if outs else ""))
        self.tree.pack(fill="both", expand=True, padx=8, pady=(8, 0))
        self.tree.bind("<<TreeviewSelect>>", lambda _e: self._sync_buttons())
        ttk.Label(self, text="提示：「清单=无」是旧版记录，没有保存文件清单，不能重打；"
                            "重打只会把文件加回列表，不会立刻出纸。",
                  style="Muted.TLabel").pack(anchor="w", padx=10, pady=(0, 2))
        self._sync_buttons()
        place_on_master_monitor(self, master, 820, 440)

    def _selected(self):
        sel = self.tree.selection()
        if not sel:
            return None
        try:
            return self._records[int(sel[0])]
        except Exception:
            return None

    def _sync_buttons(self):
        rec = self._selected()
        ok = bool(rec and rec.get("文件") and self._on_reload)
        self._btn_reload.configure(state="normal" if ok else "disabled")
        self._btn_clear.configure(state="normal" if self._records else "disabled")

    def _reload(self):
        rec = self._selected()
        if not rec:
            return
        files = [str(p) for p in (rec.get("文件") or []) if p]
        if not files:
            messagebox.showinfo(tr("无法重打"),
                                tr("这条是旧版记录，当时没有保存文件清单，没法重新载入。"),
                                parent=self)
            return
        exist = [p for p in files if os.path.isfile(p)]
        if not exist:
            messagebox.showwarning(tr("文件已不在"),
                                   tr("这一批文件现在一个都找不到了（可能被移动或删除）。"),
                                   parent=self)
            return
        missing = len(files) - len(exist)
        note = f"（另有 {missing} 个文件已找不到，会跳过）" if missing else ""
        if not messagebox.askyesno(
                tr("重新打印这一批"),
                f"把这一批 {len(exist)} 个文件重新加入列表{note}。\n\n"
                "会**替换当前列表**；确认参数后再点「开始任务」才会打印，"
                "现在不会立刻出纸。\n\n确定继续吗？", parent=self):
            return
        try:
            done = bool(self._on_reload(exist))
        except Exception as exc:                                   # noqa: BLE001
            messagebox.showerror(tr("载入失败"), f"没能载入这一批：{exc}", parent=self)
            return
        if done:
            self.destroy()

    def _clear(self):
        if not self._records:
            return
        if not messagebox.askyesno(
                tr("清空打印历史"),
                f"确定清空全部 {len(self._records)} 条打印历史吗？\n\n"
                "只清历史记录本身，不会删除任何输出文件；此操作不可撤销。",
                parent=self):
            return
        from .config import save_history
        if not save_history([]):
            messagebox.showerror(tr("清空失败"),
                                 tr("没能写入历史文件（磁盘满或目录只读），历史未改动。"),
                                 parent=self)
            return
        self._records = []
        self.tree.delete(*self.tree.get_children())
        self._sync_buttons()
        messagebox.showinfo(tr("已清空"), tr("打印历史已清空。"), parent=self)


# ------------------------------------------------------------- 打印队列监控
class PrintQueueDialog(tk.Toplevel):
    """打印队列监控：实时查看各打印机的排队作业，可暂停 / 恢复 / 取消 / 重新开始。

    为什么需要它：作业一旦提交给 Windows，就归系统后台打印程序（spooler）管了，
    主窗口的「暂停 / 取消」只能停在"文件与文件之间"，管不到已经进队的东西。
    这个窗口把队列直接列出来操作，相当于把「设备和打印机 → 查看打印队列」
    搬进程序里，而且支持多选批量操作。

    两个实现上的硬约束：
      · 枚举作业放在**后台线程**里做 —— 网络打印机掉线时 EnumJobs 会卡好几秒，
        放主线程界面直接冻住；
      · 子线程只往 queue 里投结果，所有 Tk 操作留在主线程
        （沿用主程序 _poll_queue 的同一套做法，子线程碰 Tk 会挂死界面）。
    """

    REFRESH_MS = 1200          # 自动刷新节奏（batchPrint-master 用的是 1 秒）
    POLL_MS = 250              # 主线程取结果的节奏
    FETCH_STALE_S = 90         # 取数超过这么久还没回来，视为线程已失联（允许重取）

    def __init__(self, master, printers, current: str = "", theme: dict | None = None):
        super().__init__(master)
        paint_dialog(self)          # 顶层底色跟上主题
        t = theme or {}
        self.configure(background=t.get("bg", "#f4f6fa"))
        self.title(tr("打印队列监控"))
        self.geometry("940x540")
        self.transient(master)
        place_on_master_monitor(self, master, 940, 540)
        self._printers = [str(p) for p in (printers or [])]
        self._q: queue.Queue = queue.Queue()
        self._rows: dict[str, dict] = {}       # iid -> 作业字典（当前列表里的）
        self._fetching = False                 # 是否有一次取数正在进行
        self._fetch_seq = 0                    # 取数序号：只认"最新那次"的结果
        self._active_seq = 0                   # 当前在飞的那次的序号
        self._closed = False
        self._after_id = None
        self._last_fetch = 0.0

        self._build(current)
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.bind("<Destroy>", self._on_destroy, add="+")
        self._tick()

    # ------------------------------------------------------------ 界面
    def _build(self, current: str):
        top = ttk.Frame(self)
        top.pack(fill="x", padx=8, pady=(8, 4))
        ttk.Label(top, text=tr("打印机：")).pack(side="left")
        values = ["所有打印机"] + self._printers
        self._target_var = tk.StringVar(
            value=current if current in self._printers else "所有打印机")
        cb = ttk.Combobox(top, textvariable=self._target_var, values=values,
                          width=34, state="readonly")
        cb.pack(side="left")
        cb.bind("<<ComboboxSelected>>", lambda e: self._force_refresh())
        self._auto_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(top, text=tr("自动刷新"), variable=self._auto_var,
                        style=CHECK_STYLE).pack(side="left", padx=10)
        ttk.Button(top, text=tr("立即刷新"), command=self._force_refresh).pack(side="left")
        self._stat_var = tk.StringVar(value="正在读取…")
        ttk.Label(top, textvariable=self._stat_var, style="Muted.TLabel").pack(side="right")

        wrap = ttk.Frame(self)
        wrap.pack(fill="both", expand=True, padx=8)
        cols = ("printer", "status", "document", "pages", "size", "submitted", "owner", "job")
        heads = {"printer": "打印机", "status": "状态", "document": "文档",
                 "pages": "页数", "size": "大小", "submitted": "提交时间",
                 "owner": "所有者", "job": "作业号"}
        widths = {"printer": 160, "status": 110, "document": 300, "pages": 70,
                  "size": 80, "submitted": 110, "owner": 90, "job": 60}
        self.tree = ttk.Treeview(wrap, columns=cols, show="headings", selectmode="extended")
        for c in cols:
            self.tree.heading(c, text=heads[c])
            self.tree.column(c, width=widths[c], stretch=(c == "document"),
                             anchor="w" if c in ("printer", "document", "owner") else "center")
        vsb = ttk.Scrollbar(wrap, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")
        # Ctrl+A 全选（Treeview 没有内置这个绑定；提示里说了就得真的能用）
        self.tree.bind("<Control-a>", self._select_all)
        self.tree.bind("<Control-A>", self._select_all)

        btns = ttk.Frame(self)
        btns.pack(fill="x", padx=8, pady=(8, 2))
        ttk.Button(btns, text=tr("暂停"), command=lambda: self._do_action("pause")).pack(side="left")
        ttk.Button(btns, text=tr("恢复"),
                   command=lambda: self._do_action("resume")).pack(side="left", padx=6)
        ttk.Button(btns, text=tr("取消作业"),
                   command=lambda: self._do_action("cancel")).pack(side="left", padx=6)
        ttk.Button(btns, text=tr("重新开始"),
                   command=lambda: self._do_action("restart")).pack(side="left", padx=6)
        ttk.Button(btns, text=tr("关闭"), command=self.close).pack(side="right")
        ttk.Label(self, text="提示：可多选（Ctrl / Shift 点选，Ctrl+A 全选）后批量操作；"
                            "取消作业不会收回已经打出来的纸。",
                  style="Muted.TLabel").pack(anchor="w", padx=10, pady=(0, 8))

    # ------------------------------------------------------------ 刷新循环
    def _tick(self):
        if self._closed:
            return
        try:
            if not self.winfo_exists():
                return
        except Exception:
            return
        try:
            self._drain()
            now = time.monotonic()
            self._check_stale_fetch(now)
            if (not self._fetching
                    and (bool(self._auto_var.get()) or self._last_fetch == 0.0)
                    and now - self._last_fetch >= self.REFRESH_MS / 1000):
                self._start_fetch()
        except Exception as exc:
            # 刷新出问题不能让窗口"僵住"：写一行状态、照常续下一拍
            try:
                self._stat_var.set(f"刷新出错（已忽略）：{exc}")
            except Exception:
                pass
        try:
            self._after_id = self.after(self.POLL_MS, self._tick)
        except tk.TclError:
            pass

    def _check_stale_fetch(self, now=None):
        """取数线程万一失联（网络打印机把 RPC 挂死之类），别永远锁着自动刷新。"""
        if now is None:
            now = time.monotonic()
        if self._fetching and now - self._last_fetch > self.FETCH_STALE_S:
            self._fetching = False

    def _start_fetch(self):
        if self._fetching:
            return
        self._fetching = True
        self._last_fetch = time.monotonic()
        self._fetch_seq += 1
        token = self._fetch_seq
        self._active_seq = token
        target = self._target_var.get()
        names = self._printers if target == "所有打印机" else [target]
        threading.Thread(target=self._fetch_worker,
                         args=(names, target, token), daemon=True).start()

    def _fetch_worker(self, names, target, token):
        """后台线程：只读队列、只投结果，绝不碰 Tk 控件。"""
        jobs, errors = [], []
        try:
            for name in names:
                try:
                    jobs.extend(printer.queue_jobs(name))
                except Exception as exc:
                    errors.append(f"{name}：{exc}")
        except Exception as exc:                    # 兜底：绝不让 _fetching 卡在 True
            errors.append(f"读取队列时出错：{exc}")
        finally:
            self._q.put(("jobs", jobs, errors, target, token))

    def _drain(self):
        """主线程：把后台线程投递的结果画到界面上。"""
        try:
            while True:
                msg = self._q.get_nowait()
                if msg[0] == "jobs":
                    _, jobs, errors, target, token = msg
                    if token == self._active_seq:
                        self._fetching = False
                    if token != self._active_seq or target != self._target_var.get():
                        # 过期结果（看门狗重取过 / 用户中途换了打印机）：
                        # 直接作废，别把旧打印机/旧时刻的数据画上去。
                        # 不用管 _last_fetch —— 换目标时 _force_refresh 已经触发重取，
                        # 看门狗场景下新的一次取数也已经在飞。
                        continue
                    self._render(jobs)
                    if errors:
                        self._stat_var.set(f"共 {len(jobs)} 个作业；"
                                           f"{len(errors)} 台打印机读取失败："
                                           + "；".join(errors[:2]))
                    else:
                        self._stat_var.set(f"共 {len(jobs)} 个作业 · "
                                           f"最后刷新 {time.strftime('%H:%M:%S')}")
                elif msg[0] == "action":
                    _, action, ok, errs = msg
                    self._on_action_done(action, ok, errs)
        except queue.Empty:
            pass

    def _select_all(self, event=None):
        """Ctrl+A：全选当前列表（提示里承诺过）。"""
        self.tree.selection_set(self.tree.get_children())
        return "break"

    def _render(self, jobs):
        """增量更新列表：同一个作业只改值、不重建行（避免整表闪、丢选中）。"""
        want: dict[str, dict] = {}
        ordered = sorted(jobs, key=lambda j: (j["printer"], j["position"], j["job_id"]))
        for j in ordered:
            iid = f"{j['printer']}|{j['job_id']}"
            if iid in want:
                continue                    # 理论上不会重，防御一下
            want[iid] = j
            vals = (j["printer"], j["status_text"], j["document"],
                    f"{j['pages_printed']}/{j['pages']}" if j["pages"] else "—",
                    j["size_text"] or "—", j["submitted_text"] or "—",
                    j["owner"] or "—", j["job_id"])
            if iid in self._rows:
                self.tree.item(iid, values=vals)
                self.tree.move(iid, "", len(want) - 1)
            else:
                self.tree.insert("", "end", iid=iid, values=vals)
        for iid in list(self._rows):
            if iid not in want:
                try:
                    self.tree.delete(iid)       # 作业消失（打完 / 被取消）
                except Exception:
                    pass
        self._rows = want

    # ------------------------------------------------------------ 作业操作
    def _selected_jobs(self):
        return [self._rows[i] for i in self.tree.selection() if i in self._rows]

    def _do_action(self, action: str):
        jobs = self._selected_jobs()
        if not jobs:
            messagebox.showinfo(tr("提示"), tr("请先选中要操作的作业（可多选）。"), parent=self)
            return
        label = printer.JOB_ACTION_LABELS.get(action, action)
        if action == "cancel":
            if not messagebox.askyesno(
                    tr("取消作业"),
                    f"确定取消选中的 {len(jobs)} 个作业吗？\n已经打出来的纸收不回来。",
                    parent=self):
                return
        self._stat_var.set(f"正在{label} {len(jobs)} 个作业…")
        threading.Thread(target=self._action_worker, args=(jobs, action),
                         daemon=True).start()

    def _action_worker(self, jobs, action):
        ok, errs = 0, []
        for j in jobs:
            try:
                printer.control_job(j["printer"], j["job_id"], action)
                ok += 1
            except Exception as exc:
                errs.append(f"{j['document'] or ('作业 ' + str(j['job_id']))}：{exc}")
        self._q.put(("action", action, ok, errs))

    def _on_action_done(self, action, ok, errs):
        label = printer.JOB_ACTION_LABELS.get(action, action)
        if errs:
            messagebox.showwarning(
                tr("部分操作未成功"),
                f"已{label} {ok} 个作业，{len(errs)} 个失败：\n" + "\n".join(errs[:5]),
                parent=self)
        else:
            self._stat_var.set(f"已{label} {ok} 个作业")
        self._force_refresh()

    def _force_refresh(self):
        """让下一拍轮询立刻取数（不打断已经在进行的那次取数）。"""
        self._last_fetch = 0.0

    # ------------------------------------------------------------ 关闭
    def close(self):
        self._closed = True
        if self._after_id:
            try:
                self.after_cancel(self._after_id)
            except Exception:
                pass
            self._after_id = None
        try:
            self.destroy()
        except Exception:
            pass

    def _on_destroy(self, event):
        if event.widget is self:
            self._closed = True


# ------------------------------------------------------------- 任务完成提示
class TaskDoneDialog(tk.Toplevel):
    """任务完成：中文按钮，可直接跳到打印队列 / 只重跑未成功项。

    不用 wait_window()：按钮直接执行回调，避免嵌套事件循环与 _poll_queue 重入
    （主循环每 120ms 还在跑）。grab_set() 保留「必须处理一下」的模态感。
    """
    def __init__(self, master, message: str, theme: dict | None = None, *,
                 on_queue=None, on_rerun=None, rerun_count: int = 0,
                 on_open_output=None, failed: bool = False):
        super().__init__(master)
        paint_dialog(self)
        t = theme or current_theme()
        self.configure(background=t.get("bg", "#f4f6fa"))
        self.title("任务完成（有失败项）" if failed else "任务完成")
        self.geometry("640x380")
        self.transient(master)

        btns = ttk.Frame(self)
        btns.pack(side="bottom", fill="x", padx=12, pady=10)
        ttk.Button(btns, text=tr("关闭"), command=self.destroy).pack(side="right")
        if on_queue:
            ttk.Button(btns, text=tr("查看打印队列"),
                       command=lambda: self._act(on_queue)).pack(side="right", padx=6)
        if on_open_output:
            ttk.Button(btns, text=tr("打开输出目录"),
                       command=lambda: self._act(on_open_output)).pack(side="right", padx=6)
        if on_rerun:
            ttk.Button(btns, text=f"只重跑未成功的 {rerun_count} 个",
                       command=lambda: self._act(on_rerun)).pack(side="left")

        ttk.Label(self, text="任务已完成" if not failed else "任务已完成，但有失败项",
                  font=("Microsoft YaHei UI", 12, "bold")).pack(anchor="w", padx=14, pady=(12, 4))
        wrap = ttk.Frame(self)
        wrap.pack(fill="both", expand=True, padx=12, pady=(0, 4))
        txt = tk.Text(wrap, wrap="word", state="disabled", relief="flat",
                      background=t.get("panel", t.get("bg", "#f4f6fa")),
                      foreground=t.get("fg", "#1f2937"),
                      font=("Microsoft YaHei UI", 9), padx=8, pady=6)
        sb = ttk.Scrollbar(wrap, orient="vertical", command=txt.yview)
        txt.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        txt.pack(side="left", fill="both", expand=True)
        txt.configure(state="normal")
        txt.insert("1.0", message)
        txt.configure(state="disabled")
        ttk.Label(self, text="提示：作业交给 Windows 之后由后台打印程序接管，"
                            "点「查看打印队列」可确认是否真的进队。",
                  style="Muted.TLabel", wraplength=600,
                  justify="left").pack(anchor="w", padx=14, pady=(0, 4))

        place_on_master_monitor(self, master, 640, 380)
        self.grab_set()
        self.bind("<Escape>", lambda _e: self.destroy())
        self.bind("<Return>", lambda _e: self.destroy())
        self.focus_set()

    def _act(self, fn):
        try:
            self.destroy()      # 先释放 grab，再开下一个窗口
        except Exception:
            pass
        if fn is not None:
            try:
                fn()
            except Exception:                                     # noqa: BLE001
                pass        # 打开队列/目录失败不该弹第二个报错框


# ------------------------------------------------------------- 打印环境自检
def _is_dark_bg(color: str) -> bool:
    """按背景亮度挑前景色：浅色主题用深红，深色主题用亮红（可读性是硬要求）。"""
    try:
        h = str(color).lstrip("#")
        r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
        return (0.299 * r + 0.587 * g + 0.114 * b) < 128
    except Exception:
        return False


class EnvCheckDialog(tk.Toplevel):
    """「帮助 → 打印环境自检…」：一键只读体检，报告可整段复制 / 存成 txt。

    检查逻辑全在 app/envcheck.py（不依赖 tkinter，可离线自测）；这里只负责
    「后台线程跑 + 主线程增量显示」，照 PrintQueueDialog 的四件套写。
    **绝不真的提交打印作业、绝不改系统默认打印机**，所以放在帮助菜单里很安全。
    """

    POLL_MS = 150

    def __init__(self, master, theme: dict | None = None):
        super().__init__(master)
        paint_dialog(self)          # 顶层底色跟上主题
        t = theme or current_theme()
        self._bg = t.get("bg", "#f4f6fa")
        self._fg = t.get("fg", "#1f2937")
        self._muted = t.get("muted", "#4b5563")
        self.configure(background=self._bg)
        self.title(tr("打印环境自检"))
        self.geometry("880x580")
        self.transient(master)
        self._q: queue.Queue = queue.Queue()
        self._closed = False
        self._running = False
        self._after_id = None
        self._report = ""
        self._results: list = []

        # 按钮行先占位（side="bottom"），否则内容一多会把按钮挤出窗口
        btns = ttk.Frame(self)
        btns.pack(side="bottom", fill="x", padx=10, pady=8)
        self._btn_rerun = ttk.Button(btns, text=tr("重新检测"), command=self._start)
        self._btn_rerun.pack(side="left")
        self._btn_copy = ttk.Button(btns, text=tr("复制报告"), command=self._copy)
        self._btn_copy.pack(side="left", padx=6)
        self._btn_save = ttk.Button(btns, text=tr("保存报告…"), command=self._save)
        self._btn_save.pack(side="left", padx=6)
        ttk.Button(btns, text=tr("关闭"), command=self.close).pack(side="right")

        head = ttk.Frame(self)
        head.pack(side="top", fill="x", padx=10, pady=(10, 4))
        self._stat = ttk.Label(head, text=tr("正在准备检测…"), foreground=self._muted,
                               wraplength=820, justify="left")
        self._stat.pack(anchor="w")
        self._bar = ttk.Progressbar(self, mode="indeterminate")
        self._bar.pack(fill="x", padx=10, pady=(0, 6))

        wrap = ttk.Frame(self)
        wrap.pack(fill="both", expand=True, padx=10, pady=(0, 4))
        # 用 tk.Text 而不是 Treeview：检查详情有换行、路径很长，平铺文本最好读也最好复制
        self.txt = tk.Text(wrap, wrap="word", state="disabled", relief="flat",
                           background=t.get("panel", self._bg), foreground=self._fg,
                           font=("Microsoft YaHei UI", 9), padx=8, pady=6)
        sb = ttk.Scrollbar(wrap, orient="vertical", command=self.txt.yview)
        self.txt.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.txt.pack(side="left", fill="both", expand=True)
        dark = _is_dark_bg(self._bg)
        self.txt.tag_configure("ok", foreground=self._fg)
        self.txt.tag_configure("warn", foreground="#ffb020" if dark else "#8a5300")
        self.txt.tag_configure("bad", foreground="#ff6b6b" if dark else "#b91c1c")
        self.txt.tag_configure("skip", foreground=self._muted)
        self.txt.tag_configure("bold", font=("Microsoft YaHei UI", 9, "bold"))
        self.txt.tag_configure("detail", foreground=self._muted)

        ttk.Label(self, text="只读取环境信息：不会真的打印、不会改动默认打印机，"
                            "报告里的本机用户名会自动隐去。",
                  style="Muted.TLabel").pack(anchor="w", padx=12, pady=(0, 4))

        place_on_master_monitor(self, master, 880, 580)
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.bind("<Destroy>", self._on_destroy, add="+")
        self._tick()
        self._start()

    # ------------------------------------------------------------ 后台
    def _start(self):
        if self._running or self._closed:
            return
        self._running = True
        self._report = ""
        self._results = []
        self.txt.configure(state="normal")
        self.txt.delete("1.0", "end")
        self.txt.configure(state="disabled")
        self._stat.configure(text=tr("正在检测…（只读取环境，不会真的打印）"))
        for b in (self._btn_rerun, self._btn_copy, self._btn_save):
            b.configure(state="disabled")
        self._bar.start(12)
        threading.Thread(target=self._worker, daemon=True).start()

    def _worker(self):
        """后台线程：只往队列投结果，绝不碰 Tk 控件。"""
        from . import envcheck
        t0 = time.monotonic()
        try:
            results = envcheck.run_checks(
                on_item=lambda r: self._q.put(("item", r)), include_slow=True)
            report = envcheck.format_report(results, time.monotonic() - t0)
        except Exception as exc:                                   # noqa: BLE001
            results = []
            report = (f"自检没能完成：{type(exc).__name__}: {exc}\n"
                      "请点「重新检测」再试；仍失败时可用「关于 → 导出诊断包」留证。")
        self._q.put(("done", results, report))

    def _tick(self):
        if self._closed:
            return
        try:
            if not self.winfo_exists():
                return
        except Exception:
            return
        self._drain()
        try:
            self._after_id = self.after(self.POLL_MS, self._tick)
        except tk.TclError:
            pass

    def _drain(self):
        try:
            while True:
                msg = self._q.get_nowait()
                if msg[0] == "item":
                    self._append_item(msg[1])
                elif msg[0] == "done":
                    self._results, self._report = msg[1], msg[2]
                    self._finish()
        except queue.Empty:
            pass

    def _append_item(self, r):
        tag = {"正常": "ok", "警告": "warn", "异常": "bad", "跳过": "skip"}.get(
            r.status, "skip")
        self.txt.configure(state="normal")
        self.txt.insert("end", f"{r.mark} {r.name}  ({r.seconds:.2f}s)\n",
                        (tag, "bold"))
        for row in str(r.detail).splitlines():
            self.txt.insert("end", "      " + row + "\n", "detail")
        if r.advice and r.status in ("警告", "异常"):
            self.txt.insert("end", "      建议：" + r.advice + "\n", tag)
        self.txt.insert("end", "\n")
        self.txt.configure(state="disabled")
        self.txt.see("end")

    def _finish(self):
        self._running = False
        self._bar.stop()
        try:
            from . import envcheck
            c = envcheck.summarize(self._results)
            text = (f"检测完成：正常 {c['正常']} 项 / 警告 {c['警告']} 项 / "
                    f"异常 {c['异常']} 项 / 跳过 {c['跳过']} 项。"
                    "  点「复制报告」可整段发给支持人员。")
        except Exception:
            text = "检测完成。点「复制报告」可整段发给支持人员。"
        self._stat.configure(text=text)
        for b in (self._btn_rerun, self._btn_copy, self._btn_save):
            b.configure(state="normal")
        self.txt.configure(state="normal")
        self.txt.insert("end", "── 检测完成 ──\n", "bold")
        self.txt.configure(state="disabled")
        self.txt.see("end")

    # ------------------------------------------------------------ 按钮
    def _copy(self):
        try:
            self.clipboard_clear()
            self.clipboard_append(self._report or "（还没有生成报告）")
            self._stat.configure(text=tr("报告已复制到剪贴板，可直接粘贴发送。"))
        except Exception as exc:                                   # noqa: BLE001
            messagebox.showwarning(tr("复制失败"), f"剪贴板不可用：{exc}", parent=self)

    def _save(self):
        from tkinter import filedialog
        from .config import DATA_DIR
        from datetime import datetime
        path = filedialog.asksaveasfilename(
            parent=self, title=tr("保存自检报告"), defaultextension=".txt",
            initialdir=str(DATA_DIR),
            initialfile=f"打印环境自检_{datetime.now():%Y%m%d_%H%M%S}.txt",
            filetypes=[("文本文件", "*.txt")])
        if not path:
            return
        try:
            # utf-8-sig：记事本打开不乱码
            Path(path).write_text(self._report or "（还没有生成报告）",
                                  encoding="utf-8-sig")
            self._stat.configure(text=f"已保存：{path}")
        except Exception as exc:                                   # noqa: BLE001
            messagebox.showerror(tr("保存失败"), f"没能写出报告：{exc}", parent=self)

    # ------------------------------------------------------------ 关闭
    def close(self):
        self._closed = True
        if self._after_id:
            try:
                self.after_cancel(self._after_id)
            except Exception:
                pass
            self._after_id = None
        try:
            self.destroy()
        except Exception:
            pass

    def _on_destroy(self, event):
        if event.widget is self:
            self._closed = True
