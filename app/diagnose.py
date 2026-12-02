# -*- coding: utf-8 -*-
"""现场诊断包：把"出问题时该看的东西"一次收齐，用户点一下就能发出来。

来由（2026-10-10 真机事故复盘，见《真机日志分析》）：
    用户报「运行不了，解压的也运行不了，还删除不了」，可程序自己的
    `data\\历史记录.json` 里**一条失败都没有** —— 因为启动阶段的故障根本进不了
    任务队列（历史只记"跑完的任务"）。现场只留在 `data\\logs` 里，
    而普通用户不会去翻、也不知道该发哪个文件，于是开发者一直在盲飞。

所以诊断分两层：
  · 程序**完全起不来**（双击没反应）→ 用随包的「急救_诊断.bat」（rescue.ps1），
    它会结束卡住的实例、采集环境、再启动一次盯 25 秒，最后生成「诊断报告.txt」；
  · 程序**能跑但不对** → 用本模块（界面：「关于 → 导出诊断包」），
    把日志 + 环境 + 历史 + 设置打成一个 zip，用户直接发过来。

铁律：**绝不调用任何可能卡住的东西**（COM、打印机驱动、纸盒/DEVMODE 枚举、
      外部进程、网络路径），每一项都各自 try/except —— 诊断本身绝不能成为
      新的故障点，那才是真的讽刺。
"""

from __future__ import annotations

import os
import platform
import sys
import time
import zipfile
from pathlib import Path

# 收进包里的日志文件名（data\logs 下）
_LOG_FILES = ("启动.txt", "错误日志.txt", "LibreOffice失败输出.txt",
              "启动卡住_堆栈.txt", "上次启动未完成.txt")
# 收进包里的数据文件（data 下）
_DATA_FILES = ("历史记录.json", "设置.json", "自检报告.json")


def _ver() -> tuple[str, str]:
    from .config import APP_NAME, APP_VERSION
    return APP_NAME, APP_VERSION


def env_lines() -> list[str]:
    """采集环境摘要。每一行都是"用户/开发者一眼能看懂的事实"。"""
    out: list[str] = []

    def add(text: str) -> None:
        out.append(text)

    name, ver = _ver()
    add(f"{name} {ver}")
    add(f"时间：{time.strftime('%Y-%m-%d %H:%M:%S')}")
    add(f"系统：{platform.platform()}（{platform.machine()}）")
    add(f"Python：{sys.version.split()[0]}  打包运行：{bool(getattr(sys, 'frozen', False))}")
    add(f"可执行：{sys.executable}")

    from . import config
    add("")
    add("【目录与临时目录】")
    for label, val in (("程序目录", config.BASE_DIR), ("数据目录", config.DATA_DIR),
                       ("输出目录", config.OUT_DIR), ("日志目录", config.LOG_DIR),
                       ("中间目录", config.TMP_DIR), ("转换临时目录", config.SCRATCH_DIR)):
        try:
            p = Path(val)
            add(f"  {label}：{p}（存在={p.exists()}，可写={os.access(str(p), os.W_OK)}）")
        except Exception as exc:                                  # noqa: BLE001
            add(f"  {label}：读取失败 {exc}")
    add(f"  TMP  = {os.environ.get('TMP') or '（空）'}")
    add(f"  TEMP = {os.environ.get('TEMP') or '（空）'}")
    note = getattr(config, "TEMP_FIX_NOTE", "")
    add(f"  临时目录自愈：{note or '正常，没动过'}")

    add("")
    add("【外部组件】")
    try:
        from . import printer
        sm = Path(printer._LOCAL_SUMATRA)
        add(f"  SumatraPDF：{'有' if sm.exists() else '缺'}  {sm}")
    except Exception as exc:                                      # noqa: BLE001
        add(f"  SumatraPDF：检查失败 {exc}")
    try:
        from . import converters
        add(f"  Office 能力：{converters.office_available()}")
    except Exception as exc:                                      # noqa: BLE001
        add(f"  Office 能力：检查失败 {exc}")
    try:
        from . import converters
        oda = converters._find_oda_converter()
        add(f"  ODA（DWG）：{oda or '未检测到'}")
    except Exception as exc:                                      # noqa: BLE001
        add(f"  ODA（DWG）：检查失败 {exc}")

    add("")
    add("【打印机】（只列名字，不查驱动/纸盒 —— 那一步在离线打印机上会卡住）")
    try:
        from . import printer
        names = printer.list_printers()
        dft = printer.default_printer()
        add(f"  共 {len(names)} 台；默认：{dft or '（无）'}")
        for n in names:
            add(f"    {'*' if n == dft else ' '} {n}")
    except Exception as exc:                                      # noqa: BLE001
        add(f"  枚举失败：{exc}")

    add("")
    add("【说明】本文件由「关于 → 导出诊断包」生成；不含任何文件内容，")
    add("        只含路径、环境、日志与设置。日志里可能出现过你的文件名。")
    add("        设置里的 PDF 密码字段在打包时已清空；用户名已替换为 %用户%。")
    return [_mask_user(x) for x in out]


