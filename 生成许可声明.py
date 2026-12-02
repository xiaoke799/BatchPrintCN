# -*- coding: utf-8 -*-
"""生成「第三方组件与许可证.txt」+ licenses\\ 全文 + 许可证索引.json。

为什么要这个脚本
    本项目内置 PyMuPDF/MuPDF（AGPL-3.0 双许可）与 SumatraPDF（GPLv3）。
    对外分发二进制时，附许可证全文与声明是法定义务；手工维护 16 份全文
    必然漏、必然过期。打包前 `build_exe.py` 会自动调用它。

数据从哪来（**只复制真实文件，绝不凭空生成许可证文本**）
    · pip 包：`importlib.metadata` 找到该包的 dist-info，复制其中的 LICENSE/COPYING；
    · Python 本体：`sys.prefix\\LICENSE.txt`；
    · Tcl/Tk：`sys.prefix\\tcl\\tk8.6\\license.terms`；
    · SumatraPDF：仓库里的 `tools\\SumatraPDF-GPLv3.txt`；
    · AGPL：优先仓库 `licenses\\AGPL-3.0.txt`，其次 PyMuPDF 包内的 AGPL 全文。
    找不到就**明确报缺口**，不会写一个空文件冒充。

用法
    python 生成许可声明.py            # 生成；缺文件只告警，退出码 0
    python 生成许可声明.py --严格      # 发布闸门：任何一份全文缺失/过短 → 退出码 1
"""
from __future__ import annotations

import argparse
import importlib.metadata as md
import json
import platform
import re
import shutil
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent
OUT_DIR = BASE / ".devdeps" / "许可声明"
LIC_DIR = OUT_DIR / "licenses"
NOTICES = OUT_DIR / "第三方组件与许可证.txt"
INDEX = OUT_DIR / "许可证索引.json"

# 许可证全文短于这个字节数基本可以断定是空文件/占位符（最短的 MIT 也有 ~1 KB）
MIN_LICENSE_BYTES = 900

SOURCE_URL = "https://github.com/xiaoke799"
SOURCE_EMAIL = "celiang-xiang@foxmail.com"


def read_app_meta() -> tuple[str, str]:
    """从 app/config.py 读名字与版本（正则，避免 import 时建目录等副作用）。"""
    text = (BASE / "app" / "config.py").read_text(encoding="utf-8")
    name = re.search(r'^APP_NAME\s*=\s*"([^"]+)"', text, re.M)
    ver = re.search(r'^APP_VERSION\s*=\s*"([^"]+)"', text, re.M)
    return (name.group(1) if name else "小可批量打印助手",
            ver.group(1) if ver else "0.0.0")


APP_NAME, APP_VERSION = read_app_meta()


def dist_version(dist_name: str) -> str:
    try:
        return md.version(dist_name)
    except Exception:                                              # noqa: BLE001
        return "未知版本"


_LICENSE_NAMES = frozenset({
    "license", "licence", "copying", "copyright", "notice",
    "license.txt", "licence.txt", "copying.txt", "copyright.txt", "notice.txt",
})


def find_dist_file(dist_name: str, name_part: str) -> Path | None:
    """在包的 dist-info 里按文件名片段找某个文件（如 AGPL 全文）。"""
    try:
        dist = md.distribution(dist_name)
    except Exception:                                              # noqa: BLE001
        return None
    for f in dist.files or []:
        if name_part.lower() not in str(f).lower():
            continue
        try:
            p = Path(dist.locate_file(f))
        except Exception:                                          # noqa: BLE001
            continue
        if p.is_file():
            return p
    return None


def find_dist_license(dist_name: str) -> Path | None:
    """在一个 pip 包的 dist-info 里找主许可证文件。

    只看 `*.dist-info/` 下的文件，**不看包内子目录** —— 否则 matplotlib 会
    抓到字体目录里的 LICENSE_DEJAVU、numpy 会抓到 libdivide，那都不是主许可证。
    文件名必须**正好**是 license/copying/…（`LICENSE.external` 这种第三方
    字体许可不算主许可证）。
    """
    try:
        dist = md.distribution(dist_name)
    except Exception:                                              # noqa: BLE001
        return None
    best: tuple[tuple[int, int], Path] | None = None
    for f in dist.files or []:
        parts = str(f).split("/")
        if not any(p.endswith(".dist-info") for p in parts):
            continue
        name = parts[-1].lower()
        if name not in _LICENSE_NAMES:
            continue
        try:
            p = Path(dist.locate_file(f))
        except Exception:                                          # noqa: BLE001
            continue
        if not p.is_file():
            continue
        # 层级越浅越像主许可证；带 licenses/ 子目录的优先（numpy/lxml 的规范位置）
        depth = len(parts)
        prefer = 0 if "licenses" in [x.lower() for x in parts] else 1
        score = (depth, prefer)
        if best is None or score < best[0]:
            best = (score, p)
    return best[1] if best else None


