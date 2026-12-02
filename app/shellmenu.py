# -*- coding: utf-8 -*-
"""资源管理器右键菜单：选中文件/文件夹 →「用小可批量打印打开」。

为什么写在 HKCU：
  · 不需要管理员权限（安装包本身就是按用户安装，不弹 UAC）；
  · 源码运行也能用（打包版还没做出来时就能先试）；
  · 卸载时如果没清干净，也只是多一个指向不存在 exe 的菜单项，用户可以在
    「设置 → 移除资源管理器右键菜单」里清掉。

Windows 11 的右键菜单默认折叠：要再点一次「显示更多选项」才能看到。
这是系统行为，程序改不了（除非做 IExplorerCommand / 打包成 MSIX）。
"""
from __future__ import annotations

import sys
import winreg
from pathlib import Path

LABEL = "用小可批量打印打开"
MENU_KEY = r"Software\Classes\*\shell\XiaoKeBatchPrint"
DIR_KEY = r"Software\Classes\Directory\shell\XiaoKeBatchPrint"


def launch_command() -> str:
    """命令模板（含 `%1`）。

    打包版：直接调程序自己的 exe；
    源码运行：调 pythonw（避免每个文件闪一个黑框）+ main.py。
    路径都加引号 —— 安装目录/项目目录带空格时，裸路径会被拆成两个参数。
    """
    exe = Path(sys.executable)
    if getattr(sys, "frozen", False):
        return f'"{exe}" "%1"'
    pyw = exe.with_name("pythonw.exe")
    runner = pyw if pyw.is_file() else exe
    main = Path(__file__).resolve().parent.parent / "main.py"
    return f'"{runner}" "{main}" "%1"'


def icon_path() -> str:
    exe = Path(sys.executable)
    if getattr(sys, "frozen", False):
        return str(exe)
    ico = Path(__file__).resolve().parent / "icon.ico"
    return str(ico) if ico.is_file() else str(exe)


def _write_menu(root, subkey: str, command: str, icon: str) -> None:
    with winreg.CreateKeyEx(root, subkey, 0, winreg.KEY_WRITE) as k:
        winreg.SetValueEx(k, "", 0, winreg.REG_SZ, LABEL)
        winreg.SetValueEx(k, "Icon", 0, winreg.REG_SZ, icon)
        # 多选时让资源管理器逐个调用（单实例会把后续调用转交给已开窗口）
        winreg.SetValueEx(k, "MultiSelectModel", 0, winreg.REG_SZ, "Player")
        with winreg.CreateKeyEx(k, "command", 0, winreg.KEY_WRITE) as ck:
            winreg.SetValueEx(ck, "", 0, winreg.REG_SZ, command)


def install() -> None:
    """为「所有文件」和「文件夹」都加一项。"""
    cmd = launch_command()
    icon = icon_path()
    _write_menu(winreg.HKEY_CURRENT_USER, MENU_KEY, cmd, icon)
    _write_menu(winreg.HKEY_CURRENT_USER, DIR_KEY, cmd, icon)


def _delete_tree(subkey: str) -> None:
    # 先删子键再删父键（winreg 不能递归删）
    for k in (subkey + r"\command", subkey):
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, k)
        except FileNotFoundError:
            pass
        except OSError:
            pass


def remove() -> None:
    _delete_tree(MENU_KEY)
    _delete_tree(DIR_KEY)


def is_installed() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, MENU_KEY) as k:
            winreg.QueryValueEx(k, "")
        return True
    except OSError:
        return False


def current_command() -> str:
    """读回写进去的命令（自测/排障用）。"""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, MENU_KEY + r"\command") as k:
            return str(winreg.QueryValueEx(k, "")[0])
    except OSError:
        return ""
