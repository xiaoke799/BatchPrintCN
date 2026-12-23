# -*- coding: utf-8 -*-
"""主窗口：文件列表、参数面板、任务执行与日志。"""

from __future__ import annotations

import contextlib
import itertools
import json
import os
import queue
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from . import converters, engine, errlog, pdfops, printer, utils, winchrome
from .i18n import (LANG_EN, LANG_ZH, current_language, init_from_settings,
                   set_language, tf, tr)
from .config import (AFTER_PRINT_OPTIONS, APP_NAME, APP_TAGLINE, APP_VERSION,
                     COLLATE_OPTIONS, COLOR_OPTIONS, DATA_DIR, DUPLEX_OPTIONS,
                     EXCEL_FIT_OPTIONS, EXCEL_SCOPE_OPTIONS, NUP_OPTIONS,
                     NUP_ORDER_OPTIONS, ORIENT_MODE_OPTIONS, OUTPUT_MODES,
                     OUT_DIR, PAPER_SIZES_MM, SCALE_OPTIONS, SCENE_FILE_FORMAT,
                     SCENE_FILE_VERSION, SCENE_PRESETS, TMP_DIR,
                     exportable_scenes, load_custom_scenes, load_history,
                     load_settings, merge_scenes, parse_scene_file,
                     save_custom_scenes, save_settings)
from .models import FileItem, PrintSettings, pending_items
from .uistyle import CHECK_STYLE, install_check_style
from .ui_dialogs import (CANCELLED, AboutDialog, EnvCheckDialog, FileSettingsDialog,
                         HelpDialog, HistoryDialog, NoticesDialog, PreviewWindow,
                         PrintQueueDialog, TaskDoneDialog, TypeFilterDialog,
                         place_on_master_monitor, work_area_of)
from .utils import (extract_archive, file_identity, file_kind, natural_key,
                    safe_filename, scan_folder)

FONT_FAMILY = "Microsoft YaHei UI"

# 文件列表的列宽（用户拖过之后会记进设置里，这里只是默认值）
# 合计必须 ≤ 列表区宽度，否则最后一列会被切掉、还会冒出横向滚动条。
# 打包版实测列表区约 670px（左栏固定 690，扣掉滚动条），这里合计 650px，
# 剩下的一点空间由「参数」列吸收。用 --selfcheck 的「列表区宽度」可以复核。
DEFAULT_WIDTHS = {"序号": 46, "文件名": 200, "类型": 58, "大小": 56, "页数": 44,
                  "页面尺寸": 88, "状态": 78, "参数": 80}
MIN_WIDTHS = {"序号": 38, "文件名": 90, "类型": 46, "大小": 48, "页数": 40,
              "页面尺寸": 70, "状态": 58, "参数": 66}
# 只让最后一列"吃掉"剩余空间；它要是也拖不动，换任何一列当伸缩列都会出同样的问题，
# 但最后一列用户最不在意，代价最小。
STRETCH_COL = "参数"

# ---- 自适应列宽（2026-10-10 用户反馈："表头能拖，但不会自适应，每次打开都显示不全"）----
# 默认宽度只是"没有更好的办法时"的兜底；真正该显示多宽，要按**表头和每一行的实际
# 文字**量出来（下面 autofit_columns）。这几个常量只用于"量出来之后再收放"：
CELL_PAD = 16        # 单元格左右内边距 + 一点余量（ttk 自己还有几像素）
HEAD_EXTRA = 18      # 表头右侧要放排序箭头
# 每列的上限：文件名再长也不该把别的列挤没；这一列宽到一定程度就没意义了
MAX_WIDTHS = {"序号": 64, "文件名": 420, "类型": 130, "大小": 96, "页数": 76,
              "页面尺寸": 150, "状态": 150, "参数": 260}
# 窗口太窄、总量装不下时，按这个顺序往下压：先牺牲"少一格也看得出来"的列
# （序号/页数/大小这类数字列），最后才动页面尺寸 —— 那列写的是"420×297毫米（横）"，
# 少几个像素就看不出方向了。
SHRINK_ORDER = [STRETCH_COL, "序号", "页数", "大小", "类型", "状态", "文件名", "页面尺寸"]

# ---- 打印机查询的超时（2026-10-10 用户报"运行不了、文件夹还删不掉"）----
# Windows 打印后台在打印机离线/网络不通时可能**很久不返回**。以前开窗过程中同步枚举
# 打印机，卡住时窗口就永远画不出来、进程也不退出，exe 被占着 → 文件夹删不掉。
# 现在这些查询一律丢后台线程并限时，等不到就沿用原值 + 提示，界面绝不被它拖住。
PRINTER_QUERY_TIMEOUT = 8.0

THEMES = {
    # muted / accent_text 都按「文字可读性」选过对比度（WCAG 4.5:1 起步）：
    # 次要文字原来用 #6b7280，在表头底色 #eef2f8 上只有 4.3:1，小号字看着发虚，
    # 所以压深到 #4b5563（≈6.7:1）；强调色另立 accent_text，专门给"文字"用，
    # accent 继续给按钮/进度条当底色用（底色要的是明显，文字要的是能看清）。
    #
    # 下面这几个是给工具栏按钮用的：
    #   hover        悬停底色，比 panel 稍稍偏一点，看得出来又不刺眼
    #   hover_border 悬停时的描边，给按钮一个"按得下去"的轮廓
    #   danger       删除类操作的警示红：平时不出现，只在该按钮可点/悬停时用
    #   danger_soft  警示红配的浅底
    #
    # 深色的 accent 用 #2563eb 而不是更亮的 #3b82f6：accent 是"白字压在上面"的
    # 按钮底色（最关键的那个「开始任务」就是它），#3b82f6 上白字只有 3.68:1，
    # 低于 WCAG 正文 4.5:1；#2563eb 能到 5.17:1。**给深色底当文字用的蓝色**
    # 另有 accent_text（#60a5fa，在深底上 5.8:1），两者职责分开。
    "浅色": {
        "bg": "#f4f6fa", "panel": "#ffffff", "field": "#ffffff", "fg": "#1f2937",
        "muted": "#4b5563", "accent": "#2563eb", "accent_text": "#1d4ed8",
        "accent_fg": "#ffffff",
        "sel": "#dbeafe", "border": "#e2e8f0", "head": "#eef2f8",
        "log_bg": "#ffffff", "tree_bg": "#ffffff", "alt": "#fafbfd",
        "title_bg": "#2563eb", "title_fg": "#ffffff",
        "hover": "#e8eefb", "hover_border": "#c7d7f5",
        "danger": "#c0392b", "danger_soft": "#fdecea", "danger_border": "#f0c8c3",
        "disabled": "#a9b1bf",
        # ok 只用在"勾选/成功"这种一眼要认出来的地方（勾选框的框与勾、
        # 以后状态列的"已完成"）。浅色下用深绿保证白底对比度，深色下提亮。
        "ok": "#15803d",
        # 预览窗口的底衬：两套主题都用深色衬托白纸，深色主题下再压暗一档
        "preview_bg": "#3c3c3c",
    },
    "深色": {
        "bg": "#1b1f27", "panel": "#232833", "field": "#1a1e25", "fg": "#e6e9ef",
        "muted": "#9aa4b2", "accent": "#2563eb", "accent_text": "#60a5fa",
        "accent_fg": "#ffffff",
        "sel": "#2c3a52", "border": "#2f3644", "head": "#20252f",
        "log_bg": "#151920", "tree_bg": "#1e232c", "alt": "#212730",
        "title_bg": "#1f2a3d", "title_fg": "#e6e9ef",
        "hover": "#2c3444", "hover_border": "#3d4a61",
        "danger": "#ef8a80", "danger_soft": "#3a2528", "danger_border": "#5b3639",
        "disabled": "#5c6675",
        "ok": "#34d399",
        "preview_bg": "#111418",
    },
}


class ToolTip:
    """鼠标悬停显示中文说明（办公室同事不一定懂每个参数）。"""

    def __init__(self, widget, text: str):
        self.widget = widget
        self.text = text
        self.tip = None
        widget.bind("<Enter>", self._show)
        widget.bind("<Leave>", self._hide)
        widget.bind("<ButtonPress>", self._hide)

    def _show(self, event=None):
        if self.tip or not self.text:
            return
        try:
            x = self.widget.winfo_rootx() + 20
            y = self.widget.winfo_rooty() + self.widget.winfo_height() + 4
            self.tip = tk.Toplevel(self.widget)
            self.tip.wm_overrideredirect(True)
            self.tip.wm_geometry(f"+{x}+{y}")
            label = tk.Label(self.tip, text=self.text, justify="left",
                             background="#ffffe0", foreground="#202020",
                             relief="solid", borderwidth=1,
                             font=("Microsoft YaHei UI", 9), wraplength=320)
            label.pack(padx=6, pady=4)
            # 贴边钳制：多显示器/小屏上，右下角的控件弹提示会被屏幕边缘切掉一半。
            # 按控件所在那台显示器的可用区域夹回来，下面放不下就翻到控件上方；
            # 翻转之后**还要再夹一次** —— 控件自己就贴/超出底边时，"上方"也会落在
            # 屏幕外（实测副屏右下角就是这种情况），只判 above >= top 是不够的。
            self.tip.update_idletasks()
            tw, th = self.tip.winfo_reqwidth(), self.tip.winfo_reqheight()
            left, top, aw, ah = work_area_of(x, y)
            if aw > 0 and ah > 0:
                right, bottom = left + aw, top + ah
                x = min(max(x, left), max(left, right - tw))
                if y + th > bottom:
                    above = self.widget.winfo_rooty() - th - 4
                    y = above if above >= top else bottom - th
                y = min(max(y, top), max(top, bottom - th))
                self.tip.wm_geometry(f"+{x}+{y}")
        except Exception:
            self.tip = None

    def _hide(self, event=None):
        try:
            if self.tip:
                self.tip.destroy()
        except Exception:
            pass
        self.tip = None


HINT_RE = "\n\n可以试试："          # 统一错误文案的「下一步」引导（见下文用法）


def _app_title() -> str:
    """窗口标题：英文模式下用英文名 + 英文标语。"""
    if current_language() == "English":
        return f"Batch Print Assistant  v{APP_VERSION}   —— {tr(APP_TAGLINE)}"
    return f"{APP_NAME}  v{APP_VERSION}   —— {APP_TAGLINE}"


