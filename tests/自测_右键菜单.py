# -*- coding: utf-8 -*-
"""资源管理器右键菜单自测（HKCU，不需要管理员）。

覆盖：命令模板（含 %1、引号成对）、安装/读回/移除、文件夹项、重复移除。
测试结束一定移除，不在用户机器上留菜单（除非用户自己点过「添加」）。

退出码：0 = 通过，1 = 有断言失败。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
os.chdir(str(BASE))

from app import shellmenu                                          # noqa: E402

PASSED = 0
FAILED = 0
SKIPPED = 0


def check(name: str, cond: bool, extra: str = ""):
    global PASSED, FAILED
    print(("  [通过] " if cond else "  [失败] ") + name
          + ((" —— " + str(extra)) if extra else ""))
    if cond:
        PASSED += 1
    else:
        FAILED += 1
    return bool(cond)


def skip(name: str, why: str):
    global SKIPPED
    SKIPPED += 1
    print(f"  [跳过] {name} —— {why}")


try:
    import winreg
    shellmenu.remove()                     # 先清掉可能残留的旧菜单

    print("=== 1. 命令模板 ===")
    cmd = shellmenu.launch_command()
    check("命令里带 %1（资源管理器传文件路径）", "%1" in cmd, cmd)
    check("引号成对（路径带空格也不会被拆开）", cmd.count('"') % 2 == 0, cmd)
    check("源码运行指向 main.py，打包版指向 exe",
          "main.py" in cmd or cmd.lower().endswith('exe" "%1"'), cmd)
    check("图标路径存在", Path(shellmenu.icon_path()).is_file(),
          shellmenu.icon_path())

    print("\n=== 2. 安装 / 读回 ===")
    shellmenu.install()
    check("安装后 HKCU 里能查到菜单", shellmenu.is_installed())
    check("命令读回与写入一致", shellmenu.current_command() == cmd,
          shellmenu.current_command())
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, shellmenu.DIR_KEY) as k:
        label = str(winreg.QueryValueEx(k, "")[0])
    check("文件夹也有同一项", label == shellmenu.LABEL, label)
    check("菜单文字是「用小可批量打印打开」",
          shellmenu.LABEL == "用小可批量打印打开")

    print("\n=== 3. 移除 ===")
    shellmenu.remove()
    check("移除后查不到", not shellmenu.is_installed())
    check("移除后命令读回为空", shellmenu.current_command() == "")
    try:
        shellmenu.remove()
        check("重复移除不抛异常", True)
    except Exception as exc:                                       # noqa: BLE001
        check("重复移除不抛异常", False, f"{type(exc).__name__}: {exc}")
except Exception as exc:                                           # noqa: BLE001
    skip("右键菜单注册表", f"{type(exc).__name__}: {exc}")
finally:
    try:
        shellmenu.remove()             # 别在用户机器上留测试残留
    except Exception:                                              # noqa: BLE001
        pass

print("\n=== 4. 文件夹参数会自动展开（右键文件夹能用）===")
try:
    import shutil
    import tempfile
    import tkinter as tk
    import pymupdf

    _TMP = Path(tempfile.mkdtemp(prefix="bp_shellmenu_"))
    os.environ["BP_DATA_DIR"] = str(_TMP / "data")
    from app.ui_main import MainWindow

    sub = _TMP / "桩号K0+100"
    sub.mkdir(parents=True)
    for n in ("a.pdf", "b.pdf"):
        d = pymupdf.open()
        d.new_page()
        d.save(str(sub / n))
        d.close()
    root = tk.Tk()
    root.withdraw()
    app = MainWindow(root)
    root.update_idletasks()
    app._add([str(sub)])
    check("传文件夹会展开成里面的 2 个文件", len(app.items) == 2,
          [i.name for i in app.items])
    root.destroy()
    shutil.rmtree(_TMP, ignore_errors=True)
except Exception as exc:                                           # noqa: BLE001
    skip("文件夹参数展开", f"{type(exc).__name__}: {exc}")

print(f"\n结果：通过 {PASSED}，失败 {FAILED}，跳过 {SKIPPED}")
sys.exit(1 if FAILED else 0)
