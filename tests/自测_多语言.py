# -*- coding: utf-8 -*-
"""多语言切换自测：词条翻译、设置持久化、界面切换与内部值稳定。

跑法：python tests\\自测_多语言.py
不需要 Windows / Office / 打印机（有 tkinter + Xvfb 即可跑界面部分）。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
os.chdir(str(BASE))
os.environ.setdefault("BP_NO_ERROR_DIALOG", "1")

PASSED = FAILED = 0


def check(label, got, want=True):
    global PASSED, FAILED
    if got == want:
        PASSED += 1; print("  [通过]", label)
    else:
        FAILED += 1; print("  [失败]", label, "got=", got, "want=", want)


def main():
    from app import config, i18n

    print("=== 1. 词条翻译与回退 ===")
    i18n.set_language("中文", save=False)
    check("中文原文不变", i18n.tr("添加文件"), "添加文件")
    i18n.set_language("English", save=False)
    check("英文翻译生效", i18n.tr("添加文件"), "Add Files")
    check("未知词条回退中文", i18n.tr("不存在的词条XYZ"), "不存在的词条XYZ")
    check("非字符串原样返回", i18n.tr(123), 123)

    print("=== 2. 设置持久化 ===")
    i18n.set_language("English", save=True)
    check("语言写进设置", config.load_settings().get("界面语言"), "English")
    i18n.set_language("中文", save=True)

    print("=== 3. 界面切换（需要 tkinter） ===")
    try:
        import tkinter as tk
        from app.ui_main import MainWindow
    except Exception as exc:
        print("  [跳过] 无 tkinter/依赖：", exc)
    else:
        d = config.load_settings(); d["界面语言"] = "中文"; config.save_settings(d)
        root = tk.Tk()
        app = MainWindow(root)
        root.update()
        check("初始中文菜单", root.nametowidget(root["menu"]).entrycget(0, "label"), "文件")
        check("初始内部纸张值为中文", app.settings.get("纸张"), "跟随原文件")

        app.settings.set("纸张", "A3"); app.settings.set("份数", 5)
        app.log("保留日志标记")
        app.toggle_language(); root.update()
        check("切到英文", i18n.current_language(), "English")
        check("英文菜单", root.nametowidget(root["menu"]).entrycget(0, "label"), "File")
        check("内部纸张值未被翻译", app.settings.get("纸张"), "A3")
        check("份数保留", app.settings.get("份数"), 5)
        check("日志保留", "保留日志标记" in app.log_text.get("1.0", "end"))

        app.toggle_language(); root.update()
        check("切回中文", i18n.current_language(), "中文")
        check("中文菜单恢复", root.nametowidget(root["menu"]).entrycget(0, "label"), "文件")
        root.destroy()

    print(f"\n结果：通过 {PASSED}，失败 {FAILED}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