def first_existing(paths) -> Path | None:
    for p in paths:
        try:
            if p and Path(p).is_file():
                return Path(p)
        except Exception:                                          # noqa: BLE001
            continue
    return None


def _pip(name, file, license_name, use, url, extra_sources=()):
    return dict(name=name, dist=name, file=file, license=license_name,
                use=use, url=url,
                sources=list(extra_sources),
                version=None)


def build_components() -> list[dict]:
    """组件清单。版本尽量从当前环境取，许可证从包内复制。"""
    py_lic = Path(sys.prefix) / "LICENSE.txt"
    tcl_lic = Path(sys.prefix) / "tcl" / "tk8.6" / "license.terms"
    # PyMuPDF 的 dist-info 里 COPYING 只是简短说明，AGPL 全文在 licenses/ 下
    pymupdf_agpl = (find_dist_file("pymupdf", "GNU_AFFERO_GPL_3.0")
                    or find_dist_license("pymupdf"))
    return [
        dict(name="Python (CPython)", dist=None, version=platform.python_version(),
             license="PSF-2.0", use="整个程序的语言运行时（内置解释器与标准库）",
             url="https://docs.python.org/3/license.html",
             file="Python-PSF-2.0.txt", sources=[py_lic]),
        dict(name="Tcl/Tk", dist=None, version="8.6",
             license="Tcl/Tk License (BSD 风格)", use="图形界面控件库（内置）",
             url="https://www.tcl.tk/software/tcltk/license.html",
             file="Tcl-Tk-license.txt", sources=[tcl_lic]),
        dict(name="PyMuPDF", dist="pymupdf", version=None,
             prefer_file="GNU_AFFERO_GPL_3.0",
             license="AGPL-3.0（或 Artifex 商业许可）",
             use="PDF 读取/写入/合并/排版（**进程内 import，属链接**）—— 见下文合规缺口",
             url="https://pymupdf.readthedocs.io/en/latest/about.html#license-and-copyright",
             file="PyMuPDF-与-MuPDF-AGPL-3.0.txt",
             sources=[pymupdf_agpl, BASE / "licenses" / "AGPL-3.0.txt"]),
        dict(name="MuPDF", dist=None, version="随 PyMuPDF 内置",
             license="AGPL-3.0（或 Artifex 商业许可）",
             use="PyMuPDF 内置的 PDF 渲染/解析原生库（mupdfcpp64.dll、_mupdf.pyd）",
             url="https://mupdf.com/licensing/index.html",
             file="PyMuPDF-与-MuPDF-AGPL-3.0.txt", sources=[pymupdf_agpl]),
        _pip("Pillow", "Pillow-MIT-CMU.txt", "MIT-CMU",
             "图片解码/缩放（JPG/PNG/TIFF/PSD…）", "https://python-pillow.org/"),
        _pip("numpy", "NumPy-BSD-3-Clause.txt", "BSD-3-Clause",
             "数值计算（matplotlib 依赖）", "https://numpy.org/"),
        _pip("matplotlib", "matplotlib-LICENSE.txt", "PSF 风格 (matplotlib License)",
             "把 DXF 图纸画成 PDF（内置字体 DejaVu/STIX 各有许可证，随包已带）",
             "https://matplotlib.org/stable/users/project/license.html"),
        _pip("ezdxf", "ezdxf-MIT.txt", "MIT", "解析 DXF 图纸",
             "https://ezdxf.mozman.at/"),
        _pip("lxml", "lxml-BSD-3-Clause.txt",
             "BSD-3-Clause（libxml2/libxslt 为 MIT）",
             "XML/HTML 解析（EPUB、网页排版）", "https://lxml.de/"),
        dict(name="pywin32", dist="pywin32", version=None, license="PSF-2.0",
             use="调用 Office / WPS COM 接口、打印机 API（win32print）",
             url="https://github.com/mhammond/pywin32",
             file="pywin32-PSF-2.0.txt",
             # pywin32 项目整体是 PSF-2.0；包内 win32\license.txt 只有 1.5 KB
             # 的 BSD 声明，不能当 PSF 全文用。优先附 Python 的 LICENSE.txt。
             sources=[py_lic,
                      Path(sys.prefix) / "Lib" / "site-packages" / "win32" / "license.txt",
                      Path(sys.prefix) / "Lib" / "site-packages" / "pythonwin" / "license.txt"]),
        _pip("python-dateutil", "python-dateutil-Apache-2.0.txt",
             "Apache-2.0 / BSD-3-Clause（双许可）",
             "解析文档里的日期（matplotlib 依赖）",
             "https://dateutil.readthedocs.io/"),
        _pip("fonttools", "fontTools-MIT.txt", "MIT",
             "字体处理（matplotlib 依赖）",
             "https://github.com/fonttools/fonttools"),
        _pip("contourpy", "contourpy-BSD-3-Clause.txt", "BSD-3-Clause",
             "等值线计算（matplotlib 依赖）",
             "https://github.com/contourpy/contourpy"),
        _pip("kiwisolver", "kiwisolver-BSD-3-Clause.txt", "BSD-3-Clause",
             "约束求解（matplotlib 依赖）",
             "https://github.com/nucleic/kiwi"),
        _pip("tkinterdnd2", "tkinterdnd2-MIT.txt", "MIT",
             "把文件拖进窗口", "https://github.com/Eliav2/tkinterdnd2"),
        dict(name="SumatraPDF", dist=None, version="3.6.1", license="GPLv3",
             use="静默打印（**以独立进程方式调用未修改的官方 exe，属聚合而非链接**）",
             url="https://github.com/sumatrapdfreader/sumatrapdf",
             file="SumatraPDF-GPLv3.txt",
             sources=[BASE / "tools" / "SumatraPDF-GPLv3.txt"]),
    ]


