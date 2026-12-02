# -*- coding: utf-8 -*-
"""把小可批量打印助手打成 MSI 安装包（WiX）。

★ 为什么用 MSI（本项目**唯一**的安装包形态；2026-10-10 起 Inno 方案已撤）
    setup.exe 是「自解压程序」：运行时要先把自己解到 %TEMP%\\is-XXXX.tmp\\ 再执行。
    未签名的自解压程序往临时目录落地文件，正是安全软件爱拦的行为 ——
    在装了火绒的机器上实测报「安装程序无法创建目录 … 错误 5: 拒绝访问」，
    连安装向导都出不来。（单文件版 exe 当年也是栽在同一件事上：解压到临时目录被拦，
    弹 "Could not create temporary directory!"，所以它也被撤了。）

    .msi 不是可执行程序，它是一份**数据**，由微软签名的 msiexec.exe 执行安装。
    拦「未签名程序写临时目录」的规则对它不生效，所以在被管得严的机器上更可靠。

★ 按用户安装，不装 Program Files、不要管理员
    %LOCALAPPDATA%\\Programs\\XiaoKeBatchPrint
    目录名用英文：外部组件（SumatraPDF / LibreOffice / ODA）对非 ASCII 路径不友好。
    数据（设置/日志/输出）在 <安装目录>\\data\\ 下跟着程序走。
    理由详见 installer.wxs 顶部注释。

前提：
  1. 先跑「打包成文件夹版.bat」，产出 发行版\\小可批量打印助手\\
     （安装包就是把那个文件夹装进去，所以必须先有它；
      源目录比 app\\ 下的源码旧时本脚本**拒绝打包**，见下面的「原料新鲜度」）
  2. 要有 WiX：dotnet tool install --global wix --version "6.*"
     （**必须用 6.x**：WiX 7 要求接受 OSMF 付费维护协议，构建脚本不该替你同意）

用法：双击「打包成MSI.bat」，或 python 打包成MSI.py
     加 --force 可以跳过原料新鲜度检查（真的要用旧原料打包时才加）
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path

BASE = Path(__file__).resolve().parent
# 与 build_exe.py 一致：默认 `发行版`，可用环境变量 BP_DIST 覆盖
# （旧产物目录被锁住时会换父目录打包，两边必须读同一个值，否则 MSI 会拿到旧产物）。
DIST = Path(os.environ.get("BP_DIST") or (BASE / "发行版"))
SRC_DIR = DIST / "小可批量打印助手"
SRC_EXE = SRC_DIR / "小可批量打印助手.exe"
# 运行数据目录：1.0.0 起叫 data，老产物里叫「数据」。两个名字都不进安装包
# （与 build_exe.py 的同名常量保持一致）。
RUNTIME_DATA_DIRS = ("data", "数据")
WXS = BASE / "installer.wxs"
LICENSE = BASE / "LICENSE"
# 和 wix 6.0.2 对齐；不写死的话会拉到面向 WiX 7 的版本，加载不进 6.x
WIX_UI_EXT_VERSION = "6.0.2"
# 原料新鲜度：源码比源目录里的 exe 新就拒绝打包，除非显式加 --force
FORCE_FLAG = "--force"


def find_wix() -> Path | None:
    """找 WiX 的 CLI。它是 dotnet 全局工具，默认落在 %USERPROFILE%\\.dotnet\\tools。"""
    cands = []
    env = os.environ.get("WIX_EXE")
    if env:
        cands.append(Path(env))
    home = os.environ.get("USERPROFILE") or os.path.expanduser("~")
    cands.append(Path(home) / ".dotnet" / "tools" / "wix.exe")
    from shutil import which
    found = which("wix")
    if found:
        cands.append(Path(found))
    for c in cands:
        try:
            if c.is_file():
                return c
        except OSError:
            continue
    return None


def read_version() -> str:
    text = (BASE / "app" / "config.py").read_text(encoding="utf-8")
    m = re.search(r'^APP_VERSION\s*=\s*"([^"]+)"', text, re.M)
    return m.group(1) if m else "1.0.0"


# 产物名带版本号（2026-12-02）：用户机器上同时放着几个版本时不会互相覆盖，
# 发给别人也能一眼看出是哪个版本。必须在 read_version 之后定义。
OUT = DIST / f"小可批量打印助手_安装版_v{read_version()}.msi"


def to_msi_version(ver: str) -> str:
    """把 APP_VERSION 规整成 Windows Installer 认的 x.y.z。

    ProductVersion 只允许最多三段十进制数（每段 0~255 / 0~65535），
    '1.0.1-beta'、'1.0'、'1.0.0.0' 这类写法直接喂给 WiX 会编译失败，
    或者被悄悄截断成另一个版本号（那样 MajorUpgrade 又会认错版本）。
    """
    nums = [int(n) for n in re.findall(r"\d+", ver)[:3]]
    while len(nums) < 3:
        nums.append(0)
    return ".".join(str(n) for n in nums)


# —— 文件清单：为什么不让 WiX 自己收 ——
# WiX 的 <Files Include="..."> 会给**每个文件**生成一个 Component。本程序 1422 个
# 文件就是 1424 个组件，Windows Installer 要逐个写注册表、登记安装状态 —— 双击后
# 要等半天才出向导、装一次一两分钟，慢就慢在这儿。
# 改成每个 Component 塞 FILES_PER_COMPONENT 个文件后，组件数降到几十个，这点开销
# 基本消失。代价是失去「单文件修复 / 增量补丁」的粒度，对这个应用无所谓。
FILES_WXS = BASE / "installer_files.wxs"
FILES_PER_COMPONENT = 60
# 组件 GUID / Id 由这个命名空间 + **文件相对路径**派生：同一份清单每次编译得到
# 同一批 GUID，源目录增删别处的文件也不会让某个组件换身份。
# （GUID 变了会被 Windows Installer 当成全新组件，覆盖安装/修复就失去一致性；
#  以前是按全局序号 cmp_0001、f_00001 派生的，随便加一个文件就会让后面全体错位。）
COMPONENT_GUID_NS = uuid.UUID("6f1a3d92-8c47-4e05-9b3a-2d7c5e8f1a64")
# WiX 标准标识符（Directory/@Id、Component/@Id、File/@Id）的长度上限
ID_LIMIT = 72

_XML_ESCAPES = (("&", "&amp;"), ("<", "&lt;"), (">", "&gt;"), ('"', "&quot;"))


def xml_escape(s: str) -> str:
    for raw, esc in _XML_ESCAPES:
        s = s.replace(raw, esc)
    return s


def dir_id(rel: str) -> str:
    """相对目录路径 → 合法的 WiX Directory Id（只允许字母数字下划线点）。

    WiX 的标识符有长度上限（标准标识符 72 字符），而 numpy 带的许可证目录路径
    相当深，例如：
        _internal/numpy-2.4.6.dist-info/licenses/numpy/_core/include/numpy/libdivide
    直接拼出来有 88 个字符，会刷出一串 WIX1026 警告。超长时改成
    「前 56 字符 + 路径的稳定哈希」，既压到限长内，又不会两个目录撞成同一个 Id。

    注意：单看这一个函数无法发现「归一化撞车」（a/b 与 a_b 都会变成 a_b），
    真正保证互不相同的是 build_dir_ids()；本函数保留给单独调用它的场合。
    """
    safe = re.sub(r"[^A-Za-z0-9_]", "_", rel) if rel else "root"
    did = "d_" + safe
    if len(did) <= ID_LIMIT:
        return did
    return _hashed_id("d_", safe, rel, 8)


def path_hash(key: str, n: int = 8) -> str:
    """路径 → 定长十六进制短哈希（同一个路径永远是同一串）。"""
    return uuid.uuid5(COMPONENT_GUID_NS, key).hex[:n]


def _hashed_id(prefix: str, safe: str, key: str, n: int) -> str:
    keep = max(1, ID_LIMIT - len(prefix) - 1 - n)
    return f"{prefix}{safe[:keep]}_{path_hash(key, n)}"


def unique_ids(prefix: str, keys: "list[str]") -> dict[str, str]:
    """键集合 → 一组稳定、合法、**互不相同**的 WiX Id。

    规则：
      · 能放下就用「前缀 + 路径里非字母数字的字符全换成下划线」的可读形式；
      · 超长（numpy 的深层许可证目录能到 88 字符）改成「截断 + 路径短哈希」；
      · 归一化后跟别人撞车（`a/b` 与 `a_b` 都变成 `a_b`）就**追加原路径哈希**，
        哈希逐次加长直到不再撞 —— 撞车与否只看这组键自身，与扫描顺序无关。
    """
    out: dict[str, str] = {}
    taken: set[str] = set()
    for key in keys:
        safe = re.sub(r"[^A-Za-z0-9_]", "_", key) if key else "root"
        cand = prefix + safe
        if len(cand) > ID_LIMIT:
            cand = _hashed_id(prefix, safe, key, 8)
        n = 8
        while cand in taken:
            n += 2
            cand = _hashed_id(prefix, safe, key, n)
        taken.add(cand)
        out[key] = cand
    return out


def guid_for(name: str) -> str:
    return "{" + str(uuid.uuid5(COMPONENT_GUID_NS, name)).upper() + "}"


def write_files_fragment() -> tuple[Path, int, int]:
    """扫描源目录，生成收拢全部程序文件的 WiX fragment。返回 (路径, 文件数, 组件数)。"""
    # 运行数据目录（data\ / 老名字 数据\）**永不进安装包**：main() 打包前已经把它删掉，
    # 这里再兜一道 —— 万一将来那道复核被改松，也不能把开发机的设置与几百 MB 临时文件
    # 装进 MSI（2026-10-11 真的差一点：864 MB 诊断日志 + 设置.json）。
    rel_files = sorted(
        str(p.relative_to(SRC_DIR)) for p in SRC_DIR.rglob("*")
        if p.is_file() and p.relative_to(SRC_DIR).parts[0] not in RUNTIME_DATA_DIRS
    )
    _skipped = sum(1 for p in SRC_DIR.rglob("*")
                   if p.is_file() and p.relative_to(SRC_DIR).parts[0] in RUNTIME_DATA_DIRS)
    if _skipped:
        print(f"  ⚠ 源目录里还有 {_skipped} 个运行数据文件，已按策略排除（不进安装包）")

    # 目录树：parent(相对路径) -> [child(相对路径)]
    tree: dict[str, list[str]] = {}
    for rel in rel_files:
        parts = rel.split("\\")[:-1]
        for i in range(len(parts)):
            parent = "\\".join(parts[:i])
            child = "\\".join(parts[:i + 1])
            kids = tree.setdefault(parent, [])
            if child not in kids:
                kids.append(child)

    # Id 全部按相对路径稳定派生（与扫描顺序无关），且保证互不相同。
    # 目录集合 = tree 的键（有子目录的那些）∪ 各键下的子目录（叶子目录只出现在值里）。
    all_dirs = set(tree)
    for kids in tree.values():
        all_dirs.update(kids)
    dir_ids = unique_ids("d_", sorted(all_dirs))

    lines = [
        '<?xml version="1.0" encoding="utf-8"?>',
        "<!-- 本文件由 打包成MSI.py 自动生成，不要手改。",
        "     Directory/Component/File 的 Id 与 Component 的 GUID 都由**文件相对路径**",
        "     派生（见脚本里的 unique_ids / guid_for），所以源目录增删文件不会让",
        "     「别的」组件换身份。 -->",
        '<Wix xmlns="http://wixtoolset.org/schemas/v4/wxs">',
        "",
        "  <Fragment>",
        '    <DirectoryRef Id="INSTALLFOLDER">',
    ]

    def emit(rel: str, indent: int) -> None:
        for child in sorted(tree.get(rel, [])):
            pad = " " * indent
            name = xml_escape(child.split("\\")[-1])
            lines.append(f'{pad}<Directory Id="{dir_ids[child]}" Name="{name}">')
            emit(child, indent + 2)
            lines.append(f"{pad}</Directory>")

    emit("", 6)
    lines += ["    </DirectoryRef>", "  </Fragment>", "", "  <Fragment>",
              '    <ComponentGroup Id="AppFiles">']

    # 按**所在目录**分组再分块：一个 Component 里的文件必须装到同一个目录，否则
    # <Component Directory="..."> 只对第一个文件成立，后面的会被装错地方。
    by_dir: dict[str, list[str]] = {}
    for rel in rel_files:
        by_dir.setdefault("\\".join(rel.split("\\")[:-1]), []).append(rel)

    # 每个 Component 的身份 = 它的 keypath 文件（块里第一个文件）的相对路径。
    # 用路径而不是序号：给任何目录增删文件，别的组件（尤其是别的目录里的）
    # Id/GUID 都不会跟着变，覆盖安装因此认得自己。
    key_rels = []
    for sub in sorted(by_dir):
        bucket = by_dir[sub]
        for start in range(0, len(bucket), FILES_PER_COMPONENT):
            key_rels.append(bucket[start])
    comp_ids = unique_ids("cmp_", key_rels)
    file_ids = unique_ids("f_", rel_files)

    n_comp = 0
    n_file = 0
    for sub in sorted(by_dir):
        bucket = by_dir[sub]
        target = dir_ids[sub] if sub else "INSTALLFOLDER"
        for start in range(0, len(bucket), FILES_PER_COMPONENT):
            chunk = bucket[start:start + FILES_PER_COMPONENT]
            key_rel = chunk[0]
            lines.append(f'      <Component Id="{comp_ids[key_rel]}" Directory="{target}" '
                         f'Guid="{guid_for(key_rel)}">')
            for i, rel in enumerate(chunk):
                keypath = ' KeyPath="yes"' if i == 0 else ""
                src = xml_escape(str(SRC_DIR.relative_to(BASE) / rel))
                lines.append(f'        <File Id="{file_ids[rel]}" Source="{src}"{keypath} />')
                n_file += 1
            lines.append("      </Component>")
            n_comp += 1

    lines += ["    </ComponentGroup>", "  </Fragment>", "</Wix>", ""]
    FILES_WXS.write_text("\n".join(lines), encoding="utf-8")
    return FILES_WXS, len(rel_files), n_comp


def to_rtf(text: str) -> str:
    """纯文本转 RTF。

    安装向导的「许可证」页只认 RTF。中文一律转成 \\uNNNN? 转义，
    这样不依赖代码页，免得换个系统就变乱码。
    """
    out = [r"{\rtf1\ansi\deff0{\fonttbl{\f0\fnil\fcharset134 Microsoft YaHei;}}"
           r"\viewkind4\uc1\pard\f0\fs18 "]
    for ch in text:
        if ch == "\r":
            continue
        if ch == "\n":
            out.append("\\par\n")
        elif ch == "\t":
            out.append("\\tab ")
        elif ord(ch) < 128:
            out.append("\\" + ch if ch in "\\{}" else ch)
        else:
            out.append(f"\\u{ord(ch)}?")
    out.append("}")
    return "".join(out)


def make_license_rtf(version: str) -> Path:
    """把 LICENSE 转成向导要的许可证 RTF。

    向导的许可页是用户装机时唯一会认真扫一眼的法律文本，所以要写清真实的许可安排：
    自有代码 Apache-2.0，而**整包**因为内置 PyMuPDF/MuPDF 而按 AGPL-3.0 分发，
    并指明随包附带的全文位置（AGPL 第 4 条要求给收件人一份许可证副本）。
    """
    lic = BASE / "LICENSE"
    body = lic.read_text(encoding="utf-8", errors="replace") if lic.is_file() else ""
    head = (f"小可批量打印助手  v{version}\n\n"
            "本程序自有代码按 Apache License 2.0 发布（完整条款见下）；\n"
            "由于内置了 PyMuPDF / MuPDF（AGPL-3.0 双许可），本发行版**整体**\n"
            "依据 GNU AGPL-3.0 授权给你：可以自由使用、修改、分发，也允许商用，\n"
            "但不提供任何担保。\n\n"
            "许可证完整条款：\n"
            "  · Apache-2.0：https://www.apache.org/licenses/LICENSE-2.0\n"
            "  · AGPL-3.0  ：https://www.gnu.org/licenses/agpl-3.0.txt\n"
            "安装目录下也随附了全文：licenses\\AGPL-3.0.txt 与 LICENSE；\n"
            "程序里点菜单「帮助 → 开源协议与第三方许可」还能逐项查看各组件的许可证。\n"
            "完整对应源码见 https://github.com/xiaoke799 （或发邮件索取）。\n"
            "下面随附本项目的版权声明与 Apache-2.0 正文。\n\n")
    dst = BASE / "installer" / "许可证.rtf"
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text(to_rtf(head + body), encoding="ascii", errors="replace")
    return dst


def decode(raw: bytes) -> str:
    for enc in ("utf-8", "gbk"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


# —— 原料新鲜度 ——
# 安装包是把「文件夹版」整个装进去，所以源目录里的 exe 必须比 app\ 下的源码新。
# 2026-10-09 真的出过事：文件夹版 zip 是 14:09 打的，而源码 14:31 才改完 ——
# 改完 —— 安装包照样"成功"产出，还打印了版本号和文件数，看着一切正常，
# 发出去跑的却是改动前的旧逻辑。所以这里宁可拒绝打包。
def newest_source() -> tuple[float, Path | None]:
    """app\\**\\*.py 与 main.py 里最后一次改动（mtime 与文件）。"""
    newest_m, newest_p = 0.0, None
    for p in sorted((BASE / "app").rglob("*.py")) + [BASE / "main.py"]:
        try:
            m = p.stat().st_mtime
        except OSError:
            continue
        if m > newest_m:
            newest_m, newest_p = m, p
    return newest_m, newest_p


def fmt_time(ts: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))


def report_freshness(src_exe: Path) -> bool:
    """打印「源码 vs 源目录 exe」的时间戳对比，返回源目录是否够新。"""
    src_m, src_p = newest_source()
    try:
        exe_m = src_exe.stat().st_mtime
    except OSError:
        return False
    which = src_p.relative_to(BASE) if src_p else "(没扫到源码)"
    print(f"原料    : 源目录 exe {fmt_time(exe_m)}"
          f" / 源码最新 {fmt_time(src_m)}（{which}）")
    return src_m <= exe_m


def ensure_license() -> str:
    """把根目录的 LICENSE 放进取材目录，保证它真的跟着安装包发出去。

    Apache-2.0 第 4 条要求「随分发提供许可证副本」，程序「关于」里也写了
    「完整协议随程序附带 LICENSE 文件」。build_exe.py 打文件夹版时会顺手放一份，
    这里再兜一道：源目录是旧产物（那时候还没把 LICENSE 放进去）也不会漏。
    """
    if not LICENSE.is_file():
        return "❌ 根目录没有 LICENSE"
    dst = SRC_DIR / "LICENSE"
    try:
        if dst.is_file() and dst.read_bytes() == LICENSE.read_bytes():
            return f"{dst.relative_to(BASE)}（与根目录一致）"
        shutil.copy2(str(LICENSE), str(dst))
        return f"{dst.relative_to(BASE)}（已复制进取材目录）"
    except OSError as exc:
        return f"⚠ 复制失败：{exc}"


def main() -> int:
    print("=" * 70)
    print("打包 MSI 安装包（WiX）")
    print("=" * 70)

    if not SRC_EXE.is_file():
        print(f"\n❌ 没找到文件夹版：{SRC_EXE}")
        print("   安装包是把「文件夹版」装进去，所以要先双击「打包成文件夹版.bat」。")
        return 1

    fresh = report_freshness(SRC_EXE)
    if not fresh and FORCE_FLAG not in sys.argv:
        src_m, src_p = newest_source()
        print("\n❌ 源目录里的文件夹版比源码旧，装出来的包跑的是旧逻辑：")
        print(f"   源码最新改动 {fmt_time(src_m)}（{src_p.relative_to(BASE) if src_p else '?'}）"
              f" 晚于 exe {fmt_time(SRC_EXE.stat().st_mtime)}")
        print("   请先双击「打包成文件夹版.bat」重打一份文件夹版，再回来打安装包。")
        print(f"   （确实要用旧原料打包，加 {FORCE_FLAG}：python 打包成MSI.py {FORCE_FLAG}）")
        return 1
    if not fresh:
        print(f"\n⚠ {FORCE_FLAG}：跳过原料新鲜度检查，打出来的安装包里是**旧原料**。")

    wix = find_wix()
    if wix is None:
        print("\n❌ 没找到 WiX（wix.exe）。装一下（用户级，不要管理员）：")
        print('   dotnet tool install --global wix --version "6.*"')
        print("   注意必须用 6.x：WiX 7 要求接受 OSMF 付费维护协议。")
        print("   也可以设环境变量 WIX_EXE 指向已有的 wix.exe。")
        return 1

    # 源目录里可能有开发机跑出来的运行数据（data\ 或旧名 数据\）—— 里面存着输出
    # 目录、打印机名，绝不能跟着安装包发给别人。删干净之后**必须复核**：
    # 2026-10-11 实测过一次：残留的隐藏 EXCEL.EXE 抓着 data\temp\Diagnostics 里的日志，
    # rmtree 删不掉（ignore_errors 把异常吞了，脚本照样往下走），而下面 write_files_fragment()
    # 是逐个文件枚举的 —— 于是 864 MB 诊断日志 + 开发机的设置.json 全都会进安装包。
    for name in ("data", "数据"):
        junk = SRC_DIR / name
        if not junk.exists():
            continue
        shutil.rmtree(junk, ignore_errors=True)
        if junk.exists():
            print(f"\n❌ 源目录里的运行数据删不掉：{junk}")
            print("   最常见的原因：残留的隐藏 Excel/Office/WPS 进程正抓着 data\\temp 里的文件"
                  "（隐藏窗口、没有界面）。")
            print("   先双击「发行版\\急救_诊断.bat」结束这类残留进程，再重跑本脚本。")
            print("   绝不能带着它打包：里面有你的输出目录与打印机名，"
                  "而且可能有几百 MB 的临时文件（装出来的包会大一个数量级）。")
            return 1
        print(f"\n已从源目录移除运行数据：{name}\\（不然会打进安装包）")

    version = read_version()
    msi_version = to_msi_version(version)
    print(f"\nWiX     : {wix}")
    print(f"源目录  : {SRC_DIR}")
    print(f"版本号  : {version}", end="")
    print(f"（注入 MSI 的 ProductVersion = {msi_version}）"
          if msi_version == version else
          f"（规整成 MSI 能认的 {msi_version} 后注入）")

    # LICENSE 先放进源目录，再数文件数：报出来的「源大小」要和真正装进去的一致
    print(f"许可证  : {ensure_license()}")

    size = sum(f.stat().st_size for f in SRC_DIR.rglob("*") if f.is_file())
    nfiles = sum(1 for f in SRC_DIR.rglob("*") if f.is_file())
    print(f"源大小  : {size / 1024 / 1024:.1f} MB / {nfiles} 个文件")

    rtf = make_license_rtf(version)
    print(f"许可证页: {rtf.relative_to(BASE)}（由 LICENSE 生成）")

    files_wxs, n_files, n_comp = write_files_fragment()
    print(f"文件清单: {files_wxs.name} —— {n_files} 个文件收进 {n_comp} 个组件")
    print("            （WiX 默认一个文件一个组件，1400 多个组件会让安装慢上好几倍）")
    print("            （组件 Id/GUID 按文件相对路径派生，增删文件不会让别的组件换身份）")

    print("\n开始编译（cab 高压缩，167 MB 大概几十秒）…\n")

    if OUT.exists():
        OUT.unlink()
    # 需要 UI 扩展才有安装向导（欢迎/许可/选文件夹/进度/完成）。
    # 版本号和 WiX 对齐，避免拉到面向 WiX 7 的版本。
    # -d Version=... 是**必须**的：installer.wxs 里的 Package/@Version 用的是
    # 预处理器变量 $(Version)，不传就等于用文件里那个仅供阅读的默认值 1.0.0，
    # 于是 Upgrade 表永远按 1.0.0 比对（同版本重装会留下两条「应用和功能」记录）。
    cmd = [str(wix), "build", str(WXS), str(files_wxs), "-arch", "x64",
           "-d", f"Version={msi_version}",
           "-ext", f"WixToolset.UI.wixext/{WIX_UI_EXT_VERSION}",
           "-culture", "zh-CN",
           "-o", str(OUT)]
    proc = subprocess.run(cmd, cwd=str(BASE), capture_output=True)
    out = decode(proc.stdout) + decode(proc.stderr)
    for line in out.strip().splitlines():
        print("  " + line)

    if proc.returncode != 0:
        print(f"\n❌ 编译失败，wix 退出码 {proc.returncode}")
        return proc.returncode
    if not OUT.is_file():
        print(f"\n⚠ 报告成功但没有产物：{OUT}")
        return 1

    mb = OUT.stat().st_size / 1024 / 1024
    print(f"\n✅ 产物：{OUT}")
    print(f"   体积 {mb:.1f} MB（源文件夹 {size / 1024 / 1024:.1f} MB）")
    # 手写组件（开始菜单/桌面快捷方式、安装目录注册表键）在 installer.wxs 里。
    # 以前写死 +2，加组件后就会少报一个 —— 直接从 wxs 数，别再手抄。
    hand = len(re.findall(r"<Component\s+Id=", WXS.read_text(encoding="utf-8")))
    print(f"   版本 {msi_version}（已注入 ProductVersion / Upgrade 表）"
          f"、{n_files} 个文件 / {n_comp + hand} 个组件")
    print("   安装位置：%LOCALAPPDATA%\\Programs\\XiaoKeBatchPrint"
          "（按用户装，不要管理员、不弹 UAC）")
    print("\n发给别人：直接发这一个 .msi，双击 → 下一步 → 完成。")
    print("自测：python tests\\自测_MSI安装包.py")
    return 0


if __name__ == "__main__":
    sys.exit(main())
