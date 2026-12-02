# -*- coding: utf-8 -*-
"""设置页签滚动自测：不许「滑出一片空白」（2026-11-17 用户反馈回归）。

用户反馈：标签栏下面能滚出一大片什么都没有的空白。根因不是控件排错，
而是 _scroll_tab() 直接把 scrollregion 设成 canvas.bbox("all")：
  · 内容比画布矮时，滚动区域反而比可视区小，Tk 会把内容顶下去 / 允许滚过头；
  · 内容放得下时滚动条也一直挂着，明摆着邀请用户去滑；
  · 滚轮用 bind_all，滚文件列表 / 日志时会把设置页签悄悄滚走。
修复后：scrollregion 顶部恒为 0、高度至少等于画布；内容放得下就收起滚动条；
滚轮只在指针确实落在本页签里、且真有内容被遮住时才生效。

退出码：0 = 全部通过，1 = 有断言失败。需要 tkinter（用项目 venv 跑）。
只开一个真实 Tk 窗口做布局测量，不打印；切换主题后会还原成原来的值。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
os.chdir(str(BASE))

PASSED = 0
FAILED = 0


def check(name: str, cond: bool, extra: str = ""):
    global PASSED, FAILED
    print(("  [通过] " if cond else "  [失败] ") + name
          + ((" —— " + extra) if extra else ""))
    if cond:
        PASSED += 1
    else:
        FAILED += 1
    return bool(cond)


print("=== 1. 源码接线：四道闸门都在 ===")
src = (BASE / "app" / "ui_main.py").read_text(encoding="utf-8")
body = src[src.index("def _scroll_tab"):src.index("def _combo")]
check("scrollregion 顶部写死 0、高度取内容和画布的较大者",
      "scrollregion=(0, 0, w, total)" in body and "max(ih, h)" in body,
      "不许再用 bbox('all') 当 scrollregion")
check("内容放得下时收起滚动条", "grid_remove()" in body and "need_scroll" in body)
check("会把无效的旧滚动位置夹回顶部", "canvas.canvasy(0)" in body
      and "yview_moveto(0.0)" in body)
check("滚轮先确认指针在本页签里", "_in_this_tab" in body
      and "winfo_containing" in body)
check("不再把 bbox('all') 直接塞进 scrollregion",
      "scrollregion=canvas.bbox" not in body)

import tkinter as tk  # noqa: E402
from tkinter import ttk  # noqa: E402

from main import _set_dpi_aware  # noqa: E402

_set_dpi_aware()
from app.ui_main import MainWindow  # noqa: E402

root = tk.Tk()
app = None


def settle(n: int = 8) -> None:
    for _ in range(n):
        root.update()


def region_parts(cv):
    return [int(float(v)) for v in str(cv.cget("scrollregion")).split()]


def assert_sane(tag: str, cv) -> None:
    """任意状态下都不许出现「上方空白」和「滚过头」。"""
    reg = region_parts(cv)
    h = max(1, cv.winfo_height())
    inner = cv.winfo_children()[0]
    ih = max(1, inner.winfo_reqheight())
    check(f"{tag}：滚动区域顶部为 0", len(reg) == 4 and reg[1] == 0, str(reg))
    check(f"{tag}：滚动区域不比画布矮", len(reg) == 4 and reg[3] >= h,
          f"region={reg} canvas_h={h}")
    check(f"{tag}：内容贴着页签顶部（canvasy(0)=0）",
          abs(cv.canvasy(0)) <= 1, f"canvasy(0)={cv.canvasy(0)}")
    check(f"{tag}：滚动条只在真有遮挡时出现",
          bool(_vsb(cv).winfo_manager()) == (ih > h + 1),
          f"inner_h={ih} canvas_h={h}")


def _vsb(cv):
    """页签外框里那条垂直滚动条。"""
    outer = cv.master
    for w in outer.winfo_children():
        if isinstance(w, ttk.Scrollbar):
            return w
    raise AssertionError("找不到页签滚动条")


errors = []
try:
    app = MainWindow(root)
    root.geometry("1400x900+0+0")
    settle(14)

    print("\n=== 2. 五个页签的初始布局 ===")
    for i, cv in enumerate(app._tab_canvases):
        app.nb.select(i)
        settle(8)
        assert_sane(f"页签{i}", cv)

    print("\n=== 3. 改窗口大小 / 切主题 / 切页签，都不许滑出空白 ===")
    cv = app._tab_canvases[0]
    app.nb.select(0)
    for geo in ("1100x700", "1900x1200", "1000x600", "1600x1000"):
        root.geometry(geo + "+0+0")
        settle(14)
        assert_sane(f"尺寸 {geo}", cv)
    orig_theme = app.settings.get("主题", "浅色")
    other_theme = "深色" if orig_theme == "浅色" else "浅色"
    app.apply_theme(other_theme)
    settle(14)
    assert_sane("切换主题", cv)
    app.apply_theme(orig_theme)
    settle(14)
    assert_sane("主题还原", cv)
    for i in (1, 2, 3, 4, 0):
        app.nb.select(i)
        settle(8)
        assert_sane(f"切到页签{i}", cv)

    print("\n=== 4. 滚到底之后再拉高窗口，不能把内容顶到下面 ===")
    root.geometry("1000x600+0+0")
    settle(14)
    cv.yview_moveto(1.0)
    settle(4)
    check("矮窗口确实还能往下滚", cv.canvasy(0) > 0, f"canvasy(0)={cv.canvasy(0)}")
    root.geometry("1900x1200+0+0")
    settle(14)
    assert_sane("滚到底后拉高", cv)
    check("内容放得下时滚动条已收起", not _vsb(cv).winfo_manager())

    print("\n=== 5. 注入畸形滚动区域，一次布局同步就该修回正常 ===")
    w = cv.winfo_width()
    cv.configure(scrollregion=(0, -150, w, 2200))   # 负顶 + 远超内容的高度
    check("畸形区域确实注入了", region_parts(cv) == [0, -150, w, 2200],
          str(region_parts(cv)))
    cv.event_generate("<Configure>")       # 触发 _sync_region
    settle(6)
    reg = region_parts(cv)
    ih = max(1, cv.winfo_children()[0].winfo_reqheight())
    h = max(1, cv.winfo_height())
    check("顶部被修回 0", reg[1] == 0, str(reg))
    check("高度被修回 max(内容, 画布)", reg[3] == max(ih, h),
          f"region={reg} inner_h={ih} canvas_h={h}")
    check("不会残留虚高区域（滑不出空白）", reg[3] < 2200, str(reg))
    check("内容仍贴着页签顶部", abs(cv.canvasy(0)) <= 1,
          f"canvasy(0)={cv.canvasy(0)}")

    print("\n=== 6. 滚轮不再误伤：放得下不滚、别处滚也不带走页签 ===")
    cv.yview_moveto(0.0)
    root.geometry("1900x1200+0+0")          # 内容放得下
    settle(14)
    cv.event_generate("<Enter>")           # 装上全局滚轮绑定
    settle(2)
    check("进入页签后确实挂上了滚轮绑定", bool(cv.bind_all("<MouseWheel>")))
    before = cv.yview()
    app.tree.event_generate("<MouseWheel>", delta=-120, x=5, y=5)
    cv.event_generate("<MouseWheel>", delta=-120, x=5, y=5)
    settle(4)
    check("内容放得下时，滚轮滚不出任何空白", cv.yview() == before,
          f"before={before} after={cv.yview()}")
    check("canvasy(0) 仍是 0", abs(cv.canvasy(0)) <= 1)

    root.geometry("1000x600+0+0")          # 内容放不下，滚动条回来
    settle(14)
    check("内容放不下时滚动条重新出现", bool(_vsb(cv).winfo_manager()))
    before = cv.yview()
    app.tree.event_generate("<MouseWheel>", delta=-120, x=5, y=5)
    settle(4)
    check("在文件列表上滚滚轮，页签纹丝不动", cv.yview() == before,
          f"before={before} after={cv.yview()}")
    # 正对照：同样是在滚滚轮，指针落回页签里就必须能滚。
    # 没有这一条，上面那条「纹丝不动」有可能是事件根本没送到而假绿。
    before = cv.yview()
    cv.event_generate("<MouseWheel>", delta=-120, x=5, y=5)
    settle(4)
    check("指针回到页签里就确实能滚（排除假绿）", cv.yview() != before,
          f"before={before} after={cv.yview()}")
    check("滚到底也不越界", cv.canvasy(0) <= max(1, cv.winfo_children()[0].winfo_reqheight()
                                              - cv.winfo_height()) + 2,
          f"canvasy(0)={cv.canvasy(0)}")
    cv.event_generate("<Leave>")
    settle(2)
except Exception:
    import traceback
    errors.append(traceback.format_exc())
finally:
    try:
        root.destroy()
    except Exception:
        pass

if errors:
    print("界面构建/测量失败：")
    print(errors[0])
    FAILED += 1

print(f"\n结果：通过 {PASSED}，失败 {FAILED}")
sys.exit(1 if FAILED else 0)