def resolve_license(comp: dict) -> Path | None:
    """按候选顺序找许可证来源：指定的全文文件 → dist-info 主许可证 → 显式候选。"""
    if comp.get("dist") and comp.get("prefer_file"):
        p = find_dist_file(comp["dist"], comp["prefer_file"])
        if p is not None:
            return p
    if comp.get("dist"):
        p = find_dist_license(comp["dist"])
        if p is not None:
            return p
    return first_existing(comp.get("sources") or [])


def collect() -> tuple[list[dict], dict[str, Path], list[str]]:
    """算出每个组件的版本与许可证来源；返回 (组件, 文件→来源, 缺口说明)。"""
    comps = build_components()
    copies: dict[str, Path] = {}
    gaps: list[str] = []
    for c in comps:
        if c.get("version") is None and c.get("dist"):
            c["version"] = dist_version(c["dist"])
        src = resolve_license(c)
        if src is None:
            gaps.append(f"{c['name']}：找不到许可证全文")
            c["source"] = None
            continue
        size = src.stat().st_size
        if size < MIN_LICENSE_BYTES:
            gaps.append(f"{c['name']}：{src} 只有 {size} 字节，疑似占位符")
        c["source"] = src
        copies[c["file"]] = src
    # AGPL 单独一份（程序里「帮助 → 开源许可」按这个名字找）
    agpl = first_existing([BASE / "licenses" / "AGPL-3.0.txt",
                           copies.get("PyMuPDF-与-MuPDF-AGPL-3.0.txt")])
    if agpl is None:
        gaps.append("AGPL-3.0.txt：找不到全文")
    else:
        copies["AGPL-3.0.txt"] = agpl
    return comps, copies, gaps


def write_licenses(copies: dict[str, Path], gaps: list[str]) -> None:
    LIC_DIR.mkdir(parents=True, exist_ok=True)
    for name, src in copies.items():
        try:
            shutil.copy2(str(src), str(LIC_DIR / name))
        except Exception as exc:                                   # noqa: BLE001
            gaps.append(f"{name}：复制失败（{exc}）")


