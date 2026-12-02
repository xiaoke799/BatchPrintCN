# -*- coding: utf-8 -*-
"""文件列表的「列宽可拖」与「整窗可拖放」自测。

背景（2026-10-08 用户报）：
  · 文件名那一列特别宽，想拖窄却怎么拖都不动；
  · 拖文件进窗口没反应。
原因：
  · 原来 `stretch=(c == "文件名")` 让「文件名」成了唯一自动伸缩的列，
    用户拖它的分隔线时 ttk 会立刻把宽度还原去填满空白 —— 表现就是"拖不动"；
  · 原来只给文件列表注册了拖放目标，拖到工具栏/右边参数区就等于没反应。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
os.chdir(str(BASE))

from app.config import SCRATCH_DIR                               # noqa: E402
from app.ui_main import (DEFAULT_WIDTHS, MIN_WIDTHS,             # noqa: E402
                         STRETCH_COL, MainWindow)
from main import _make_root                                      # noqa: E402

PASS = FAIL = 0


def check(cond, msg, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [通过] {msg}" + (f" —— {extra}" if extra else ""))
    else:
        FAIL += 1
        print(f"  [失败] {msg}" + (f" —— {extra}" if extra else ""))


def build():
    root = _make_root()
    root.geometry("1280x820")
    app = MainWindow(root)
    root.update()
    return root, app


def cols(app):
    return list(app.tree["displaycolumns"])


def widths(app):
    return {c: int(app.tree.column(c, "width")) for c in cols(app)}


def drag(app, root, x_from, x_to, y=12):
    """在列头区域模拟一次拖拽（按住 -> 移动 -> 松开）。"""
    app.tree.event_generate("<Button-1>", x=x_from, y=y)
    root.update()
    step = 10 if x_to > x_from else -10
    x = x_from
    while (step > 0 and x < x_to) or (step < 0 and x > x_to):
        x += step
        app.tree.event_generate("<B1-Motion>", x=x, y=y)
        root.update()
    app.tree.event_generate("<ButtonRelease-1>", x=x_to, y=y)
    root.update()


def right_edge_of(app, col: str) -> int:
    """某一列右边界的大致 x（列头左侧留白按 0 算，够用来定位分隔线）。"""
    x = 0
    for c in cols(app):
        x += widths(app)[c]
        if c == col:
            return x
    return x


# ============================================================ 1
print("=== 1. 只有一列负责伸缩（且不是「文件名」）===")
root, app = build()
stretch_cols = [c for c in cols(app) if app.tree.column(c, "stretch")]
check(stretch_cols == [STRETCH_COL], f"唯一的伸缩列是「{STRETCH_COL}」",
      f"实际 {stretch_cols}")
check("文件名" not in stretch_cols,
      "「文件名」不再是伸缩列（否则它的分隔线拖不动）")

# ============================================================ 2
print("\n=== 2. 拖「文件名」的分隔线：真的能拖窄 ===")
before = widths(app)["文件名"]
drag(app, root, right_edge_of(app, "文件名"), right_edge_of(app, "文件名") - 100)
after = widths(app)["文件名"]
check(after < before - 50, "往左拖 100px 后文件名列确实变窄了",
      f"{before} -> {after}")

print("\n=== 3. 再往右拖宽：也能生效 ===")
w0 = widths(app)["文件名"]
drag(app, root, right_edge_of(app, "文件名"), right_edge_of(app, "文件名") + 80)
w1 = widths(app)["文件名"]
check(w1 > w0 + 40, "往右拖 80px 后文件名列确实变宽了", f"{w0} -> {w1}")

print("\n=== 4. 拖其他列的分隔线也有效 ===")
w_before = widths(app)["序号"]
drag(app, root, right_edge_of(app, "序号"), right_edge_of(app, "序号") + 40)
w_after = widths(app)["序号"]
check(w_after > w_before, "序号列也能拖宽", f"{w_before} -> {w_after}")

# ============================================================ 5
print("\n=== 5. 列宽会记进设置，重开窗口能恢复 ===")
target = widths(app)["文件名"]
saved = app.settings.get("列表列宽", {})
check(isinstance(saved, dict) and int(saved.get("文件名", -1)) == target,
      "拖完的列宽写进了设置", f"记录 {saved.get('文件名')}，实际 {target}")

root.destroy()
root2, app2 = build()
# 自动列宽把「上次拖的宽度」当**地板**：内容需要更宽时会再加几像素。
# README 的承诺是"不会被压回去"，不是"一像素都不许变" —— 所以断言用 ≥。
# 用 == 的旧写法在慢机器上会停在 207、快机器上停在 205（2026-12-01 全量门禁
# 反复抓到），那是机器快慢导致自动列宽跑没跑，不是列宽没记住。
actual2 = widths(app2)["文件名"]
check(actual2 >= target, "重新打开后文件名列宽不小于上次拖的（只会为内容加宽）",
      f"期望 ≥{target}，实际 {actual2}")

# ============================================================ 6
print("\n=== 6. 「恢复默认列宽」能一键复位 ===")
app2.reset_column_widths()
check(widths(app2)["文件名"] == DEFAULT_WIDTHS["文件名"], "文件名列回到默认宽度",
      f"{DEFAULT_WIDTHS['文件名']}")
for c in cols(app2):
    check(widths(app2)[c] >= MIN_WIDTHS[c], f"{c} 列没有小于最小宽度",
          f"{widths(app2)[c]} >= {MIN_WIDTHS[c]}")

# ============================================================ 7
print("\n=== 7. 拖放目标铺满整个窗口 ===")
check(getattr(app2, "dnd_ok", False), "拖放已启用")
targets = getattr(app2, "dnd_targets", [])
check(len(targets) >= 7, f"注册了 {len(targets)} 个拖放目标（原来只有 1 个：文件列表）")
# 按控件身份核对（不能靠控件名，Tk 的路径名是 !frame 这种）
for attr in ("tree", "root", "toolbar", "paned", "left", "right", "header"):
    w = getattr(app2, attr, None)
    check(w is not None and any(w is t for t in targets),
          f"「{attr}」也能接收拖入",
          f"已注册 {len(targets)} 个")

# ============================================================ 8
print("\n=== 8. 拖入的文件真的会进列表 ===")
SCRATCH_DIR.mkdir(parents=True, exist_ok=True)
made = []
for i in range(3):
    p = SCRATCH_DIR / f"_拖放样本{i}.pdf"
    p.write_bytes(b"%PDF-1.4\n%test\n")
    made.append(p)
a_file = made[0]
a_dir = SCRATCH_DIR                      # 目录也应该被展开


class FakeEvent:
    def __init__(self, data):
        self.data = data


n0 = len(app2.items)
app2._on_drop(FakeEvent("{" + str(a_file) + "}"))
check(len(app2.items) == n0 + 1, "拖一个文件进去 -> 列表 +1", f"{n0} -> {len(app2.items)}")
check(app2.items[-1].path == str(a_file), "加进来的就是拖的那个文件",
      app2.items[-1].name)

n1 = len(app2.items)
app2._on_drop(FakeEvent("{" + str(made[1]) + "} {" + str(made[2]) + "}"))
check(len(app2.items) == n1 + 2, "一次拖两个文件 -> 列表 +2", f"{n1} -> {len(app2.items)}")

app2._on_drop(FakeEvent("{" + str(a_dir) + "}"))
check(len(app2.items) > n1 + 2, "拖文件夹会按支持的类型展开",
      f"目录里有 {len(app2.items) - n1 - 2} 个被导入")

# ============================================================ 9
print("\n=== 9. 拖动时的「松手即添加」提示样式存在 ===")
try:
    app2._on_drag_enter()
    check(app2.tree.cget("style") == "Drop.Treeview", "拖进来时列表会高亮")
    app2._on_drag_leave()
    check(app2.tree.cget("style") == "Treeview", "拖走/松手后高亮取消")
except Exception as exc:
    check(False, "拖动提示样式可用", str(exc))

# ============================================================ 10
# 踩过的坑：把「文件名」默认宽度调大之后，所有列加起来超过列表区宽度，
# 结果最后一列被切掉、底部还冒出一条横向滚动条。
print("\n=== 10. 默认列宽合计不会撑破列表区 ===")
app2._cancel_poll()
root2.destroy()
root3, app3 = build()
avail = app3.tree.winfo_width()
others = sum(DEFAULT_WIDTHS[c] for c in cols(app3) if c != STRETCH_COL)
need = others + MIN_WIDTHS[STRETCH_COL]
check(need <= avail, f"其余列 + 伸缩列最小宽度（{need}）不超过列表区（{avail}）",
      f"差 {avail - need}px")
total_default = sum(DEFAULT_WIDTHS[c] for c in cols(app3))
check(total_default <= avail, f"默认列宽合计（{total_default}）也在列表区内",
      f"列表区 {avail}")

# ============================================================ 11
print("\n=== 11. 滚动条按需显示（放得下就不占地方）===")
app3._sync_scrollbars()
check(app3._hsb_shown is False, "内容放得下 -> 横向滚动条不显示")
check(not app3.hsb.winfo_manager(), "横向滚动条确实没有布局出来")
app3.tree.column("文件名", width=1200)      # 故意撑破
root3.update()
app3._sync_scrollbars()
check(app3._hsb_shown is True, "列宽撑破列表区 -> 横向滚动条出现")
check(bool(app3.hsb.winfo_manager()), "横向滚动条已布局")
app3.tree.column("文件名", width=DEFAULT_WIDTHS["文件名"])
root3.update()
app3._sync_scrollbars()
check(app3._hsb_shown is False, "收窄回去之后横向滚动条又收起来了")
root3.destroy()

# 收拾样本
for p in made:
    try:
        p.unlink()
    except Exception:
        pass

print(f"\n列宽与拖放自测结束：通过 {PASS} 项，失败 {FAIL} 项")
sys.exit(1 if FAIL else 0)