def _collect(dest: Path) -> list[tuple[Path, str]]:
    """返回 [(源文件, 包内名字)]。只收存在且非空的。"""
    from . import config
    items: list[tuple[Path, str]] = []
    for fn in _LOG_FILES:
        p = Path(config.LOG_DIR) / fn
        if p.is_file() and p.stat().st_size > 0:
            items.append((p, f"日志/{fn}"))
    for fn in _DATA_FILES:
        if fn == "设置.json":
            continue        # 设置里有明文的 PDF 密码，改由 build_bundle 脱敏后再写入
        p = Path(config.DATA_DIR) / fn
        if p.is_file() and p.stat().st_size > 0:
            items.append((p, f"数据/{fn}"))
    return items


# ── 脱敏（2026-10-11 审计发现，三处独立互证）───────────────────────────────
# 诊断包原先会把 `设置.json` 原样打进去，而里面有 `打开密码`/`PDF打开密码` 的**明文**；
# 界面与「怎么用.txt」还写着"不含任何文件内容"、并让用户"直接发给开发者"——
# 用户照做就等于把加密 PDF 的口令交了出去。以下两处把它堵住。
_REDACT_KEYS = ("打开密码", "PDF打开密码")
_REDACT_HINTS = ("密码", "口令", "密钥", "token", "Token", "secret", "Secret")


def _mask_user(text: str) -> str:
    """把路径里的用户名换成 %用户%（只认 `\\Users\\<名字>` 与用户主目录，避免误伤普通词）。

    2026-11-17：JSON 文本里的反斜杠是**两个**（`C:\\\\Users\\\\X`），
    原来只替换 `USERPROFILE` 的单反斜杠写法，于是「数据/历史记录.json」这类
    文件里的路径压根没脱敏。两种写法都要换，且先换单的、再换双的。
    """
    import re
    home = os.environ.get("USERPROFILE") or ""
    user = os.environ.get("USERNAME") or ""
    if home:
        text = text.replace(home, "%用户%")
        text = text.replace(home.replace("\\", "\\\\"), "%用户%")
    if user:
        text = re.sub(r"(?i)(\\Users\\)" + re.escape(user) + r"(?=\\|$)",
                      r"\1%用户%", text)
        # JSON 转义形式：\\Users\\X\\ 也别漏掉（home 没设时靠这条兜底）
        text = re.sub(r"(?i)(\\\\Users\\\\)" + re.escape(user) + r"(?=\\\\|$)",
                      r"\1%用户%", text)
    return text


def _sanitized_settings() -> tuple[str | None, list[str]]:
    """返回 (脱敏后的设置.json 文本, 被隐去的键名列表)；读不出来则 (None, [])。"""
    import json
    from . import config
    p = Path(config.DATA_DIR) / "设置.json"
    try:
        if not (p.is_file() and p.stat().st_size > 0):
            return None, []
        data = json.loads(p.read_text(encoding="utf-8", errors="replace"))
    except Exception:                                             # noqa: BLE001
        return None, []
    removed: list[str] = []
    if isinstance(data, dict):
        for key in list(data):
            name = str(key)
            if key in _REDACT_KEYS or any(h in name for h in _REDACT_HINTS):
                if data.get(key) not in ("", None):
                    removed.append(name)
                data[key] = ""
    try:
        return json.dumps(data, ensure_ascii=False, indent=2), removed
    except Exception:                                             # noqa: BLE001
        return None, []