def fmt_table(comps: list[dict]) -> str:
    rows = ["组件                        版本           许可证"
            "                               许可证全文"]
    for c in comps:
        rows.append(f"{c['name']:<26}{str(c['version']):<14}"
                    f"{c['license']:<38}{c['file']}")
    return "\n".join(rows)


def write_notices(comps: list[dict], gaps: list[str]) -> None:
    build_tool_ver = dist_version("pyinstaller")
    body = f"""==============================================================================
{APP_NAME} v{APP_VERSION} · 第三方组件与许可证
==============================================================================

本程序**自身**的代码按 Apache License 2.0 发布（完整条款见同目录 LICENSE）。
但程序内置了若干第三方组件，其中 **PyMuPDF / MuPDF 是 AGPL-3.0**（强著佐权），
所以**本发行版整体依据 AGPL-3.0 授权给收件人**（全文见 licenses\\AGPL-3.0.txt），
自有代码同时也可依 Apache-2.0 使用。第三节写清了这套安排是怎么满足 AGPL 的。

本文件把随包的组件列全，并把各自许可证全文放在同目录 licenses\\ 里，随程序一起分发。
程序里也能直接看：菜单「帮助 → 开源协议与第三方许可」，点左边的组件就能看全文。

【如果你是最终用户】
  你只需要知道：这些都允许免费使用与分发，你不用做任何事。想看清楚条款就看
  licenses\\ 里对应的文本。

【如果你是分发者 / 二传手】
  请**整个文件夹一起转发**（或使用安装包），不要只把 exe 拿走 ——
  只发 exe 会丢掉许可证与声明，那才是不合规。

------------------------------------------------------------------------------
一、随程序一起分发的第三方组件
------------------------------------------------------------------------------

{fmt_table(comps)}

"""
    for c in comps:
        body += (f"· {c['name']} {c['version']}\n"
                 f"    用途：{c['use']}\n"
                 f"    许可证：{c['license']}\n"
                 f"    官方：{c['url']}\n"
                 f"    全文：licenses\\{c['file']}\n\n")
    body += f"""------------------------------------------------------------------------------
二、构建期使用、**不随包分发**的工具（致谢）
------------------------------------------------------------------------------

· PyInstaller {build_tool_ver} —— GPL-2.0-or-later WITH Bootloader Exception
    打包器。它明确授予「无限许可」去链接/嵌入编译后的引导器，所以打包分发是允许的
    https://pyinstaller.org/en/stable/license.html
· WiX Toolset 6.x —— Microsoft Reciprocal License (MS-RL)
    制作 MSI 安装包
    https://wixtoolset.org/
· LibreOffice （用户自备，不随包） —— MPL-2.0
    可选后备转换引擎：只在用户本机装有它时才调用
    https://www.libreoffice.org/about-us/licenses/

------------------------------------------------------------------------------
三、本发行版如何满足 AGPL-3.0（PyMuPDF / MuPDF）
------------------------------------------------------------------------------

PyMuPDF 及其内置的 MuPDF 采用「GNU AGPL-3.0 或 Artifex 商业许可」双许可。
本程序在**同一进程内 import PyMuPDF**，这属于链接：对外分发二进制时，
AGPL-3.0 的义务就落到整个发行版上。本项目**已按 AGPL-3.0 履行**，具体是：

  ✅ (1) 整体许可：本发行版整体（含自带代码与全部第三方组件）依据 AGPL-3.0 授权给收件人，
         完整全文见 licenses\\AGPL-3.0.txt。程序自带的代码同时也可依 Apache-2.0 使用
         （见同目录 LICENSE）—— 两者对收件人并行有效，AGPL-3.0 是整体分发的那一份。
  ✅ (2) 附许可证全文：AGPL-3.0 全文随包（licenses\\AGPL-3.0.txt），
         安装包与文件夹版都能在程序里「帮助 → 开源协议与第三方许可」直接点开查看。
  ✅ (3) 完整对应源码：本项目源码即为对应源码，获取途径——
         · 项目仓库：{SOURCE_URL}（源码与打包脚本都在里面）
         · 仓库不可用时发邮件索取：{SOURCE_EMAIL}（会提供完整源码）
  ✅ (4) 无额外限制：不对收件人行使 AGPL-3.0 授予的权利附加任何额外限制；
         本程序也没有联网功能，不涉及 AGPL 第 13 条的网络交互条款。
  ✅ (5) 适当法律声明：程序「关于」对话框显示版权与无担保声明，
         并指明在哪里查看本许可证（AGPL-3.0 第 0/5(d) 条要求的 Appropriate Legal Notices）。

其他两条路线（如果将来想改回只按 Apache-2.0 分发才需要，现在不必做）：
  · 向 Artifex 购买 PyMuPDF 商业许可；
  · 把 PyMuPDF 换成宽松许可的引擎（如 Apache-2.0 的 pypdfium2），
    代价是 PDF 排版、合并、水印、N-up 等要重写。

本包已随附 AGPL-3.0 全文（见 licenses\\ 里的 PyMuPDF-与-MuPDF-AGPL-3.0.txt）✔

SumatraPDF 是 GPLv3，但它是**以独立进程方式调用**的未修改官方 exe：
这属于「聚合」，不要求本程序整体改用它那套许可证；只需随包附 GPLv3 全文
（licenses\\SumatraPDF-GPLv3.txt）并告知源码获取途径，本文件已做到。

------------------------------------------------------------------------------
四、怎么拿到这些组件的源码
------------------------------------------------------------------------------

· PyMuPDF / MuPDF：https://github.com/pymupdf/PyMuPDF 与 https://mupdf.com/downloads/
  （AGPL 义务要求你能向收件人提供对应源码；路线 A 下建议在发行说明里给出上面链接
   以及本项目源码地址。）
· SumatraPDF：https://github.com/sumatrapdfreader/sumatrapdf
· 其余 Python 组件：见各自官方地址（上文第一节已列）。

==============================================================================
说明：本文档由「生成许可声明.py」在打包时自动生成，请勿手工修改；
      内容依据本机 Python 环境的包元数据（dist-info）与实际许可证文件生成。
      本文档不是法律意见；正式对外发布前建议找律师确认。
==============================================================================
"""
    if gaps:
        body += "\n⚠ 生成时发现的缺口（正式发布前必须补齐）：\n"
        for g in gaps:
            body += f"  · {g}\n"
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    NOTICES.write_text(body, encoding="utf-8-sig")


