# -*- coding: utf-8 -*-
"""打印环境自检：给用户用的「一键诊断」，输出可直接复制的文本报告。

和 app/diagnose.py 的区别（别混用）：
  · diagnose.py 打的是**诊断包**（zip：日志 + 脱敏设置 + 环境），给开发者排查用；
  · 这里是**逐项结论 + 建议**，用户在「帮助 → 打印环境自检」里点一下就看得到，
    打印不出来时直接把这段文本复制给支持人员。
  · main.py 的 --selfcheck 是打包验货（量列宽、写 json 后退出），也不是这个。

铁律（今天的事故都是这么来的）：
  1. **绝不真的提交打印作业**：不调 print_pdf*、不喂 output=、不弹「另存为」；
  2. **绝不改系统默认打印机**：只读 GetDefaultPrinter，不切 COM 的 ActivePrinter；
  3. 每个检查独立兜异常，一项卡住/报错不影响其余项，也不许把界面拖死
     （可能卡的进程调用一律 Popen + 显式超时 + kill，不用 subprocess.run(timeout=)）；
  4. 报告里的路径做用户名脱敏，且**不含任何文件内容、不含任何密码**。

这个模块不 import tkinter，可以在无界面环境里直接跑自测。
"""

from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .config import (APP_NAME, APP_VERSION, BASE_DIR, DATA_DIR, LOG_DIR, OUT_DIR,
                     SCRATCH_DIR, TMP_DIR)

OK = "正常"
WARN = "警告"
BAD = "异常"
SKIP = "跳过"

_SUMATRA_TIMEOUT = 10.0          # 秒；本机出过 rc=1 秒退 / 慢 15~60s 两种异常态


@dataclass
class CheckResult:
    """一项检查的结论。status 只用 OK / WARN / BAD / SKIP 四个值。"""
    name: str
    status: str
    detail: str = ""
    advice: str = ""
    seconds: float = 0.0

    @property
    def mark(self) -> str:
        return {OK: "[正常]", WARN: "[警告]", BAD: "[异常]", SKIP: "[跳过]"}.get(
            self.status, "[?]")

    def as_dict(self) -> dict:
        return {"名称": self.name, "结论": self.status, "详情": self.detail,
                "建议": self.advice, "耗时秒": round(self.seconds, 3)}


def _mask(text: str) -> str:
    """路径里的用户名换掉，报告是要外发的（复用诊断包那套脱敏口径）。"""
    try:
        from .diagnose import _mask_user
        return _mask_user(str(text))
    except Exception:
        return str(text)


def _emit(on_item, r: CheckResult) -> CheckResult:
    if on_item is not None:
        try:
            on_item(r)              # 回调在后台线程里，只允许往队列投，不许碰 Tk
        except Exception:
            pass                    # 展示层坏了不能拖垮检查本身
    return r


def _safe(name: str, fn, on_item) -> CheckResult:
    t0 = time.monotonic()
    try:
        status, detail, advice = fn()
    except Exception as exc:                                      # noqa: BLE001
        status = BAD
        detail = f"检查本身出错：{type(exc).__name__}: {exc}"
        advice = "这一项没查完，可点「重新检测」再试；反复出现请把本报告发回。"
    return _emit(on_item, CheckResult(name, status, _mask(detail), _mask(advice),
                                      time.monotonic() - t0))


# ---------------------------------------------------------------- 单项检查
def _quick_process(args: list[str], timeout: float) -> tuple[int, str, str, bool]:
    """跑一个只读命令；超时必须把子进程杀掉（subprocess.run 的 timeout 不杀）。"""
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            creationflags=flags)
    try:
        out, err = proc.communicate(timeout=timeout)
        return (proc.returncode,
                out.decode("utf-8", "ignore")[:2000],
                err.decode("utf-8", "ignore")[:2000], False)
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
        except Exception:
            pass
        try:
            proc.communicate(timeout=2)
        except Exception:
            pass
        return (-1, "", "", True)


def _check_program():
    frozen = bool(getattr(sys, "frozen", False))
    detail = (f"{APP_NAME} v{APP_VERSION}；运行形态："
              f"{'打包程序' if frozen else '源码运行'}；"
              f"Python {platform.python_version()}；{platform.system()} "
              f"{platform.release()}（{platform.machine()}）\n"
              f"程序目录：{BASE_DIR}")
    return OK, detail, ""


