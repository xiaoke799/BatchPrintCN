# -*- coding: utf-8 -*-
"""打包「文件夹版」—— 本项目唯一的 exe 产物形态。

用法（务必用项目的虚拟环境，见下面 check_env 的说明）：
    ..\\.venv\\Scripts\\python.exe build_exe.py --文件夹版
    ..\\.venv\\Scripts\\python.exe build_exe.py            # 同上（默认就是文件夹版）

两种发行形态（2026-10-10 定，优先级从高到低）：
  1. MSI 安装包   —— 发给别人的首选，见 打包成MSI.py
  2. 文件夹版     —— 免安装绿色版；**同时也是 MSI 的原料**，得先出它
  3. 源码运行     —— 启动.bat

⚠️ 单文件版与 Inno 的 setup.exe 这两种形态**已撤**（2026-10-10）：
    · 单文件版每次启动都要把运行库解压到 %TEMP%，被沙箱/杀软拦住就弹
      「Failed to extract MSVCP140.dll」直接起不来（真机上撞到过），
      而且它是唯一没地方放 licenses\\ 许可证文本的形态；
    · Inno 的 setup.exe 同为自解压程序，要管理员、要 UAC、HIPS 还会拦，
      MSI 用微软签名的 msiexec 干活，没这些毛病；留两套只会让人装错。
    两个方案的脚本、安装包、.bat、自测脚本都已一并删除。

改了 app/ 下任何源码就要重打（文件夹版 → MSI）：原料旧了 打包成MSI.py 会拒收，
它比的是「文件夹版 exe 的 mtime vs app\\*.py + main.py 的最新 mtime」。

打完会自动把整个文件夹压成 发行版\\小可批量打印助手_文件夹版.zip（不想要就加 --no-zip）
—— 免得出现「文件夹是新的、zip 还是旧的」那种收件人拿到旧逻辑的事。

产物都会带上 LICENSE（Apache-2.0 正文）与「第三方组件与许可证.txt + licenses\\」
（AGPL/GPL 合规，见 生成许可声明.py）；MSI 由 打包成MSI.py 再兜一道。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

BASE = Path(__file__).resolve().parent
# 产物父目录。默认 `发行版`；可用环境变量 BP_DIST 覆盖 ——
# 2026-10-11：旧产物目录被锁住时（杀软占用，或本机安全策略给目录加了
# "Everyone 拒绝删除子目录和文件"，普通权限根本删不掉），不改脚本也能换个
# 干净目录继续打包。打包成MSI.py 读的是同一个环境变量，两边始终一致。
DIST = Path(os.environ.get("BP_DIST") or (BASE / "发行版"))
# 产物目录名固定，父目录跟着 BP_DIST 走（2026-10-11 重构时漏了这行定义，
# 下面 ship_* / build 里都在用 APP_DIR；补回来，语义保持不变）。
APP_DIR = DIST / "小可批量打印助手"
WORK = BASE / "构建"
TOOLS = BASE / "tools" / "SumatraPDF.exe"
# SumatraPDF 是 GPLv3 组件：它的许可证必须随包一起发（只发 exe 不合规）。
TOOLS_LICENSES = [BASE / "tools" / "SumatraPDF-GPLv3.txt"]
ICON = BASE / "app" / "icon.ico"
IMAGES = BASE / "app" / "images"
LICENSE = BASE / "LICENSE"
GUIDE = BASE / "使用说明.txt"
# 第三方组件与许可证声明（法律合规）：由 生成许可声明.py 在打包前生成到 .devdeps\
# 里面含各组件的许可证全文；必须随包发出（AGPL/GPL 的义务，见那份清单第三节）。
NOTICE_SCRIPT = BASE / "生成许可声明.py"
NOTICE_DIR = BASE / ".devdeps" / "许可声明"
NOTICES = NOTICE_DIR / "第三方组件与许可证.txt"
NOTICE_LICENSES = NOTICE_DIR / "licenses"

COMMON = [
    "--noconfirm", "--clean", "--windowed", "--icon", str(ICON),
    # UPX 会压缩 DLL/EXE：杀软误报明显变多，个别机器上解压还会失败
    # （2026-10-11 审计 打包 A3）。不差这点体积。
    "--noupx",
    "--collect-all", "tkinterdnd2",
    "--add-binary", f"{TOOLS};tools",
    # GPLv3 组件（SumatraPDF）的许可证也放进 tools\ —— 只发 exe 不合规（见报告 B25 尾巴）
    *[arg for lic in TOOLS_LICENSES if lic.is_file()
      for arg in ("--add-data", f"{lic};tools")],
    # 赞赏码等随程序一起打包（关于对话框里要用）
    "--add-data", f"{IMAGES};app/images",
    # 说明：许可证声明与 licenses\ 全文**不再**打进 _internal ——
    # 文件夹版由 ship_notices() 平铺在程序目录下（MSI 取材于此，也一并装进去），
    # 程序里的「帮助 → 开源协议与第三方许可」会在程序目录找到它们。
    # 图标也要打进包里：--icon 只改 exe 自己的图标资源，
    # 运行时 iconbitmap() 读的是文件，不一起打包的话标题栏和对话框
    # 就只能顶着 Tk 默认的羽毛图标。
    "--add-data", f"{ICON};app",
    "--hidden-import", "matplotlib", "--hidden-import", "ezdxf",
    "--hidden-import", "pymupdf", "--hidden-import", "PIL",
    "--hidden-import", "win32print", "--hidden-import", "win32timezone",
    "--hidden-import", "pythoncom", "--hidden-import", "win32com.client",
    "--exclude-module", "PyQt5", "--exclude-module", "PyQt6",
    "--exclude-module", "PySide6", "--exclude-module", "IPython",
    "--exclude-module", "pytest", "--exclude-module", "jupyter",
    "--exclude-module", "notebook", "--exclude-module", "scipy",
    "--exclude-module", "pandas", "--exclude-module", "tk",
]


def _version_file() -> Path | None:
    """生成 Windows 版本资源文件（exe 属性里的版本/产品名/版权）。

    2026-10-11 审计（打包 A1）：以前没传 `--version-file`，exe 的"属性 → 详细信息"
    全是空白（版本号、产品名、版权都没有）。企业里做软件清点时这栏是空的，
    也容易被当成"来路不明的程序"。
    """
    try:
        import app.config as _cfg
    except Exception:                                             # noqa: BLE001
        _cfg = None
    name = getattr(_cfg, "APP_NAME", "小可批量打印助手")
    ver = getattr(_cfg, "APP_VERSION", "1.0.0")
    author = getattr(_cfg, "APP_AUTHOR", "xiaoke799")
    copyright_ = getattr(_cfg, "APP_COPYRIGHT", f"© {author}")
    tagline = getattr(_cfg, "APP_TAGLINE", "批量打印工具")
    parts = (ver.split(".") + ["0", "0", "0"])[:4]
    try:
        nums = ", ".join(str(int(x)) for x in parts)
    except Exception:                                             # noqa: BLE001
        nums = "1, 0, 0, 0"
    out = WORK / "版本资源.txt"
    strings = [
        ("CompanyName", author),
        ("FileDescription", name),
        ("FileVersion", ver),
        ("InternalName", name),
        ("LegalCopyright", copyright_),
        ("OriginalFilename", f"{name}.exe"),
        ("ProductName", name),
        ("ProductVersion", ver),
        ("Comments", tagline),
    ]
    def _q(s: str) -> str:
        # 版本资源是 Python 字面量文本，PyInstaller 会 eval 它 —— 引号/反斜杠必须转义
        return "'" + str(s).replace("\\", "\\\\").replace("'", "\\'") + "'"

    structs = ",\n            ".join(f"StringStruct({_q(k)}, {_q(v)})" for k, v in strings)
    # 注意结构：kids 是**一个列表**，里面两项 StringFileInfo / VarFileInfo。
    # 第一版把 VarFileInfo 写成了列表外的第二项（kids=[...], [VarFileInfo(...)]），
    # PyInstaller 解析时直接报 "Failed to deserialize VSVersionInfo"（2026-10-11 实测）。
    text = (
        "VSVersionInfo(\n"
        "  ffi=FixedFileInfo(filevers=(%s), prodvers=(%s),\n"
        "                    mask=0x3f, flags=0x0, OS=0x40004, fileType=0x1,\n"
        "                    subtype=0x0, date=(0, 0)),\n"
        "  kids=[StringFileInfo([StringTable('080404B0', [\n"
        "            %s])]),\n"
        "        VarFileInfo([VarStruct('Translation', [2052, 1200])])]\n"
        ")\n" % (nums, nums, structs)
    )
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
        # 自检：先自己 eval 一遍。PyInstaller 也是这么解析的，
        # 这里过不了就别交给它（第一次就是交出去才在打包中途炸的）。
        from PyInstaller.utils.win32.versioninfo import VSVersionInfo  # noqa
        _ns = {"VSVersionInfo": VSVersionInfo}
        try:
            from PyInstaller.utils.win32.versioninfo import (  # noqa
                FixedFileInfo, StringFileInfo, StringStruct, StringTable,
                VarFileInfo, VarStruct)
            _ns.update(FixedFileInfo=FixedFileInfo, StringFileInfo=StringFileInfo,
                       StringStruct=StringStruct, StringTable=StringTable,
                       VarFileInfo=VarFileInfo, VarStruct=VarStruct)
        except Exception:                                         # noqa: BLE001
            pass
        eval(text, _ns)                      # noqa: S307 - 只 eval 自己刚生成的文本
        return out
    except Exception as exc:                                      # noqa: BLE001
        print(f"  ! 版本资源生成失败（不影响打包，只是属性里没有版本信息）：{exc}")
        return None


def run(args: list[str]) -> int:
    print(">", " ".join(args[:6]), "…")
    return subprocess.call([sys.executable, "-m", "PyInstaller"] + args)


# 打包前必须能 import 到的包。缺了不会报错，只会「静默」打出一个残包：
# PyInstaller 对 --hidden-import / --collect-all 找不到的模块只写一行警告，
# 照样输出 exe，结果就是双击能开、但 PDF 打不开、拖放没反应。
# 2026-10-09 踩过一次：用系统 Python 3.14 打包（PyMuPDF 装在项目的 .venv 里），
# 产物从 80MB 掉到 64MB、少了 PyMuPDF 和 tkinterdnd2，还差点当成成功发出去。
REQUIRED = [
    ("pymupdf", "PDF 渲染、预览和几乎所有格式转换"),
    ("tkinterdnd2", "把文件拖进窗口"),
]

REQUIRED_HINT = r"请用项目的虚拟环境打包（双击「打包成exe.bat」），或执行：..\.venv\Scripts\python.exe build_exe.py"


def check_env() -> list[str]:
    import importlib.util
    return [f"{mod}（{why}）" for mod, why in REQUIRED
            if importlib.util.find_spec(mod) is None]


def check_hidden_imports() -> list[str]:
    """检查 --hidden-import 里写的模块是否真的存在。

    2026-10-11 审计（打包 A6）：PyInstaller 对找不到的 hidden-import 只写一行警告、
    照样出包 —— 写了但不存在等于**没写**（该带的依赖没带），而日志里看不出来。
    这里明确列出来，让打包日志自己说话。
    """
    import importlib.util
    mods = [a for i, a in enumerate(COMMON)
            if i and COMMON[i - 1] == "--hidden-import"]
    return [m for m in mods if importlib.util.find_spec(m) is None]


def check_interpreter() -> str:
    """确认打包用的是**项目虚拟环境**的解释器，不是碰巧 PATH 里的系统 Python。

    2026-10-11 审计（打包 A2）：声明支持的是 Python 3.11.x，本机实际打包用的是
    系统 Python 3.14.4（项目 .venv 压根不存在）—— 解释器换了、依赖树也换了，
    打出来的包和"声明的支持环境"并不是一回事。这里至少做到：
      · 有 .venv 就必须用它（否则直接失败，别打出个来路不明的包）；
      · 用系统解释器时把版本与路径**显著**打出来，并在报告里留下记录。
    """
    exe = Path(sys.executable)
    venv = BASE / ".venv"
    in_venv = venv.exists() and str(venv).lower() in str(exe).lower()
    ver = ".".join(str(x) for x in sys.version_info[:3])
    if venv.exists() and not in_venv:
        raise SystemExit(
            f"❌ 打包解释器不对：项目里有虚拟环境 {venv}，"
            f"但当前用的是 {exe}。\n   {REQUIRED_HINT}\n"
            f"   （想强行用系统解释器打包：加 --allow-system-python，"
            f"并在交付说明里写清用的是哪个 Python）")
    tag = "虚拟环境" if in_venv else "系统解释器"
    print(f"  打包解释器：{exe}")
    print(f"  Python 版本：{ver}（{tag}）")
    if not in_venv:
        print(f"  ⚠ 没有用项目虚拟环境 —— 请确认 {ver} 下装齐了全部依赖，"
              f"并且这个版本是你要对外声明的支持环境。")
    return ver


def drop_bundled_ucrt(dst_dir: Path) -> int:
    """删掉 PyInstaller 一起打进来的 UCRT 运行库副本。

    2026-10-11 审计（打包 A4）：`ucrtbase.dll` / `api-ms-win-crt-*.dll` 在打包机上
    是"系统自带"的，PyInstaller 会把它们复制进 `_internal`。带到 Win7/8 或打了
    不同补丁的机器上，这份**旧副本**会盖掉系统自己的版本，表现是
    "双击没反应 / 提示缺少 api-ms-win-crt…"。Windows 10+ 自带 UCRT，删掉最安全。
    删完由 自测_exe验货.py 真机启动一次来确认没删坏。
    """
    roots = [dst_dir / "_internal", dst_dir]
    removed = 0
    for root in roots:
        if not root.is_dir():
            continue
        for pat in ("ucrtbase.dll", "api-ms-win-crt-*.dll",
                    "api-ms-win-core-*.dll", "vcruntime140.dll",
                    "vcruntime140_1.dll", "msvcp140.dll"):
            for f in root.glob(pat):
                try:
                    f.unlink()
                    removed += 1
                    print(f"    已移除随包副本：{f.relative_to(dst_dir)}")
                except Exception as exc:                          # noqa: BLE001
                    print(f"    ! 删不掉 {f.name}：{exc}")
    return removed


# 注意：BP_DIST 换的是**父目录**，exe 名与产物目录名始终是「小可批量打印助手」——
# PyInstaller 的 --name 同时决定 exe 名和输出子目录名，分开改会把 exe 也改名。
DATA_KEEP = WORK / "_上次的运行数据"
ZIP_NAME = "小可批量打印助手_文件夹版.zip"


def ship_license(dst: Path) -> None:
    """把 Apache-2.0 的 LICENSE 放进产物里。

    「关于」对话框里写了「完整协议随程序附带 LICENSE 文件」，协议第 4 条也要求
    「随分发提供许可证副本」，所以产物都得带：
      · 文件夹版 → 复制进 发行版\\小可批量打印助手\\（会被 MSI 一起收进安装包）
      · 再往 发行版\\ 下也放一份（压缩包与 MSI 都会带上）
    """
    if not LICENSE.is_file():
        print(f"⚠ 根目录没有 {LICENSE.name}，这份产物不会带开源协议")
        return
    try:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(str(LICENSE), str(dst))
        print(f"已附带 LICENSE（Apache-2.0）→ {dst}")
    except OSError as exc:
        print(f"LICENSE 复制失败：{exc}")


def ship_rescue_tools(dst_dir: Path) -> None:
    """把「急救_诊断.bat / .ps1」放进产物目录。

    来由（2026-10-10 用户报「运行不了，解压的也运行不了，还删除不了」）：
    这两个脚本是给用户自助用的 —— 结束卡住的实例（解决"删不掉"）、采集现场、
    再启动一次盯着看是"出窗口 / 空转不出 / 启动即失败"，最后生成诊断报告。
    以前放进去过一版，但 PyInstaller 会清空整个输出目录，**每次重打包就没了**，
    所以这件事必须由打包脚本自己负责，不能靠手工复制。
    """
    src = BASE / "发行版"
    # 只发 ASCII 文件名的 .ps1：中文名+cmd 代码页会让 .bat 找不到它（2026-10-10 用户实测踩到）
    # 「修复Config.Msi权限.bat」也在仓库根目录里躺着（2026-10-10 写好），但**一直没随包发**：
    # 发行版根目录、程序文件夹、MSI 里都没有它（2026-10-11 审计 3-C 实测确认）。
    # 它治的是 Windows Installer 的经典毛病——`C:\Config.Msi` 权限被改坏后，
    # 装/卸任何 MSI 都报 1926/2503，用户自己完全没法处理，所以必须随包给。
    for name in ("急救_诊断.bat", "rescue.ps1", "修复Config.Msi权限.bat"):
        s = src / name
        if not s.is_file():
            s = BASE / name                      # 这个在仓库根目录
        if not s.is_file():
            print(f"⚠ 没有 {name}（该自救脚本不会随包发出）")
            continue
        try:
            shutil.copy2(str(s), str(dst_dir / name))
            print(f"已附带 {name}"
                  + ("（双击即可结束卡住的实例并生成诊断报告）"
                     if name != "修复Config.Msi权限.bat"
                     else "（MSI 装/卸报 1926/2503 时双击它修权限）"))
        except OSError as exc:
            print(f"{name} 复制失败：{exc}")


def ship_notices(dst_dir: Path) -> None:
    """把「第三方组件与许可证」清单与 licenses\\ 全文放进产物目录。

    为什么必须放：本程序内置 PyMuPDF/MuPDF（AGPL-3.0 双许可）与 SumatraPDF（GPLv3），
    对外分发二进制时有附许可证全文与声明的义务。文件夹版（以及由它做出来的 MSI）
    就靠这个函数平铺进产物。
    """
    if not NOTICES.is_file():
        print("⚠ 没有生成「第三方组件与许可证.txt」—— 先跑 python 生成许可声明.py")
        return
    try:
        shutil.copy2(str(NOTICES), str(dst_dir / NOTICES.name))
        # 索引也要带：程序里那个查看窗口靠它列出「哪个组件 → 哪份全文」，
        # 缺了就只能退化成按文件名列目录（能看，但少了版本与许可证名）。
        index = NOTICE_DIR / "许可证索引.json"
        if index.is_file():
            shutil.copy2(str(index), str(dst_dir / index.name))
        n = 0
        if NOTICE_LICENSES.is_dir():
            out_lic = dst_dir / "licenses"
            out_lic.mkdir(parents=True, exist_ok=True)
            for f in sorted(NOTICE_LICENSES.glob("*")):
                if f.is_file():
                    shutil.copy2(str(f), str(out_lic / f.name))
                    n += 1
        print(f"已附带第三方组件与许可证声明（{n} 份许可证全文）→ {dst_dir.name}\\licenses\\")
    except Exception as exc:
        print("许可证声明复制失败：", exc)


def make_notices() -> int:
    """打包前先生成第三方组件与许可证声明（缺 AGPL 全文时只告警，不挡住开发打包）。"""
    if not NOTICE_SCRIPT.is_file():
        print("⚠ 找不到 生成许可声明.py，跳过许可证声明生成")
        return 0
    print("\n=== 生成第三方组件与许可证声明 ===")
    try:
        rc = subprocess.call([sys.executable, str(NOTICE_SCRIPT)])
    except Exception as exc:
        print("生成许可证声明失败：", exc)
        return 0
    return rc


def make_zip() -> Path | None:
    """把文件夹版压成 zip（发给别人的绿色版）。

    以前这一步是手工右键压缩，于是出现过「文件夹是新的、zip 是旧的」——
    收件人拿到的是改动前的旧逻辑（2026-10-09 实际发生）。打包时顺手压好，
    省得忘。加 --no-zip 跳过。
    """
    if "--no-zip" in sys.argv:
        print("已按 --no-zip 跳过压缩包（要发给别人可自己压 发行版\\小可批量打印助手\\）")
        return None
    dst = DIST / ZIP_NAME
    try:
        if dst.exists():
            dst.unlink()
        n = 0
        with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zf:
            for p in sorted(APP_DIR.rglob("*")):
                if p.is_file():
                    # 解压出来是「小可批量打印助手\...」整个文件夹，不是一堆散文件
                    zf.write(p, str(Path(APP_DIR.name) / p.relative_to(APP_DIR)))
                    n += 1
    except OSError as exc:
        print(f"⚠ 压缩失败（不影响文件夹版）：{exc}")
        return None
    print(f"已压缩：{dst.name} —— {n} 个文件 / "
          f"{dst.stat().st_size / 1024 / 1024:.1f} MB")
    return dst


def stash_data():
    """文件夹版重打包时 PyInstaller 会清空整个输出目录，先把运行数据挪走。

    用改名（rename）而不是复制+删除：不动里面一个个文件，
    既快又不会触发批量删除保护。
    目录名 1.0.0 起从「数据」改成英文的 data（见 app/config.py 的 DATA_DIR_NAME），
    两个名字都认，免得旧产物里的数据在重打包时被 PyInstaller 一起清掉。
    """
    for src in (APP_DIR / "data", APP_DIR / "数据"):
        if not src.exists():
            continue
        if DATA_KEEP.exists():
            shutil.rmtree(DATA_KEEP, ignore_errors=True)
        os.rename(str(src), str(DATA_KEEP))
        print(f"已暂存运行数据：{src} → {DATA_KEEP}")
        return True
    return False


def restore_data(stashed: bool):
    if not stashed or not DATA_KEEP.exists():
        return
    dst = APP_DIR / "data"
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        shutil.rmtree(dst, ignore_errors=True)
    os.rename(str(DATA_KEEP), str(dst))
    print(f"已还原运行数据：{dst}")


def clear_stray_temp_dirs() -> int:
    """清掉产物目录里"程序自己建错地方"的临时目录。

    来由（2026-10-10 实际挡了一次打包）：运行环境里系统临时目录不可用时，`tempfile`
    会退化成"当前目录"，于是 tkinterdnd2 解压 Tcl 库、`mkdtemp()` 之类的调用直接在
    exe 旁边建出 `tmpXXXXXXXX` / `dwgin_*` / `dwgout_*`。这种目录留着会害两件事：
      · PyInstaller 要清空整个输出目录，删不掉就直接失败（"❌ PyInstaller 失败"）；
      · 发出去的文件夹里多出莫名其妙的目录。
    只认这几种命名（和 app/config.py 里回收残留用的是同一套），绝不动别的目录。
    """
    import re
    if not APP_DIR.is_dir():
        return 0
    pat = re.compile(r"^(tmp[0-9a-z_]{8}|dwgin_[0-9a-z_]+|dwgout_[0-9a-z_]+)$")
    n = 0
    for p in list(APP_DIR.iterdir()):
        try:
            if p.is_dir() and pat.match(p.name):
                shutil.rmtree(str(p), ignore_errors=True)
                if not p.exists():
                    n += 1
                else:
                    print(f"⚠ 清不掉（可能正被某个实例占用）：{p}")
        except Exception as exc:
            print(f"⚠ 清理 {p.name} 失败：{exc}")
    if n:
        print(f"已清掉产物目录里残留的临时目录 {n} 个")
    return n


def main():
    DIST.mkdir(exist_ok=True)
    WORK.mkdir(exist_ok=True)
    if not TOOLS.exists():
        print(f"缺少 {TOOLS}，无法打包")
        return 1

    missing = check_env()
    if missing:
        print("❌ 当前解释器缺少下面这些包，打出来的 exe 会缺功能（而且不会报错）：")
        for m in missing:
            print("   -", m)
        print(f"\n当前解释器：{sys.executable}")
        print(REQUIRED_HINT)
        return 1
    if "--allow-system-python" not in sys.argv:
        check_interpreter()             # 有 .venv 就必须用它（见函数说明）
    else:
        print(f"  打包解释器：{sys.executable}"
              f"（Python {'.'.join(str(x) for x in sys.version_info[:3])}，"
              f"已按 --allow-system-python 放行）")
    print(f"环境检查通过（{sys.version.split()[0]}）："
          + "、".join(m for m, _ in REQUIRED))
    _ghost = check_hidden_imports()
    if _ghost:
        print(f"  ⚠ 下面这些 --hidden-import 在本环境里**不存在**（等于没写，"
              f"PyInstaller 只会静默忽略）：{'、'.join(_ghost)}")
    else:
        print("  --hidden-import 全部存在")

    # 只出文件夹版这一种形态；老文档/脚本里还在传 `--文件夹版`，保留兼容并提示一句
    # （以前这里只赋值给一个从不使用的变量，等于这个参数被静默忽略）。
    if "--文件夹版" in sys.argv:
        print("提示：现在只出文件夹版，「--文件夹版」无需指定（保留兼容）。")
    make_notices()                      # 先出许可证声明与索引，下面要平铺进产物
    clear_stray_temp_dirs()
    stashed = stash_data()

    # 只出一种形态：文件夹版（单文件版与 Inno setup.exe 已撤，理由见文件顶部说明）。
    # 文件夹版启动时**不需要**把运行库解压到临时目录，所以
    #   · 不会碰到「创建临时目录失败」（bootloader 在 TEMP 里建 _MEI<pid> 目录失败
    #     就直接弹框退出）—— 2026-10-09 用户真机上撞到过，单文件版就这么废的；
    #   · 冷启动快得多（单文件版每次开机第一次启动都要先解压 ~1500 个文件）。
    print("=== 打包文件夹版（免解压，启动不依赖临时目录）===")
    _common = list(COMMON)
    _vf = _version_file()               # exe 属性里的版本/产品名/版权（打包 A1）
    if _vf:
        _common += ["--version-file", str(_vf)]
        print(f"  已带上版本资源：{_vf.name}")
    rc = run(["--onedir", "--name", "小可批量打印助手", "--distpath", str(DIST),
              "--workpath", str(WORK / "work_onedir"), "--specpath", str(WORK)]
             + _common + ["main.py"])
    restore_data(stashed)
    if rc != 0:
        print(f"\n❌ PyInstaller 失败（退出码 {rc}）。")
        return rc

    out = APP_DIR / "小可批量打印助手.exe"
    if not out.exists():
        print(f"\n❌ 没看到产物：{out}")
        return 1
    # 删掉随包带进来的 UCRT/VC 运行库副本（见 drop_bundled_ucrt 的说明）：
    # 这些副本在新系统上会盖掉系统自带版本，表现是"双击没反应"。
    print("=== 清理随包运行库副本（UCRT / VC++）===")
    n_ucrt = drop_bundled_ucrt(APP_DIR)
    print(f"  共移除 {n_ucrt} 个文件（0 个也正常：新版 PyInstaller 已经不带了）")
    # 给最终用户看的说明（怎么运行、怎么发给别人、杀软误报怎么办）一起放进去。
    # 收件人往往不是开发者，光给一个 exe 他不知道 _internal 不能拆开。
    if GUIDE.exists():
        shutil.copy2(str(GUIDE), str(APP_DIR / GUIDE.name))
        print(f"已附带 {GUIDE.name}（给最终用户看的运行说明）")
    # 先放 LICENSE 与许可证声明再压 zip，免得压缩包里漏掉协议
    ship_license(APP_DIR / "LICENSE")
    ship_notices(APP_DIR)            # 许可证声明 + licenses\ 全文（AGPL/GPL 义务）
    ship_rescue_tools(APP_DIR)       # 急救与诊断脚本（双击就能用，2026-10-10 加）
    size = sum(f.stat().st_size for f in APP_DIR.rglob("*") if f.is_file())
    print(f"\n产物：{out}")
    print(f"整个文件夹 {size / 1024 / 1024:.1f} MB，要拷就整个「小可批量打印助手」文件夹一起拷。")
    make_zip()
    ship_license(DIST / "LICENSE")

    print("\n=== 创建桌面快捷方式 ===")
    try:
        subprocess.call([sys.executable, str(BASE / "创建桌面快捷方式.py")])
    except Exception as exc:
        print("快捷方式创建失败：", exc)

    print("\n打包完成，产物在：", DIST)
    for f in sorted(DIST.glob("*")):
        print("  -", f.name)
    return 0


if __name__ == "__main__":
    sys.exit(main())
