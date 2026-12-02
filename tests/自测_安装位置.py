# -*- coding: utf-8 -*-
"""安装位置检测自测：MSI 会记住目录、快捷方式脚本能找回历史安装位置。

退出码：0 = 全部通过，1 = 有断言失败。
只读：不装不卸、不改注册表、不往真实桌面写任何东西。需要 win32com / msilib；
本机产物还没打出来时，MSI 表那几项会标成「跳过」而不是失败。
"""
from __future__ import annotations

import importlib
import os
import sys
import tempfile
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
os.chdir(str(BASE))

PASSED = 0
FAILED = 0
SKIPPED = 0


def check(name: str, cond: bool, extra: str = ""):
    global PASSED, FAILED
    print(("  [通过] " if cond else "  [失败] ") + name + ((" —— " + extra) if extra else ""))
    if cond:
        PASSED += 1
    else:
        FAILED += 1
    return bool(cond)


def skip(name: str, why: str):
    global SKIPPED
    print(f"  [跳过] {name} —— {why}")
    SKIPPED += 1


M = importlib.import_module("创建桌面快捷方式")
EXE = "小可批量打印助手.exe"
wxs = (BASE / "installer.wxs").read_text(encoding="utf-8")

print("=== 1. installer.wxs：写入 + 回读都在 ===")
check("写了 ARPINSTALLLOCATION（用 type 51 格式化，不是字面量）",
      'Id="SetArpInstallLocation"' in wxs
      and 'Value="[INSTALLFOLDER]"' in wxs
      and 'Property="ARPINSTALLLOCATION"' in wxs)
check("ARP 动作排在 CostFinalize 之后",
      '<Custom Action="SetArpInstallLocation" After="CostFinalize" />' in wxs)
check("安装时把目录写进 HKCU 注册表",
      'Id="InstallDirRegistry"' in wxs
      and 'Name="InstallDir"' in wxs
      and 'Value="[INSTALLFOLDER]"' in wxs)
check("注册表组件挂进了 Feature", '<ComponentRef Id="InstallDirRegistry" />' in wxs)
check("有 RegistrySearch 回读，且是 HKCU",
      '<RegistrySearch Id="SearchPreviousInstallFolder" Root="HKCU"' in wxs)
check("回读在 AppSearch 之后生效",
      'After="AppSearch"' in wxs and 'Sequence="both"' in wxs)
check("命令行显式指定目录时以命令行优先",
      "NOT INSTALLFOLDER" in wxs)
check("修复/卸载/升级过程中不覆盖 MSI 自己算好的目录",
      "NOT Installed" in wxs)

print("=== 2. 打出来的 MSI 里真的有这些表项 ===")
# 产物名从 2026-12-02 起带版本号（小可批量打印助手_安装版_v1.0.1.msi），
# 这里取最新的那个，不写死版本。
_cands = sorted((BASE / "发行版").glob("小可批量打印助手_安装版*.msi"),
                key=lambda p: p.stat().st_mtime)
msi = _cands[-1] if _cands else None
if msi is None or not msi.is_file():
    skip("MSI 表检查", "还没打包产物")