def _check_deps():
    rows, bad = [], []
    for mod, label, required in (("pymupdf", "PyMuPDF（PDF 渲染）", True),
                                 ("PIL", "Pillow（图片）", True),
                                 ("win32print", "pywin32（打印机 / 队列）", True),
                                 ("tkinterdnd2", "tkinterdnd2（拖放）", False),
                                 ("ezdxf", "ezdxf（DXF）", False)):
        try:
            m = __import__(mod)
            ver = (getattr(m, "VersionBind", "") or getattr(m, "__version__", "")
                   or "已安装")
            rows.append(f"{label}：{ver}")
        except Exception as exc:                                   # noqa: BLE001
            rows.append(f"{label}：缺失（{type(exc).__name__}）")
            if required:
                bad.append(label)
    if bad:
        return BAD, "\n".join(rows), "缺少核心依赖，程序可能无法正常工作；建议重新安装或跑一次「安装依赖.bat」。"
    miss = [r for r in rows if "缺失" in r]
    if miss:
        return WARN, "\n".join(rows), "可选组件缺失：对应格式（拖放 / DXF）会不可用，其他功能不受影响。"
    return OK, "\n".join(rows), ""


def _probe_write(d: Path) -> str:
    """在目录里建一个一次性探测文件再删掉，返回空串表示可写。"""
    try:
        d.mkdir(parents=True, exist_ok=True)
        p = d / f"环境自检_{os.getpid()}_{int(time.time() * 1000) % 100000}.tmp"
        fd = os.open(str(p), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        try:
            os.write(fd, b"ok")
        finally:
            os.close(fd)
        os.remove(str(p))
        return ""
    except Exception as exc:                                       # noqa: BLE001
        return f"{type(exc).__name__}: {exc}"


def _check_dirs():
    rows, bad = [], []
    for label, d in (("数据目录", DATA_DIR), ("输出目录", OUT_DIR),
                     ("临时目录", TMP_DIR), ("日志目录", LOG_DIR),
                     ("转换中间目录", SCRATCH_DIR)):
        err = _probe_write(Path(d))
        rows.append(f"{label} {d}：{'可写' if not err else '不可写（' + err + '）'}")
        if err:
            bad.append(label)
    detail = "\n".join(rows)
    if bad:
        return BAD, detail, ("「" + "、".join(bad) + "」不可写：打印/转换会中途失败。"
                             "请检查目录权限、只读介质或安全软件的写入拦截；"
                             "也可在「设置 → 设置默认输出目录」换一个位置。")
    return OK, detail, ""


def _check_disk():
    total, used, free = shutil.disk_usage(str(DATA_DIR))
    gib = 1024 ** 3
    detail = f"数据目录所在盘：共 {total / gib:.1f} GB，可用 {free / gib:.1f} GB"
    if free < 512 * 1024 ** 2:
        return WARN, detail, "可用空间不足 512 MB，合并大批量 PDF 时可能写不下，建议先清理磁盘。"
    return OK, detail, ""


def _check_spooler():
    try:
        import win32serviceutil
        state = win32serviceutil.QueryServiceStatus("Spooler")[1]
        names = {1: "已停止", 2: "正在启动", 3: "正在停止", 4: "运行中",
                 5: "继续挂起", 6: "暂停挂起", 7: "已暂停"}
        text = names.get(state, f"状态代码 {state}")
        if state != 4:
            return BAD, f"Print Spooler：{text}", (
                "打印后台服务没在运行，所有打印都会失败。到 services.msc 里找到 "
                "「Print Spooler」启动它，或在管理员命令行执行 net start spooler。")
        return OK, f"Print Spooler：{text}", ""
    except ImportError:
        return SKIP, "未安装 win32service，跳过服务状态检查", ""
    except Exception as exc:                                       # noqa: BLE001
        return WARN, f"读不到服务状态：{type(exc).__name__}: {exc}", (
            "服务状态读不到不代表一定不能打印，可直接看下面的「打印机列表」结论。")


def _check_printers():
    from . import printer
    names = printer.list_printers()
    if not names:
        return BAD, "系统里一台打印机都没枚举到", (
            "先确认 Windows「设置 → 蓝牙和其他设备 → 打印机」里确实有打印机；"
            "再确认 Print Spooler 在运行。装好打印机后点「重新检测」。")
    shown = "、".join(names[:8]) + (f"…（共 {len(names)} 台）" if len(names) > 8 else "")
    return OK, f"共 {len(names)} 台：{shown}", ""


def _check_default_printer():
    from . import printer
    name = printer.default_printer()
    if not name:
        return WARN, "读不到系统默认打印机", (
            "到 Windows 打印机设置里指定一台默认打印机；也可以在程序的「打印机」下拉框里手动选一台。")
    names = printer.list_printers()
    if names and name not in names:
        return WARN, f"默认打印机「{name}」不在刚才枚举到的列表里", (
            "可能是权限或网络打印机连接问题；建议在程序里手动选一台打印机再试。")
    st = printer.printer_status(name)
    detail = f"默认打印机：{name}；状态：{st}"
    if "未知" in st:
        return WARN, detail, "状态读不到，可到「设置 → 打印队列」看这台打印机的实际作业情况。"
    return OK, detail, ""


def _check_virtual_printer():
    from . import printer
    names = printer.list_printers()
    pdf_like = [n for n in names if any(k in n.lower() for k in
                                       ("pdf", "xps", "virtual", "虚拟"))]
    if not pdf_like:
        return OK, "没有检测到 PDF / XPS 类虚拟打印机", (
            "实体打印会走自带的 SumatraPDF；若想合并输出 PDF，用「输出模式 → 合并为一个 PDF 文件」即可，"
            "不需要虚拟打印机。")
    return OK, "检测到：" + "、".join(pdf_like[:6]), (
        "这类打印机会由程序**直接写出 PDF**（输出目录\\虚拟打印机输出\\），不过驱动；"
        "这是为了避免驱动吞作业和反复弹「另存为」，属正常行为。")


def _check_sumatra_file():
    from . import printer
    exe = printer.sumatra_path()
    if not exe or not Path(exe).is_file():
        return BAD, "没找到 SumatraPDF.exe（tools\\ 下和系统安装位置都没有）", (
            "实体打印目前只有这一条通道。请重新安装本程序补齐 tools\\SumatraPDF.exe，"
            "或改用「输出模式 → 合并为一个 PDF 文件」先出 PDF。")
    size = Path(exe).stat().st_size / 1024 / 1024
    return OK, f"{exe}（{size:.1f} MB）", ""


def _check_sumatra_run():
    from . import printer
    exe = printer.sumatra_path()
    if not exe or not Path(exe).is_file():
        return SKIP, "没有可执行文件，跳过运行探测", ""
    code, out, err, timed_out = _quick_process([exe, "-list-printers"], _SUMATRA_TIMEOUT)
    tail = (err or out or "").strip().replace("\r", " ")[:200]
    if timed_out:
        return BAD, f"-list-printers 超过 {_SUMATRA_TIMEOUT:.0f} 秒没返回（已强制结束）", (
            "SumatraPDF 启动就被卡住，实体打印会超时。常见原因：安全软件 HIPS 拦截、"
            "网络证书吊销检查超时、临时目录被限速。请检查安全软件日志、重启后重试，"
            "并到「关于 → 导出诊断包」把日志发回。")
    if code != 0:
        return BAD, f"-list-printers 退出码 {code}" + (f"；输出：{tail}" if tail else ""), (
            "SumatraPDF 没能正常启动，实体打印会整批失败。请依次排查："
            "① 安全软件（火绒 / WorkBuddy 安全中心）是否拦截了这个 exe；"
            "② 换一个目录再运行；③ 重启后重试；④ 用「关于 → 导出诊断包」留证。")
    lines = [x for x in out.splitlines() if x.strip()]
    return OK, f"-list-printers 退出码 0，读到 {len(lines)} 行输出", ""


def _check_office():
    from . import converters
    caps = converters.available_office(probe=False)     # 只查注册表，毫秒级，不启动 Office
    yes = [k for k, v in caps.items() if v]
    no = [k for k, v in caps.items() if not v]
    detail = ("可用：" + ("、".join(yes) if yes else "无") + "\n"
              "不可用：" + ("、".join(no) if no else "无"))
    lo = converters._find_libreoffice()
    oda = converters._find_oda_converter()
    detail += f"\nLibreOffice：{lo or '未找到'}；ODA（DWG）：{oda or '未找到'}"
    if not yes:
        return WARN, detail, ("没检测到任何 Office 转换引擎：Word / Excel / PPT 需要先另存为 PDF，"
                              "或安装 LibreOffice / WPS 后重新检测。")
    return OK, detail, "「可用」按注册表判断（毫秒级，不启动 Office）；真正转换时还会自动逐级兜底。"


def _check_settings():
    from .config import CONFIG_FILE, load_settings
    if not Path(CONFIG_FILE).is_file():
        return OK, "还没有保存过设置（首次运行会用默认值）", ""
    s = load_settings()
    mode = str(s.get("输出模式", "") or "（未设置）")
    prn = str(s.get("打印机", "") or "（跟随系统默认）")
    out = str(s.get("输出目录", "") or OUT_DIR)
    return OK, (f"输出模式：{mode}\n打印机：{prn}\n输出目录：{out}\n"
                f"设置文件：{CONFIG_FILE}"), ""


def _check_error_log():
    from .errlog import LOG_PATH
    p = Path(LOG_PATH)
    if not p.is_file() or p.stat().st_size == 0:
        return OK, "错误日志为空（近期没有记录到异常）", ""
    size = p.stat().st_size
    try:
        txt = p.read_text(encoding="utf-8", errors="replace")
        n = txt.count("===== [")
    except Exception:                                              # noqa: BLE001
        n = 0
    detail = f"错误日志：{p}（{size / 1024:.0f} KB，约 {n} 条记录）"
    if n:
        return WARN, detail, ("日志里有历史异常，多数是当时的环境问题；"
                              "若打印确实不正常，可用「关于 → 导出诊断包」把日志一并发回。")
    return OK, detail, ""


# ---------------------------------------------------------------- 编排
def run_checks(on_item=None, include_slow: bool = True, probes: dict | None = None
               ) -> list[CheckResult]:
    """逐项跑完，返回全部结果。on_item 每完成一项回调一次（后台线程安全）。

    include_slow=False 跳过「可能要等外部进程」的项，给离线自测用；
    probes 可注入替身函数（键 = 检查名），同样只给自测用。
    任何一项抛异常都会被转成「异常」结论，绝不让整轮自检崩掉。
    """
    p = dict(probes or {})
    results: list[CheckResult] = []

    def one(name, fn, slow=False):
        if slow and not include_slow:
            # 跳过的项也要进结果表：报告必须固定列出全部检查项，
            # 否则「快速模式」的报告会凭空少 5 行，用户以为漏检了。
            r = _emit(on_item, CheckResult(name, SKIP, "已跳过（快速模式）", "", 0.0))
            results.append(r)
            return r
        r = _safe(name, p.get(name, fn), on_item)
        results.append(r)
        return r

    one("程序与系统", _check_program)
    one("关键依赖", _check_deps)
    one("目录可写性", _check_dirs)
    one("磁盘空间", _check_disk)
    one("打印后台服务", _check_spooler)
    one("打印机列表", _check_printers, slow=True)
    one("默认打印机", _check_default_printer, slow=True)
    one("虚拟打印机", _check_virtual_printer, slow=True)
    one("SumatraPDF 文件", _check_sumatra_file)
    one("SumatraPDF 可运行", _check_sumatra_run, slow=True)
    one("Office 转换通道", _check_office, slow=True)
    one("当前设置", _check_settings)
    one("错误日志", _check_error_log)
    return results


def summarize(results: list[CheckResult]) -> dict:
    return {k: sum(1 for r in results if r.status == k)
            for k in (OK, WARN, BAD, SKIP)}


def format_report(results: list[CheckResult], elapsed: float | None = None) -> str:
    """生成可整段复制的中文文本报告（路径已脱敏）。"""
    c = summarize(results)
    lines = [
        f"{APP_NAME} · 打印环境自检报告",
        f"生成时间：{datetime.now():%Y-%m-%d %H:%M:%S}",
        f"版本：{APP_VERSION}  |  系统：{platform.system()} {platform.release()}",
        (f"耗时：{elapsed:.1f} 秒  |  " if elapsed is not None else "")
        + f"结论：正常 {c[OK]} 项 / 警告 {c[WARN]} 项 / 异常 {c[BAD]} 项 / 跳过 {c[SKIP]} 项",
        "",
        "本报告只读取环境信息，没有提交任何打印作业，也没有改动系统默认打印机。",
    ]
    focus = [r for r in results if r.status in (WARN, BAD)]
    if focus:
        lines += ["", "── 需要关注 ──"]
        for r in focus:
            lines.append(f"{r.mark} {r.name}：{r.advice or r.detail}")
    lines += ["", "── 逐项结果 ──"]
    for r in results:
        lines.append(f"{r.mark} {r.name}  ({r.seconds:.2f}s)")
        if r.detail:
            for row in str(r.detail).splitlines():
                lines.append("      " + row)
        if r.advice and r.status in (WARN, BAD):
            lines.append("      建议：" + r.advice)
    lines += ["", "── 说明 ──",
              "· 路径里的本机用户名已替换为 %用户%；报告不含文件内容、不含任何密码。",
              "· 报障时把本段整段复制发出即可；更完整的日志请用「关于 → 导出诊断包」。"]
    return _mask("\n".join(lines))


def report_json(results: list[CheckResult]) -> str:
    """结构化结果（验货 / 自动化用）。"""
    return json.dumps({"版本": APP_VERSION,
                       "生成时间": datetime.now().isoformat(timespec="seconds"),
                       "汇总": summarize(results),
                       "项目": [r.as_dict() for r in results]},
                      ensure_ascii=False, indent=2)