class MainWindow:
    """主窗口。"""

    # 见文件顶部 PRINTER_QUERY_TIMEOUT 的说明：查询打印机/纸盒的最长等待。
    # 放成类属性是为了自测能压短（`MainWindow.PRINTER_QUERY_TIMEOUT = 0.5`）。
    PRINTER_QUERY_TIMEOUT = PRINTER_QUERY_TIMEOUT

    def __init__(self, root: tk.Tk):
        self.root = root
        self.settings = PrintSettings(load_settings())
        self.items: list[FileItem] = []
        self.q: queue.Queue = queue.Queue()
        self.cancel_event = threading.Event()
        self.pause_event = threading.Event()   # set = 已暂停
        # 日志缓冲：任务运行时一秒能来几百条日志（每个文件"转换：…"+"已打印：…"），
        # 逐条 insert + see("end") 会让主线程**每 120ms 卡 60~100ms**（2026-10-11 探针
        # 实测 300 个文件：21 次轮询共 1158ms，单次最长 97ms）。攒到这一轮消息处理完
        # 再一次性写进去，界面就不抖了。
        # ⚠ 只在"轮询 drains 队列"期间攒；平时（比如用户点一下按钮产生的日志）立刻写，
        # 免得测试/用户看到日志延迟。
        self._log_buf: list[str] = []
        self._flushing_logs = False
        self._in_poll = False
        self.running = False
        self._sync_menu_states()
        self.theme = THEMES.get(self.settings.get("主题", "浅色"), THEMES["浅色"])
        self.selected_iid = None
        self.preview_cache: dict[str, str] = {}
        self._preview_temps: set[str] = set()          # 预览生成的中间 PDF，退出时清掉
        self._preview_seq = itertools.count(1)
        self._editing_locked = False
        self._run_menus: list[tk.Menu] = []            # 右键菜单建一次复用，别每次新建
        # 普通 Tk 控件（tk.Frame / tk.Label / tk.Text）不会自己跟着 ttk 样式走，
        # 切主题时要手动刷色，这里登记一份"控件 -> 主题色名"的清单。
        self._plain_widgets: list[tuple[tk.Misc, dict]] = []
        # 工具栏里"要有选中文件 / 要有文件"才能点的按钮，交给 _sync_toolbar_state 管
        self._tb_need_sel: list[ttk.Button] = []
        self._tb_need_items: list[ttk.Button] = []
        self._tb_lock_when_running: list[ttk.Button] = []
        self._worker_thread: threading.Thread | None = None
        # 打印机/纸盒查询是否还在后台跑（避免连点「刷新」堆一串线程）
        self._printers_busy = False
        self._sources_busy = False
        # 所有 tk.Menu：下拉/右键菜单是 Tk 自己画的，能跟着主题染色；
        # 只有窗口顶上那条菜单栏是 Windows 原生 HMENU，染色对它无效（见 _menu_style）。
        self._menus: list[tk.Menu] = []
        self._poll_after_id = None
        self._closing = False

        # 语言从设置文件读取（旧版本没有这个键 -> 中文）
        init_from_settings()
        root.title(_app_title())
        # 图标要在窗口映射出来**之前**设，否则会先闪一下 Tk 默认的羽毛图标
        try:
            winchrome.set_window_icon(root)
        except Exception:
            pass
        self._rebuilding = False
        self._saved_logs: list[str] = []
        self._setup_window_size()
        self._build_ui()          # 末尾会注册拖放（语言切换重建界面时也会重挂）
        self._poll_queue()
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        self._sync_toolbar_state()
        self._sync_log_button()
        # 窗口图标 + 标题栏配色。必须等窗口真正映射出来，
        # 否则拿到的 HWND 还没有标题栏可设（会静默失败）。
        self._apply_window_chrome(later=True)
        self.log(tr("欢迎使用") + APP_NAME + tr("。文件全部在本机处理。"))
        # Office 能力探测较慢（要逐个启动 COM 组件），放到后台线程，避免开窗卡顿。
        # ⚠ 2026-10-11：这行占位文案**不许盖掉已经出现的警告** —— 第 223 行的
        # `_poll_queue()` 是同步排空一次队列的，只要开窗稍慢一点，打印机枚举的
        # 超时消息就已经在里面了：刚写成「⚠ 打印机列表读取超时（可点「刷新」重试）」，
        # 紧接着被这里的"正在检测 Office / WPS 转换能力……"盖掉，之后 Office 探测
        # 回来又写成"就绪" —— 用户永远看不到那句提示。
        # （`自测_启动不卡.py` 的偶发红就是这么来的；探针记录了状态栏每一次写入才定位到。）
        if not str(self.status_var.get()).startswith("⚠"):
            self.status_var.set(tr("正在检测 Office / WPS 转换能力……"))
        threading.Thread(target=self._detect_office_async, daemon=True).start()

    def _build_ui(self):
        """搭建/重建整棵界面控件树。语言切换时复用它，不丢数据与设置。"""
        self._menus = []
        # 旧控件会被 destroy；这些登记表必须一起清空，否则每切一次语言就累积
        # 一批已销毁的控件，之后切主题/刷新工具栏状态会遍历到失效控件。
        self._plain_widgets = []
        self._tb_need_sel = []
        self._tb_need_items = []
        self._tb_lock_when_running = []
        self._init_style()
        self._build_menu()
        self._build_header()
        self._build_toolbar()
        self._build_bottom()
        self._build_body()
        self._setup_dnd()

    def toggle_language(self):
        """在中文 / 英文之间切换，立即重建界面。

        注意：设置里的枚举值（纸张、输出方式等）保持内部中文 key 不变，
        只重建"显示层"；这样老场景/任务列表/命令行参数都不受影响。
        """
        if self.running:
            messagebox.showinfo(tr("提示"), tr("任务运行中不能切换语言，请等任务结束后再试"),
                                parent=self.root)
            return
        new = LANG_ZH if current_language() == LANG_EN else LANG_EN
        set_language(new)
        # 保留当前日志文本，重建后原样写回
        saved = ""
        try:
            saved = self.log_text.get("1.0", "end-1c")
        except Exception:
            pass
        self._rebuilding = True
        self._cancel_pending_after()
        for child in list(self.root.winfo_children()):
            try:
                child.destroy()
            except Exception:
                pass
        self._build_ui()
        self._rebuilding = False
        if saved:
            self.log_text.configure(state="normal")
            self.log_text.insert("end", saved + "\n")
            self.log_text.configure(state="disabled")
        self.root.title(_app_title())
        self.refresh_tree()
        self._apply_window_chrome(later=True)
        if not getattr(self, "_poll_after_id", None):
            self._poll_queue()
        self.log(tr("已切换界面语言为") + new)

    # -------------------------------------------------------------- 窗口 / 主题刷色
    def _apply_window_chrome(self, later: bool = False) -> None:
        """把标题栏（关闭/最小化那条）配色改成跟当前主题一致。

        走的是 Windows 原生的 DWM 接口，只重着色、不动窗口边框，
        所以拖拽分屏、边缘缩放、任务栏按钮、系统阴影全都还是原生的。
        细节和踩坑记录见 app/winchrome.py。

        图标在 __init__ 里已经提前设好了，这里只管配色。
        """
        def run():
            try:
                # 深色主题要同时告诉 DWM「这是深色标题栏」，
                # 否则底色变深了、最小化/关闭那三个按钮图标还是黑的不看见
                dark = self.settings.get("主题", "浅色") == "深色"
                winchrome.apply_titlebar_theme(self.root, self.theme, dark)
            except Exception:
                pass
        if later:
            # 等窗口真正映射出来再设；只 after(0) 有时还是太早，所以再补一次
            self.root.after(0, run)
            self.root.after(120, run)
        else:
            run()

    @staticmethod
    def _dpi_scale(root: tk.Tk) -> float:
        """本机 DPI 缩放倍数（96 DPI = 1.0）。

        Tk 会按 DPI 把"磅"放大，但 geometry 给的是物理像素：
        高分屏上如果不乘这个系数，窗口就显得又小、字又挤（2026-10-08 实测本机 150%）。
        """
        try:
            ppi = float(root.winfo_fpixels("1i"))
            if ppi <= 0:
                return 1.0
            return max(1.0, min(3.0, ppi / 96.0))
        except Exception:
            return 1.0

    def _setup_window_size(self):
        """按本机 DPI 定窗口大小。

        界面里的字号由 Tk 按 DPI 自动放大，而 geometry 说的是物理像素；
        不乘缩放系数的话，高分屏上就会"字很大、窗口很小"，一屏看不了几行。
        """
        s = self._dpi_scale(self.root)
        w, h = int(1280 * s), int(820 * s)
        mw, mh = int(1100 * s), int(700 * s)
        try:
            sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
            # 别把屏幕占满，留出任务栏和边距；小屏上也保证能放下
            w, h = min(w, int(sw * 0.94)), min(h, int(sh * 0.88))
            mw, mh = min(mw, max(880, int(sw * 0.60))), min(mh, max(560, int(sh * 0.58)))
        except Exception:
            pass
        self.root.geometry(f"{max(w, mw)}x{max(h, mh)}")
        self.root.minsize(mw, mh)

    def _tk_paint(self, widget, **opts):
        """给普通 Tk 控件上主题色，并登记下来，切主题时一起刷新。

        opts 形如 background="panel", foreground="muted" —— 值一律是主题色名。
        """
        self._plain_widgets.append((widget, opts))
        self._paint_now(widget, opts)
        return widget

    def _paint_now(self, widget, opts: dict):
        t = self.theme
        conf = {}
        for opt, key in opts.items():
            if key in t:
                conf[opt] = t[key]
        if conf:
            try:
                widget.configure(**conf)
            except Exception:
                pass

    def _recolor_plain(self):
        """切主题后把登记过的普通控件刷成新配色。"""
        for widget, opts in getattr(self, "_plain_widgets", []):
            try:
                if widget.winfo_exists():
                    self._paint_now(widget, opts)
            except Exception:
                pass

    def _detect_office_async(self):
        try:
            note = converters.office_available()
        except Exception as exc:
            note = f"Office 能力检测失败：{exc}"
        self.q.put(("log", "转换能力：" + note))
        self.q.put(("status", "就绪"))

    # -------------------------------------------------------------- 样式
    def _init_style(self):
        t = self.theme
        self.root.configure(background=t["bg"])
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except Exception:
            pass
        # ---- 基础 ----
        style.configure(".", background=t["bg"], foreground=t["fg"],
                        fieldbackground=t["field"], font=(FONT_FAMILY, 9),
                        bordercolor=t["border"], lightcolor=t["panel"], darkcolor=t["panel"],
                        focusthickness=0, focuscolor=t["accent"])
        style.configure("TFrame", background=t["bg"])
        style.configure("TLabel", background=t["bg"], foreground=t["fg"])
        style.configure("Muted.TLabel", background=t["bg"], foreground=t["muted"])
        style.configure("Accent.TLabel", background=t["bg"], foreground=t["accent_text"])

        # ---- 按钮：普通按钮 + 强调色主按钮 ----
        # width=-1 很关键：clam 默认给 TButton 设了 -width -11（最少 11 字符宽），
        # 结果「清空」和「添加文件夹」一样宽，整排按钮像页签似的齐刷刷铺满一行。
        # 改成 -1 之后按钮才会按自己文字的长短收缩（2026-10-08 查出来的）。
        style.configure("TButton", background=t["panel"], foreground=t["fg"],
                        padding=(10, 5), bordercolor=t["border"], relief="flat",
                        width=-1)
        style.map("TButton",
                  background=[("active", t["hover"]), ("pressed", t["sel"])],
                  foreground=[("disabled", t["disabled"])],
                  bordercolor=[("active", t["accent"])])
        style.configure("Accent.TButton", background=t["accent"], foreground=t["accent_fg"],
                        padding=(16, 7), bordercolor=t["accent"], relief="flat",
                        font=(FONT_FAMILY, 9, "bold"))
        style.map("Accent.TButton",
                  background=[("active", t["accent"]), ("pressed", t["accent"]),
                              ("disabled", t["border"])],
                  foreground=[("active", t["accent_fg"]), ("disabled", t["muted"])])

        # ---- 工具栏按钮 ----
        # 平时完全融进工具条的底色（无边框、无底色），鼠标一上去才浮出来，
        # 于是一排按钮看着是"一组操作"，而不是一排凸起的小方块。
        style.configure("Bar.TButton", background=t["panel"], foreground=t["fg"],
                        padding=(10, 5), bordercolor=t["panel"], relief="flat",
                        width=-1, font=(FONT_FAMILY, 9))
        style.map("Bar.TButton",
                  background=[("disabled", t["panel"]),
                              ("pressed", t["sel"]),
                              ("active", t["hover"])],
                  foreground=[("disabled", t["disabled"]),
                              ("active", t["accent_text"])],
                  bordercolor=[("disabled", t["panel"]),
                               ("active", t["hover_border"]),
                               ("pressed", t["accent"])])
        # 主操作（「添加文件」）：整条工具栏只有它是实心强调色，一眼知道从哪儿开始
        style.configure("BarPrimary.TButton", background=t["accent"],
                        foreground=t["accent_fg"], padding=(13, 5),
                        bordercolor=t["accent"], relief="flat", width=-1,
                        font=(FONT_FAMILY, 9, "bold"))
        style.map("BarPrimary.TButton",
                  background=[("disabled", t["border"]),
                              ("pressed", t["accent"]),
                              ("active", t["accent"])],
                  foreground=[("disabled", t["disabled"]), ("active", t["accent_fg"])],
                  bordercolor=[("disabled", t["border"]), ("active", t["accent"])])
        # 删除类操作：平时和其他按钮一样，悬停 / 按下时才泛红，提醒"这个会删东西"
        style.configure("BarDanger.TButton", background=t["panel"], foreground=t["fg"],
                        padding=(10, 5), bordercolor=t["panel"], relief="flat",
                        width=-1, font=(FONT_FAMILY, 9))
        style.map("BarDanger.TButton",
                  background=[("disabled", t["panel"]),
                              ("pressed", t["danger_soft"]),
                              ("active", t["danger_soft"])],
                  foreground=[("disabled", t["disabled"]), ("active", t["danger"])],
                  bordercolor=[("disabled", t["panel"]),
                               ("active", t["danger_border"]),
                               ("pressed", t["danger"])])

        # ---- 复选 / 单选 ----
        # 勾选框自己画（clam 自带的选中态是"小方块里画个叉"，像关闭）：
        # 见 app/uistyle.py 顶部说明。样式名固定，切主题时只换里面的图标。
        install_check_style(self.root, style, t, font_size=9, font_family=FONT_FAMILY)
        style.configure("TCheckbutton", background=t["bg"], foreground=t["fg"], padding=(2, 2))
        style.map("TCheckbutton", background=[("active", t["bg"])],
                  indicatorcolor=[("selected", t["accent"]), ("!selected", t["field"])])
        style.configure("TRadiobutton", background=t["bg"], foreground=t["fg"])
        style.map("TRadiobutton", indicatorcolor=[("selected", t["accent"])])

        # ---- 分组（卡片） ----
        style.configure("TLabelframe", background=t["bg"], bordercolor=t["border"],
                        relief="solid", borderwidth=1)
        style.configure("TLabelframe.Label", background=t["bg"], foreground=t["accent_text"],
                        font=(FONT_FAMILY, 9, "bold"))

        # ---- 页签 ----
        style.configure("TNotebook", background=t["bg"], bordercolor=t["border"],
                        tabmargins=(2, 4, 2, 0))
        style.configure("TNotebook.Tab", background=t["head"], foreground=t["muted"],
                        padding=(14, 6), bordercolor=t["border"],
                        focuscolor=t["head"], lightcolor=t["head"], darkcolor=t["head"])
        style.map("TNotebook.Tab",
                  background=[("selected", t["panel"]), ("active", t["hover"])],
                  foreground=[("selected", t["accent_text"])])
        # 选中页签上那圈虚线焦点框点一下就一直在，看着像没画干净，去掉
        try:
            style.layout("TNotebook.Tab",
                         [e for e in style.layout("TNotebook.Tab")
                          if e[0] != "Notebook.focus"])
        except Exception:
            pass

        # ---- 文件列表 ----
        style.configure("Treeview", background=t["tree_bg"], foreground=t["fg"],
                        fieldbackground=t["tree_bg"], rowheight=28,
                        bordercolor=t["border"], borderwidth=1, relief="flat")
        style.configure("Treeview.Heading", background=t["head"], foreground=t["muted"],
                        bordercolor=t["border"], relief="flat", padding=(6, 5),
                        font=(FONT_FAMILY, 9, "bold"))
        style.map("Treeview",
                  background=[("selected", t["sel"])],
                  foreground=[("selected", t["fg"])])
        style.map("Treeview.Heading", background=[("active", t["sel"])])
        # 拖文件进来时临时套用的样式：底色和边框都亮起来，看着就知道"松手有效"
        style.configure("Drop.Treeview", background=t["sel"], foreground=t["fg"],
                        fieldbackground=t["sel"], rowheight=28,
                        bordercolor=t["accent"], borderwidth=2, relief="solid")

        # ---- 进度条 ----
        style.configure("TProgressbar", background=t["accent"], troughcolor=t["head"],
                        bordercolor=t["border"], thickness=8)

        # ---- 滚动条：跟着主题走，不然是系统灰、很跳 ----
        style.configure("TScrollbar", background=t["head"], troughcolor=t["bg"],
                        bordercolor=t["bg"], arrowcolor=t["muted"], relief="flat")
        style.map("TScrollbar", background=[("active", t["border"])])
        style.configure("Sash", sashthickness=6, gripcount=0)

        # ---- 输入控件 ----
        style.configure("TCombobox", fieldbackground=t["field"], foreground=t["fg"],
                        background=t["panel"], arrowcolor=t["fg"], selectbackground=t["field"],
                        selectforeground=t["fg"], bordercolor=t["border"])
        style.map("TCombobox",
                  fieldbackground=[("readonly", t["field"]), ("!disabled", t["field"])],
                  foreground=[("readonly", t["fg"]), ("!disabled", t["fg"])],
                  selectbackground=[("readonly", t["field"])],
                  selectforeground=[("readonly", t["fg"])],
                  background=[("readonly", t["panel"]), ("active", t["sel"])],
                  arrowcolor=[("!disabled", t["fg"])])
        style.configure("TSpinbox", fieldbackground=t["field"], foreground=t["fg"],
                        background=t["panel"], arrowcolor=t["fg"], insertcolor=t["fg"],
                        bordercolor=t["panel"], lightcolor=t["panel"], darkcolor=t["panel"])
        style.map("TSpinbox",
                  fieldbackground=[("!disabled", t["field"]), ("readonly", t["field"])],
                  foreground=[("!disabled", t["fg"]), ("readonly", t["fg"])],
                  arrowcolor=[("!disabled", t["fg"])])
        # 自定义样式名，确保输入区在各主题下都跟随配色
        style.configure("Dark.TSpinbox", fieldbackground=t["field"], foreground=t["fg"],
                        background=t["panel"], arrowcolor=t["fg"], insertcolor=t["fg"],
                        bordercolor=t["panel"], lightcolor=t["panel"], darkcolor=t["panel"])
        style.map("Dark.TSpinbox",
                  fieldbackground=[("!disabled", t["field"]), ("readonly", t["field"])],
                  foreground=[("!disabled", t["fg"]), ("readonly", t["fg"])],
                  arrowcolor=[("!disabled", t["fg"])])
        style.configure("TEntry", fieldbackground=t["field"], foreground=t["fg"])
        style.map("TEntry", fieldbackground=[("!disabled", t["field"])],
                  foreground=[("!disabled", t["fg"])])
        style.configure("TProgressbar", background=t["accent"])
        self.root.option_add("*TCombobox*Listbox.background", t["field"])
        self.root.option_add("*TCombobox*Listbox.foreground", t["fg"])
        self.root.option_add("*TCombobox*Listbox.selectBackground", t["sel"])
        self.root.option_add("*TCombobox*Listbox.selectForeground", t["fg"])
        self.root.option_add("*Font", (FONT_FAMILY, 9))
        self.root.option_add("*Text.background", t["log_bg"])
        self.root.option_add("*Text.foreground", t["fg"])
        self.root.option_add("*Entry.background", t["field"])
        self.root.option_add("*Entry.foreground", t["fg"])

    # -------------------------------------------------------------- 菜单
    def _menu_style(self) -> dict:
        """菜单配色。

        注意：这只对**下拉出来的部分**和右键菜单有效——它们是 Tk 自己画的窗口。
        窗口顶上那条菜单栏（文件/任务/编辑…）是 Windows 原生 HMENU，
        实测给它设 -background 一点用都没有，uxtheme 那几个未公开的深色模式
        导出也压不动它。所以深色主题下那条菜单栏仍然是系统浅色，
        这是 Windows + Tk 的硬限制，不是漏配。
        """
        t = self.theme
        return dict(background=t["panel"], foreground=t["fg"],
                    activebackground=t["accent"], activeforeground=t["accent_fg"],
                    disabledforeground=t["disabled"],
                    selectcolor=t["field"], relief="flat",
                    borderwidth=0, activeborderwidth=0)

    def _make_menu(self, parent) -> tk.Menu:
        m = tk.Menu(parent, tearoff=False, **self._menu_style())
        self._menus.append(m)
        return m

    def _recolor_menus(self) -> None:
        style = self._menu_style()
        for m in list(self._menus):
            try:
                m.configure(**style)
            except Exception:
                pass

    def _build_menu(self):
        m = self._make_menu(self.root)
        self.root.configure(menu=m)
        fmenu = self._make_menu(m)
        fmenu.add_command(label=tr("添加文件…"), command=self.add_files)
        fmenu.add_command(label=tr("添加文件夹…"), command=self.add_folder)
        fmenu.add_separator()
        fmenu.add_command(label=tr("保存任务列表…"), command=self.save_task)
        fmenu.add_command(label=tr("载入任务列表…"), command=self.load_task)
        fmenu.add_separator()
        fmenu.add_command(label=tr("打印历史…"),
                          command=lambda: HistoryDialog(
                              self.root, load_history(), self.theme,
                              on_reload=self._reload_history_batch))
        fmenu.add_command(label=tr("导出本次任务报告…"), command=self.export_report)
        fmenu.add_separator()
        fmenu.add_command(label=tr("退出"), command=self.on_close)
        m.add_cascade(label=tr("文件"), menu=fmenu)

        jmenu = self._make_menu(m)
        jmenu.add_command(label=tr("开始任务（F5）"), command=self.start_job)
        jmenu.add_command(label=tr("重跑未成功项"),
                          command=lambda: self.start_job(only_pending=True))
        jmenu.add_command(label=tr("暂停 / 继续（F9）"), command=self.toggle_pause)
        jmenu.add_separator()
        jmenu.add_command(label=tr("取消任务"), command=self.cancel_job)
        m.add_cascade(label=tr("任务"), menu=jmenu)
        # 记住"任务"菜单，供 _sync_menu_states() 置灰用（2026-10-11 审计 3-D）。
        # 菜单项一律**按标签**匹配（Tk 支持用 label 当 index），不用数字下标——
        # 以后在菜单里插一项，置灰逻辑不会跟着错位。
        self._menu_task = jmenu


        emenu = self._make_menu(m)
        emenu.add_command(label=tr("删除选中"), command=self.remove_selected)
        emenu.add_command(label=tr("清空列表"), command=self.clear_list)
        emenu.add_separator()
        emenu.add_command(label=tr("上移"), command=lambda: self.move(-1))
        emenu.add_command(label=tr("下移"), command=lambda: self.move(1))
        emenu.add_command(label=tr("按文件名排序"), command=lambda: self.sort_by(
            lambda i: natural_key(i.name), column="文件名"))
        emenu.add_command(label=tr("按类型排序"), command=lambda: self.sort_by(
            lambda i: (i.kind, natural_key(i.name)), column="类型"))
        emenu.add_command(label=tr("反转顺序"), command=lambda: self.sort_by(None, reverse=True))
        emenu.add_separator()
        self.reverse_var = tk.BooleanVar(value=bool(self.settings.get("反向顺序", False)))
        emenu.add_checkbutton(label=tr("打印时反向顺序（从最后一个文件开始）"),
                              variable=self.reverse_var,
                              command=lambda: self._set("反向顺序", bool(self.reverse_var.get())))
        m.add_cascade(label=tr("编辑"), menu=emenu)

        scene_menu = self._make_menu(m)
        for name in SCENE_PRESETS:
            scene_menu.add_command(
                label=tf("套用「{name}」", name=tr(name)),
                command=lambda n=name: (self.scene_var.set(tr(n)), self.apply_selected_scene()))
        scene_menu.add_separator()
        scene_menu.add_command(label=tr("把当前设置存为场景…"), command=self.save_current_as_scene)
        scene_menu.add_command(label=tr("删除自定义场景…"), command=self.delete_custom_scene)
        scene_menu.add_separator()
        # 导出/导入 = 把场景真正「共享给同事」（README 一直这么写，这里才落地）
        scene_menu.add_command(label=tr("导出场景给同事…"), command=self.export_scenes)
        scene_menu.add_command(label=tr("从文件导入场景…"), command=self.import_scenes)
        m.add_cascade(label=tr("常用场景"), menu=scene_menu)

        vmenu = self._make_menu(m)
        vmenu.add_command(label=tr("切换深色 / 浅色"), command=self.toggle_theme)
        self.lang_menu_label = tr("🌐  Language: 中文 / English")
        vmenu.add_command(label=self.lang_menu_label, command=self.toggle_language)
        vmenu.add_command(label=tr("预览选中文件"), command=self.preview_selected)
        vmenu.add_command(label=tr("显示 / 隐藏日志"), command=self.toggle_log)
        m.add_cascade(label=tr("视图"), menu=vmenu)

        smenu = self._make_menu(m)
        smenu.add_command(label=tr("打开数据目录"), command=lambda: self._open_path(str(DATA_DIR)))
        smenu.add_command(label=tr("设置默认输出目录…"), command=self.choose_out_dir)
        smenu.add_command(label=tr("打印机属性…"), command=self.open_printer_props)
        smenu.add_command(label=tr("打印测试页"), command=self.print_test)
        smenu.add_command(label=tr("打印队列…"), command=self.open_print_queue)
        smenu.add_separator()
        smenu.add_command(label=tr("添加资源管理器右键菜单"), command=self.install_shell_menu)
        smenu.add_command(label=tr("移除资源管理器右键菜单"), command=self.remove_shell_menu)
        smenu.add_separator()
        smenu.add_command(label=tr("恢复默认设置"), command=self.reset_settings)
        m.add_cascade(label=tr("设置"), menu=smenu)

        hmenu = self._make_menu(m)
        hmenu.add_command(label=tr("使用说明"), command=lambda: HelpDialog(self.root))
        # 打印不出来时的一键只读体检：报告可整段复制，用户报障直接发这段
        # （逻辑在 app/envcheck.py，绝不真打印、绝不改默认打印机）。
        hmenu.add_command(label=tr("打印环境自检…"), command=self.open_env_check)
        # 第三方许可证全文的查看入口（AGPL/GPL 合规：点组件即可看全文）。
        # 名字要和窗口标题、README、使用说明里写的一致，否则用户照文档找不到。
        hmenu.add_command(label=tr("开源协议与第三方许可"),
                          command=lambda: NoticesDialog(self.root))
        hmenu.add_separator()
        hmenu.add_command(label=tr("关于"), command=lambda: AboutDialog(self.root, APP_VERSION, self.theme))
        m.add_cascade(label=tr("帮助"), menu=hmenu)

    # -------------------------------------------------------------- 顶部标题栏
    def _build_header(self):
        """顶部品牌条：让界面第一眼看上去是"成品软件"而不是脚本工具。"""
        t = self.theme
        self.header = self._tk_paint(
            tk.Frame(self.root, background=t["title_bg"], height=56),
            background="title_bg")
        self.header.pack(fill="x", side="top")
        self.header.pack_propagate(False)

        self.header_title = self._tk_paint(
            tk.Label(self.header, text=f"  {APP_NAME}", background=t["title_bg"],
                     foreground=t["title_fg"], font=(FONT_FAMILY, 14, "bold"), anchor="w"),
            background="title_bg", foreground="title_fg")
        self.header_title.pack(side="left", padx=(10, 0))
        self.header_sub = self._tk_paint(
            tk.Label(self.header,
                     text=f"v{APP_VERSION}   {tr(APP_TAGLINE)}",
                     background=t["title_bg"], foreground=self._dim(t["title_fg"]),
                     font=(FONT_FAMILY, 9), anchor="w"),
            background="title_bg")
        self.header_sub.configure(foreground=self._dim(t["title_fg"]))
        self.header_sub.pack(side="left", padx=(12, 0))
        host = os.environ.get("COMPUTERNAME", "")
        self.header_host = self._tk_paint(
            tk.Label(self.header, background=t["title_bg"],
                     foreground=self._dim(t["title_fg"]),
                     text=(tr("拖入文件即可添加　·　双击一行可单独设参数")
                           + ((tr("　·　本机：") + host) if host else "")),
                     font=(FONT_FAMILY, 9), anchor="e"),
            background="title_bg")
        self.header_host.configure(foreground=self._dim(t["title_fg"]))
        self.header_host.pack(side="right", padx=14)

    @staticmethod
    def _dim(color: str, factor: float = 0.78) -> str:
        """把标题栏副文字调暗一点，形成层次。"""
        try:
            c = color.lstrip("#")
            r, g, b = (int(c[i:i + 2], 16) for i in (0, 2, 4))
            if r + g + b < 3 * 140:      # 深色底 -> 提亮
                r = min(255, int(r + (255 - r) * 0.35))
                g = min(255, int(g + (255 - g) * 0.35))
                b = min(255, int(b + (255 - b) * 0.35))
            else:                         # 浅色底 -> 压暗
                r, g, b = int(r * factor), int(g * factor), int(b * factor)
            return f"#{r:02x}{g:02x}{b:02x}"
        except Exception:
            return color

    def _recolor_header(self):
        t = self.theme
        try:
            self.header.configure(background=t["title_bg"])
            self.header_title.configure(background=t["title_bg"], foreground=t["title_fg"])
            self.header_sub.configure(background=t["title_bg"],
                                      foreground=self._dim(t["title_fg"]))
            self.header_host.configure(background=t["title_bg"],
                                       foreground=self._dim(t["title_fg"]))
        except Exception:
            pass

    # -------------------------------------------------------------- 工具栏
    def _build_toolbar(self):
        """顶部工具条。

        设计上就三条规矩：
          1. 按"干什么"分组，组之间用细竖线隔开 —— 不用一排等宽的方块，
             那看着像页签，看不出哪几个是一伙的；
          2. 每个按钮都是「图标 + 文字」，配上悬停中文说明，办公室同事不用猜；
          3. 只有「添加文件」用实心强调色（主操作），删除类平时不扎眼、
             鼠标一上去才泛红，避免误点。
        """
        t = self.theme
        bar = tk.Frame(self.root, background=t["panel"], highlightthickness=1,
                       highlightbackground=t["border"], highlightcolor=t["border"], bd=0)
        self._tk_paint(bar, background="panel",
                       highlightbackground="border", highlightcolor="border")
        self.toolbar = bar
        bar.pack(fill="x", padx=6, pady=(6, 5))

        # (图标, 文字, 命令, 样式, 悬停说明, 需要什么才能点)
        groups = [
            [("＋", "添加文件", self.add_files, "BarPrimary.TButton",
              "添加要打印的文件\n（也可以直接把文件 / 文件夹拖进窗口，拖哪儿都行）", None),
             ("📁", "添加文件夹", self.add_folder, "Bar.TButton",
              "导入整个文件夹，可以选择含不含子文件夹，还能按文件类型筛选", None)],
            [("↑", "上移", lambda: self.move(-1), "Bar.TButton",
              "把选中的文件往上挪一行 —— 列表顺序就是打印顺序", "sel"),
             ("↓", "下移", lambda: self.move(1), "Bar.TButton",
              "把选中的文件往下挪一行", "sel")],
            [("⚙", "文件参数", self.edit_file_settings, "Bar.TButton",
              "只给选中的这一个文件单独设参数（在列表里双击该行也一样）", "sel"),
             ("🔍", "预览", self.preview_selected, "Bar.TButton",
              "先转成 PDF 看一眼效果，确认没问题再打印", "sel")],
            [("✕", "删除", self.remove_selected, "BarDanger.TButton",
              "把选中的文件从列表里移除（按 Delete 键同样可以）", "sel"),
             ("🗑", "清空", self.clear_list, "BarDanger.TButton",
              "把整个列表清空（会先问一次，确认了才清）", "items")],
        ]
        for gi, group in enumerate(groups):
            if gi:
                self._toolbar_sep(bar)
            for icon, text, cmd, style, tip, need in group:
                btn = ttk.Button(bar, text=f"{icon}  {tr(text)}", command=cmd, style=style)
                btn.pack(side="left", padx=1, pady=4)
                ToolTip(btn, tr(tip))
                self._tb_lock_when_running.append(btn)   # 任务运行中全部锁住
                if need == "sel":
                    self._tb_need_sel.append(btn)
                elif need == "items":
                    self._tb_need_items.append(btn)

        # ---- 右侧：只放"看"的操作，和左边"改列表"的动作分开，省得手滑 ----
        # pack 的 side="right" 是"越先放越靠右"，所以这里的顺序是倒着写的：
        #   先放主题 -> 再放日志 -> 分隔线 -> 最左边才是筛选框
        self.btn_lang = ttk.Button(bar, text="🌐  EN" if current_language() == "中文" else "🌐  中",
                                   width=6, style="Bar.TButton", command=self.toggle_language)
        self.btn_lang.pack(side="right", padx=(1, 2), pady=4)
        ToolTip(self.btn_lang, tr("中文 / English 界面切换，立即生效"))
        self.btn_theme = ttk.Button(bar, text=self._theme_button_text(), width=8,
                                    style="Bar.TButton", command=self.toggle_theme)
        self.btn_theme.pack(side="right", padx=(1, 3), pady=4)
        ToolTip(self.btn_theme, tr("浅色 / 深色主题来回切，马上生效"))
        self.btn_log = ttk.Button(bar, text="☰  " + tr("隐藏日志"), width=9, style="Bar.TButton",
                                  command=self.toggle_log)
        self.btn_log.pack(side="right", padx=1, pady=4)
        ToolTip(self.btn_log, tr("显示 / 隐藏下面的运行日志（日志里记着每个文件转换和打印的结果）"))
        self._toolbar_sep(bar, side="right")

        # 文件筛选：一次打几十上百个文件时，靠它把要找的那几个挑出来。
        # 只影响"看得见哪几行"，不动列表本身，也不动打印顺序。
        self.filter_var = tk.StringVar(value="")
        fbox = self._tk_paint(
            tk.Frame(bar, background=t["panel"], highlightthickness=1,
                     highlightbackground=t["border"], highlightcolor=t["border"], bd=0),
            background="panel", highlightbackground="border", highlightcolor="border")
        fbox.pack(side="right", padx=(1, 3), pady=4)
        self._tk_paint(
            tk.Label(fbox, text=tr("筛选"), background=t["panel"], foreground=t["muted"],
                     font=(FONT_FAMILY, 9)),
            background="panel", foreground="muted").pack(side="left", padx=(8, 3))
        self.filter_entry = ttk.Entry(fbox, textvariable=self.filter_var, width=16)
        self.filter_entry.pack(side="left", pady=3)
        self.filter_entry.bind("<KeyRelease>", lambda e: self.apply_filter())
        self.filter_entry.bind("<Escape>", lambda e: (self.clear_filter(), "break")[1])
        ToolTip(self.filter_entry,
                tr("输入关键字就只看名字里含这几个字的文件\n"
                   "（只影响显示，不影响打印顺序；按 Esc 清空）"))
        self.btn_filter_clear = ttk.Button(fbox, text="✕", width=2, style="Bar.TButton",
                                           command=self.clear_filter, state="disabled")
        self.btn_filter_clear.pack(side="left", padx=(0, 3), pady=1)
        ToolTip(self.btn_filter_clear, tr("清掉筛选关键字，显示全部文件"))

    def _toolbar_sep(self, parent, side: str = "left"):
        """工具条里分组用的细竖线。"""
        sep = tk.Frame(parent, width=1, background=self.theme["border"])
        self._tk_paint(sep, background="border")
        sep.pack(side=side, fill="y", padx=7, pady=7)
        return sep

    def _theme_button_text(self) -> str:
        """主题按钮的文字跟着当前主题走，点之前就知道会切到哪套。"""
        if self.settings.get("主题", "浅色") == "浅色":
            return "☾  " + tr("深色")
        return "☀  " + tr("浅色")

    def _sync_toolbar_state(self):
        """工具栏按钮跟着列表状态亮 / 灰。

        「删除 / 上移 / 预览」这些没有选中文件时点不动是应该的，
        与其点了弹一个"请先选中文件"，不如直接把按钮灰掉，一眼就知道现在能不能点。
        """
        try:
            has_sel = bool(self.tree.selection())
        except Exception:
            has_sel = False
        has_items = bool(self.items)
        # 任务运行中：列表与参数的改动一律锁住（引擎跑的是开始那一刻的参数快照，
        # 允许中途改只会让人以为改动生效了）
        running = bool(getattr(self, "running", False))
        for btn in getattr(self, "_tb_lock_when_running", []):
            if running:
                with contextlib.suppress(Exception):
                    btn.configure(state="disabled")
        for btn in getattr(self, "_tb_need_sel", []):
            if running:
                continue
            try:
                btn.configure(state="normal" if has_sel else "disabled")
            except Exception:
                pass
        for btn in getattr(self, "_tb_need_items", []):
            if running:
                continue
            try:
                btn.configure(state="normal" if has_items else "disabled")
            except Exception:
                pass

    # -------------------------------------------------------------- 主体
    def _build_body(self):
        paned = ttk.PanedWindow(self.root, orient="horizontal")
        self.paned = paned
        paned.pack(fill="both", expand=True, padx=6, pady=2)

        left = ttk.Frame(paned, width=690)
        self.left = left
        # 固定左栏请求宽度：列比较多，让它自己按内容收缩会把后面的列挤出屏幕
        left.pack_propagate(False)
        paned.add(left, weight=5)
        cols = ("序号", "文件名", "类型", "大小", "页数", "页面尺寸", "状态", "参数", "路径")
        show_cols = cols[:-1]
        self.tree = ttk.Treeview(left, columns=cols, show="headings",
                                 displaycolumns=show_cols, selectmode="extended")
        # 默认列宽：文件名给得宽一点，长文件名一眼能看全
        # 「只有最后一列负责吃掉剩余空间」——千万不能让「文件名」当伸缩列：
        # 那样用户拖它的分隔线时，ttk 会立刻把宽度还原去填满空白，
        # 表现就是"这根线怎么拖都不动"（2026-10-08 用户报的 bug）。
        saved = self.settings.get("列表列宽", {}) or {}
        if not isinstance(saved, dict):
            saved = {}
        for c in show_cols:
            # 点列头即可排序（再点一次反向）
            self.tree.heading(c, text=tr(c), command=lambda col=c: self.sort_by_column(col))
            # 伸缩列（「参数」）的宽度永远是"剩下的那些"，不读也不记：
            # 记下来的值只反映当时那个窗口有多宽，换个窗口就完全不对（实测用户设置里
            # 存着 参数=508，正是文件列表被挤得显示不全的来源之一）。
            w = DEFAULT_WIDTHS[c]
            if c != STRETCH_COL:
                try:
                    w = int(saved.get(c, DEFAULT_WIDTHS[c]))
                except Exception:
                    w = DEFAULT_WIDTHS[c]
            self.tree.column(c, width=w, anchor="w",
                             minwidth=MIN_WIDTHS[c],
                             stretch=(c == STRETCH_COL))
        self.tree.column("路径", width=0, stretch=False)
        self._col_widths = {c: int(self.tree.column(c, "width")) for c in show_cols}
        # 拖完列宽就记下来，下次打开还是这个样子
        self._press_region = ""
        self.tree.bind("<ButtonPress-1>", self._on_tree_press, add="+")
        self.tree.bind("<ButtonRelease-1>", self._remember_column_widths)
        # 自适应列宽要用到的状态（字体、量过的文字宽度、是否人工调过、待执行的适配）
        self._tree_font = None
        self._tree_head_font = None
        self._text_w_cache: dict = {}
        self._cols_tuned = False        # 本次运行里用户手工拖过列宽
        self._fit_job = None
        self._last_tree_w = 0
        self.sort_column: str = ""
        self.sort_desc: bool = False
        self.hsb = ttk.Scrollbar(left, orient="horizontal", command=self.tree.xview)
        self.tree.configure(xscrollcommand=self._on_xscroll)
        self.vsb = ttk.Scrollbar(left, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=self._on_yscroll)
        self.vsb.pack(side="right", fill="y")
        self.tree.pack(fill="both", expand=True)
        self._hsb_shown = False
        self._vsb_shown = True
        self.tree.bind("<Configure>", self._on_tree_configure)
        # 双击表头分隔线 = 只把这一列调到刚放得下内容（Excel / 资源管理器的手感）
        self.tree.bind("<Double-Button-1>", self._on_tree_double, add="+")
        self.tree.bind("<Double-1>", lambda e: self.edit_file_settings())
        self.tree.bind("<Button-3>", self._popup_menu)
        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        # 列表里的常用键盘操作：删掉选中、直接开始
        self.tree.bind("<Delete>", lambda e: (self.remove_selected(), "break")[1])
        self.root.bind("<F5>", lambda e: self.start_job())
        # Esc = 取消正在跑的任务（2026-10-11 审计 3-D 键盘可达性）。
        # 约定俗成：跑长任务时按 Esc 能停下来 —— 原来只能去点「取消」按钮，
        # 纯键盘操作的用户够不着。没有任务在跑时是空操作，不会误触。
        # 注意：过滤框自己的 Esc（清空过滤）是**控件级**绑定且返回 "break"，
        # Tk 里控件级先于窗口级触发，所以不会互相打架（已在自测里断言）。
        self.root.bind("<Escape>", self._on_escape)

        # 打开就先把列宽按内容与窗口宽度摆一次（窗口还没布局好会自动等一轮）
        self._schedule_autofit(60)

        right = ttk.Frame(paned, width=430)
        self.right = right
        paned.add(right, weight=3)
        # 常用场景一键套用（放在参数面板最上方，一眼就能看到）
        scene_bar = ttk.Frame(right)
        scene_bar.pack(fill="x", pady=(0, 4))
        ttk.Label(scene_bar, text=tr("常用场景")).pack(side="left")
        self.scene_var = tk.StringVar()
        self.scene_combo = ttk.Combobox(scene_bar, textvariable=self.scene_var, width=22, state="readonly")
        self.scene_combo.pack(side="left", padx=4)
        ToolTip(self.scene_combo,
                tr("选一个常见办公场景（如「试卷 / 讲义 2 合 1 双面」），\n"
                   "下面的参数会自动配好，直接点右下角「开始任务」即可"))
        ttk.Button(scene_bar, text=tr("套用"), width=6, command=self.apply_selected_scene).pack(side="left", padx=2)
        ttk.Button(scene_bar, text=tr("存为场景"), width=9,
                   command=self.save_current_as_scene).pack(side="left", padx=2)
        self.refresh_scenes()

        self.nb = ttk.Notebook(right)
        self.nb.pack(fill="both", expand=True)
        self.vars: dict[str, tk.Variable] = {}
        # 每个设置项对应的控件（用于"按输出方式置灰不生效项"，2026-10-11 审计 S4-A）
        self._widgets: dict = {}
        self._tab_canvases: list[tk.Canvas] = []
        self._tab_basic()
        self._tab_layout()
        self._tab_watermark()
        self._tab_output()
        self._tab_selected()
        # 所有页签建完后同步一次"哪些项在只输出 PDF 时不生效"（2026-10-11 审计 S4-A）。
        # 放在这里是因为「单双面」「逐份方式」在后面的页签里才创建。
        try:
            self._sync_mode_widgets()
        except Exception:                                             # noqa: BLE001
            pass

    def _row(self, parent, r: int, label: str):
        ttk.Label(parent, text=label).grid(row=r, column=0, sticky="w", padx=8, pady=4)

    # -------------------------------------------------------------- 可滚动页签
    def _scroll_tab(self, title: str):
        """参数页签放进可滚动区域：小屏幕上也能看到全部参数。

        2026-11-17 修「能滑出一片空白」：
          · scrollregion 顶部恒为 0、高度至少等于画布高度 —— 内容永远贴着
            页签顶部，既不会滚出上方空白，也不会滚出下方空白；
          · 内容放得下就收起滚动条，并把视图夹回顶部；
          · 任何时刻 canvasy(0) 都不允许为负（负值 = 内容被顶到下面、
            上方露出一大片空白）；
          · 滚轮只在指针确实落在本页签里、且真的有内容被遮住时才生效。
        """
        outer = ttk.Frame(self.nb)
        self.nb.add(outer, text=title)
        canvas = tk.Canvas(outer, highlightthickness=0, bd=0,
                           background=self.theme["bg"])
        vsb = ttk.Scrollbar(outer, orient="vertical", command=canvas.yview)
        inner = ttk.Frame(canvas, padding=8)
        win = canvas.create_window((0, 0), window=inner, anchor="nw")
        canvas.configure(yscrollcommand=vsb.set)
        # 用 grid 而不是 pack：滚动条要能按内容高度显示/收起，
        # grid_remove() / grid() 会记住位置，不会打乱画布的布局顺序。
        outer.columnconfigure(0, weight=1)
        outer.rowconfigure(0, weight=1)
        canvas.grid(row=0, column=0, sticky="nsew")
        vsb.grid(row=0, column=1, sticky="ns")
        vsb.grid_remove()

        _busy = {"v": False}

        def _sync_region(event=None):
            # itemconfigure 会让 inner 再收到一次 <Configure>，这里挡住重入，
            # 顺带避免「显示/收起滚动条 → 画布变宽 → 又要重算」来回抖。
            if _busy["v"]:
                return
            _busy["v"] = True
            try:
                w = max(1, canvas.winfo_width())
                h = max(1, canvas.winfo_height())
                if w > 1:
                    canvas.itemconfigure(win, width=w)
                ih = max(1, inner.winfo_reqheight())
                total = max(ih, h)
                canvas.configure(scrollregion=(0, 0, w, total))
                need_scroll = ih > h + 1
                if need_scroll and not vsb.winfo_manager():
                    vsb.grid()
                elif not need_scroll and vsb.winfo_manager():
                    vsb.grid_remove()
                # 窗口拉高 / 内容变矮之后，旧的滚动位置可能已经失效：
                # Tk 会把内容顶到下面，上方就露出一片空白。夹回合法范围。
                top = canvas.canvasy(0)
                if top < 0 or not need_scroll:
                    canvas.yview_moveto(0.0)
                elif top > ih - h:
                    canvas.yview_moveto((ih - h) / total)
            finally:
                _busy["v"] = False

        def _in_this_tab(event) -> bool:
            """bind_all 收到的是全程序的滚轮事件，先确认指针真在这个页签里。

            优先看事件自带的 widget：Tk 的 bind_all 会保留"指针底下那个控件"，
            它不受窗口位置、多显示器、测试里 event_generate 的 root 坐标影响。
            拿不到 widget 时才退回按屏幕坐标查（event.x_root/y_root 在合成事件里
            常常是 -1，winfo_containing 会返回 None，以前就因此偶发假失败）。
            """
            w = getattr(event, "widget", None)
            while w is not None:
                if w is inner or w is canvas:
                    return True
                w = getattr(w, "master", None)
            try:
                w = self.root.winfo_containing(
                    getattr(event, "x_root", -9999),
                    getattr(event, "y_root", -9999))
            except Exception:
                return False
            while w is not None:
                if w is inner or w is canvas:
                    return True
                w = getattr(w, "master", None)
            return False

        def _wheel(event):
            # 内容放得下时不做无谓滚动；别的区域（文件列表、日志）滚滚轮时
            # 也不能把设置页签悄悄滚走。
            if not vsb.winfo_manager() or not _in_this_tab(event):
                return
            canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")

        inner.bind("<Configure>", _sync_region)
        canvas.bind("<Configure>", _sync_region)

        # 滚轮用 bind_all 是因为鼠标常常停在里面的输入框上（Tk 的滚轮事件
        # 只发给指针底下那个控件，不冒泡给父容器）。但离开时不能直接
        # unbind_all —— 那会把这**整个程序**的滚轮绑定一起清掉（别的页签、
        # 日志框都会跟着失灵）。这里记下进来之前的绑定，离开时还原回去。
        _prev_wheel = {"script": None}

        def _enter(event=None):
            try:
                _prev_wheel["script"] = canvas.bind_all("<MouseWheel>")
            except Exception:
                _prev_wheel["script"] = None
            canvas.bind_all("<MouseWheel>", _wheel)

        def _leave(event=None):
            if _prev_wheel["script"]:
                canvas.bind_all("<MouseWheel>", _prev_wheel["script"])
            else:
                with contextlib.suppress(Exception):
                    canvas.unbind_all("<MouseWheel>")

        canvas.bind("<Enter>", _enter)
        canvas.bind("<Leave>", _leave)
        self._tab_canvases.append(canvas)
        return inner

    def _combo(self, parent, r: int, label: str, key: str, values, width=20,
               readonly=True, tip: str = ""):
        self._row(parent, r, label)
        values = [str(x) for x in values]
        # 显示值走 tr()，内部仍是中文原值：设置文件、引擎、命令行都不受语言影响。
        shown = [tr(x) for x in values]
        rev = {tr(x): x for x in values}
        cur = str(self.settings.get(key, ""))
        v = tk.StringVar(value=rev.get(cur, tr(cur)))
        cb = ttk.Combobox(parent, textvariable=v, values=shown, width=width,
                          state="readonly" if readonly else "normal")
        cb.grid(row=r, column=1, sticky="w", padx=8, pady=4)
        cb.bind("<<ComboboxSelected>>",
                lambda e, k=key, var=v, m=rev: self._set(k, m.get(var.get(), var.get())))
        self.vars[key] = v
        self._widgets[key] = cb          # 记下控件，供「置灰不生效项」用（审计 S4-A）
        # 记住反查表：_reload_setting_widgets 载入设置后要把显示值翻回译文
        if not hasattr(self, "_combo_reverse"):
            self._combo_reverse = {}
        self._combo_reverse[key] = rev
        if tip:
            ToolTip(cb, tip)
        return cb

    def _spin(self, parent, r: int, label: str, key: str, minv=0, maxv=9999, width=8,
              is_float=False, tip: str = ""):
        self._row(parent, r, label)
        v = tk.StringVar(value=str(self.settings.get(key, "")))
        sp = ttk.Spinbox(parent, from_=minv, to=maxv, textvariable=v, width=width,
                         style="Dark.TSpinbox")
        sp.grid(row=r, column=1, sticky="w", padx=8, pady=4)
        # 失焦/回车时走 _spin_commit：夹取范围 + **回填真实值**。
        # 2026-10-11 审计（A7 第 2、3 条）：`to=` 只管箭头点击（键入 999999 会原样生效），
        # 而且解析失败被 `_set` 静默 `pass` —— 控件里显示 "1,5"、设置里其实还是 5.0。
        sp.bind("<FocusOut>", lambda e, k=key, var=v: self._spin_commit(
            k, var, is_float, minv, maxv))
        sp.bind("<Return>", lambda e, k=key, var=v: self._spin_commit(
            k, var, is_float, minv, maxv))
        self._widgets[key] = sp          # 记下控件（审计 S4-A / A7）
        self.vars[key] = v
        # 记下每项的允许范围：_spin_commit 要按它夹取，自测也要能用（2026-10-11 审计 A7）。
        ranges = getattr(self, "_spin_ranges", None)
        if ranges is None:
            ranges = self._spin_ranges = {}
        ranges[key] = (minv, maxv)
        if tip:
            ToolTip(sp, tip)
        return sp

    def _entry(self, parent, r: int, label: str, key: str, width=22, tip: str = ""):
        self._row(parent, r, label)
        v = tk.StringVar(value=str(self.settings.get(key, "")))
        e = ttk.Entry(parent, textvariable=v, width=width)
        e.grid(row=r, column=1, sticky="w", padx=8, pady=4)
        e.bind("<FocusOut>", lambda ev, k=key, var=v: self._set(k, var.get()))
        # 回车也要落盘：Spinbox 一直是这么做的，Entry 以前只有 FocusOut，
        # 于是"改完直接按回车"看起来没反应（其实要再点别处才生效）。
        e.bind("<Return>", lambda ev, k=key, var=v: (self._set(k, var.get()), "break")[1])
        self.vars[key] = v
        if tip:
            ToolTip(e, tip)
        return e

    def _check(self, parent, r: int, label: str, key: str, column=1, tip: str = ""):
        v = tk.BooleanVar(value=bool(self.settings.get(key, False)))
        cb = ttk.Checkbutton(parent, text=label, variable=v, style=CHECK_STYLE,
                             command=lambda k=key, var=v: self._set(k, bool(var.get())))
        cb.grid(row=r, column=column, sticky="w", padx=8, pady=4)
        self.vars[key] = v
        # 与 _combo / _spin 一致：记下控件，供「当前输出方式下不生效就置灰」用
        self._widgets[key] = cb
        if tip:
            ToolTip(cb, tip)
        return cb

    def _spin_commit(self, key: str, var, is_float: bool, minv, maxv) -> None:
        """把 Spinbox 里的输入夹进 [minv, maxv] 并**回填真实值**（失焦/回车时）。

        2026-10-11 审计（A7 第 2、3 条）：
          · `to=` 只管箭头点击，直接键入 `999999` / `-5` / `0` 会原样写进设置，
            再原样落到引擎（份数 999999＝白打几十万页；灰度 DPI 9999＝吃光内存）；
          · 解析失败时 `_set` 是 `except: pass`，于是"控件显示 1,5、实际仍是 5.0"
            且没有任何提示 —— 用逗号小数点的用户会以为设了 1.5mm。
        这里统一处理：能解析就夹取并回填，不能解析就回填原值并说清楚原因。
        """
        raw = (var.get() or "").strip()
        real = self.settings.get(key)
        try:
            num = float(raw.replace("，", ".").replace(",", ".")) if raw else float(real)
        except Exception:                                         # noqa: BLE001
            self._input_rejected(key, f"「{raw}」不是有效数字（小数请用半角句号，如 1.5）",
                                 real, var)
            return
        try:
            lo, hi = float(minv), float(maxv)
        except Exception:                                         # noqa: BLE001
            lo, hi = float("-inf"), float("inf")
        if num < lo or num > hi:
            fixed = max(lo, min(hi, num))
            self._input_rejected(key, f"{num:g} 超出允许范围 {minv:g}~{maxv:g}，已按 {fixed:g} 处理",
                                 fixed, var)
            num = fixed
        if not is_float and not isinstance(real, float) and abs(num - round(num)) > 1e-9:
            self._input_rejected(key, f"「{raw}」不是整数，本项只能填整数", real, var)
            return
        new = float(num) if (is_float or isinstance(real, float)) else int(round(num))
        self._set(key, new, is_float)
        var.set(str(new))

    # 只对"真的打印"才有意义的设置项（审计 S4-A）：
    # 只输出 PDF 时它们不影响任何结果，界面上却照样能点能改 ——
    # 用户以为设了双面/换了纸盒，实际输出的是 PDF，等于白设。
    _PRINT_ONLY_KEYS = ("打印机", "纸张来源", "单双面", "逐份方式")
    _PRINTING_MODES = ("发送到打印机", "合并为一个 PDF 并打印")
    # 这几种输出方式必须先把「合并输出文件」的文件名定下来
    _MERGE_FILE_MODES = ("合并打印到同一个 PDF 文件", "合并为一个 PDF 并打印",
                         "每个文件夹合并成一个 PDF")

    def _sync_mode_widgets(self) -> None:
        """按「输出方式」置灰只对打印生效的参数，并在日志里说明一次。"""
        mode = ""
        try:
            v = self.vars.get("输出模式")
            mode = str(v.get()) if v is not None else ""
            rev = getattr(self, "_combo_reverse", {}).get("输出模式", {})
            mode = rev.get(mode, mode)
        except Exception:                                             # noqa: BLE001
            mode = ""
        printing = mode in self._PRINTING_MODES
        for key in self._PRINT_ONLY_KEYS:
            w = self._widgets.get(key)
            if w is None:
                continue
            try:
                if key in ("打印机", "纸张来源", "单双面", "逐份方式"):
                    w.configure(state="readonly" if printing else "disabled")
                else:
                    w.configure(state="normal" if printing else "disabled")
            except Exception:                                         # noqa: BLE001
                pass
        # 「合并成一个文件输出」只在「发送到打印机」下有意义：其余三种输出方式
        # 本来就是"每个文件一个"或"合并成一个"，勾它没有区别 —— 与其让人勾了
        # 以为生效，不如直接置灰（2026-10-11）。
        w = self._widgets.get("合并成一个文件输出")
        if w is not None:
            with contextlib.suppress(Exception):
                w.configure(state="normal" if mode == "发送到打印机" else "disabled")
        # 「合并输出到输入目录」只在真会合成一个文件时才生效；「发送到打印机」
        # 勾了上面的「合并成一个文件输出」之后也算合并方式。
        merge_mode = mode in self._MERGE_FILE_MODES
        if not merge_mode and mode == "发送到打印机":
            with contextlib.suppress(Exception):
                _v = self.vars.get("合并成一个文件输出")
                merge_mode = bool(_v.get()) if _v is not None else False
        w2 = self._widgets.get("合并输出到输入目录")
        if w2 is not None:
            with contextlib.suppress(Exception):
                w2.configure(state="normal" if merge_mode else "disabled")
        if not printing and mode:
            with contextlib.suppress(Exception):
                # 只在界面上留一行常驻提示（用户不看日志）：
                self.status_var.set(f"只生成 PDF、不打印（{mode}）—— 要打印请把「输出方式」"
                                    f"改成「发送到打印机」")
            self.log(f"当前是「{mode}」—— 只产出 PDF、不打印，"
                     f"所以「打印机」「纸张来源（纸盒）」「单面/双面」这些设置本就不生效"
                     f"（已置灰）；「打印份数」仍然生效，份数会直接写进 PDF 里。")

    def _input_rejected(self, key: str, why: str, value, var, keep: bool = False) -> None:
        """输入没被采纳时：控件回填真实值 + 在日志里说明白（不再静默）。"""
        try:
            var.set(str(value))
        except Exception:                                         # noqa: BLE001
            pass
        try:
            self.log(tf("输入未生效：{key} —— {why}；当前值仍是 {value}",
                        key=key, why=why, value=value))
        except Exception:                                         # noqa: BLE001
            pass
        if keep:
            self._set(key, value)

    def _set(self, key: str, value, is_float=False):
        cur = self.settings.get(key)
        if isinstance(cur, bool):
            self.settings.set(key, bool(value))
        elif isinstance(cur, int) and not isinstance(cur, bool):
            try:
                self.settings.set(key, int(float(value)))
            except Exception:
                pass
        elif isinstance(cur, float) or is_float:
            try:
                self.settings.set(key, float(value))
            except Exception:
                pass
        else:
            self.settings.set(key, value)
        if key == "主题":
            self.apply_theme(value)

    # ---- 页签1
    def _tab_basic(self):
        f = self._scroll_tab(tr("基本设置"))
        r = 0
        self._combo(f, r, tr("输出方式"), "输出模式", OUTPUT_MODES, width=22,
                   tip=tr("① 合并成一个 PDF 文件  ② 每个文件各出一个 PDF\n③ 直接发到打印机  ④ 先合并再打印"))
        # 输出方式一变就同步置灰（2026-10-11 审计 S4-A）
        _mv = self.vars.get("输出模式")
        if _mv is not None:
            _mv.trace_add("write", lambda *a: self._sync_mode_widgets())
        r += 1
        self._row(f, r, tr("合并输出文件"))
        box = ttk.Frame(f)
        box.grid(row=r, column=1, sticky="w", padx=8, pady=4)
        self.vars["输出文件"] = tk.StringVar(value=str(self.settings.get("输出文件", "")))
        e = ttk.Entry(box, textvariable=self.vars["输出文件"], width=32)
        e.pack(side="left")
        ToolTip(e, "合并成一个文件时用它作文件名。\n"
                   "「每个文件夹合并成一个 PDF」会用各文件夹的名字，忽略这里填的名字。")
        e.bind("<FocusOut>", lambda ev: self._set("输出文件", self.vars["输出文件"].get()))
        ttk.Button(box, text=tr("选择…"), width=6, command=self.choose_out_file).pack(side="left", padx=4)
        r += 1
        self._check(f, r, tr("合并结果保存到输入文件所在目录"), "合并输出到输入目录",
                    column=1, tip=(
                        "默认勾上。勾上 = 合并出来的 PDF 放在第一个输入文件所在的文件夹，\n"
                        "        文件名仍用上面「合并输出文件」里填的名字。\n"
                        "        · 文件来自不同文件夹时，以第一个为准；\n"
                        "        · 输出名和某个源文件重名时会自动加 (1)，不覆盖源文件。\n"
                        "不勾 = 按「合并输出文件」里填的完整路径输出（原来的做法）。\n"
                        "只在会合成一个文件的输出方式下生效。"))
        r += 1
        self._row(f, r, tr("单独输出目录"))
        box2 = ttk.Frame(f)
        box2.grid(row=r, column=1, sticky="w", padx=8, pady=4)
        self.vars["输出目录"] = tk.StringVar(value=str(self.settings.get("输出目录", "")))
        e2 = ttk.Entry(box2, textvariable=self.vars["输出目录"], width=32)
        e2.pack(side="left")
        e2.bind("<FocusOut>", lambda ev: self._set("输出目录", self.vars["输出目录"].get()))
        ttk.Button(box2, text=tr("选择…"), width=6, command=self.choose_out_dir).pack(side="left", padx=4)
        r += 1
        self._row(f, r, tr("打印机"))
        pbox = ttk.Frame(f)
        pbox.grid(row=r, column=1, sticky="w", padx=8, pady=4)
        self.printer_var = tk.StringVar()
        self.printer_combo = ttk.Combobox(pbox, textvariable=self.printer_var, width=20, state="readonly")
        self.printer_combo.pack(side="left")
        self.printer_combo.bind("<<ComboboxSelected>>",
                                lambda e: self._set("打印机", self.printer_var.get()))
        ttk.Button(pbox, text=tr("刷新"), width=6, command=self.refresh_printers).pack(side="left", padx=4)
        self._widgets["打印机"] = self.printer_combo       # 供"只输出 PDF 时置灰"用（S4-A）
        r += 1
        # 「合并成一个文件输出」：不管选的是真实打印机还是虚拟打印机，
        # 都先把全部文件合成一个 PDF 落到「合并输出文件」里（2026-10-11 新增）。
        self._check(f, r, tr("合并成一个文件输出（不再每个文件一个）"), "合并成一个文件输出",
                    column=1, tip=(
                        "只在「输出方式 = 发送到打印机」时生效。\n"
                        "勾上 = 先把全部文件合成一个 PDF 写到上面的「合并输出文件」，\n"
                        "        再按所选打印机处理 —— 不管选的是真实打印机还是\n"
                        "        虚拟打印机，产物都是这一个文件。\n"
                        "        · 真实打印机：合成后作为**一个**作业送出（也更快）；\n"
                        "        · Microsoft Print to PDF 这类：合成结果就是那个文件，\n"
                        "          不再另外过一遍驱动。\n"
                        "不勾 = 每个源文件各自送一次打印机（原来的行为）。\n"
                        "注意：合成一份只能用一套参数，单个文件单独设的参数本次不生效。"))
        # 这个勾决定「发送到打印机」算不算合并输出方式，一变就同步置灰同目录选项
        _mv2 = self.vars.get("合并成一个文件输出")
        if _mv2 is not None:
            _mv2.trace_add("write", lambda *a: self._sync_mode_widgets())
        r += 1
        self._row(f, r, tr("纸张来源（纸盒）"))
        sbox = ttk.Frame(f)
        sbox.grid(row=r, column=1, sticky="w", padx=8, pady=4)
        self._source_reverse: dict[str, str] = {}
        self.source_var = tk.StringVar(
            value=tr(str(self.settings.get("纸张来源", "打印机默认"))))
        self.source_combo = ttk.Combobox(sbox, textvariable=self.source_var, width=20, state="readonly")
        self.source_combo.pack(side="left")
        self.source_combo.bind(
            "<<ComboboxSelected>>",
            lambda e: self._set("纸张来源",
                                self._source_reverse.get(self.source_var.get(),
                                                         self.source_var.get())))
        ttk.Button(sbox, text=tr("刷新"), width=6, command=self.refresh_sources).pack(side="left", padx=4)
        self._widgets["纸张来源"] = self.source_combo       # 供"只输出 PDF 时置灰"用（S4-A）
        r += 1
        self._spin(f, r, tr("打印份数"), "份数", 1, 999)
        r += 1
        self._entry(f, r, tr("页码范围"), "页码范围", 18,
                   tip=tr("只打指定页：1-3,5,8- 表示第 1~3 页、第 5 页、第 8 页到末页。\n留空 = 全部页"))
        r += 1
        self._combo(f, r, tr("单面 / 双面"), "单双面", DUPLEX_OPTIONS,
                   tip=tr("长边翻转 = 像书本一样翻页（最常用）\n短边翻转 = 像台历一样翻页"))
        r += 1
        self._combo(f, r, tr("色彩"), "色彩", COLOR_OPTIONS,
                   tip=tr("黑白（灰度）省墨，但页面会按图片方式重绘，文字不能再选中"))
        r += 1
        ttk.Button(f, text=tr("打印测试页"), command=self.print_test).grid(row=r, column=1, sticky="w", padx=8, pady=6)
        r += 1
        ttk.Button(f, text=tr("打开打印机属性…"), command=self.open_printer_props).grid(
            row=r, column=1, sticky="w", padx=8, pady=2)
        r += 1
        ttk.Separator(f, orient="horizontal").grid(row=r, column=0, columnspan=2, sticky="ew", pady=8)
        r += 1
        self._check(f, r, tr("允许重复添加同一个文件"), "允许重复文件", column=0, tip=(
            "勾上（默认）= 同一个文件可以重复加进列表，按需要重复打印；\n"
            "取消 = 导入时自动跳过列表里已有（路径相同）的文件。"))
        r += 1
        # 开窗时**不**同步问系统要打印机列表，只填上次用的那台；
        # 真正的枚举丢到后台（见 refresh_printers 的说明）。
        self._show_saved_printer()
        self.refresh_printers()
    # ---- 页签2
    def _tab_layout(self):
        f = self._scroll_tab(tr("页面排版"))
        r = 0
        self._combo(f, r, tr("纸张大小"), "纸张", list(PAPER_SIZES_MM.keys()),
                   tip=tr("跟随原文件 = 保留原文档的纸张、方向和页边距，\n不会把原本一页的表格挤成两页"))
        r += 1
        self._spin(f, r, tr("自定义纸宽（毫米）"), "自定义纸宽毫米", 10, 2000, is_float=True)
        r += 1
        self._spin(f, r, tr("自定义纸高（毫米）"), "自定义纸高毫米", 10, 2000, is_float=True)
        r += 1
        self._combo(f, r, tr("方向方式"), "方向方式", ORIENT_MODE_OPTIONS, width=24,
                   tip=tr("同文档：横向的页横着打、纵向的页竖着打\n同打印机：不管方向，交给打印机驱动\n后两项：全部强制纵向 / 横向"))
        r += 1
        self._tk_paint(
            ttk.Label(f, text=tr("同文档=每页沿用原文档方向；同打印机=不干预，由打印机驱动决定"),
                      wraplength=300, justify="left"),
            foreground="accent_text").grid(
            row=r, column=0, columnspan=2, sticky="w", padx=8, pady=2)
        r += 1
        self._combo(f, r, tr("缩放方式"), "缩放方式", SCALE_OPTIONS)
        r += 1
        self._spin(f, r, tr("自定义缩放（%）"), "自定义缩放百分比", 1, 400)
        r += 1
        self._combo(f, r, tr("每张纸页数（拼版）"), "每张纸页数", [str(x) for x in NUP_OPTIONS], width=8,
                   tip=tr("把 2 / 4 / 6 / 9 页缩小拼排到一张纸上，适合讲义、校样、草稿"))
        r += 1
        self._combo(f, r, tr("拼版顺序"), "拼版顺序", NUP_ORDER_OPTIONS)
        r += 1
        self._spin(f, r, tr("页边距（毫米）"), "页边距毫米", 0, 60, is_float=True)
        r += 1
        self._spin(f, r, tr("拼版间距（毫米）"), "拼版间距毫米", 0, 60, is_float=True)
        r += 1
        self._combo(f, r, tr("旋转角度"), "旋转角度", ["0", "90", "180", "270"], width=8)
        r += 1
        self._check(f, r, tr("跳过空白页"), "跳过空白页")
        r += 1
        # 界面给用户的可用范围（72~600）是引擎范围（36~1200，见 pdfops 的 _clamp）的子区间：
        # 界面上不该出现「选了会被引擎压回去」的值，这个包含关系由自测第 23 组守着。
        self._spin(f, r, tr("黑白渲染分辨率"), "灰度渲染分辨率", 72, 600)
        r += 1
        ttk.Separator(f, orient="horizontal").grid(row=r, column=0, columnspan=2, sticky="ew", pady=8)
        r += 1
        self._combo(f, r, tr("Excel 缩放"), "Excel缩放方式", EXCEL_FIT_OPTIONS, width=24,
                   tip="原样 = 完全沿用工作簿里设好的打印区域、页边距、纸张、\n"
                       "缩放和方向，程序一个字都不改\n"
                       "缩放到一页 = 内容只比一页多出一点点时（例如最后一行被挤到\n"
                       "第 2 页），按比例缩一点点压成一页，最省纸\n"
                       "缩放到一页宽 = 只压宽度，高度超出仍会分页")
        r += 1
        self._combo(f, r, tr("Excel 导出范围"), "Excel导出范围", EXCEL_SCOPE_OPTIONS, width=24)
        r += 1
        self._tk_paint(
            ttk.Label(f, text=tr("「原样」= 完全沿用工作簿里设好的打印区域、页边距、"
                                 "纸张与缩放，程序不改任何设置；\n"
                                 "「缩放到一页」= 修改的是中间副本，你的原文件不会被改动"),
                      wraplength=300, justify="left"),
            foreground="accent_text").grid(
            row=r, column=0, columnspan=2, sticky="w", padx=8, pady=2)

    # ---- 页签3
    def _tab_watermark(self):
        f = self._scroll_tab(tr("水印与页眉"))
        r = 0
        self._check(f, r, tr("启用水印"), "启用水印", column=0)
        r += 1
        self._entry(f, r, tr("水印文字"), "水印文字", 18)
        r += 1
        self._spin(f, r, tr("水印字号"), "水印字号", 6, 200)
        r += 1
        self._entry(f, r, tr("水印颜色（#RRGGBB）"), "水印颜色", 12)
        r += 1
        self._spin(f, r, tr("水印透明度（0-1）"), "水印透明度", 0, 1, is_float=True)
        r += 1
        self._spin(f, r, tr("水印角度"), "水印角度", 0, 360)
        r += 1
        self._check(f, r, tr("水印平铺整页"), "水印平铺", column=0)
        r += 1
        ttk.Separator(f, orient="horizontal").grid(row=r, column=0, columnspan=2, sticky="ew", pady=8)
        r += 1
        self._check(f, r, tr("启用页眉页脚"), "启用页眉页脚", column=0)
        r += 1
        self._entry(f, r, tr("页眉文字"), "页眉文字", 18,
                    tip="可用变量：{文件名} {日期} {时间} {页码} {总页数}\n"
                        "例如：{日期}    {文件名}")
        r += 1
        self._entry(f, r, tr("页脚文字"), "页脚文字", 18,
                    tip="可用变量：{页码} {总页数} {日期} {时间} {文件名}\n"
                        "填了 {页码} 或 {总页数} 就不再自动追加「第 X 页 / 共 Y 页」，"
                        "避免重复")
        r += 1
        self._check(f, r, tr("页眉显示文件名"), "页眉显示文件名")
        r += 1
        self._check(f, r, tr("页脚显示页码"), "页脚显示页码")
        r += 1
        self._spin(f, r, tr("页眉页脚字号"), "页眉页脚字号", 6, 24)

    # ---- 页签4
    def _tab_output(self):
        f = self._scroll_tab(tr("输出选项"))
        r = 0
        self._check(f, r, tr("合并时插入书签（目录）"), "合并时插入书签", column=0)
        r += 1
        self._check(f, r, tr("书签按文件夹分组（两级）"), "书签按文件夹分组", column=0,
                    tip="文件来自多个文件夹时，书签做成「文件夹 → 文件」两级；"
                        "只有一个文件夹时自动保持一级，不会多一层空壳")
        r += 1
        self._check(f, r, tr("在最前面生成目录页"), "合并时生成目录页", column=0,
                    tip="按书签内容生成目录页（文件名 + 页码），目录页本身不盖页码；"
                        "装订成册（小册子）模式下自动跳过，避免目录被打散")
        r += 1
        self._check(f, r, tr("每个文件前插入分隔页"), "合并时插入分隔页", column=0)
        r += 1
        self._check(f, r, tr("装订成册（骑马订小册子）"), "装订成册（小册子）", column=0,
                    tip=tr("把页面按书本顺序重排并两页拼一张，打印后对折装订就是一本册子"))
        r += 1
        self._check(f, r, tr("在最前面插入封面页"), "插入封面页", column=0)
        r += 1
        self._entry(f, r, tr("封面页文字（可空）"), "封面页文字", 18)
        r += 1
        self._check(f, r, tr("合并后统一编页码"), "合并后统一页码", column=0)
        r += 1
        self._check(f, r, tr("每个文件后留一页空白"), "每文件后空一页", column=0)
        r += 1
        self._check(f, r, tr("完成后打开所在文件夹"), "完成后打开文件夹", column=0)
        r += 1
        self._check(f, r, tr("完成后打开 PDF"), "完成后打开 PDF", column=0)
        r += 1
        self._entry(f, r, tr("PDF 标题"), "PDF标题", 18)
        r += 1
        self._entry(f, r, tr("PDF 作者"), "PDF作者", 18)
        r += 1
        self._entry(f, r, tr("输出 PDF 打开密码（可空）"), "打开密码", 18)
        r += 1
        self._entry(f, r, tr("源 PDF 密码（加密文件用）"), "PDF打开密码", 18)
        r += 1
        ttk.Separator(f, orient="horizontal").grid(row=r, column=0, columnspan=2, sticky="ew", pady=8)
        r += 1
        self._combo(f, r, tr("逐份方式"), "逐份方式", COLLATE_OPTIONS, width=20,
                   tip=tr("打 3 份时：\n按文档 = 完整出完第一份再出第二份\n按页 = 先出 3 张第 1 页，再出 3 张第 2 页\n交给打印机 = 让打印机自己整理"))
        r += 1
        self._combo(f, r, tr("打印后处理"), "打印后操作", AFTER_PRINT_OPTIONS, width=18,
                   tip=tr("打印成功后自动处理源文件，适合「打印完就归档」的场景"))
        r += 1
        self._row(f, r, tr("处理后文件夹"))
        box = ttk.Frame(f)
        box.grid(row=r, column=1, sticky="w", padx=8, pady=4)
        self.vars["打印后文件夹"] = tk.StringVar(value=str(self.settings.get("打印后文件夹", "")))
        e = ttk.Entry(box, textvariable=self.vars["打印后文件夹"], width=26)
        e.pack(side="left")
        e.bind("<FocusOut>", lambda ev: self._set("打印后文件夹", self.vars["打印后文件夹"].get()))
        ttk.Button(box, text=tr("选择…"), width=6, command=self.choose_after_dir).pack(side="left", padx=4)
        r += 1
        ttk.Label(f, text=tr("说明：合并书签会在 PDF 左侧生成目录，方便在合并后的大文件里快速跳转。"),
                  style="Muted.TLabel", wraplength=300, justify="left").grid(
            row=r, column=0, columnspan=2, sticky="w", padx=8, pady=(6, 2))

    # ---- 页签5
    def _tab_selected(self):
        f = self._scroll_tab(tr("选中文件"))
        self.sel_label = ttk.Label(f, text=tr("未选中文件"), wraplength=380, justify="left")
        self.sel_label.grid(row=0, column=0, sticky="w", padx=8, pady=8)
        ttk.Button(f, text=tr("编辑该文件参数…"), command=self.edit_file_settings).grid(
            row=1, column=0, sticky="w", padx=8, pady=4)
        ttk.Button(f, text=tr("清除该文件专属参数"), command=self.clear_file_override).grid(
            row=2, column=0, sticky="w", padx=8, pady=4)
        ttk.Button(f, text=tr("预览该文件"), command=self.preview_selected).grid(
            row=3, column=0, sticky="w", padx=8, pady=4)
        ttk.Button(f, text=tr("打开文件所在目录"), command=self.open_file_dir).grid(
            row=4, column=0, sticky="w", padx=8, pady=4)
        self.sel_summary = self._tk_paint(
            ttk.Label(f, text="", wraplength=380, justify="left"),
            foreground="accent_text")
        self.sel_summary.grid(row=5, column=0, sticky="w", padx=8, pady=8)

    # -------------------------------------------------------------- 底部
    def _build_bottom(self):
        # 整块底部区域固定在窗口下沿，内部再放日志与状态行，
        # 这样"显示/隐藏日志"不会打乱主体列表的排布。
        t = self.theme
        self.bottom_area = ttk.Frame(self.root)
        self.bottom_area.pack(fill="x", side="bottom")

        # ---- 运行日志：做成一张带标题栏的卡片，别让它像个裸文本框 ----
        self._log_shown = True          # 日志默认是显示着的（工具栏按钮文字跟着它走）
        self.log_frame = self._tk_paint(
            tk.Frame(self.bottom_area, background=t["panel"], highlightthickness=1,
                     highlightbackground=t["border"], highlightcolor=t["border"], bd=0),
            background="panel", highlightbackground="border", highlightcolor="border")
        self.log_frame.pack(fill="both", expand=False, padx=6, pady=(2, 4))

        log_head = self._tk_paint(tk.Frame(self.log_frame, background=t["panel"]),
                                  background="panel")
        log_head.pack(fill="x")
        self._tk_paint(
            tk.Label(log_head, text=tr("运行日志"), background=t["panel"],
                     foreground=t["muted"], font=(FONT_FAMILY, 9, "bold"), anchor="w"),
            background="panel", foreground="muted").pack(side="left", padx=(9, 0), pady=3)
        self._tk_paint(
            tk.Label(log_head, text=tr("转换进度、失败原因都会记在这里"),
                     background=t["panel"], foreground=t["muted"],
                     font=(FONT_FAMILY, 8), anchor="w"),
            background="panel", foreground="muted").pack(side="left", padx=(10, 0), pady=3)
        ttk.Button(log_head, text=tr("清空"), width=5, style="Bar.TButton",
                   command=self.clear_log).pack(side="right", padx=(2, 5), pady=1)

        log_body = self._tk_paint(tk.Frame(self.log_frame, background=t["panel"]),
                                  background="panel")
        log_body.pack(fill="both", expand=True)
        self.log_text = self._tk_paint(
            tk.Text(log_body, height=6, wrap="word", relief="flat", borderwidth=0,
                    highlightthickness=0, padx=9, pady=4, spacing1=1,
                    background=t["log_bg"], foreground=t["fg"],
                    insertbackground=t["fg"], font=(FONT_FAMILY, 9)),
            background="log_bg", foreground="fg", insertbackground="fg")
        sb = ttk.Scrollbar(log_body, command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.log_text.pack(side="left", fill="both", expand=True)
        self.log_text.configure(state="disabled")

        # ---- 进度 + 状态行 ----
        self.bottom_row = ttk.Frame(self.bottom_area)
        self.bottom_row.pack(fill="x", padx=6, pady=(0, 6))
        self.progress = ttk.Progressbar(self.bottom_row, mode="determinate", maximum=100)
        self.progress.pack(fill="x", side="top", pady=(0, 5))
        row = ttk.Frame(self.bottom_row)
        row.pack(fill="x")
        self.status_var = tk.StringVar(value=tr("就绪"))
        self.status_label = ttk.Label(row, textvariable=self.status_var, style="Muted.TLabel")
        self.status_label.pack(side="left")
        self.btn_start = ttk.Button(row, text=tr("▶  开始任务"), command=self.start_job,
                                    style="Accent.TButton")
        self.btn_start.pack(side="right", padx=(4, 0))
        ToolTip(self.btn_start, "按当前参数开始处理列表里的文件\n（快捷键 F5）")
        self.btn_cancel = ttk.Button(row, text=tr("取消"), command=self.cancel_job,
                                     state="disabled", width=6)
        self.btn_cancel.pack(side="right", padx=4)
        ToolTip(self.btn_cancel, "中止当前任务（已经做完的文件不会回滚）")
        self.btn_pause = ttk.Button(row, text=tr("⏸  暂停"), command=self.toggle_pause,
                                    state="disabled", width=8)
        self.btn_pause.pack(side="right", padx=4)
        ToolTip(self.btn_pause,
                "暂停 / 继续（快捷键 F9）。\n\n"
                "暂停停在「文件与文件之间」：正在转换或正在打印的那一份会先做完，\n"
                "不会把文件做一半丢在那儿。适合中途要加纸、换纸盒、处理别的事。")
        self.root.bind("<F9>", lambda e: self.toggle_pause())
        self.btn_open_out = ttk.Button(row, text=tr("打开输出目录"), command=self.open_out_dir,
                                       width=11)
        self.btn_open_out.pack(side="right", padx=4)
        ToolTip(self.btn_open_out, "在资源管理器里打开这次任务输出所在的文件夹")

    def clear_log(self):
        """清空运行日志。"""
        try:
            self.log_text.configure(state="normal")
            self.log_text.delete("1.0", "end")
            self.log_text.configure(state="disabled")
        except Exception:
            pass

    # -------------------------------------------------------------- 场景模板
    def all_scenes(self) -> dict:
        scenes = dict(SCENE_PRESETS)
        scenes.update(load_custom_scenes())
        return scenes

    def refresh_scenes(self):
        try:
            names = list(self.all_scenes().keys())
            self._scene_reverse = {tr(n): n for n in names}
            self.scene_combo.configure(values=[tr(n) for n in names])
            self.scene_var.set(tr(names[0]) if names else "")
        except Exception:
            pass

    def _guard_editing(self) -> bool:
        """任务运行中禁止改动列表与参数；返回 True 表示可以继续。

        工具栏按钮已经被置灰，但**菜单、快捷键（Delete）、拖放**都会绕过按钮，
        所以这些入口统一在方法开头问一句（引擎跑的是开始那一刻的参数快照，
        中途改只会让人以为改动生效了）。
        """
        if getattr(self, "_editing_locked", False):
            self.log(tr("任务运行中：列表与参数已锁定。要改动请先点「取消」，或等任务结束。"))
            return False
        return True

    def apply_selected_scene(self):
        if not self._guard_editing():
            return
        disp = self.scene_var.get().strip()
        if not disp:
            return
        name = getattr(self, "_scene_reverse", {}).get(disp, disp)
        preset = self.all_scenes().get(name)
        if not preset:
            return
        self.apply_preset(preset)
        shown = tr(name)
        self.log(tf("已套用场景「{name}」", name=shown))
        self.status_var.set(tf("已套用场景「{name}」，确认后点「开始任务」", name=shown))

    def apply_preset(self, preset: dict):
        """把一批参数写进设置并同步到界面控件。"""
        for key, value in preset.items():
            self.settings.set(key, value)
            var = self.vars.get(key)
            if var is not None:
                try:
                    var.set(value)
                except Exception:
                    pass
        # 特殊控件同步（统一走 _reload_setting_widgets，别在这里再抄一遍）
        self._reload_setting_widgets()
        save_settings(self.settings.data)

    def save_current_as_scene(self):
        from tkinter import simpledialog
        name = simpledialog.askstring("保存场景", "给当前这套参数起个名字：")
        if not name:
            return
        name = name.strip()
        scenes = load_custom_scenes()
        scenes[name] = dict(self.settings.data)
        save_custom_scenes(scenes)
        self.refresh_scenes()
        self.log(tf("已保存场景「{name}」", name=name))

    def delete_custom_scene(self):
        scenes = load_custom_scenes()
        if not scenes:
            messagebox.showinfo(tr("提示"), tr("还没有保存过自定义场景"))
            return
        names = list(scenes.keys())
        choice = self._choose_dialog("删除场景", "选择要删除的场景：", names)
        if not choice:
            return
        scenes.pop(choice, None)
        save_custom_scenes(scenes)
        self.refresh_scenes()
        self.log(tf("已删除场景「{choice}」", choice=choice))

    def export_scenes(self):
        """把自定义场景存成一个 .json，发给同事就能导入。"""
        scenes = exportable_scenes(load_custom_scenes())
        if not scenes:
            messagebox.showinfo(
                tr("导出场景"),
                "还没有自定义场景可以导出。\n\n"
                "先在参数面板调好一套设置，点「存为场景」保存，再回来导出。")
            return
        default = f"小可打印场景_{time.strftime('%Y%m%d')}.json"
        path = filedialog.asksaveasfilename(
            title=tr("导出场景"),
            defaultextension=".json",
            initialfile=default,
            filetypes=[("场景文件", "*.json"), ("所有文件", "*.*")])
        if not path:
            return
        payload = {
            "类型": SCENE_FILE_FORMAT,
            "版本": SCENE_FILE_VERSION,
            "导出时间": time.strftime("%Y-%m-%d %H:%M:%S"),
            "说明": "小可批量打印助手的场景文件，可在「设置 → 常用场景 → "
                    "从文件导入场景」里导入。",
            "场景": scenes,
        }
        try:
            Path(path).write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception as exc:                                  # noqa: BLE001
            messagebox.showerror(tr("导出场景"), f"写文件失败：{exc}")
            return
        self.log(tf("已导出 {n} 个场景：{path}", n=len(scenes), path=path))
        messagebox.showinfo(
            tr("导出场景"),
            f"已导出 {len(scenes)} 个场景：\n{path}\n\n"
            "输出路径、打印机、密码这类只对这台机器有意义的设置不会写进文件，"
            "同事导入后会用自己的。")

    def import_scenes(self):
        """从 .json 导入场景；重名一次问清，坏文件不动现有场景。"""
        if not self._guard_editing():
            return
        path = filedialog.askopenfilename(
            title=tr("导入场景"),
            filetypes=[("场景文件", "*.json"), ("所有文件", "*.*")])
        if not path:
            return
        try:
            incoming = parse_scene_file(
                Path(path).read_text(encoding="utf-8", errors="replace"))
        except Exception as exc:                                  # noqa: BLE001
            messagebox.showerror(tr("导入场景"), f"这个文件不能导入：\n{exc}")
            return
        current = load_custom_scenes()
        overlap = [n for n in incoming if n in current]
        overwrite = False
        if overlap:
            # 一次问清，不逐个弹窗；默认「跳过」不动本地参数
            choice = self._choose_dialog(
                "场景重名",
                f"有 {len(overlap)} 个场景和本地重名，怎么处理？",
                ["跳过重名的", "覆盖本地的", "取消导入"])
            if not choice or choice == "取消导入":
                return
            overwrite = (choice == "覆盖本地的")
        merged, added, replaced, skipped = merge_scenes(current, incoming, overwrite)
        if not save_custom_scenes(merged):
            messagebox.showerror(tr("导入场景"), tr("保存失败（可能是磁盘满或目录只读）"))
            return
        self.refresh_scenes()
        self.log(f"已导入场景：新增 {added}、覆盖 {replaced}、"
                 f"跳过 {len(skipped)}（{path}）")
        msg = f"导入完成：新增 {added} 个，覆盖 {replaced} 个，跳过 {len(skipped)} 个。"
        if skipped:
            msg += "\n\n跳过的重名场景：" + "、".join(skipped[:6])
            if len(skipped) > 6:
                msg += f" 等 {len(skipped)} 个"
        messagebox.showinfo(tr("导入场景"), msg)

    def _choose_dialog(self, title: str, prompt: str, options: list[str]) -> str:
        """简单的单选对话框（避免再引入额外依赖）。"""
        win = tk.Toplevel(self.root)
        win.title(title)
        win.geometry("360x240")
        win.transient(self.root)
        win.grab_set()
        # 多显示器：跟主窗口同屏居中（否则主窗口在副屏时它会开在主屏，用户看不到）
        place_on_master_monitor(win, self.root, 360, 240)
        ttk.Label(win, text=prompt).pack(anchor="w", padx=12, pady=(12, 6))
        var = tk.StringVar(value=options[0] if options else "")
        for o in options:
            ttk.Radiobutton(win, text=o, value=o, variable=var).pack(anchor="w", padx=20, pady=2)
        result = {"value": ""}

        def ok():
            result["value"] = var.get()
            win.destroy()

        ttk.Button(win, text=tr("确定"), command=ok).pack(pady=10)
        win.wait_window()
        return result["value"]

    # -------------------------------------------------------------- 文件列表操作
    def add_files(self):
        paths = filedialog.askopenfilenames(title=tr("选择要打印的文件"), filetypes=self._filetypes())
        self._add(paths)

    def _filetypes(self):
        from .config import FILE_OPEN_WILDCARD
        parts = FILE_OPEN_WILDCARD.split("|")
        return [(parts[i], parts[i + 1]) for i in range(0, len(parts) - 1, 2)]

    def add_folder(self):
        folder = filedialog.askdirectory(title=tr("选择文件夹（会导入其中所有可打印文件）"))
        if not folder:
            return
        recursive = messagebox.askyesno(tr("导入方式"), tr("是否包含子文件夹里的文件？"))
        files = scan_folder(folder, recursive)
        if not files:
            messagebox.showinfo(tr("提示"), tr("该文件夹里没有找到可打印的文件"))
            return
        # 按类型筛选
        kinds = list(dict.fromkeys(file_kind(p) for p in files))
        picked = None
        if len(kinds) > 1:
            picked = TypeFilterDialog(self.root, kinds).show()
            if picked:
                files = [p for p in files if file_kind(p) in picked]
        if not files:
            messagebox.showinfo(tr("提示"), tr("未勾选任何类型，已取消导入"))
            return
        self._add(files)
        self.log(f"从文件夹导入 {len(files)} 个文件：{folder}"
                 + (f"（类型：{'、'.join(sorted(picked))}）" if picked else ""))

    def _add(self, paths):
        if not self._guard_editing():
            return
        expanded: list[str] = []
        archives: list[str] = []
        for p in paths:
            p = str(p)
            # 资源管理器右键 / 命令行传进来的可能是文件夹：展开成里面的可打印文件
            # （拖放路径本来就会展开，这里补齐另外两个入口）。
            if os.path.isdir(p):
                expanded.extend(scan_folder(p, True))
                continue
            if file_kind(p) == "压缩包":
                archives.append(p)
            else:
                expanded.append(p)
        added = self._add_paths(expanded)
        if added:
            self.status_var.set(tf("已添加 {added} 个文件，共 {total} 个",
                                   added=added, total=len(self.items)))
            self._count_pages_async()
        if archives:
            # 解压放到工作线程做：解压是磁盘密集的活，之前**在界面线程里同步做**，
            # 一个 20000 条目的压缩包能让窗口僵住 22 秒、点不动也取消不了
            # （二轮审查 A1）。这里只把结果通过队列送回主线程入库。
            self.status_var.set(tf("正在展开 {n} 个压缩包…", n=len(archives)))
            self.log("正在展开压缩包：" + "、".join(Path(a).name for a in archives[:5])
                     + ("…" if len(archives) > 5 else ""))
            threading.Thread(target=self._expand_archives_worker,
                             args=(archives,), daemon=True).start()

    def _expand_archives_worker(self, archives: list[str]):
        """工作线程：把压缩包展开成里面的文件（结果经队列回主线程）。

        整个函数都包在 try 里：线程里一旦抛出没被接住的异常，就会**静默死掉** ——
        界面停在"正在展开压缩包…"上，用户以为程序没反应（实测踩过一次：
        只导入函数的写法让这里 NameError，列表里什么都没出现，界面也没有任何提示）。
        """
        inner: list[str] = []
        problems: list[tuple[str, str]] = []
        try:
            for p in archives:
                try:
                    dest = TMP_DIR / ("压缩包_" + safe_filename(Path(p).stem))
                    got = extract_archive(p, str(dest))
                    note = getattr(utils, "LAST_ARCHIVE_NOTE", "")
                    inner += got
                    self.q.put(("log", f"压缩包 {Path(p).name} 已展开 {len(got)} 个文件"
                                      + (f"（{note}）" if note else "")))
                except Exception as exc:
                    problems.append((p, str(exc)))
                    self.q.put(("log", f"压缩包展开失败（{Path(p).name}）：{exc}"))
        except Exception as exc:
            problems.append(("", f"展开压缩包时出错：{exc}"))
            self.q.put(("log", f"展开压缩包时出错：{exc}"))
        self.q.put(("expanded", (inner, problems)))

    def _add_paths(self, paths) -> int:
        """把一批文件入库（去重、建 FileItem、刷列表）。返回真正加入的个数。

        去重按**文件身份**（卷号+文件号，取不到才退化成规范化真实路径），
        不再按路径字符串：`C:\\a\\报告.pdf`、`c:\\A\\报告.pdf`、8.3 短名、
        软/硬链接过去会被当成不同文件，同一份文件被打两遍（审计 A9 第 3 条）。
        「允许重复文件」开着时，**同一个写法**仍然允许重复添加（那是用户的明确意图），
        但同一文件的另一种写法会被拦下来并说明。
        """
        allow_dup = bool(self.settings.get("允许重复文件", True))
        raw = {i.path for i in self.items}
        ids = {file_identity(i.path) for i in self.items}
        added = 0
        skipped_same = 0
        for p in paths:
            p = str(p)
            if p in raw and allow_dup:
                pass                                  # 明确允许"同名同路径"重复
            elif file_identity(p) in ids:
                skipped_same += 1
                continue
            try:
                item = FileItem(path=p)
            except Exception:
                continue
            self.items.append(item)
            raw.add(p)
            ids.add(file_identity(p))
            added += 1
        if skipped_same:
            self.log(f"已跳过 {skipped_same} 个重复文件 —— 它们和列表里的文件是同一个"
                     "（只是路径写法不同，例如大小写/短名/快捷方式）")
        if added:
            self.refresh_tree()
        return added

    def remove_selected(self):
        if not self._guard_editing():
            return
        sel = self._selected_items()
        if not sel:
            return
        for item in sel:
            self.items.remove(item)
        self.refresh_tree()

    def clear_list(self):
        if not self._guard_editing():
            return
        if self.items and not messagebox.askyesno(tr("确认"), tr("确定清空文件列表？")):
            return
        self.items.clear()
        self.refresh_tree()

    def sort_by(self, key=None, reverse=False, column: str = ""):
        """整表排序 / 反转。

        以前走菜单排序不刷列头，▲▼ 还停在上一次点过的列上，看着像"点了没生效"；
        这里统一把列头指示同步过去（不是按列排就清掉）。
        """
        if not self._guard_editing():
            return
        if key:
            self.items.sort(key=key, reverse=reverse)
        else:
            self.items.reverse()
        self.sort_column = column or None
        self.sort_desc = bool(reverse)
        self.refresh_tree()
        self._update_headings()
        if column:
            self.status_var.set(tf("已按「{column}」{order}排列",
                                   column=tr(column),
                                   order=tr("降序" if reverse else "升序")))
        else:
            self.status_var.set(tr("已反转列表顺序（列表顺序就是打印顺序）"))

    # -------------------------------------------------------------- 排序
    def _column_key(self, col: str):
        """按列取排序键。"""
        import re as _re

        def page_width(item: FileItem) -> float:
            m = _re.search(r"([\d.]+)\s*×", item.page_size or "")
            if m:
                try:
                    return float(m.group(1))
                except Exception:
                    pass
            return -1.0

        table = {
            "序号": lambda i: 0,
            "文件名": lambda i: natural_key(i.name),
            "类型": lambda i: (i.kind, natural_key(i.name)),
            "大小": lambda i: i.size_bytes,
            "页数": lambda i: i.pages if i.pages else 10 ** 9,   # 未统计的排最后
            "页面尺寸": lambda i: page_width(i),
            "状态": lambda i: i.status,
            "参数": lambda i: (0 if i.override is None else 1, natural_key(i.name)),
            "路径": lambda i: natural_key(i.path),
        }
        return table.get(col, lambda i: natural_key(i.name))

    def sort_by_column(self, col: str):
        """点击列头排序，第二次点击切换升 / 降序。"""
        if not self._guard_editing():
            return
        if self.sort_column == col:
            self.sort_desc = not self.sort_desc
        else:
            self.sort_column = col
            self.sort_desc = False
        key = self._column_key(col)
        try:
            self.items.sort(key=key, reverse=self.sort_desc)
        except Exception:
            self.items.sort(key=self._column_key("文件名"), reverse=self.sort_desc)
        self.refresh_tree()
        self._update_headings()
        self.status_var.set(tf("已按「{column}」{order}排列",
                               column=tr(col),
                               order=tr("降序" if self.sort_desc else "升序")))

    def _update_headings(self):
        """在排序列的标题上显示 ▲ / ▼。"""
        for c in self.tree["displaycolumns"]:
            base = tr(c)
            if c == self.sort_column:
                base = f"{base} {'▼' if self.sort_desc else '▲'}"
            try:
                self.tree.heading(c, text=base)
            except Exception:
                pass

    def move(self, delta: int):
        if not self._guard_editing():
            return
        sel = self._selected_items()
        if not sel:
            return
        idxs = sorted({self.items.index(i) for i in sel})
        if delta < 0:
            if idxs[0] == 0:
                return
            for i in idxs:
                self.items[i - 1], self.items[i] = self.items[i], self.items[i - 1]
        else:
            if idxs[-1] == len(self.items) - 1:
                return
            for i in reversed(idxs):
                self.items[i + 1], self.items[i] = self.items[i], self.items[i + 1]
        # 手动调整过顺序之后，列头那个排序箭头就不成立了，清掉
        self.sort_column = None
        self._update_headings()
        self.refresh_tree(keep_selection=True)

    # ---- 列表筛选（只影响显示，不动打印顺序） ----
    def _filter_text(self) -> str:
        try:
            return self.filter_var.get().strip().lower()
        except Exception:
            return ""

    def _visible_items(self) -> list[tuple[int, FileItem]]:
        """返回 [(序号, 文件), ...]；序号按整份列表算，筛选时也不会跳号。"""
        pairs = list(enumerate(self.items, 1))
        q = self._filter_text()
        if not q:
            return pairs
        return [(n, it) for n, it in pairs
                if q in it.name.lower() or q in it.kind.lower()]

    def apply_filter(self):
        self.refresh_tree(keep_selection=True)

    def clear_filter(self):
        try:
            self.filter_var.set("")
        except Exception:
            pass
        self.refresh_tree(keep_selection=True)

    def refresh_tree(self, keep_selection=False):
        # 选中集必须在 delete **之前**取出来：Treeview 一删行，selection() 就空了，
        # 原来"先删再恢复"的写法永远恢复不出东西（上移/下移只能成功一次，
        # 筛选框每敲一个键也会丢选中）。
        keep = [item.iid for item in self._selected_items()] if keep_selection else []
        self.tree.delete(*self.tree.get_children())
        for n, item in self._visible_items():
            ov = tr("跟随全局") if item.override is None else tr("自定义")
            self.tree.insert("", "end", iid=item.iid,
                             values=(n, item.name, item.kind, item.size_text,
                                     item.pages or "", item.page_size, tr(item.status),
                                     ov, item.path))
        for iid in keep:
            with contextlib.suppress(Exception):
                self.tree.selection_add(iid)
        total = len(self.items)
        shown = len(self.tree.get_children())
        if shown != total:
            self.status_var.set(f"筛选出 {shown} / {total} 个文件"
                                f"（打印顺序仍按完整列表算）")
        else:
            self.status_var.set(tf("共 {total} 个文件", total=total))
        try:
            self.btn_filter_clear.configure(
                state="normal" if self._filter_text() else "disabled")
        except Exception:
            pass
        self._sync_toolbar_state()
        # 列表内容换了（加文件/筛选/排序）就可能有的列放不下了 —— 重排一次。
        # 用户手工调过列宽时 _schedule_autofit 会自己跳过，不会跟他抢。
        self._schedule_autofit()

    def _dnd_widgets(self) -> list:
        """能接收拖入的控件（尽量铺满整个窗口）。

        以前只给文件列表注册，用户把文件拖到工具栏或右边参数区就"没反应"，
        跟界面上写的"拖进窗口"对不上。现在整窗都能收，拖哪儿都行。
        """
        out = []
        for name in ("root", "header", "toolbar", "paned", "left", "right", "tree"):
            w = getattr(self, name, None)
            if w is not None and w not in out:
                out.append(w)
        return out

    def _setup_dnd(self):
        """支持把文件/文件夹直接拖进窗口。"""
        try:
            from tkinterdnd2 import DND_FILES
        except Exception:
            self.dnd_ok = False
            self.dnd_targets = []
            return
        ok = []
        for w in self._dnd_widgets():
            try:
                w.drop_target_register(DND_FILES)
                w.dnd_bind("<<Drop>>", self._on_drop)
                w.dnd_bind("<<DropEnter>>", self._on_drag_enter)
                w.dnd_bind("<<DropLeave>>", self._on_drag_leave)
                ok.append(w)
            except Exception:
                pass
        self.dnd_targets = ok
        self.dnd_ok = bool(ok)

    def _on_drag_enter(self, _event=None):
        """有东西拖进来时给个提示，让用户知道"松手就会加进来"。"""
        try:
            if not getattr(self, "_dragging", False):
                self._dragging = True
                self.tree.configure(style="Drop.Treeview")
                self.log(tr("松手即添加：把文件/文件夹拖到窗口任意位置都可以"))
        except Exception:
            pass
        return "break"

    def _on_drag_leave(self, _event=None):
        try:
            self._dragging = False
            self.tree.configure(style="Treeview")
        except Exception:
            pass
        return "break"

    def _on_drop(self, event):
        try:
            raw = event.data.strip()
            paths = self.root.tk.splitlist(raw) if " " in raw or "{" in raw else [raw]
        except Exception:
            paths = [event.data]
        files: list[str] = []
        for p in paths:
            p = str(p).strip("{}")
            if os.path.isdir(p):
                files += scan_folder(p, True)
            elif os.path.isfile(p):
                files.append(p)
        if files:
            self._add(files)
            self.log(tf("拖放导入 {n} 个文件", n=len(files)))
        return "break"

    def _selected_items(self) -> list[FileItem]:
        out = []
        for iid in self.tree.selection():
            for item in self.items:
                if item.iid == iid:
                    out.append(item)
        return out

    def _on_select(self, event=None):
        sel = self._selected_items()
        self._sync_toolbar_state()
        if not sel:
            self.sel_label.configure(text=tr("未选中文件"))
            self.sel_summary.configure(text="")
            return
        item = sel[0]
        s = item.effective(self.settings)
        self.sel_label.configure(text=f"当前文件：{item.name}\n类型：{item.kind}\n路径：{item.path}")
        tag = "（跟随全局设置）" if item.override is None else "（使用专属参数）"
        self.sel_summary.configure(text=f"{tag}\n{s.summary()}")

    def _on_xscroll(self, first, last):
        """横向滚动条：只有内容真的放不下时才露出来。"""
        self.hsb.set(first, last)
        self._sync_scrollbars()

    def _on_yscroll(self, first, last):
        self.vsb.set(first, last)
        self._sync_scrollbars()

    def _sync_scrollbars(self):
        """按需要显示/隐藏滚动条。

        以前横向滚动条是**常驻**的，内容明明放得下也一直挂在列表底下，
        看着像"右边还有东西"，也白占一行高度。
        """
        if getattr(self, "_syncing_scrollbars", False):
            return
        self._syncing_scrollbars = True
        try:
            x_first, x_last = self.tree.xview()
            y_first, y_last = self.tree.yview()
        except Exception:
            self._syncing_scrollbars = False
            return
        try:
            need_h = not (x_first <= 0.0 and x_last >= 1.0)
            need_v = not (y_first <= 0.0 and y_last >= 1.0)
            if need_h != self._hsb_shown:
                self._hsb_shown = need_h
                if need_h:
                    # before=self.tree：pack 顺序要排在表格前面，否则表格会把空间吃光
                    self.hsb.pack(side="bottom", fill="x", before=self.tree)
                else:
                    self.hsb.pack_forget()
            if need_v != self._vsb_shown:
                self._vsb_shown = need_v
                if need_v:
                    self.vsb.pack(side="right", fill="y", before=self.tree)
                else:
                    self.vsb.pack_forget()
        finally:
            self._syncing_scrollbars = False

    def _remember_column_widths(self, _event=None):
        """把用户拖出来的列宽记进设置，下次打开还是这个样子。

        只有"真的拖了某根分隔线"才记：以前是任何一次松开鼠标都比对一遍宽度，
        自动适配恰好在这前后改了宽度时，就会把**程序算出来的**宽度当成"用户的手工
        设置"落盘 —— 那它就成了地板，以后每次打开都被钉死（实测 selfcheck 里
        文件名被钉在最大值 420，列表明明还空着）。
        """
        if getattr(self, "_press_region", "") != "separator":
            return                      # 只是点了下表格/拖了别的地方，不是调列宽
        try:
            cur = {c: int(self.tree.column(c, "width"))
                   for c in self.tree["displaycolumns"]}
        except Exception:
            return
        if cur == getattr(self, "_col_widths", None):
            return                      # 分隔线没真的动
        self._col_widths = cur
        # 手工调过就不再自动改（除非用户自己点「自适应列宽」）：
        # 自动适配和"我就要这么宽"打架时，听人的。
        self._cols_tuned = True
        self._save_column_widths(cur)

    def _on_tree_press(self, event):
        """记下这一按落在哪儿 —— 松开时判断是不是在拖列宽。"""
        with contextlib.suppress(Exception):
            self._press_region = self.tree.identify_region(event.x, event.y)

    def _save_column_widths(self, cur: dict) -> None:
        """落盘列宽 —— 伸缩列不存（它的宽度是窗口宽度算出来的，存了反而害人）。"""
        data = {c: int(w) for c, w in cur.items() if c != STRETCH_COL}
        self.settings.set("列表列宽", data)
        try:
            save_settings(self.settings.data)
        except Exception:
            pass

    # ---- 自适应列宽 ----
    def _font_of(self, spec: str):
        """把 ttk 样式里的字体描述变成可测量的字体对象。"""
        from tkinter import font as tkfont
        try:
            return tkfont.nametofont(spec, root=self.root)
        except Exception:
            return tkfont.Font(root=self.root, font=spec)

    def _setup_fonts(self) -> None:
        if self._tree_font is not None:
            return
        st = ttk.Style(self.root)
        body = st.lookup("Treeview", "font") or "TkDefaultFont"
        head = st.lookup("Treeview.Heading", "font") or body
        self._tree_font = self._font_of(body)
        self._tree_head_font = self._font_of(head)

    def _text_w(self, text: str, head: bool = False) -> int:
        """量一段文字要多少像素（结果缓存：同一批文件名会重复量很多次）。"""
        key = (head, text)
        got = self._text_w_cache.get(key)
        if got is None:
            self._setup_fonts()
            f = self._tree_head_font if head else self._tree_font
            try:
                got = int(f.measure(text))
            except Exception:
                got = len(text) * 8      # 量不出来就按每字 8px 粗算，总比不量强
            self._text_w_cache[key] = got
        return got

    def _max_char_px(self, head: bool = False) -> float:
        """这个字体里**一个字符最多占多宽**（保守上限）。

        用来在 `_needed_widths()` 里先做一次粗筛：如果"字数 × 单字上限"都比该列当前
        最大值还窄，那这格**不可能**刷新列宽，就不必去问 Tk 量像素了。
        300 个文件 × 7 列 = 2100 次 `Font.measure`，实测 189ms —— 粗筛能砍掉其中的短格
        （页数"2"、状态"就绪"、大小"1.2 MB"…）。
        上限取得**偏大**才安全：偏大只会少跳过几格，绝不会把列算窄（汉字全角宽≈em，
        em 又≈ascent+descent，这里再乘 1.4 兜住字形溢出的情况）。
        """
        key = ("__maxch__", head)
        got = self._text_w_cache.get(key)
        if got is None:
            self._setup_fonts()
            f = self._tree_head_font if head else self._tree_font
            try:
                em = int(f.metrics("ascent")) + int(f.metrics("descent"))
                got = max(10.0, em * 1.4)
            except Exception:
                got = 20.0
            self._text_w_cache[key] = got
        return float(got)

    def _needed_widths(self, rows=None) -> dict:
        """每列"要多少像素才不截断"：表头文字与所有行内容取最大值。

        `rows` 只给部分行时，只量这些行（表头照量）。
        """
        need = {}
        for c in self.tree["displaycolumns"]:
            w = self._text_w(str(self.tree.heading(c, "text")), head=True) + HEAD_EXTRA
            need[c] = max(w, MIN_WIDTHS.get(c, 40))
        cap = self._max_char_px()
        for iid in (self.tree.get_children() if rows is None else rows):
            for c in self.tree["displaycolumns"]:
                try:
                    val = self.tree.set(iid, c)
                except Exception:
                    continue
                if not val:
                    continue
                # 粗筛：这格再宽也宽不过"字数 × 单字上限"，比当前最大值小就直接放过
                if len(str(val)) * cap + CELL_PAD <= need[c]:
                    continue
                w = self._text_w(str(val)) + CELL_PAD
                if w > need[c]:
                    need[c] = w
        return need

    def _saved_widths(self) -> dict:
        """用户手工拖过的列宽（作为下限用：他要是特意拖宽了，别给他改回去）。"""
        saved = self.settings.get("列表列宽", {}) or {}
        if not isinstance(saved, dict):
            return {}
        out = {}
        for c, w in saved.items():
            if c == STRETCH_COL:
                continue
            try:
                out[c] = int(w)
            except Exception:
                continue
        return out

    def autofit_columns(self, force: bool = False, _retry: int = 3) -> bool:
        """按内容 + 可用宽度重排列宽。

        规则（好记、也不跟用户打架）：
          · 每列至少放下自己的表头和最长的那格内容（这就是"显示不全"的解药）；
          · 用户手工拖过的宽度当地板 —— 你特意拖宽了，程序不会给你改回去；
          · 「参数」列吃掉剩下的全部宽度，所以窗口变宽时不会有空白，也不会冒滚动条；
          · 真的装不下（窗口太窄 / 文件名太长）时，按 SHRINK_ORDER 从右往左压到最小
            宽度，压完还超才出横向滚动条。
        返回是否真的应用了（窗口还没布局好、或用户手工调过时会返回 False）。
        """
        if self._cols_tuned and not force:
            return False
        cols = list(self.tree["displaycolumns"])
        avail = int(self.tree.winfo_width())
        if avail <= 1:                    # 还没真正布局，等下一轮再来
            if _retry > 0:
                self.root.after(140, lambda: self.autofit_columns(force, _retry - 1))
            return False
        if getattr(self, "_fitting", False):
            return False
        self._fitting = True
        try:
            if self._vsb_shown:
                with contextlib.suppress(Exception):
                    avail -= int(self.vsb.winfo_width())
            avail = max(avail, MIN_WIDTHS[STRETCH_COL] + 40)
            need = self._needed_widths()
            saved = self._saved_widths()
            target = {}
            for c in cols:
                if c == STRETCH_COL:
                    continue
                want = max(need.get(c, MIN_WIDTHS[c]), saved.get(c, 0))
                target[c] = max(MIN_WIDTHS.get(c, 40),
                                min(want, MAX_WIDTHS.get(c, 400)))
            used = sum(target.values())
            if used + MIN_WIDTHS[STRETCH_COL] <= avail:
                # 放得下：伸缩列吃掉剩下的全部（"参数"本来就该宽一点）
                target[STRETCH_COL] = min(
                    max(avail - used, MIN_WIDTHS[STRETCH_COL]),
                    MAX_WIDTHS.get(STRETCH_COL, 400))
                # 若被上限卡住，多出来的宽度还给「文件名」——它是最容易被截断的一列
                rest = avail - sum(target.values())
                if rest > 0 and "文件名" in target:
                    room = MAX_WIDTHS.get("文件名", 420) - target["文件名"]
                    give = max(0, min(rest, room))
                    target["文件名"] += give
                    target[STRETCH_COL] += rest - give
            else:
                # 装不下：按让位顺序往下压（自动列先让，用户手工设过的最后动）
                over = used + MIN_WIDTHS[STRETCH_COL] - avail
                target[STRETCH_COL] = MIN_WIDTHS[STRETCH_COL]
                for c in self._shrink_order():
                    if over <= 0:
                        break
                    if c not in target:
                        continue
                    room = target[c] - MIN_WIDTHS.get(c, 30)
                    if room <= 0:
                        continue
                    cut = min(room, over)
                    target[c] -= cut
                    over -= cut
            for c in cols:
                w = int(target.get(c, MIN_WIDTHS.get(c, 40)))
                if int(self.tree.column(c, "width")) != w:
                    self.tree.column(c, width=w)
            # 算出来的可用宽度和 ttk 认定的宽度总会差几个像素（边框、内边距），
            # "刚好相等"也会冒出横向滚动条 —— 那就太冤了。干脆按 ttk 自己的说法再收一轮。
            self._trim_to_viewport()
            self._col_widths = {c: int(self.tree.column(c, "width")) for c in cols}
            with contextlib.suppress(Exception):
                self._sync_scrollbars()
            return True
        finally:
            self._fitting = False

    def _shrink_order(self) -> list:
        """空间不够时先动谁：**自动算出来的列先让位，用户手工设过的列最后**。

        这条规则来自用户反馈："表头能拖，但不会自适应" —— 反过来也要成立：
        程序自动适配时不能把用户特意拖宽的列改掉。所以让位顺序分成两段。
        """
        cols = list(self.tree["displaycolumns"])
        saved = self._saved_widths()
        auto = [c for c in SHRINK_ORDER if c in cols and c not in saved]
        mine = [c for c in SHRINK_ORDER if c in cols and c in saved]
        return auto + mine

    def _trim_to_viewport(self) -> None:
        """若 ttk 仍认为内容超宽，按 SHRINK_ORDER 收几个像素，直到真的不超。

        为什么要让 Tk 先跑一次空闲任务：`tree.column(width=…)` 之后，`xview()`
        要等布局重新算过才反映新宽度 —— 立刻读会读到旧值（"明明收窄了却还说出滚动条"）。
        """
        cols = list(self.tree["displaycolumns"])
        with contextlib.suppress(Exception):
            self.tree.update_idletasks()
        # 每一次循环都要 `update_idletasks()` 重算整棵树的布局：行一多就很贵
        # （300 行实测每轮 ~70ms，4 轮就是 ~300ms 的界面停顿）。行多时最多收 2 轮
        # —— 第 1 轮通常就已经收干净了，剩下的只是几个像素的尾差。
        rounds = 2 if len(self.tree.get_children()) > 200 else 4
        for _ in range(rounds):
            try:
                x_first, x_last = self.tree.xview()
            except Exception:
                return
            # xview 给的是"可见部分占内容总宽的比例"：内容正好放得下是 (0.0, 1.0)。
            # 超出多少像素要拿比例反推 —— 一开始写成 (x_last-1)*total 是错的
            # （那是负数，于是这一步直接返回，收尾永远不生效）。
            visible = max(0.0, float(x_last) - float(x_first))
            if visible >= 0.9999 and x_first <= 0.0001:
                return
            total = sum(int(self.tree.column(c, "width")) for c in cols) or 1
            over = int(round(total * (1.0 - visible))) + 2
            if over <= 0:
                over = 2
            for c in self._shrink_order():
                if over <= 0 or c not in cols:
                    continue
                cur = int(self.tree.column(c, "width"))
                room = cur - MIN_WIDTHS.get(c, 30)
                if room <= 0:
                    continue
                cut = min(room, over)
                self.tree.column(c, width=cur - cut)
                over -= cut
            if over > 0:
                return            # 都压到最小宽度了还超，那就该出滚动条（窗口实在太窄）
            with contextlib.suppress(Exception):
                self.tree.update_idletasks()

    def _fill_stretch(self) -> None:
        """把剩余宽度补给伸缩列（单列自适应之后要收尾，否则右边会空一块）。"""
        cols = list(self.tree["displaycolumns"])
        others = sum(int(self.tree.column(c, "width")) for c in cols if c != STRETCH_COL)
        avail = int(self.tree.winfo_width())
        if self._vsb_shown:
            with contextlib.suppress(Exception):
                avail -= int(self.vsb.winfo_width())
        want = max(avail - others, MIN_WIDTHS[STRETCH_COL])
        want = min(want, MAX_WIDTHS.get(STRETCH_COL, 400))
        if want > 0 and int(self.tree.column(STRETCH_COL, "width")) != want:
            self.tree.column(STRETCH_COL, width=int(want))

    def autofit_column(self, col: str) -> bool:
        """双击表头分隔线：只把这一列调到刚放得下内容。"""
        if col not in self.tree["displaycolumns"]:
            return False
        need = self._needed_widths().get(col, 0)
        want = max(MIN_WIDTHS.get(col, 40), min(need, MAX_WIDTHS.get(col, 400)))
        delta = want - int(self.tree.column(col, "width"))
        if col != STRETCH_COL:
            # 差额优先从伸缩列身上拿（拿到它的最小宽度为止；实在不够就让滚动条出现）
            stretch = int(self.tree.column(STRETCH_COL, "width"))
            room = stretch - MIN_WIDTHS[STRETCH_COL]
            if delta > 0 and room > 0:
                give = min(room, delta)
                self.tree.column(STRETCH_COL, width=stretch - give)
        self.tree.column(col, width=want)
        if col != STRETCH_COL:
            self._fill_stretch()          # 收尾：别在右边留一块空白
        self._trim_to_viewport()
        self._col_widths = {c: int(self.tree.column(c, "width"))
                            for c in self.tree["displaycolumns"]}
        with contextlib.suppress(Exception):
            self._sync_scrollbars()
        return True

    def _schedule_autofit(self, delay: int = 140) -> None:
        """稍后再适配（合并连续调用：加 100 个文件不该算 100 遍）。"""
        if self._cols_tuned:
            return
        job = getattr(self, "_fit_job", None)
        if job:
            with contextlib.suppress(Exception):
                self.root.after_cancel(job)
        self._fit_job = self.root.after(delay, self._autofit_now)

    def _autofit_now(self) -> None:
        self._fit_job = None
        self.autofit_columns()

    def _on_tree_configure(self, event=None) -> None:
        """列表被改大小：同步滚动条；宽度变了就重新适配一次列宽。"""
        if event is not None and str(getattr(event, "widget", "")) == str(self.tree):
            try:
                w = int(event.width)
            except Exception:
                w = int(self.tree.winfo_width())
            if w != self._last_tree_w:
                self._last_tree_w = w
                self._schedule_autofit()
        self._sync_scrollbars()

    def _on_tree_double(self, event):
        """双击表头分隔线 = 自适应那一列；双击别处不拦（还有"文件参数"的绑定）。"""
        try:
            if self.tree.identify_region(event.x, event.y) != "separator":
                return None
            col = self.tree.identify_column(event.x)
        except Exception:
            return None
        cols = list(self.tree["displaycolumns"])
        try:
            idx = int(str(col).lstrip("#")) - 1
        except Exception:
            return None
        if 0 <= idx < len(cols):
            self.autofit_column(cols[idx])
            return "break"
        return None

    def reset_column_widths(self):
        """列宽拖乱了，一键恢复默认。"""
        for c, w in DEFAULT_WIDTHS.items():
            if c in self.tree["displaycolumns"]:
                self.tree.column(c, width=w)
        self._col_widths = {c: int(self.tree.column(c, "width"))
                            for c in self.tree["displaycolumns"]}
        self._cols_tuned = False          # 恢复默认之后重新允许自动适配
        # 取消"待执行的自动适配"：不然它会在几毫秒后把你刚恢复的默认值顶掉，
        # 用户点了「恢复默认列宽」却看不到默认样子（日志还写着已恢复）。
        job = getattr(self, "_fit_job", None)
        if job:
            with contextlib.suppress(Exception):
                self.root.after_cancel(job)
            self._fit_job = None
        self._save_column_widths(self._col_widths)
        self.log(tr("已恢复默认列宽"))

    def _popup_menu(self, event):
        iid = self.tree.identify_row(event.y)
        if iid:
            self.tree.selection_set(iid)
        # 右键菜单只建一次、反复复用：以前每次右键都新建一个 tk.Menu 并挂进
        # self._menus 清单（从不销毁），长会话下越积越多，切主题时还要把
        # 它们整个遍历一遍。
        menu = getattr(self, "_popup", None)
        if menu is None:
            menu = self._make_menu(self.root)
            menu.add_command(label=tr("预览"), command=self.preview_selected)
            menu.add_command(label=tr("文件参数…"), command=self.edit_file_settings)
            menu.add_separator()
            menu.add_command(label=tr("上移"), command=lambda: self.move(-1))
            menu.add_command(label=tr("下移"), command=lambda: self.move(1))
            menu.add_command(label=tr("删除"), command=self.remove_selected)
            menu.add_separator()
            menu.add_command(label=tr("打开文件所在目录"), command=self.open_file_dir)
            menu.add_separator()
            menu.add_command(label=tr("自适应列宽（按内容）"), command=self._menu_autofit)
            menu.add_command(label=tr("恢复默认列宽"), command=self.reset_column_widths)
            self._popup = menu
        self.tree.selection_set(self.tree.selection())    # 触发一次选中态同步
        self._sync_toolbar_state()
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def open_file_dir(self):
        sel = self._selected_items()
        if not sel:
            return
        self._open_path(os.path.dirname(sel[0].path))

    def _menu_autofit(self):
        """右键菜单里的「自适应列宽」：用户明确要求，忽略"手工调过"的标记。"""
        self._cols_tuned = False
        if self.autofit_columns(force=True):
            need = self._needed_widths()
            cut = [c for c in self.tree["displaycolumns"]
                   if int(self.tree.column(c, "width")) + 2 < need.get(c, 0)]
            if cut:
                self.log(f"已按内容自适应列宽；窗口太窄，{('、'.join(cut))} 列仍可能显示不全，"
                         f"把窗口拉宽或双击该列的分隔线即可")
            else:
                self.log(tr("已按内容自适应列宽"))
        else:
            self.log(tr("列宽已经是最合适的了"))

    def _open_path(self, path: str):
        try:
            os.startfile(path)  # noqa
        except Exception as exc:
            messagebox.showerror(tr("错误"), f"打开失败：{exc}")

    # -------------------------------------------------------------- 参数设置
    def choose_out_file(self):
        path = filedialog.asksaveasfilename(title=tr("合并输出为一个 PDF 文件"),
                                            defaultextension=".pdf",
                                            filetypes=[("PDF 文件", "*.pdf")],
                                            initialdir=str(OUT_DIR))
        if path:
            self.vars["输出文件"].set(path)
            self._set("输出文件", path)

    def choose_out_dir(self):
        path = filedialog.askdirectory(title=tr("选择单独输出 PDF 的目录"), initialdir=str(OUT_DIR))
        if path:
            if "输出目录" in self.vars:
                self.vars["输出目录"].set(path)
            self._set("输出目录", path)

    def choose_after_dir(self):
        path = filedialog.askdirectory(title=tr("选择打印后移动 / 复制到的文件夹"))
        if path:
            self.vars["打印后文件夹"].set(path)
            self._set("打印后文件夹", path)

    def open_out_dir(self):
        """打开当前输出位置，省得用户自己在资源管理器里翻。"""
        mode = str(self.settings.get("输出模式", OUTPUT_MODES[0]))
        target = ""
        if mode == OUTPUT_MODES[0]:
            target = str(self.settings.get("输出文件", "") or "")
            target = str(Path(target).parent) if target else ""
        else:
            target = str(self.settings.get("输出目录", "") or "")
        if not target or not os.path.isdir(target):
            target = str(OUT_DIR)
        os.makedirs(target, exist_ok=True)
        self._open_path(target)

    def _fill_source_options(self, values):
        """填纸张来源下拉：界面显示译文，设置里仍存中文内部值。"""
        values = [str(v) for v in values]
        self._source_reverse = {tr(v): v for v in values}
        self.source_combo.configure(values=[tr(v) for v in values])
        cur = str(self.settings.get("纸张来源", "打印机默认") or "打印机默认")
        if cur not in values:
            cur = values[0] if values else "打印机默认"
        self.source_var.set(tr(cur))

    def _show_saved_printer(self):
        """开窗时先把"上次用的打印机"填进下拉框，不等系统枚举。

        以前这里是同步 `refresh_printers()`：建窗口建到一半就去问 Windows 打印后台
        要列表，遇到离线 / 不存在的网络打印机时这一步能卡很久 —— 用户看到的是
        "双击没反应"，可进程还在，于是 exe 被占着、整个文件夹都删不掉
        （2026-10-10 用户报"运行不了，解压的也运行不了，还删除不了"）。
        """
        saved = str(self.settings.get("打印机", "") or "")
        try:
            self.printer_combo.configure(values=[saved] if saved else [])
        except Exception:
            pass
        self.printer_var.set(saved)
        try:
            self._fill_source_options(["打印机默认", "自动（按纸张大小）"])
        except Exception:
            pass

    def _query_with_timeout(self, fn, timeout: float):
        """在子线程里跑 fn()，最多等 timeout 秒；超时返回 None。

        不能无限等：Windows 打印后台遇到离线网络打印机时会一直不返回，
        而这几个查询只是给界面填下拉框，不值得为它把界面卡住。
        """
        box: dict = {}

        def work():
            try:
                box["value"] = fn()
            except Exception as exc:                       # noqa: BLE001
                box["err"] = exc

        th = threading.Thread(target=work, daemon=True)
        th.start()
        th.join(timeout)
        if th.is_alive():
            return None
        if "err" in box:
            raise box["err"]
        return box.get("value")

    def refresh_printers(self, blocking: bool = False):
        """刷新打印机列表（默认**不阻塞界面**）。

        blocking=True 是给自测用的老行为；界面上的「刷新」按钮和开窗都走后台线程 +
        队列，最多等 `PRINTER_QUERY_TIMEOUT` 秒，超时就沿用原值并提示。
        """
        if blocking:
            self._apply_printer_list(printer.list_printers(), printer.default_printer())
            return
        if getattr(self, "_printers_busy", False):
            return
        self._printers_busy = True
        self.status_var.set(tr("正在读取打印机列表…"))

        def work():
            try:
                got = self._query_with_timeout(
                    lambda: (printer.list_printers(), printer.default_printer()),
                    self.PRINTER_QUERY_TIMEOUT)
            except Exception as exc:                       # noqa: BLE001
                self.q.put(("printers", ("err", str(exc))))
                return
            self.q.put(("printers", ("timeout", None) if got is None else ("ok", got)))

        threading.Thread(target=work, daemon=True).start()

    def _apply_printer_list(self, names, default):
        """把拿到的打印机列表填进界面（**主线程**里调）。"""
        placeholder = False
        names = list(names or [])
        if not names:
            names = ["（未检测到打印机）"]
            placeholder = True
        self.printer_combo.configure(values=names)
        saved = str(self.settings.get("打印机", "") or "")
        cur = saved or default
        if placeholder:
            # 未检测到打印机：绝不能把「（未检测到打印机）」这个占位文字写进配置
            # ——那样 start_job 的"请先选择打印机"校验永远通过，真正开始任务时
            # 才在底层报一个用户看不懂的错，而且占位文字会被存进设置文件。
            self.printer_var.set(names[0])
            self.settings.set("打印机", "")
            self.status_var.set(tr("⚠ 未检测到打印机：请检查打印机是否已连接并开机"))
            with contextlib.suppress(Exception):
                self._fill_source_options(["打印机默认"])
            return
        if cur not in names:
            # 以前这里**静默**换成默认打印机：用户明明设的是「仓库那台」，
            # 换台电脑 / 打印机掉线之后，任务会悄悄打到另一台机器上，
            # 而界面上看不出任何异常。现在明确提示，并把不认得的名字记录下来。
            self.log(f"⚠ 原来用的打印机「{saved or cur}」当前不可用，"
                     f"已临时改用「{names[0]}」，请确认后再开始任务")
            self.status_var.set(tf("⚠ 原打印机「{saved}」不可用，已临时改用「{now}」",
                                   saved=saved or cur, now=names[0]))
            cur = names[0]
        self.printer_var.set(cur)
        self.settings.set("打印机", cur)
        self.refresh_sources()

    def refresh_sources(self, blocking: bool = False):
        """刷新所选打印机支持的纸盒（默认同样不阻塞界面）。"""
        if blocking:
            self._apply_sources(printer.list_paper_sources(self.printer_var.get()))
            return
        if getattr(self, "_sources_busy", False):
            return
        self._sources_busy = True
        # 每轮查询带个序号：只认最后一轮的结果，避免连点「刷新」时
        # 先前发出的慢查询后回来，把新打印机的结果覆盖掉。
        self._sources_seq = getattr(self, "_sources_seq", 0) + 1
        seq = self._sources_seq
        name = self.printer_var.get()

        def work():
            try:
                got = self._query_with_timeout(
                    lambda: printer.list_paper_sources(name), self.PRINTER_QUERY_TIMEOUT)
            except Exception as exc:                       # noqa: BLE001
                self.q.put(("sources", ("err", str(exc), seq)))
                return
            self.q.put(("sources", ("timeout", None, seq) if got is None
                        else ("ok", got, seq)))

        threading.Thread(target=work, daemon=True).start()

    def _apply_sources(self, pairs):
        """把拿到的纸盒列表填进界面（**主线程**里调）。"""
        try:
            opts = ["打印机默认", "自动（按纸张大小）"]
            for bid, bname in (pairs or []):
                if bid == 0:
                    continue
                opts.append(bname)
            self._fill_source_options(opts)
            self.settings.set("纸张来源",
                              self._source_reverse.get(self.source_var.get(), opts[0]))
        except Exception as exc:
            # 纸盒枚举失败不影响打印（驱动会用默认纸盒），但要留一行日志，
            # 否则用户报"纸盒选项是空的"时完全没有线索。
            self.log(tf("读取打印机纸盒失败（将使用打印机默认纸盒）：{error}", error=exc))

    def open_printer_props(self):
        try:
            printer.open_printer_properties(self.printer_var.get())
        except Exception as exc:
            # 错误文案统一（2026-10-11 审计 3-D）：说清**哪一步**失败 + 原始信息 + 下一步，
            # 而不是甩一个标题叫「错误」的裸异常给用户猜。
            messagebox.showerror(tr("打开打印机属性失败"),
                                 f"{exc}" + HINT_RE + "换一台打印机再试，或到"
                                 "「设置 → 蓝牙和其他设备 → 打印机和扫描仪」"
                                 "里确认这台打印机还在、且驱动正常。")

    def print_test(self):
        try:
            msg = printer.print_test_page(self.printer_var.get())
            self.log("测试页：" + msg)
            messagebox.showinfo(tr("提示"), msg)
        except Exception as exc:
            messagebox.showerror(tr("打印测试页失败"),
                                 f"{exc}" + HINT_RE + "先确认打印机已开机、"
                                 "纸盒有纸、没有卡纸；也可以点「打印机属性」"
                                 "看一眼端口是否指向了正确的那台设备。")

    def open_env_check(self):
        """「帮助 → 打印环境自检…」：只开一个窗口，重复点就把已有窗口带到前面。"""
        dlg = getattr(self, "_envcheck_dlg", None)
        if dlg is not None:
            try:
                if dlg.winfo_exists():
                    dlg.deiconify()
                    dlg.lift()
                    dlg.focus_set()
                    return
            except Exception:
                pass
        self._envcheck_dlg = EnvCheckDialog(self.root, self.theme)

    def open_print_queue(self):
        """打开打印队列监控（默认停在你当前选的那台打印机上）。

        只开一个窗口：重复点菜单就把已有窗口带到前面，不叠一摞。
        """
        dlg = getattr(self, "_queue_dlg", None)
        if dlg is not None:
            try:
                if dlg.winfo_exists():
                    dlg.deiconify()
                    dlg.lift()
                    dlg.focus_set()
                    return
            except Exception:
                pass
        names = printer.list_printers()
        if not names:
            messagebox.showinfo(tr("提示"), tr("系统里没有找到打印机。"))
            return
        self._queue_dlg = PrintQueueDialog(self.root, names, self.printer_var.get(),
                                           self.theme)

    def edit_file_settings(self):
        if not self._guard_editing():
            return
        sel = self._selected_items()
        if not sel:
            messagebox.showinfo(tr("提示"), tr("请先在左侧选中一个文件"))
            return
        item = sel[0]
        dlg = FileSettingsDialog(self.root, item, self.settings, self.theme)
        result = dlg.show()
        if result is CANCELLED:
            # 用户点了取消（或直接关窗）：什么都不改。
            # 以前这里会把 result=None 当成"跟随全局"，把专属参数清掉。
            self.refresh_tree()
            self._on_select()
            return
        if result is None and item.override is not None:
            item.override = None
            self.log(tf("已清除专属参数：{name}", name=item.name))
        elif result is not None:
            item.override = result
            self.log(tf("已设置专属参数：{name}", name=item.name))
        self.refresh_tree()
        self._on_select()

    def clear_file_override(self):
        sel = self._selected_items()
        if not sel:
            return
        sel[0].override = None
        self.refresh_tree()
        self._on_select()

    def install_shell_menu(self):
        """给资源管理器加右键菜单（HKCU，不需要管理员）。"""
        try:
            from . import shellmenu
            shellmenu.install()
        except Exception as exc:                                   # noqa: BLE001
            messagebox.showerror(tr("右键菜单"), f"添加失败：{exc}")
            return
        self.log("已添加资源管理器右键菜单（文件/文件夹 → 右键 →"
                 "「用小可批量打印打开」）")
        messagebox.showinfo(
            tr("右键菜单"),
            "已添加。\n\n"
            "在资源管理器里选中文件或文件夹，右键就能看到"
            "「用小可批量打印打开」。\n"
            "Windows 11 默认折叠右键菜单，可能要再点一次「显示更多选项」。")

    def remove_shell_menu(self):
        try:
            from . import shellmenu
            shellmenu.remove()
        except Exception as exc:                                   # noqa: BLE001
            messagebox.showerror(tr("右键菜单"), f"移除失败：{exc}")
            return
        self.log(tr("已移除资源管理器右键菜单"))
        messagebox.showinfo(tr("右键菜单"), tr("已移除。"))

    def reset_settings(self):
        if not self._guard_editing():
            return
        if not messagebox.askyesno(tr("确认"), tr("恢复所有参数为默认值？")):
            return
        from .config import DEFAULT_SETTINGS
        self.settings = PrintSettings(dict(DEFAULT_SETTINGS))
        ok = save_settings(self.settings.data)
        # 界面上所有参数控件要立刻跟着回默认值：以前只改 self.settings，
        # 控件里还是旧值，之后随便哪个输入框失焦就把旧值又写回去了
        # （"恢复了默认，可看起来一项都没变"）。
        self._reload_setting_widgets()
        with contextlib.suppress(Exception):
            self.refresh_printers()
        self.refresh_tree()
        self._count_pages_async()
        messagebox.showinfo(tr("提示"), "已恢复默认设置" if ok
                            else "已恢复默认设置（但设置文件写入失败，重启后会丢失）")

    def toggle_theme(self):
        cur = self.settings.get("主题", "浅色")
        new = "深色" if cur == "浅色" else "浅色"
        self.settings.set("主题", new)
        self.apply_theme(new)

    def apply_theme(self, name: str):
        self.theme = THEMES.get(name, THEMES["浅色"])
        save_settings(self.settings.data)
        self._init_style()
        self._recolor_header()
        # 普通 Tk 控件不会自己跟着 ttk 样式变，靠登记表统一刷一遍
        self._recolor_plain()
        for cv in getattr(self, "_tab_canvases", []):
            try:
                cv.configure(background=self.theme["bg"])
            except Exception:
                pass
        try:
            self.tree.configure(style="Drop.Treeview" if getattr(self, "_dragging", False)
                                else "Treeview")
        except Exception:
            pass
        try:
            self.btn_theme.configure(text=self._theme_button_text())
        except Exception:
            pass
        # 标题栏（关闭/最小化那条）也跟着换色，不然深色界面顶着一条白色标题栏很割裂
        self._apply_window_chrome()
        # 下拉菜单和右键菜单是 Tk 自己画的，可以跟着主题走
        self._recolor_menus()
        self.status_var.set(tf("已切换为{name}主题", name=tr(name)))
        self.log(tf("已切换为{name}主题", name=tr(name)))

    def toggle_log(self):
        """显示 / 隐藏运行日志；按钮文字跟着当前状态走，不点也知道现在是什么状态。"""
        if self._log_shown:
            self.log_frame.pack_forget()
            self._log_shown = False
        else:
            self.log_frame.pack(fill="both", expand=False, padx=6, pady=(2, 4),
                                before=self.bottom_row)
            self._log_shown = True
        self._sync_log_button()
        self._sync_toolbar_state()

    def _log_button_text(self) -> str:
        shown = getattr(self, "_log_shown", True)
        return ("☰  " + tr("隐藏日志")) if shown else ("☰  " + tr("显示日志"))

    def _sync_log_button(self):
        btn = getattr(self, "btn_log", None)
        if btn is None:
            return
        # 不用 winfo_ismapped()：窗口还没真正显示出来时它一律返回 0，
        # 会让按钮一开始就写着"显示日志"（明明日志就在那儿）
        shown = getattr(self, "_log_shown", True)
        try:
            btn.configure(text=("☰  " + tr("隐藏日志")) if shown else ("☰  " + tr("显示日志")))
        except Exception:
            pass

    # -------------------------------------------------------------- 预览
    def preview_selected(self):
        if not self._guard_editing():
            return
        sel = self._selected_items()
        if not sel:
            messagebox.showinfo(tr("提示"), tr("请先选中一个文件"))
            return
        item = sel[0]
        key = self._preview_key(item)
        cached = self.preview_cache.get(key)
        if cached and os.path.exists(cached):
            PreviewWindow(self.root, cached, title=f"预览 · {item.name}", theme=self.theme)
            return
        # 转换 + 排版放到工作线程：以前整段在主线程同步跑，大 Word/Excel
        # 一预览界面就"未响应"，用户以为程序死了。
        self.status_var.set(tr("正在转换预览……"))
        with contextlib.suppress(Exception):
            self.root.config(cursor="watch")
        self.progress.configure(mode="indeterminate")
        with contextlib.suppress(Exception):
            self.progress.start(40)

        def work():
            pdf = ""
            try:
                s = item.effective(self.settings)
                # 参数必须传进去：以前 to_pdf 不传 settings，Excel 的缩放/导出范围
                # 在预览里永远不体现（用户看到的和实际打出来的不是一个东西）。
                pdf = converters.to_pdf(item.path, item.kind, s)
                doc = pdfops.layout_pdf(pdf, s, display_name=item.name, copies=1)
                pdfops.apply_page_numbers(doc, s)
                out = str(TMP_DIR / (f"预览_{safe_filename(Path(item.name).stem)}"
                                     f"_{next(self._preview_seq):04d}.pdf"))
                pdfops.save_pdf(doc, out)
                doc.close()
                # 走队列回主线程，**不要**在这里 `self.root.after(...)`：
                # 工作线程调 after 会抛 "main thread is not in main loop"
                # （主线程正卡在模态框里、或正在退出时），异常被吞掉就是
                # "点了预览没反应"。界面自己的 _poll_queue 才是安全通道。
                self.q.put(("preview", (item, key, out, None)))
            except Exception as exc:
                self.q.put(("preview", (item, key, None, exc)))
            finally:
                # 转换出来的中间 PDF 用完就删：预览窗口一直开着、反复点预览，
                # 以前每点一次就留一个中间件（二轮审查 A4）。
                # `pdf != item.path` 这层判断不能省：源文件自己也可能落在临时目录里，
                # 那就成了"把用户的源文件删掉"（实测踩过），绝不能发生。
                if pdf and converters.in_scratch(pdf) and \
                        os.path.abspath(pdf) != os.path.abspath(item.path):
                    with contextlib.suppress(Exception):
                        os.remove(pdf)
                        self._preview_temps.discard(pdf)

        threading.Thread(target=work, daemon=True).start()

    def _preview_key(self, item: FileItem) -> str:
        """预览缓存的键：路径 + 类型 + **当前生效参数的指纹**。

        以前只按路径缓存，改完参数再预览看到的还是旧效果（最典型的
        "参数改了没生效"）。
        """
        import json as _json
        try:
            s = item.effective(self.settings)
            fp = _json.dumps(s.data, sort_keys=True, ensure_ascii=False, default=str)
        except Exception:
            fp = ""
        return f"{item.path}|{item.kind}|{fp}"

    def _preview_ready(self, item, key, out, err):
        with contextlib.suppress(Exception):
            self.progress.stop()
            self.progress.configure(mode="determinate")
        with contextlib.suppress(Exception):
            self.root.config(cursor="")
        if err is not None:
            self.status_var.set(tr("预览失败"))
            messagebox.showerror(tr("预览失败"),
                                 f"{err}" + HINT_RE + "确认这个文件没有被"
                                 "别的程序占用；如果是加密 PDF，请先在上面"
                                 "填入打开密码。")
            return
        old = self.preview_cache.get(key)
        if old and old != out and not any(v == old for v in self.preview_cache.values()):
            with contextlib.suppress(Exception):
                os.remove(old)
        self.preview_cache[key] = out
        self._preview_temps.add(out)
        self.status_var.set(tr("预览已生成"))
        PreviewWindow(self.root, out, title=f"预览 · {item.name}", theme=self.theme)

    # -------------------------------------------------------------- 任务
    def log(self, msg: str):
        """写一行日志。

        走缓冲区：一次轮询里可能来几百条（300 个文件 ≈ 600 行），逐条 insert 还带
        `see("end")` 会把主线程拖住（实测单次轮询 97ms）。同一轮的消息一次性写进去。
        """
        self._log_buf.append(str(msg))
        if not self._in_poll and not self._flushing_logs:
            self._flush_logs()

    def _flush_logs(self):
        """把攒下的日志一次写进控件（顺带做 500 行截断与滚到底）。"""
        if not self._log_buf:
            return
        text = getattr(self, "log_text", None)
        if text is None:               # 控件还没建出来（极早期调用），留着稍后写
            return
        buf, self._log_buf = self._log_buf, []
        self._flushing_logs = True
        try:
            text.configure(state="normal")
            text.insert("end", "\n".join(buf) + "\n")
            lines = int(text.index("end-1c").split(".")[0])
            if lines > 500:
                text.delete("1.0", "100.0")
            text.see("end")
            text.configure(state="disabled")
        except tk.TclError:
            pass                        # 窗口正在关闭
        finally:
            self._flushing_logs = False

    def _count_pages_async(self):
        """后台统计 PDF 页数，结果通过队列回到界面线程填「页数」列。"""
        if getattr(self, "_counting", False):
            return                      # 上一个还在数就不重复起线程
        self._counting = True

        def work():
            try:
                for item in list(self.items):
                    if item.kind != "PDF":
                        continue
                    try:
                        n = pdfops.count_pages(item.path)
                    except Exception as exc:
                        # 单个文件数不出来（文件被删/加密）不能把整轮统计打断，
                        # 以前这里一抛异常后面所有文件的页数就永远停空着。
                        self.q.put(("log", f"统计页数失败：{item.name}（{exc}）"))
                        continue
                    self.q.put(("pages", (item, n)))
            except Exception as exc:
                self.q.put(("log", f"统计页数时出错（已跳过）：{exc}"))
            finally:
                self._counting = False

        threading.Thread(target=work, daemon=True).start()

    def _commit_focused_entry(self):
        """让当前正在编辑的输入框失焦，把刚敲的值写进参数。

        按 F5（或点「开始任务」）时焦点还在输入框里，FocusOut 不触发，
        刚输入的「页码范围 / 水印文字 / PDF 标题」就被丢掉、按旧值执行。
        """
        try:
            w = self.root.focus_get()
            if w is not None and w is not self.root:
                self.root.focus_set()
                self.root.update_idletasks()
        except Exception:
            pass

    def start_job(self, only_pending: bool = False, skip_confirm: bool = False):
        if self.running:
            return
        self._commit_focused_entry()
        if not self.items:
            messagebox.showinfo(tr("提示"), tr("请先添加要打印的文件"))
            return
        items = self.items
        if only_pending:
            # 「重跑未成功项」：只跑失败/没跑到的，已成功的绝不重打（重复出纸最恼火）
            items = pending_items(self.items)
            if not items:
                messagebox.showinfo(tr("提示"), tr("列表里没有未成功的文件，不需要重跑。"))
                return
            skipped = len(self.items) - len(items)
            self.log(f"只重跑未成功项：本次跑 {len(items)} 个文件"
                     + (f"，跳过 {skipped} 个已成功的（不会重打）" if skipped else ""))
        mode = self.settings.get("输出模式", "")
        # 勾了「合并成一个文件输出」时，「发送到打印机」也要落在「合并输出文件」上，
        # 所以那个文件名同样必须先填好（2026-10-11）
        _needs_out_file = list(self._MERGE_FILE_MODES)
        if mode == "发送到打印机" and self.settings.get("合并成一个文件输出", False):
            _needs_out_file.append("发送到打印机")
        if mode in _needs_out_file:
            if not self.settings.get("输出文件"):
                messagebox.showwarning(tr("提示"), tr("请先设置合并输出的 PDF 文件名"))
                return
        if mode in ("发送到打印机", "合并为一个 PDF 并打印"):
            if not self.settings.get("打印机"):
                messagebox.showwarning(tr("提示"), tr("请先选择打印机"))
                return
            pr = str(self.settings.get("打印机", ""))
            _merge_one = bool(self.settings.get("合并成一个文件输出", False))
            if mode == "发送到打印机" and _merge_one:
                self.log(f"已勾选「合并成一个文件输出」：先把 {len(items)} 个文件合成一个 PDF "
                         f"写入「{self.settings.get('输出文件')}」，再交给「{pr}」。")
            elif printer.is_virtual_printer(pr) and mode == "发送到打印机":
                if printer.writes_pdf_file(pr):
                    self.log(f"「{pr}」是打印到文件的虚拟打印机，程序会直接把 PDF 写到"
                             f"「输出目录\\虚拟打印机输出\\」并按原文件命名，"
                             f"不经过打印机驱动、不会弹「另存为」。")
                else:
                    self.log(f"「{pr}」是虚拟打印机，程序会自动给每个文件填好文件名，"
                             f"输出到「输出目录\\虚拟打印机输出\\」，不会弹保存对话框。")
            # 真实打印机 + 文件多 + 没勾「不等待」：提示一句这个开关能省掉大部分等待
            # （2026-10-11：打印慢的抱怨多半来自"每个文件都要等打印机回话"）。
            if (mode in ("发送到打印机", "合并为一个 PDF 并打印")
                    and not printer.is_virtual_printer(pr)
                    and len(items) >= 8
                    and not self.settings.get("打印后不等待", False)):
                self.log("提示：文件比较多，程序默认会等打印机把每个作业交完再继续。"
                         "想让列表跑得更快，可以勾上「打印后不等待」"
                         "（在「输出选项」页）—— 提交后就接着处理下一个，"
                         "打印由 Windows 后台接着做。")
        if mode not in ("发送到打印机", "合并为一个 PDF 并打印"):
            # 2026-10-11 真实反馈补上：默认「输出方式」就是只出 PDF，
            # 用户点开始后一张纸都没出来、打印机还被置灰，以为软件坏了。
            # 这条必须先说清楚，且给出去哪改。
            #
            # ⚠ `skip_confirm`：命令行 `--start` 那一类**无人值守**的调用必须跳过这个
            # 确认框 —— 它是模态的，没人点就永远停在这儿，任务根本不会开始
            # （2026-10-11 实测：CLI --start 跑完 12 秒也没产出，就是这个框挂在那儿）。
            # 手动点「开始」、按 F5、菜单调用都不传这个参数，确认照旧弹。
            if skip_confirm:
                self.log("命令行自动开始：已跳过「本次不会打印」确认框"
                         f"（当前输出方式「{mode}」只生成 PDF，不发打印机）")
            elif not messagebox.askyesno(
                    tr("本次不会打印"),
                    f"当前「输出方式」是「{mode}」—— 只会生成 PDF 文件，不会发到打印机。\n\n"
                    f"要真的打印：把「输出方式」改成「发送到打印机」，再点开始。\n\n"
                    f"要先只生成 PDF 吗？"):
                self.log(tr("已取消：当前输出方式不会打印，用户选择了先不执行。"))
                return
        self.cancel_event.clear()
        self.pause_event.clear()
        self.running = True
        self._sync_menu_states()
        self.btn_start.configure(state="disabled")
        self.btn_cancel.configure(state="normal")
        self.btn_pause.configure(state="normal", text=tr("⏸  暂停"))
        self.progress["value"] = 0
        # 任务运行期间锁住会改变"这一单内容"的操作：改参数（引擎已按开始时的
        # 快照跑，改了不会生效、只会让人误会）、增删/清空列表、上移下移。
        self._set_editing_enabled(False)
        if not save_settings(self.settings.data):
            self.log(tr("⚠ 设置保存失败，本次参数只对当前运行有效"))
        self._worker_thread = threading.Thread(target=self._run_worker, args=(items,),
                                               daemon=True)
        self._worker_thread.start()

    def _set_editing_enabled(self, enabled: bool) -> None:
        """任务运行中禁止改动列表与参数（引擎按开始时的快照执行）。

        真正的置灰逻辑集中在 _sync_toolbar_state（它看 self.running），
        这里只负责把状态同步一下，外加挡掉快捷键与拖放。
        """
        self._editing_locked = not enabled
        with contextlib.suppress(Exception):
            self._sync_toolbar_state()

    def _run_worker(self, items):
        try:
            eng = engine.Engine(
                items, self.settings,
                on_log=lambda m: self.q.put(("log", m)),
                on_progress=lambda a, b, t: self.q.put(("progress", (a, b, t))),
                on_file_state=lambda item, st: self.q.put(("state", (item, st))),
                should_cancel=lambda: self.cancel_event.is_set(),
                should_pause=lambda: self.pause_event.is_set(),
            )
            result = eng.run()
            self.q.put(("done", result))
        except engine.JobCancelled:
            self.q.put(("cancelled", None))
        except Exception:
            import traceback
            self.q.put(("error", traceback.format_exc(limit=3)))

    def toggle_pause(self):
        """暂停 / 继续。暂停只在文件之间生效，当前这个文件会做完。"""
        if not self.running:
            return
        if self.pause_event.is_set():
            self.pause_event.clear()
            self.btn_pause.configure(text=tr("⏸  暂停"))
            self.status_var.set(tr("继续执行……"))
            self.log(tr("▶ 已点「继续」，任务继续执行"))
        else:
            self.pause_event.set()
            self.btn_pause.configure(text=tr("▶ 继续"))
            self.status_var.set(tr("已暂停（点「继续」恢复；当前文件会先处理完）"))
            self.log(tr("⏸ 已点「暂停」，当前文件处理完后停下"))

    def _job_finished(self):
        """一次任务收尾时的按钮归位。"""
        self.running = False
        self._sync_menu_states()
        self.pause_event.clear()
        self.cancel_event.clear()
        self.btn_start.configure(state="normal")
        self.btn_cancel.configure(state="disabled")
        self.btn_pause.configure(state="disabled", text=tr("⏸  暂停"))
        self._set_editing_enabled(True)      # 解锁列表与参数

    def _sync_menu_states(self):
        """按当前状态置灰「任务」菜单里的项（2026-10-11 审计 3-D）。

        以前这些菜单项**永远可点**：没任务时点「取消任务」什么都不会发生，
        任务跑着还能点「开始任务」——用户以为点了没反应，其实是根本不该点。
        按钮那边早就按 running 置灰了，菜单漏了同一套规则。
        """
        m = getattr(self, "_menu_task", None)
        if m is None:
            return
        busy = bool(getattr(self, "running", False))
        for label, enabled in ((tr("开始任务（F5）"), not busy),
                               (tr("暂停 / 继续（F9）"), busy),
                               (tr("取消任务"), busy)):
            try:
                m.entryconfig(label, state="normal" if enabled else "disabled")
            except Exception:                                     # noqa: BLE001
                pass          # 菜单项改名/没建好都不该把主流程带崩

    def cancel_job(self):
        if self.running:
            self.cancel_event.set()
            self.pause_event.clear()        # 暂停中也能取消
            self.btn_pause.configure(state="disabled")
            self.status_var.set(tr("正在取消……"))

    def _on_escape(self, _event=None):
        """Esc：有任务在跑就取消，没任务时什么都不做（2026-10-11 审计 3-D）。

        为什么值得加：纯键盘操作的用户原来只能靠鼠标去点「取消」按钮；
        而长任务（几百个文件）恰恰是最需要"马上停"的场景。
        没任务时保持空操作，避免误触；过滤框自己的 Esc 是控件级绑定，
        先于窗口级触发，不受影响（自测里有断言）。
        """
        if self.running:
            self.cancel_job()
            return "break"        # 拦住后续 Esc 处理，避免"取消"与别的动作一起发生
        return None

    def _poll_inbox(self):
        """收第二个进程转交的文件，并把窗口带到前面（单实例锁）。

        只在窗口**完全建好之后**才收：__init__ 里会同步跑一次 _poll_queue，
        那一轮控件刚落地，不适合立刻往列表里塞文件（见 _inbox_ready）。
        """
        if not getattr(self, "_inbox_ready", False):
            return
        try:
            from . import single_instance
            records = single_instance.poll_inbox()
        except Exception:                                          # noqa: BLE001
            return                     # 收件是增值功能，坏了绝不能影响打印
        if not records:
            return
        files: list[str] = []
        for rec in records:
            files.extend(rec.get("files") or [])
        self._bring_to_front()
        if files:
            self.log(tf("已收到另一个窗口转交的 {n} 个文件", n=len(files)))
            # _add 自带「任务进行中」保护：正在打印时会拒绝并提示，不会插队
            self._add(files)
        else:
            self.log(tr("已切换到本窗口（程序只开一个窗口，不会重复启动）"))

    def _bring_to_front(self):
        """把主窗口置前。Windows 不让后台进程直接抢前台，短暂 topmost 最稳。"""
        def _reset():
            try:
                self.root.wm_attributes("-topmost", False)
            except Exception:
                pass            # 窗口可能已经关了

        try:
            self.root.deiconify()
            self.root.lift()
            self.root.focus_set()
            self.root.wm_attributes("-topmost", True)
            self.root.after(600, _reset)
        except Exception:
            pass

    def _poll_queue(self):
        try:
            # 这一轮里的日志先攒着（见 log()），处理完整轮消息再一次性写进控件
            self._in_poll = True
            self._poll_inbox()
            # 子线程里的未捕获异常只能"排队"，由这里的主循环负责弹出来
            # （子线程直接碰 Tk 会挂死界面，详见 app/errlog.py）
            errlog.pump()
            while True:
                kind, payload = self.q.get_nowait()
                if kind == "log":
                    self.log(payload)
                elif kind == "status":
                    # ⚠ 2026-10-11：后台线程的"就绪"会把**更重要的警告**盖掉。
                    # 实测（`自测_启动不卡.py` 偶发红，探针复现 4 遍里 3 遍）：
                    # 开窗时枚举打印机超时 → 状态栏刚写成「⚠ 打印机列表读取超时（可点
                    # 「刷新」重试）」，紧接着 `_detect_office_async()` 的
                    # ("status", "就绪") 被处理，状态栏又变回"就绪" ——
                    # 用户只看到"就绪"，根本不知道打印机列表没读出来。
                    # "就绪"只是"没事"的默认值，不许覆盖 ⚠ 开头的警告。
                    if payload == "就绪" and str(self.status_var.get()).startswith("⚠"):
                        continue
                    self.status_var.set(
                        tr(payload) if isinstance(payload, str) else payload)
                elif kind == "progress":
                    a, b, t = payload
                    self.progress["value"] = int(a * 100 / max(b, 1))
                    self.status_var.set(t)
                elif kind == "state":
                    item, st = payload
                    item.status = st
                    try:
                        self.tree.set(item.iid, "状态", tr(st))
                        if item.pages:
                            self.tree.set(item.iid, "页数", item.pages)
                    except Exception:
                        pass
                elif kind == "pages":
                    item, n = payload
                    item.pages = n
                    try:
                        self.tree.set(item.iid, "页数", n)
                    except Exception:
                        pass
                elif kind == "expanded":
                    inner, problems = payload
                    n = self._add_paths(inner)
                    if n:
                        self.status_var.set(tf("已添加 {added} 个文件，共 {total} 个",
                                               added=n, total=len(self.items)))
                        self._count_pages_async()
                    else:
                        self.status_var.set(tr("就绪"))
                    for p, why in problems[:3]:        # 最多弹三个，别刷屏
                        title = Path(p).name if p else "压缩包"
                        messagebox.showwarning(tr("压缩包"), f"{title} 展开失败：{why}")
                elif kind == "preview":
                    self._preview_ready(*payload)
                elif kind == "done":
                    self._job_finished()
                    self.progress["value"] = 100
                    res = payload
                    self.last_result = res
                    self.status_var.set(res["摘要"])
                    self.log(res["摘要"])
                    outputs = res.get("输出") or []
                    msg = ((f"{res['摘要']}\n\n输出文件：\n" + "\n".join(outputs[:5]))
                           if outputs else res["摘要"])
                    # 完成弹窗改成中文按钮的自定义对话框：一个窗口里同时给出
                    # 「查看打印队列」「打开输出目录」「只重跑未成功项」。
                    # 回调式、不用 wait_window，主循环的 _poll_queue 照常跑。
                    pending_n = (len(pending_items(self.items))
                                 if res.get("失败数") else 0)
                    TaskDoneDialog(
                        self.root, msg, self.theme,
                        on_queue=self.open_print_queue,
                        on_rerun=(lambda: self.start_job(only_pending=True))
                        if pending_n else None,
                        rerun_count=pending_n,
                        on_open_output=(lambda: self._open_path(
                            str(Path(outputs[0]).parent))) if outputs else None,
                        failed=bool(res.get("失败数")))
                elif kind == "cancelled":
                    self._job_finished()
                    self.status_var.set(tr("已取消"))
                    self.log(tr("任务已取消"))
                elif kind == "error":
                    self._job_finished()
                    self.log("发生错误：" + str(payload))
                    messagebox.showerror(tr("错误"), str(payload)[:800])
                elif kind == "printers":
                    # 后台线程问出来的打印机列表（开窗时不再同步等系统）
                    state, got = payload
                    self._printers_busy = False
                    if state == "ok":
                        names, default = got
                        self._apply_printer_list(names, default)
                    elif state == "timeout":
                        self.log(f"⚠ 读取打印机列表超过 {self.PRINTER_QUERY_TIMEOUT:.0f} 秒没有响应"
                                 "——多半是网络打印机没开机、或者打印后台卡住了。"
                                 "先沿用上次选的打印机，等打印机就绪后点「刷新」再试。")
                        self.status_var.set(tr("⚠ 打印机列表读取超时（可点「刷新」重试）"))
                    else:
                        self.log(tf("读取打印机列表失败（可点「刷新」重试）：{error}",
                                    error=got))
                        self.status_var.set(tr("⚠ 读取打印机列表失败（可点「刷新」重试）"))
                elif kind == "sources":
                    state, got, seq = payload
                    if seq != getattr(self, "_sources_seq", 0):
                        continue       # 过期结果（用户又换了打印机 / 点了刷新）
                    self._sources_busy = False
                    if state == "ok":
                        self._apply_sources(got)
                    elif state == "timeout":
                        self.log(f"⚠ 读取打印机纸盒超过 {self.PRINTER_QUERY_TIMEOUT:.0f} 秒没有响应，"
                                 "先按「打印机默认」走")
                    else:
                        self.log(tf("读取打印机纸盒失败（将使用打印机默认纸盒）：{error}",
                                    error=got))
        except queue.Empty:
            pass
        except Exception as exc:
            # 任何一个 handler 抛异常，以前都会让定时器**不再续订**：
            # 日志/进度/状态/完成回调全部静默失效，running 卡在 True
            # （开始按钮永久灰、取消按钮永久可点），极难排查。
            # 现在捕下来、记里日志、照常续订。
            with contextlib.suppress(Exception):
                self.log(tf("界面轮询处理消息时出错（已忽略并继续）：{error}", error=exc))
        finally:
            # 日志一次性写进去（本轮可能攒了几百条），再续订下一次轮询
            self._in_poll = False
            self._flush_logs()
            # 从下一轮起才允许收「另一个进程转交的文件」：__init__ 里会同步
            # 跑一次本函数，那一轮窗口还没进事件循环，不适合改文件列表。
            self._inbox_ready = True
            # 记下定时器 id：窗口关掉之后要取消，否则 Tk 会报
            # "invalid command name ..._poll_queue"（关闭时刷一屏红字，很难看）
            if not getattr(self, "_closing", False):
                try:
                    # 万一窗口不是走 on_close 关的（测试里直接 destroy、或异常退出），
                    # _closing 还是 False —— 这里再问一句「窗口还在吗」，别把定时器
                    # 续到一个已经没了的解释器上（Tcl 会在 stderr 刷红字）。
                    if self.root.winfo_exists():
                        self._poll_after_id = self.root.after(120, self._poll_queue)
                except tk.TclError:
                    pass

    def _cancel_poll(self):
        """关窗前停掉轮询定时器。"""
        self._closing = True
        aid = getattr(self, "_poll_after_id", None)
        if aid:
            try:
                self.root.after_cancel(aid)
            except Exception:
                pass
            self._poll_after_id = None

    # -------------------------------------------------------------- 任务列表存取
    def export_report(self):
        """把本次任务结果导出成中文文本报告（留档用）。"""
        res = getattr(self, "last_result", None)
        if not res:
            messagebox.showinfo(tr("提示"), tr("还没有可导出的任务结果，请先执行一次任务"))
            return
        path = filedialog.asksaveasfilename(title=tr("导出任务报告"), defaultextension=".txt",
                                            filetypes=[("文本文件", "*.txt")],
                                            initialdir=str(OUT_DIR),
                                            initialfile="打印任务报告.txt")
        if not path:
            return
        lines = ["小可批量打印助手 —— 任务报告",
                 "=" * 40,
                 f"输出方式：{self.settings.get('输出模式', '')}",
                 f"打印机　：{self.settings.get('打印机', '') or '（未指定）'}",
                 f"成功 {res['成功数']} 个，失败 {res['失败数']} 个，预计用纸约 {res['预计用纸']} 张",
                 f"耗时 {res['耗时']:.1f} 秒",
                 ""]
        if res.get("合并文件"):
            lines.append(f"合并输出：{res['合并文件']}")
        if res.get("输出"):
            lines.append("输出文件：")
            lines += ["  " + o for o in res["输出"][:50]]
        lines += ["", "逐文件明细："]
        for d in res.get("明细", []):
            flag = "成功" if d.ok else "失败"
            lines.append(f"  [{flag}] {Path(d.file_path).name}"
                         f"（{d.pages} 页）{(' —— ' + d.message) if d.message else ''}")
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write("\n".join(lines))
            self.log(tf("任务报告已导出：{path}", path=path))
            messagebox.showinfo(tr("完成"), f"报告已导出：\n{path}")
        except Exception as exc:
            messagebox.showerror(tr("导出任务报告失败"),
                                 f"{exc}" + HINT_RE + "换一个保存位置"
                                 "（比如桌面），或确认目标文件没有正被"
                                 "记事本 / Excel 打开。")

    def save_task(self):
        if not self.items:
            messagebox.showinfo(tr("提示"), tr("列表为空"))
            return
        path = filedialog.asksaveasfilename(title=tr("保存任务列表"), defaultextension=".json",
                                            filetypes=[("任务列表", "*.json")], initialdir=str(DATA_DIR))
        if not path:
            return
        import json
        data = {"文件": [i.to_dict() for i in self.items], "全局参数": self.settings.data}
        try:
            # 先写临时文件再替换：磁盘满 / 被占用时不会留下半截 JSON
            # （以前这里完全没有 try，写失败会直接把异常抛到 Tk 回调里）
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            os.replace(tmp, path)
        except Exception as exc:
            messagebox.showerror(tr("保存失败"), f"任务列表保存失败：{exc}")
            return
        self.log(tf("任务列表已保存：{path}", path=path))

    def _reload_history_batch(self, paths) -> bool:
        """「打印历史 → 重新打印这一批」：只替换当前列表，**不自动开始任务**。

        打印是要出纸/耗时的动作，所以让用户确认参数后自己点「开始任务」；
        历史里只存了源文件路径，参数一律沿用当前设置。
        """
        if not self._guard_editing():
            return False
        exist = [str(p) for p in (paths or []) if p and os.path.isfile(str(p))]
        if not exist:
            messagebox.showwarning(tr("文件已不在"), tr("这一批文件现在一个都找不到了。"))
            return False
        backup = list(self.items)
        self.items = []
        try:
            self._add(exist)        # 内部会去重、建 FileItem、刷列表、统计页数
        except Exception as exc:                                   # noqa: BLE001
            self.items = backup
            self.refresh_tree()
            messagebox.showerror(tr("载入失败"), f"没能载入这一批：{exc}")
            return False
        self._count_pages_async()
        self.log(f"已从打印历史载入 {len(self.items)} 个文件"
                 "（确认参数后点「开始任务」才会打印，现在不会出纸）")
        self.status_var.set(tf("已从历史载入 {n} 个文件", n=len(self.items)))
        return True

    def load_task(self):
        if not self._guard_editing():
            return
        path = filedialog.askopenfilename(title=tr("载入任务列表"), filetypes=[("任务列表", "*.json")],
                                          initialdir=str(DATA_DIR))
        if not path:
            return
        import json
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                raise ValueError("不是任务列表文件（顶层不是对象）")
            items = []
            bad = 0
            for d in data.get("文件", []) or []:
                try:
                    items.append(FileItem.from_dict(d))
                except Exception:
                    bad += 1
            # 先把新列表拼好再替换：以前直接 self.items = [] 之后就往里填，
            # 中途抛错会把用户当前正在编辑的列表**清空**掉，救不回来。
            self.items = items
            gp = data.get("全局参数")
            if isinstance(gp, dict):
                merged = dict(self.settings.data)
                merged.update(gp)
                self.settings = PrintSettings(merged)
                self._reload_setting_widgets()
            self.refresh_tree()
            self._count_pages_async()
            note = tf("，跳过 {bad} 条无法识别的记录", bad=bad) if bad else ""
            self.log(tf("已载入任务列表：{path}（{n} 个文件{note}）",
                        path=path, n=len(self.items), note=note))
            if bad:
                self.status_var.set(tf("载入完成，有 {bad} 条记录无法识别已跳过", bad=bad))
        except Exception as exc:
            messagebox.showerror(tr("载入失败"), f"载入失败（当前列表未改动）：{exc}")

    def _reload_setting_widgets(self):
        """把参数控件刷新成当前 self.settings 的值。

        载入任务 / 恢复默认 / 套用场景之后都要调：不然控件里还是旧值，
        之后随便哪个输入框失焦，就会把旧值写回设置，覆盖刚载入的参数。
        """
        for key, var in getattr(self, "vars", {}).items():
            if var is None:
                continue
            with contextlib.suppress(Exception):
                cur = self.settings.get(key, "")
                if isinstance(var, tk.BooleanVar):
                    var.set(bool(cur))
                else:
                    rev = getattr(self, "_combo_reverse", {}).get(key)
                    if rev is not None:
                        var.set(rev.get(str(cur), tr(str(cur))))
                    else:
                        var.set(str(cur))
        # 不登记在 self.vars 里的几个特殊控件
        for attr, key in (("printer_var", "打印机"), ("source_var", "纸张来源"),
                          ("reverse_var", "反向顺序")):
            var = getattr(self, attr, None)
            if var is None:
                continue
            with contextlib.suppress(Exception):
                cur = self.settings.get(key, "")
                var.set(bool(cur) if isinstance(var, tk.BooleanVar) else str(cur))
        with contextlib.suppress(Exception):
            self.refresh_sources()

    # -------------------------------------------------------------- 退出
    def on_close(self):
        if self.running:
            note = "（任务当前处于暂停状态）" if self.pause_event.is_set() else ""
            if not messagebox.askyesno(
                    tr("任务还没结束"),
                    f"任务还在进行中{note}，现在关闭会中断正在处理的文件。\n\n确定要关闭吗？"):
                return
            self.cancel_event.set()
            self.pause_event.clear()      # 解除暂停，让工作线程能退出
            # 等工作线程自己收尾（引擎的 finally 里会退 Office、清中间文件）。
            # 以前不等就 root.destroy()：daemon 线程被硬杀，engine.run 的 finally
            # 可能来不及跑 → 后台留下隐藏的 Word/Excel 进程或半截输出文件。
            self.log(tr("正在等待当前文件处理完并收尾……"))
            with contextlib.suppress(Exception):
                self.root.update_idletasks()
            worker = getattr(self, "_worker_thread", None)
            if worker is not None and worker.is_alive():
                worker.join(timeout=20)
                if worker.is_alive():
                    self.log(tr("⚠ 收尾超时（20 秒），仍有关闭；后台可能残留 Office 进程"))
        # 兜底：万一任务线程已经没了但缓存里还留着进程，只退**本线程**能管的那些
        try:
            converters.release_com_apps(thread_id=threading.get_ident())
        except Exception:
            pass
        self._cancel_poll()
        # 预览生成的中间 PDF 落在 data\temp，关软件时一并清掉（以前一直留着，
        # 每预览一次多一个文件）
        for p in list(getattr(self, "_preview_temps", ())):
            with contextlib.suppress(Exception):
                os.remove(p)
        self.preview_cache.clear()
        if not save_settings(self.settings.data):
            self.log(tr("⚠ 设置保存失败（下次启动会是默认值）"))
        # 关闭前把**所有**挂起的 after 回调取消（2026-10-11 审计 3-D）。
        # 以前只取消了轮询那一个：列宽自适应的重试、启动时的延迟回调等还挂着，
        # root.destroy() 之后 Tcl 再去执行它们就会打印
        # `invalid command name "..."`（("after" script)）—— 用户看到一屏红字
        # 会以为软件崩了，实际功能没事，纯噪音。
        self._cancel_pending_after()
        self.root.destroy()

    def _cancel_pending_after(self):
        """取消当前解释器里所有挂起的 after 回调（在 destroy 之前调用）。"""
        try:
            ids = self.root.tk.splitlist(self.root.tk.call("after", "info"))
        except Exception:                                         # noqa: BLE001
            return
        for aid in ids:
            with contextlib.suppress(Exception):
                self.root.after_cancel(aid)