def write_index(comps: list[dict]) -> None:
    payload = {
        "app": {
            "name": APP_NAME,
            "version": APP_VERSION,
            "license": "Apache-2.0（自有代码）",
            "aggregate_license": "AGPL-3.0（因内置 PyMuPDF/MuPDF，本发行版整体依 AGPL-3.0 分发）",
            "license_file": "LICENSE",
            "agpl_file": "licenses/AGPL-3.0.txt",
            "source_url": SOURCE_URL,
            "source_email": SOURCE_EMAIL,
        },
        "notices": NOTICES.name,
        "components": [
            {"name": c["name"], "version": str(c["version"]),
             "license": c["license"], "use": c["use"], "url": c["url"],
             "file": f"licenses/{c['file']}"}
            for c in comps
        ],
    }
    INDEX.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                     encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(description="生成第三方组件与许可证声明")
    ap.add_argument("--严格", dest="strict", action="store_true",
                    help="缺任何一份许可证全文就返回 1（发布闸门）")
    args = ap.parse_args()

    print("=== 生成第三方组件与许可证声明 ===")
    comps, copies, gaps = collect()
    write_licenses(copies, gaps)
    write_notices(comps, gaps)
    write_index(comps)

    ok = 0
    for c in comps:
        src = c.get("source")
        mark = "✅" if src and Path(src).stat().st_size >= MIN_LICENSE_BYTES else "⚠"
        ok += 1 if mark == "✅" else 0
        print(f"  {mark} {c['name']:<28} {str(c['version']):<14} {c['file']}")
    print(f"\n产物：{NOTICES}")
    print(f"      {INDEX}")
    print(f"      {LIC_DIR}\\（{len(copies)} 份全文）")
    print(f"组件 {len(comps)} 个，全文齐全 {ok} 个。")
    if gaps:
        print("\n⚠ 缺口：")
        for g in gaps:
            print(f"  · {g}")
        if args.strict:
            print("\n--严格：缺口未补齐，返回 1（正式发布前必须处理）。")
            return 1
    else:
        print("\n全部许可证全文齐全。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