def build_bundle(dest_dir=None) -> str:
    """打包成一个 zip，返回 zip 路径。任何单个文件读不出来都不会让整包失败。"""
    from .config import APP_VERSION, OUT_DIR
    name, _ = _ver()
    dest = Path(dest_dir or OUT_DIR)
    dest.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    zip_path = dest / f"诊断包_{stamp}.zip"

    env_text = "\r\n".join(env_lines())
    errors: list[str] = []
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("环境.txt", env_text)
        z.writestr("怎么用.txt", (
            f"{name} 诊断包\r\n"
            f"版本 {APP_VERSION}　生成于 {time.strftime('%Y-%m-%d %H:%M:%S')}\r\n"
            "\r\n"
            "把这个 zip 直接发给开发者即可。里面是：\r\n"
            "  环境.txt          系统 / 目录 / 外部组件 / 打印机清单\r\n"
            "  日志/             启动面包屑、错误日志、LibreOffice 失败输出、卡住时的调用栈\r\n"
            "  数据/             历史记录、设置（密码字段已清空）、自检报告\r\n"
            "                    （历史与自检报告里的本机用户名也已隐去）\r\n"
            "\r\n"
            "关于隐私：设置里的 PDF 密码字段**已经在打包前清空**，包里不会带密码；\r\n"
            "          环境.txt 里的用户名已替换成 %用户%。日志与历史里仍可能出现\r\n"
            "          你的文件名和路径 —— 发之前可以先自己解压看一眼。\r\n"
            "\r\n"
            "如果程序是「双击没反应、窗口出不来」，请改用程序目录里的\r\n"
            "「急救_诊断.bat」：它会结束卡住的实例并生成一份更完整的诊断报告。\r\n"))
        for src, arc in _collect(dest):
            try:
                if arc in ("数据/历史记录.json", "数据/自检报告.json"):
                    # 历史记录里现在存着「源文件全路径」（打印历史要能重打那一批），
                    # 自检报告里也有目录路径。这两个是文本，打包前先做用户名脱敏，
                    # 不能像以前那样原样 z.write 出去（诊断包是要外发的）。
                    raw = Path(src).read_text(encoding="utf-8", errors="replace")
                    z.writestr(arc, _mask_user(raw))
                else:
                    z.write(str(src), arc)
            except Exception as exc:                              # noqa: BLE001
                errors.append(f"{arc}: {exc}")
        san, removed = _sanitized_settings()
        if san is not None:
            z.writestr("数据/设置.json", san)
            if removed:
                z.writestr("已隐去的敏感项.txt",
                           "为避免泄露，以下设置项在打包时已被清空（其余内容原样）：\r\n"
                           + "\r\n".join(f"  · {k}" for k in removed)
                           + "\r\n\r\n这些是 PDF 打开密码一类的口令，不需要发给我们；\r\n"
                             "如果确实与故障有关，请只告诉我们「设置了密码」即可。\r\n")
        if errors:
            z.writestr("收集失败的文件.txt", "\r\n".join(errors))
    return str(zip_path)


def startup_note() -> str:
    """上次启动没走完时，给用户看的话（没这回事就返回空串）。

    读 `data\\logs\\上次启动未完成.txt`（由 main.py 在启动时落、走到事件循环才清）
    与 `启动卡住_堆栈.txt` 的末尾 —— 把"上次卡在哪一步"直接讲出来，
    而不是让用户去猜"为什么上次双击没反应"。
    """
    try:
        from .config import LOG_DIR
        mark = Path(LOG_DIR) / "上次启动未完成.txt"
        if not mark.is_file():
            return ""
        text = mark.read_text(encoding="utf-8", errors="replace").strip()
        mark.unlink()                       # 只提醒一次，避免每次启动都弹
    except Exception:
        return ""
    lines = [ln for ln in text.splitlines() if ln.strip()]
    head = lines[-1] if lines else ""
    parts = ["上一次启动**没有正常走完**（这次已经正常了）。", ""]
    if head:
        parts.append(f"上次最后停在这一步：{head}")
    try:
        from .config import LOG_DIR
        stack = Path(LOG_DIR) / "启动卡住_堆栈.txt"
        if stack.is_file():
            tail = [ln for ln in stack.read_text(encoding="utf-8", errors="replace")
                    .splitlines() if ln.strip()][-12:]
            if tail:
                parts.append("")
                parts.append("当时抓到的调用栈（最后几行）：")
                parts.extend(tail)
            parts.append("")
            parts.append(f"完整堆栈在：{stack}")
    except Exception:
        pass
    parts.append("")
    parts.append("如果反复出现，请点「关于 → 导出诊断包」把现场发给我。")
    return "\n".join(parts)


def _self_test() -> int:
    """手动自检：python -m app.diagnose"""
    print("=" * 70)
    print("诊断包自检")
    print("=" * 70)
    for ln in env_lines():
        print("  " + ln)
    path = build_bundle()
    print("\n已生成：", path)
    with zipfile.ZipFile(path) as z:
        for info in z.infolist():
            print(f"  {info.filename:<34} {info.file_size:>8} B")
    return 0


if __name__ == "__main__":
    sys.exit(_self_test())
