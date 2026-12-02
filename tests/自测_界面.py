# -*- coding: utf-8 -*-
"""界面冒烟测试：启动主窗口、加载样本、截取窗口图像后退出。"""

from __future__ import annotations

import os
import sys
import traceback
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
os.chdir(str(BASE))

from app.config import OUT_DIR  # noqa: E402
from app.models import PrintSettings  # noqa: E402

SAMPLE = BASE / "数据" / "样本"


def main():
    import tkinter as tk

    from main import _set_dpi_aware
    _set_dpi_aware()

    from app.ui_main import MainWindow

    errors = []
    root = tk.Tk()
    try:
        app = MainWindow(root)
        root.update_idletasks()
        root.update()
        # 加载样本文件
        files = sorted([str(p) for p in SAMPLE.glob("样本*.pdf")])
        files += [str(p) for p in SAMPLE.glob("样本*.png")]
        files += [str(p) for p in SAMPLE.glob("样本*.txt")]
        files += [str(p) for p in SAMPLE.glob("样本*.csv")]
        files += [str(p) for p in SAMPLE.glob("样本*.xlsx")]
        files += [str(p) for p in SAMPLE.glob("样本*.docx")]
        files += [str(p) for p in SAMPLE.glob("样本*.pptx")]
        app._add(files)
        root.update_idletasks()
        root.update()
        print(f"已加载 {len(app.items)} 个样本文件，列表行数 {len(app.tree.get_children())}")
        if app.tree.get_children():
            app.tree.selection_set(app.tree.get_children()[0])
            app._on_select()
        root.update_idletasks()
        root.update()

        # ---- 排序功能验证：点列头（真实调用界面回调）----
        try:
            from app.utils import natural_key
            names = [i.name for i in app.items]
            app.sort_by_column("文件名")
            got = [i.name for i in app.items]
            assert got == sorted(names, key=natural_key), f"文件名升序不对：{got}"
            assert app.tree.heading("文件名", "text").endswith("▲"), "升序标记未显示"
            app.sort_by_column("文件名")
            got = [i.name for i in app.items]
            assert got == sorted(names, key=natural_key, reverse=True), "再点一次应降序"
            assert app.tree.heading("文件名", "text").endswith("▼"), "降序标记未显示"
            app.sort_by_column("大小")
            sizes = [i.size_bytes for i in app.items]
            assert sizes == sorted(sizes), f"按大小升序不对：{sizes}"
            app.sort_by_column("页数")
            # 重设表头文字（加 ▲▼）不能把点击回调弄丢，否则只能排一次
            for col in ("文件名", "大小", "页数"):
                assert app.tree.heading(col, "command"), f"「{col}」列头点击回调丢了"
            print("排序验证通过：文件名升/降序、大小、页数 均可点列头排序，且回调未丢失")
        except AssertionError as exc:
            print("排序验证失败：", exc)
            errors.append(traceback.format_exc())

        # 截图：把窗口固定到左上角并置顶，只截窗口自身区域
        try:
            import time

            from PIL import ImageGrab
            sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
            w = min(1440, max(1100, sw - 80))
            h = min(920, max(700, sh - 120))
            root.geometry(f"{w}x{h}+0+0")
            root.attributes("-topmost", True)
            root.lift()
            root.focus_force()
            for _ in range(20):
                root.update()
                time.sleep(0.05)
            time.sleep(0.6)
            # 用 Win32 获取窗口真实位置（比 Tk 坐标可靠）
            bbox = None
            try:
                import ctypes
                import ctypes.wintypes as wt
                hwnd = ctypes.windll.user32.GetAncestor(root.winfo_id(), 2)  # GA_ROOT
                rc = wt.RECT()
                if hwnd and ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(rc)):
                    bbox = (rc.left, rc.top, rc.right, rc.bottom)
                    x, y = rc.left, rc.top
            except Exception as exc:
                print("  取窗口矩形失败：", exc)
            if bbox is None:
                x, y = root.winfo_rootx(), root.winfo_rooty()
                bbox = (x, y, x + w, y + h)
            # 逐个页签截图
            shots = []
            for tab_idx, tab_name in [(0, "基本设置"), (1, "页面排版"), (2, "水印与页眉"),
                                      (3, "输出选项"), (4, "选中文件")]:
                app.nb.select(tab_idx)
                for _ in range(6):
                    root.update()
                    time.sleep(0.05)
                time.sleep(0.25)
                shot = ImageGrab.grab(bbox=bbox, all_screens=True)
                out = str(OUT_DIR / f"界面截图_{tab_name}.png")
                shot.save(out)
                shots.append(out)
                print(f"界面截图已保存：{out}（{shot.size[0]}x{shot.size[1]}）")
                # 参数多、窗口矮时，页签里没显示完的部分应该能滚到底
                cv = app._tab_canvases[tab_idx]
                first, last = cv.yview()
                if last < 0.999:
                    cv.yview_moveto(1.0)
                    for _ in range(6):
                        root.update()
                        time.sleep(0.05)
                    shot2 = ImageGrab.grab(bbox=bbox, all_screens=True)
                    out2 = str(OUT_DIR / f"界面截图_{tab_name}_滚到底.png")
                    shot2.save(out2)
                    shots.append(out2)
                    print(f"  该页签内容超出可视区，已滚动到底并截图：{out2}")
                    cv.yview_moveto(0.0)
                    root.update()
        except Exception as exc:
            print("截图失败：", repr(exc))
            traceback.print_exc()
    except Exception:
        errors.append(traceback.format_exc())
    finally:
        try:
            root.destroy()
        except Exception:
            pass
    if errors:
        print("界面测试失败：")
        print(errors[0])
        sys.exit(1)
    print("界面冒烟测试通过。")


if __name__ == "__main__":
    main()
