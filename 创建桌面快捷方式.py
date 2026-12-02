# -*- coding: utf-8 -*-
"""在桌面创建「小可批量打印助手」快捷方式。

用法：双击本文件，或在命令行执行：
    python 创建桌面快捷方式.py
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))
from app.config import APP_NAME, APP_SLOGAN  # noqa: E402

# 老名字留下的快捷方式，创建新的时候顺手清掉，免得桌面上一堆同名图标
LEGACY_LNK_NAMES = ("批量打印助手.lnk",)


def desktop_dir() -> Path:
    """取真实桌面目录（兼容 OneDrive 重定向）。"""
    try:
        import win32com.client
        shell = win32com.client.Dispatch("WScript.Shell")
        p = shell.SpecialFolders("Desktop")
        if p:
            return Path(p)
    except Exception:
        pass
    return Path(os.path.expanduser("~")) / "Desktop"


# 新版 MSI 会把最终安装目录写进这里；旧包没写，所以还要靠下面的快捷方式反查。
_REG_KEY = r"Software\小可批量打印助手"
_UNINSTALL_KEYS = (
    r"Software\Microsoft\Windows\CurrentVersion\Uninstall",
    r"Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall",
)
_EXE_NAME = "小可批量打印助手.exe"


def _dir_with_exe(p: Path) -> Path | None:
    """只认「目录里确实有主程序 exe」的位置，避免指向被卸载后残留的空壳。"""
    try:
        if p and p.is_dir() and (p / _EXE_NAME).is_file():
            return p
    except OSError:
        pass
    return None


def _from_registry() -> Path | None:
    """新版 MSI 写下的 InstallDir —— 最准，用户在向导里改过目录也记着。"""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _REG_KEY) as k:
            value, _ = winreg.QueryValueEx(k, "InstallDir")
        return _dir_with_exe(Path(str(value).strip()))
    except OSError:
        return None


def _from_uninstall_record() -> Path | None:
    """读「应用和功能」里的 InstallLocation（新版 MSI 通过
    ARPINSTALLLOCATION 写入；旧包这条是空的，实测）。"""
    try:
        import winreg
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            for sub in _UNINSTALL_KEYS:
                try:
                    root = winreg.OpenKey(hive, sub)
                except OSError:
                    continue
                n = winreg.QueryInfoKey(root)[0]
                for i in range(n):
                    try:
                        item = winreg.OpenKey(root, winreg.EnumKey(root, i))
                        name = str(winreg.QueryValueEx(item, "DisplayName")[0])
                        if APP_NAME not in name:
                            continue
                        loc = str(winreg.QueryValueEx(item, "InstallLocation")[0]).strip()
                        found = _dir_with_exe(Path(loc)) if loc else None
                        if found:
                            return found
                    except OSError:
                        continue
    except OSError:
        pass
    return None


def _from_shortcut(lnk: Path) -> Path | None:
    """从 .lnk 的 TargetPath 反查安装目录。

    这是**历史安装**唯一的线索：老 MSI 既没写注册表、卸载记录里 InstallLocation
    也是空的，但安装时建的开始菜单/桌面快捷方式指向的就是真实 exe。
    """
    if not lnk.is_file():
        return None
    try:
        import win32com.client
        sc = win32com.client.Dispatch("WScript.Shell").CreateShortCut(str(lnk))
        target = Path(str(sc.TargetPath).strip())
        return _dir_with_exe(target.parent)
    except Exception:                                                # noqa: BLE001
        return None


def installed_dirs() -> list[Path]:
    """按可靠程度列出「以前装到哪」，去重保序。只做只读查询，不改任何东西。"""
    found: list[Path] = []
    for fn in (_from_registry, _from_uninstall_record):
        p = fn()
        if p:
            found.append(p)
    programs = (Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows"
                / "Start Menu" / "Programs")
    for lnk in (programs / APP_NAME / f"{APP_NAME}.lnk",
                desktop_dir() / f"{APP_NAME}.lnk"):
        p = _from_shortcut(lnk)
        if p:
            found.append(p)
    # 默认安装目录：兜底，别让「读不到任何记录」变成「找不到程序」
    found.append(Path(os.environ.get("LOCALAPPDATA", "")) / "Programs"
                  / "XiaoKeBatchPrint")
    out: list[Path] = []
    for p in found:
        key = str(p).rstrip("\\/").lower()
        if key and key not in {str(q).rstrip("\\/").lower() for q in out}:
            out.append(p)
    return out


def find_exe() -> Path | None:
    """按优先级找主程序。

    顺序：
      1. **以前装过的那份** —— 注册表 InstallDir → 卸载记录 InstallLocation →
         开始菜单/桌面快捷方式反查 → 默认安装目录；
      2. 发行版里的文件夹版（MSI 的构建原料）；
      3. 项目目录内兜底搜索。

    为什么不能只猜默认路径：MSI 的「选择安装文件夹」允许用户改目录，老版本
    既没把目录写进注册表、也没写进卸载记录，硬编码默认路径就会指向不存在的位置
    （然后悄悄落到绿色版 exe 上，用户以为快捷方式指向装好的那份，其实不是）。
    单文件版已撤（2026-10-10）：它每次启动都要把运行库解压到 %TEMP%，被拦就起不来。
    """
    for d in installed_dirs():
        p = d / _EXE_NAME
        if p.is_file():
            return p
    for p in (BASE / "发行版" / "小可批量打印助手" / _EXE_NAME,
              BASE / _EXE_NAME):
        if p.exists():
            return p
    # 兜底：只在项目目录里找。名字里带「安装版」的是安装包（MSI），
    # 不是主程序，不能拿它当快捷方式的目标。
    hits = [p for p in sorted(BASE.rglob("小可批量打印助手*.exe"))
            if "安装版" not in p.name]
    return hits[0] if hits else None


def create_shortcut(target: Path, lnk: Path) -> bool:
    try:
        import win32com.client
        shell = win32com.client.Dispatch("WScript.Shell")
        sc = shell.CreateShortCut(str(lnk))
        sc.TargetPath = str(target)
        sc.WorkingDirectory = str(target.parent)
        sc.Description = APP_SLOGAN
        icon = BASE / "app" / "icon.ico"
        if icon.exists():
            sc.IconLocation = str(icon)
        sc.save()
        return lnk.exists()
    except Exception as exc:
        print("创建快捷方式失败：", exc)
        return False


def _pause():
    """双击运行时停一下好让用户看到提示；被脚本调用时直接跳过。"""
    try:
        if sys.stdin and sys.stdin.isatty():
            input("按回车键退出……")
    except (EOFError, KeyboardInterrupt, OSError):
        pass


def main():
    exe = find_exe()
    if not exe:
        print(f"没有找到 {APP_NAME}.exe：请先安装「发行版\\{APP_NAME}_安装版.msi」，"
              f"或先跑 build_exe.py --no-zip 生成构建原料。")
        _pause()
        return
    desk = desktop_dir()
    lnk = desk / f"{APP_NAME}.lnk"
    ok = create_shortcut(exe, lnk)
    if ok:
        print(f"已在桌面创建快捷方式：{lnk}")
        print(f"指向程序：{exe}")
        # 说清是「以前装好的那份」还是「发行版里的原料」，别让人误以为装过了
        if any(exe.parent == d for d in installed_dirs()[:-1]):
            print("（来自以前安装的位置）")
        else:
            print("（来自发行版目录，尚未安装 MSI）")
    # 清掉老名字留下的快捷方式（只删快捷方式本身，不动别的）
    for old in LEGACY_LNK_NAMES:
        p = desk / old
        if p.exists():
            try:
                p.unlink()
                print(f"已清理老快捷方式：{p}")
            except Exception as exc:
                print(f"老快捷方式未能删除（可手动删）：{p}（{exc}）")
    _pause()


if __name__ == "__main__":
    main()