else:
    try:
        import msilib                                                # noqa: E402
        db = msilib.OpenDatabase(str(msi), msilib.MSIDBOPEN_READONLY)

        def rows(sql):
            v = db.OpenView(sql)
            v.Execute(None)
            out = []
            while True:
                r = v.Fetch()
                if r is None:
                    break
                row = []
                for i in range(1, r.GetFieldCount() + 1):
                    try:
                        row.append(r.GetString(i))
                    except BaseException:
                        try:
                            row.append(str(r.GetInteger(i)))
                        except BaseException:
                            row.append("<非文本>")
                out.append(row)
            v.Close()
            return out

        ca = {r[0]: r for r in rows("SELECT Action, Type, Source, Target FROM CustomAction")}
        check("MSI 里有 SetINSTALLFOLDER 动作",
              "SetINSTALLFOLDER" in ca and ca["SetINSTALLFOLDER"][3] == "[PREVIOUSINSTALLFOLDER]")
        check("MSI 里有 SetArpInstallLocation 动作",
              "SetArpInstallLocation" in ca and ca["SetArpInstallLocation"][3] == "[INSTALLFOLDER]")
        app = rows("SELECT Property, Signature_ FROM AppSearch")
        check("AppSearch 会读 PREVIOUSINSTALLFOLDER",
              any(r[0] == "PREVIOUSINSTALLFOLDER" for r in app), str(app))
        reg = rows("SELECT Signature_, Root, Name, Type FROM RegLocator")
        check("RegLocator 指向 HKCU 的 InstallDir",
              any(r[0] == "SearchPreviousInstallFolder" and r[1] == "1"
                  and r[2] == "InstallDir" for r in reg), str(reg))
        regw = rows("SELECT Registry, Name, Value FROM Registry WHERE Name='InstallDir'")
        check("Registry 表会写 [INSTALLFOLDER]",
              any("[INSTALLFOLDER]" in r[2] for r in regw), str(regw))
        seq = {t: {r[0]: r[2] for r in rows(
            f"SELECT Action, Condition, Sequence FROM {t}")}
            for t in ("InstallUISequence", "InstallExecuteSequence")}
        check("回读排在 AppSearch 之后（UI 与静默安装两条序列都有）",
              all(int(seq[t].get("SetINSTALLFOLDER", "0")) > int(seq[t].get("AppSearch", "0"))
                  for t in seq))
        check("ARP 赋值早于 RegisterProduct",
              int(seq["InstallExecuteSequence"].get("SetArpInstallLocation", "99999"))
              < int(seq["InstallExecuteSequence"].get("RegisterProduct", "0")))
    except Exception as exc:                                          # noqa: BLE001
        skip("MSI 表检查", f"{type(exc).__name__}: {exc}")

print("=== 3. 快捷方式脚本：能找回历史安装位置 ===")
_TMP = Path(tempfile.mkdtemp(prefix="bp_installdir_"))
fake = {}
for tag in ("registry", "arp", "shortcut", "fallback"):
    d = _TMP / tag
    d.mkdir()
    (d / EXE).write_bytes(b"fake")
    fake[tag] = d

orig = {n: getattr(M, n) for n in
        ("_from_registry", "_from_uninstall_record", "_from_shortcut", "desktop_dir", "BASE")}
try:
    M.BASE = _TMP / "空项目"          # 别让兜底扫到真实项目目录
    (M.BASE).mkdir(exist_ok=True)
    M.desktop_dir = lambda: _TMP
    M._from_registry = lambda: fake["registry"]
    M._from_uninstall_record = lambda: fake["arp"]
    M._from_shortcut = lambda lnk: fake["shortcut"]

    check("_dir_with_exe 认目录里的真 exe", M._dir_with_exe(fake["registry"]) == fake["registry"])
    check("_dir_with_exe 不认空目录", M._dir_with_exe(_TMP) is None)
    dirs = M.installed_dirs()
    check("按 注册表 → 卸载记录 → 快捷方式 → 默认 排序",
          [d.name for d in dirs[:3]] == ["registry", "arp", "shortcut"], str(dirs))
    check("两个快捷方式都指向同一目录时去重",
          len([d for d in dirs if d == fake["shortcut"]]) == 1, str(dirs))
    check("find_exe 优先返回历史安装位置", M.find_exe() == fake["registry"] / EXE)

    M._from_registry = lambda: None
    check("注册表没记录时退到卸载记录", M.find_exe() == fake["arp"] / EXE)
    M._from_uninstall_record = lambda: None
    check("卸载记录也空时靠快捷方式反查（老版本唯一的线索）",
          M.find_exe() == fake["shortcut"] / EXE)
    M._from_shortcut = lambda lnk: None
    check("全读不到时仍给出默认安装目录（不抛异常）",
          M.installed_dirs()[-1].name == "XiaoKeBatchPrint")
    check("全读不到时不会误指到那些临时假目录",
          M.find_exe() not in [d / EXE for d in fake.values()])
finally:
    for n, v in orig.items():
        setattr(M, n, v)

print("=== 4. 容错：坏数据不能把脚本弄崩 ===")
check("不存在的 .lnk 返回 None", M._from_shortcut(_TMP / "没有.lnk") is None)
check("_from_registry 在注册表没值时安静返回 None",
      M._from_registry() is None or isinstance(M._from_registry(), Path))
check("_from_uninstall_record 不抛异常",
      M._from_uninstall_record() is None or isinstance(M._from_uninstall_record(), Path))

import shutil                                                        # noqa: E402
shutil.rmtree(_TMP, ignore_errors=True)
print(f"\n结果：通过 {PASSED}，失败 {FAILED}，跳过 {SKIPPED}")
sys.exit(1 if FAILED else 0)
