# -*- coding: utf-8 -*-
"""打印机枚举、静默打印（借助 SumatraPDF）与打印队列监控。"""

from __future__ import annotations

import os
import subprocess
import threading
import time
from pathlib import Path

from .config import DATA_DIR, TOOLS_DIR
from .utils import clamp_copies

_LOCAL_SUMATRA = TOOLS_DIR / "SumatraPDF.exe"


class PrintError(Exception):
    pass


class PrintCancelled(Exception):
    """打印被用户取消（或进程被杀）。

    2026-10-11 审计 A1：提交打印时用的是 `subprocess.run(timeout=600)`，全程**不看
    取消标志** —— 打印机卡住时一个文件要干等 10 分钟，批量失败重试时最坏
    600 + N×600 秒，界面一直"处理中"、点取消没反应。现在改成可中断的等待。
    """


# 取消标志的注入点：与 `set_logger` 同款做法（模块级 sink），**不改函数签名** ——
# 2026-08-11 教训：给 `print_pdf_batch` 加关键字参数会打断测试里的假打印器
# （自测_批量打印.py 的 Recorder 不收新参数，整条批量路径直接记不到调用）。
_cancel_sink = None


def set_cancel_check(fn) -> None:
    """界面/引擎把自己"是否已取消"的判断接进来（None 表示不检查）。"""
    global _cancel_sink
    _cancel_sink = fn


def _should_cancel() -> bool:
    if _cancel_sink is None:
        return False
    try:
        return bool(_cancel_sink())
    except Exception:                                             # noqa: BLE001
        return False


# 自测用的"假打印器"钩子（2026-10-11）。
# 以前测试是直接替换 `printer.subprocess.run` 来抓命令行的 —— 那等于把"内部必须
# 用 subprocess.run 实现"这个细节钉死在测试里，于是这条分支**永远不能**改成能杀
# 进程树的写法；而 `subprocess.run(timeout=…)` 超时后**并不杀子进程**
# （Python 官方文档明确说了要应用自己收尾）—— 实测：一次 2 秒超时的假打印，
# 那个子进程又活了 30 秒才自己退出。放到真实打印上就是"程序报超时了，
# SumatraPDF 还在后台往打印机灌数据"。
# 改成显式钩子后，实现可以随便换，测试也抓得到命令行。
_spawn_hook = None


def set_spawn_hook(fn) -> None:
    """设成 `fn(args, timeout, creationflags) -> (returncode, stdout, stderr)` 即可替换
    真正的进程调用（自测用）；传 None 恢复。"""
    global _spawn_hook
    _spawn_hook = fn


def _timeout_text(timeout: float) -> str:
    return (f"打印超时（等了 {int(timeout)} 秒还没结束）：打印机或驱动可能卡住了。"
            f"请检查打印机是否离线/缺纸，必要时重启打印服务"
            f"（services.msc → Print Spooler）。")


def _run_with_cancel(args, *, timeout: float = 600.0, creationflags: int = 0,
                     cancel_check=None):
    """跑 SumatraPDF 并允许中途取消：返回 (returncode, stdout, stderr)。

    每 0.25 秒看一眼进程；每秒问一次 `cancel_check()`（返回 True 表示用户要取消）。
    取消 / 超时都会**结束整棵进程树**，不会留下后台的 SumatraPDF 占着文件
    （进程已经结束掉的，不再额外发 kill）。
    """
    if _spawn_hook is not None:                 # 自测：不真起进程
        try:
            return _spawn_hook(args, timeout, creationflags)
        except subprocess.TimeoutExpired:
            raise PrintError(_timeout_text(timeout)) from None
    if cancel_check is None:
        cancel_check = _should_cancel
    proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            creationflags=creationflags)
    waited = 0.0
    try:
        while True:
            try:
                out, err = proc.communicate(timeout=0.25)
                return proc.returncode, out or b"", err or b""
            except subprocess.TimeoutExpired:
                waited += 0.25
            if cancel_check is not None and int(waited * 4) % 4 == 0:
                try:
                    if cancel_check():
                        _kill_tree(proc)
                        raise PrintCancelled("用户已取消打印")
                except PrintCancelled:
                    raise
                except Exception as exc:                           # noqa: BLE001
                    # 「点了取消没反应」以前完全没有证据：回调抛异常被静默吞掉，
                    # 循环还会继续等下去。留一笔，但不打断打印。
                    from . import errlog
                    errlog.note_once("打印：取消检查回调出错", exc)
            if waited >= timeout:
                _kill_tree(proc)
                raise PrintError(_timeout_text(timeout))
    finally:
        # 已经正常结束的进程不要再去 kill —— 那会按 pid 误伤"恰好复用了同一个
        # 进程号"的别的进程。
        if proc.poll() is None:
            _kill_tree(proc)


def _kill_tree(proc) -> None:
    """结束这个进程（连同子进程），失败就算了 —— 不能因为清理再抛新异常。"""
    try:
        # 绝对路径调用系统程序：审计 A6 指出"裸程序名 + 不受控 cwd"是可被同目录
        # 同名 exe 顶替的劫持面，系统自带工具一律走 %SystemRoot%\\System32。
        taskkill = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"),
                                "System32", "taskkill.exe")
        if not os.path.isfile(taskkill):
            taskkill = "taskkill"
        subprocess.run([taskkill, "/F", "/T", "/PID", str(proc.pid)],
                       capture_output=True, timeout=15,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception as exc:                                       # noqa: BLE001
        from . import errlog
        errlog.note_once("打印：结束 SumatraPDF 进程树失败", exc)
    try:
        proc.kill()
    except Exception as exc:                                       # noqa: BLE001
        from . import errlog
        errlog.note_once("打印：兜底结束进程失败", exc)


# ------------------------------------------------------------------ 诊断输出
# 这个模块以前把失败全吞在 `except Exception: pass` 里，纸盒枚举彻底失效却
# 潜伏了很久（详见审查报告 A2）。界面启动时把日志函数接进来，失败就有据可查。
_log_sink = None


def set_logger(fn) -> None:
    """把本模块的告警接到界面日志上（不接也能跑，只是少一行提示）。"""
    global _log_sink
    _log_sink = fn


def _warn(msg: str) -> None:
    if not _log_sink:
        return
    try:
        _log_sink(f"打印机：{msg}")
    except Exception as exc:                                       # noqa: BLE001
        from . import errlog
        errlog.note_once("打印：日志回调出错", exc)


# 驱动名 / 端口名在一次运行里不会变，而 writes_pdf_file() 每个文件都会被调到，
# 重复 OpenPrinter 没必要 —— 缓存起来，刷新打印机列表时清一次即可。
_PRINTER_INFO_CACHE: dict[str, dict] = {}


def clear_printer_cache() -> None:
    """刷新打印机列表后调用，避免缓存挡住刚装的打印机。"""
    _PRINTER_INFO_CACHE.clear()


def _printer_info(printer_name: str) -> dict:
    """取 {driver, port}；查不到（没装这台打印机 / 名字是假的）返回空字典。"""
    key = printer_name or ""
    if key in _PRINTER_INFO_CACHE:
        return _PRINTER_INFO_CACHE[key]
    info: dict = {}
    if key:
        try:
            import win32print
            handle = win32print.OpenPrinter(key)
            try:
                raw = win32print.GetPrinter(handle, 2)
                info = {"driver": str(raw.get("pDriverName") or ""),
                        "port": str(raw.get("pPortName") or "")}
            finally:
                win32print.ClosePrinter(handle)
        except Exception:
            info = {}
    _PRINTER_INFO_CACHE[key] = info
    return info


def _printer_text(printer_name: str) -> str:
    """名称 + 驱动名 + 端口名（小写），用于特征匹配。"""
    info = _printer_info(printer_name)
    return " ".join((printer_name or "", info.get("driver", ""),
                     info.get("port", ""))).lower()


def list_printers() -> list[str]:
    try:
        import win32print
    except Exception:
        return []
    try:
        flags = win32print.PRINTER_ENUM_LOCAL | win32print.PRINTER_ENUM_CONNECTIONS
        names = [p[2] for p in win32print.EnumPrinters(flags)]
        return sorted(set(names))
    except Exception:
        return []


def default_printer() -> str:
    try:
        import win32print
        return win32print.GetDefaultPrinter()
    except Exception:
        return ""


def printer_status(name: str) -> str:
    try:
        import win32print
        handle = win32print.OpenPrinter(name)
        info = win32print.GetPrinter(handle, 2)
        win32print.ClosePrinter(handle)
        st = info.get("Status", 0)
        if st == 0:
            return "就绪"
        return f"状态代码 {st}"
    except Exception as exc:
        return f"未知（{exc}）"


# ---------------------------------------------------------------- 打印队列
# 任务提交给 Windows 之后，作业就归后台打印程序（spooler）管了 —— 程序自己的
# 「暂停 / 取消」只能停在"文件与文件之间"，管不到已经进队的作业。这一组函数直接
# 读 spooler：把队列里的作业列出来，并对单个作业做 暂停 / 恢复 / 取消 / 重新开始。
# 界面上的「打印队列监控」窗口用的就是它们。
#
# 两个实测出来的注意点：
#   · EnumJobs 遇到掉线的网络打印机**会卡好几秒** —— 调用方必须放到后台线程里，
#     放主线程会把界面冻住（界面那侧就是这么做的）；
#   · 作业状态是个**位掩码**（可以同时置上"正在打印"和"错误"），所以要把所有
#     置上的位都翻出来，而不是只认第一个。
_JOB_STATUS_TABLE = (
    (0x0010, "正在打印"),
    (0x0001, "已暂停"),
    (0x0002, "错误"),
    (0x0040, "缺纸"),
    (0x0400, "需要人工处理"),
    (0x0020, "脱机"),
    (0x0008, "正在后台处理"),
    (0x0004, "正在删除"),
    (0x0100, "已删除"),
    (0x0800, "重新开始"),
    (0x0200, "被设备队列阻塞"),
    (0x4000, "正在本机处理"),
    (0x2000, "保留中"),
    (0x1000, "已完成"),
    (0x0080, "已打印"),
)


def job_status_text(status, fallback: str = "") -> str:
    """把作业状态的位掩码翻成中文（多个位同时置上时用「、」连起来）。

    status 为 0（刚入队、什么都没置）显示「等待中」；翻不出中文但驱动给了
    自带文字（fallback，通常是英文）时用它兜底，总比显示个裸数字强。
    """
    try:
        bits = int(status or 0)
    except Exception:
        bits = 0
    words = [text for bit, text in _JOB_STATUS_TABLE if bits & bit]
    if words:
        return "、".join(words)
    if fallback:
        return str(fallback)
    return "等待中"


def _pick(d: dict, *keys, default=None):
    """按候选键名取第一个非空值。

    EnumJobs 的字段名在不同 Windows 版本 / 驱动上可能有出入，与其赌一种，
    不如按优先级挨个试（真实环境里 lvl1/lvl2 的键名都见过）。
    """
    for k in keys:
        if k in d:
            v = d[k]
            if v not in (None, ""):
                return v
    return default


def _as_int(v, default: int = 0) -> int:
    """尽量转 int，转不了回默认值 —— 一条畸形记录不该连累整个队列列表。"""
    try:
        return int(v)
    except Exception:
        return default


def normalize_job(raw: dict, printer_name: str) -> dict:
    """把 EnumJobs 返回的一条作业记录规整成界面直接可用的字典。"""
    from .utils import format_size
    status = _pick(raw, "Status", default=0)
    pstatus = str(_pick(raw, "pStatus", default="") or "")
    size = _pick(raw, "Size", default=0)
    submitted = _pick(raw, "Submitted")
    submitted_text = ""
    if submitted is not None:
        try:
            # spooler 返回的 Submitted 是**带 UTC 时区**的时间（实测显示出来比
            # 本地时间早 8 小时）——先转成本地时区再格式化，否则用户会看到
            # 「17:41 提交的作业显示 09:41」这种莫名其妙的时刻。
            if getattr(submitted, "tzinfo", None) is not None:
                submitted = submitted.astimezone()
            submitted_text = submitted.strftime("%m-%d %H:%M:%S")
        except Exception:
            submitted_text = str(submitted)[:19]
    return {
        "printer": printer_name,
        "job_id": _as_int(_pick(raw, "JobId", default=0)),
        "document": str(_pick(raw, "pDocument", "Document", default="") or ""),
        "status_text": job_status_text(status, pstatus),
        "status_raw": _as_int(status),
        "pages": _as_int(_pick(raw, "TotalPages", default=0)),
        "pages_printed": _as_int(_pick(raw, "PagesPrinted", default=0)),
        "size_text": format_size(size) if size else "",
        "submitted_text": submitted_text,
        "owner": str(_pick(raw, "pUserName", default="") or ""),
        "position": _as_int(_pick(raw, "Position", default=0)),
    }


def queue_jobs(printer_name: str) -> list[dict]:
    """列出一台打印机队列里的作业（按排队位置排序）。

    打印机打不开 / 枚举失败时**抛 PrintError**（带中文说明）—— 界面要把失败
    原因显示给用户，不能静默当成"队列是空的"，否则用户会以为作业都打完了。
    """
    try:
        import win32print
    except Exception as exc:
        raise PrintError(f"缺少打印组件（pywin32）：{exc}") from exc
    try:
        handle = win32print.OpenPrinter(printer_name)
    except Exception as exc:
        raise PrintError(f"无法打开打印机「{printer_name}」：{exc}") from exc
    try:
        try:
            raw_jobs = win32print.EnumJobs(handle, 0, -1, 2)
        except Exception:
            # 个别驱动对 2 级信息支持不好，退回 1 级（少 Size / Submitted 字段，
            # 界面显示「—」，不影响其余列）。
            raw_jobs = win32print.EnumJobs(handle, 0, -1, 1)
    except Exception as exc:
        raise PrintError(f"读取「{printer_name}」的打印队列失败：{exc}") from exc
    finally:
        try:
            win32print.ClosePrinter(handle)
        except Exception:
            pass
    jobs = [normalize_job(j, printer_name) for j in (raw_jobs or [])]
    jobs.sort(key=lambda j: (j["position"], j["job_id"]))
    return jobs


def queue_job_ids(printer_name: str) -> set[int] | None:
    """队列里所有作业号（轻量快照，只取 JobId；给"提交后校验"用）。

    读不到（打印机打不开 / 枚举失败）返回 **None** —— 调用方据此**跳过**校验。
    绝不能把"读不到"当成"没提交"，否则网络打印机一掉线就会满屏假警报。
    """
    try:
        import win32print
        handle = win32print.OpenPrinter(printer_name)
    except Exception:
        return None
    try:
        try:
            raw = win32print.EnumJobs(handle, 0, -1, 1)
        except Exception:
            return None
        ids = {_as_int(_pick(j, "JobId", default=0)) for j in (raw or [])}
        ids.discard(0)
        return ids
    finally:
        try:
            win32print.ClosePrinter(handle)
        except Exception:
            pass


def wait_for_new_job(printer_name: str, before_ids, timeout: float = 6.0,
                     interval: float = 0.25) -> bool | None:
    """提交后校验：等队列里出现 before_ids 之外的新作业。

    返回 True=看到了新作业；False=超时也没看到；None=队列读不到（跳过校验）。
    小作业可能"出现又秒完"，所以只要轮询期间**任何一帧**看到过新作业号，
    就算提交成功（不能只看最后一帧）。
    """
    before = set(before_ids or ())
    deadline = time.time() + max(0.0, float(timeout))
    while True:
        ids = queue_job_ids(printer_name)
        if ids is None:
            return None
        if ids - before:
            return True
        if time.time() >= deadline:
            return False
        time.sleep(max(0.05, float(interval)))


JOB_ACTION_LABELS = {"pause": "暂停", "resume": "恢复",
                     "cancel": "取消", "restart": "重新开始"}
# SetJob 的命令码。优先用 pywin32 的常量，取不到时用数值兜底
# （这几个值在 Windows API 里二十年没变过：1=暂停 2=恢复 3=取消 4=重新开始）。
_JOB_CONTROL_FALLBACK = {"pause": 1, "resume": 2, "cancel": 3, "restart": 4}


def control_job(printer_name: str, job_id: int, action: str) -> str:
    """对一个队列作业执行「暂停 / 恢复 / 取消 / 重新开始」，成功返回中文说明。

    失败抛 PrintError。注意：取消**别人**提交的作业需要「管理文档」权限，
    权限不足时会明确提示，不会静默失败。
    """
    if action not in JOB_ACTION_LABELS:
        raise PrintError(f"不支持的队列操作：{action}")
    label = JOB_ACTION_LABELS[action]
    try:
        import win32print
    except Exception as exc:
        raise PrintError(f"缺少打印组件（pywin32）：{exc}") from exc
    cmd = getattr(win32print, f"JOB_CONTROL_{action.upper()}",
                  _JOB_CONTROL_FALLBACK[action])
    try:
        handle = win32print.OpenPrinter(printer_name)
    except Exception as exc:
        raise PrintError(f"无法打开打印机「{printer_name}」：{exc}") from exc
    try:
        # 用 SetJob 的控制命令时：Level 必须为 0、JobInfo 必须为 None（MSDN 约定）。
        win32print.SetJob(handle, int(job_id), 0, None, cmd)
    except Exception as exc:
        raise PrintError(_job_error_text(exc, label, job_id)) from exc
    finally:
        try:
            win32print.ClosePrinter(handle)
        except Exception:
            pass
    return f"已{label}作业 {job_id}（{printer_name}）"


def _job_error_text(exc, label: str, job_id: int) -> str:
    """把 SetJob 的底层异常翻成人能看懂的中文。"""
    code = getattr(exc, "winerror", None)
    if code is None:
        try:
            code = int(exc.args[0])
        except Exception:
            code = None
    if code == 5:
        return (f"{label}作业 {job_id}失败：权限不足 —— "
                f"操作别人提交的作业需要「管理文档」权限")
    if code in (6, 87):
        return f"{label}作业 {job_id}失败：作业不存在或已经打完（刷新列表看看）"
    return f"{label}作业 {job_id}失败：{exc}"


def list_paper_sources(printer_name: str) -> list[tuple[int, str]]:
    """枚举打印机的纸张来源（纸盒 / 纸盘）。返回 [(编号, 名称)]。

    以前这里是坏的、而且**一声不响**，两个坑（都已实测确认）：
      · `DC_BINS` / `DC_BINNAMES` 这两个常量在 **win32con** 里；
        `win32print` 模块里根本没有以 `DC_BIN` 开头的属性（所以老代码必然抛
        AttributeError，被 except 吞掉，纸盒下拉框永远是空的）。
      · `DeviceCapabilities(设备, 端口, 能力)` 的第二个参数是**端口名**，
        传 `None` 会直接 `TypeError: None is not a valid string in this context`；
        传 `""` 或 `pPortName`（如 `USB001`）才行。
    """
    out = [(0, "打印机默认")]
    if not printer_name:
        return out
    try:
        import win32con
        import win32print
        port = _printer_info(printer_name).get("port", "")
        bins = win32print.DeviceCapabilities(printer_name, port, win32con.DC_BINS)
        names = win32print.DeviceCapabilities(printer_name, port, win32con.DC_BINNAMES)
        if bins and names and len(bins) == len(names):
            for b, n in zip(bins, names):
                try:
                    out.append((int(b), str(n)))
                except Exception:
                    continue
    except Exception as exc:
        _warn(f"读取「{printer_name}」的纸盒列表失败（只显示「打印机默认」）：{exc}")
    return out


_SUMATRA_PAPER_MAP = {"A3": "A3", "A4": "A4", "A5": "A5", "B4": "B4", "B5": "B5",
                      "Letter": "Letter", "Legal": "Legal", "Tabloid(11x17)": "Tabloid"}


def paper_size_mm(settings) -> tuple[float, float] | None:
    """当前纸张设置的尺寸（毫米）。「跟随原文件」返回 None。"""
    name = str(settings.get("纸张", "A4"))
    if name == "跟随原文件":
        return None
    from .config import PAPER_SIZES_MM
    if name == "自定义":
        return (float(settings.get("自定义纸宽毫米", 210.0)),
                float(settings.get("自定义纸高毫米", 297.0)))
    wh = PAPER_SIZES_MM.get(name)
    return wh if wh else (210.0, 297.0)


def _bin_by_name(printer_name: str, wanted: str) -> int | None:
    for bid, bname in list_paper_sources(printer_name):
        if bname == wanted:
            return bid
    return None


def pick_paper_source(settings, printer_name: str) -> int | None:
    """按设置确定纸盒编号。None = 不改（用打印机默认）。"""
    choice = str(settings.get("纸张来源", "打印机默认") or "打印机默认")
    if choice in ("打印机默认", "", "自动（按纸张大小）") and not choice.startswith("自动"):
        return None
    if choice.startswith("自动"):
        wh = paper_size_mm(settings)
        if not wh:
            return None
        w_mm, h_mm = wh
        short = min(w_mm, h_mm)
        # 按纸张短边猜纸盒：A3(297)/A4(210)/A5(148)/B4(257)/B5(182)/16开(195)
        target = None
        for key, val in (("A3", 297), ("B4", 257), ("A4", 210), ("16开", 195),
                         ("B5", 182), ("A5", 148)):
            if abs(short - val) <= 6:
                target = key
                break
        if target:
            for bid, bname in list_paper_sources(printer_name):
                if target.upper() in str(bname).upper():
                    return bid
        return None
    return _bin_by_name(printer_name, choice)


# DEVMODE 里我们会改的字段。注意：PyDEVMODEW **既不支持 copy.copy()，也没有
# Copy() 方法**（实测 `TypeError: cannot pickle 'PyDEVMODEW' object`），所以
# 千万不能用 `old = dm` 去"备份"——那只是同一个对象的别名，改完 dm 之后 old
# 也一起变了，恢复时写回去的还是被改过的值（等于没恢复，用户的打印机默认纸型
# 会被永久改掉）。正确做法是把原始字段值逐个记下来，恢复时逐个写回。
_DEVMODE_FIELDS = ("DefaultSource", "PaperSize", "PaperLength", "PaperWidth",
                   "Orientation", "Fields")


def _devmode_snapshot(dm) -> dict:
    snap: dict = {}
    for f in _DEVMODE_FIELDS:
        try:
            snap[f] = int(getattr(dm, f))
        except Exception:
            continue
    return snap


# ── 临时改过打印机纸盒/纸型时留的凭据（2026-10-11 审计 S5）─────────────────
# 恢复失败原来只 `_warn` 一句，用户完全无感 —— 打印机默认纸型会**永久**停在被
# 临时改过的状态（别的软件也跟着用错纸型）；若进程在「打印后不等待」的守护线程
# 恢复之前被杀，连内存里的快照都一起没了。现在改成：改之前先落凭据（原子写）、
# 核验恢复成功才删凭据，剩下的下次启动自动补还原。
_PRINTER_SETTINGS_MARKER = DATA_DIR / "临时改动_打印机设置.json"


def _write_settings_marker(printer_name: str, snapshot) -> None:
    try:
        import json
        import os
        snap = {str(k): int(v) for k, v in dict(snapshot or {}).items()}
        if not snap:
            return
        _PRINTER_SETTINGS_MARKER.parent.mkdir(parents=True, exist_ok=True)
        tmp = (_PRINTER_SETTINGS_MARKER.parent
               / f"{_PRINTER_SETTINGS_MARKER.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps({"打印机": printer_name, "快照": snap},
                                  ensure_ascii=False), encoding="utf-8")
        os.replace(str(tmp), str(_PRINTER_SETTINGS_MARKER))
    except Exception:
        pass


def _read_settings_marker() -> tuple[str, dict]:
    try:
        import json
        data = json.loads(_PRINTER_SETTINGS_MARKER.read_text(encoding="utf-8")) or {}
        return str(data.get("打印机", "") or ""), dict(data.get("快照", {}) or {})
    except Exception:
        return "", {}


def _clear_settings_marker() -> None:
    try:
        if _PRINTER_SETTINGS_MARKER.exists():
            _PRINTER_SETTINGS_MARKER.unlink()
    except Exception:
        pass


def restore_printer_settings_if_left() -> str:
    """上次运行崩在「临时改打印机纸盒/纸型」中间的话，这里补还原（启动时调用）。

    与 `converters.restore_default_printer_if_left()` 对称：凭据在、说明上次没还原完。
    """
    name, snap = _read_settings_marker()
    if not (name and snap):
        _clear_settings_marker()               # 空/坏的凭据留着没用
        return ""
    if restore_printer_settings(name, snap):
        return name
    return ""


def set_temp_printer_settings(printer_name: str, bin_id: int | None = None,
                              paper_mm: tuple[float, float] | None = None):
    """临时改打印机的默认设置（纸盒 / 自定义纸张）。

    返回**改动前各字段的原值快照**（dict），打印结束后交给
    restore_printer_settings 复原；没有需要改的东西时返回 None。

    只改本次打印用到的字段，并且把 DM_* 的 Fields 掩码一起设上（不设掩码
    Windows 会忽略这些字段）。
    """
    if bin_id is None and not paper_mm:
        return None
    try:
        import win32con
        import win32print
        handle = win32print.OpenPrinter(printer_name)
        try:
            info = win32print.GetPrinter(handle, 2)
            dm = info.get("pDevMode")
            if dm is None:
                _warn(f"「{printer_name}」没有可用的 DEVMODE，纸盒/自定义纸型被跳过")
                return None
            snap = _devmode_snapshot(dm)
            if not snap:
                return None
            fields = int(getattr(dm, "Fields", 0) or 0)
            if bin_id is not None:
                dm.DefaultSource = int(bin_id)
                fields |= win32con.DM_DEFAULTSOURCE
            if paper_mm:
                w_mm, h_mm = float(paper_mm[0]), float(paper_mm[1])
                dm.PaperSize = 256                       # DMPAPER_USER
                dm.PaperLength = int(round(h_mm * 10))   # 单位 0.1 毫米
                dm.PaperWidth = int(round(w_mm * 10))
                fields |= (win32con.DM_PAPERSIZE | win32con.DM_PAPERLENGTH
                           | win32con.DM_PAPERWIDTH)
            dm.Fields = fields
            info["pDevMode"] = dm
            win32print.SetPrinter(handle, 2, info, 0)
            _write_settings_marker(printer_name, snap)   # 改成就落凭据：崩溃也能补还原
            return snap
        finally:
            try:
                win32print.ClosePrinter(handle)
            except Exception:
                pass
    except Exception as exc:
        _warn(f"临时修改「{printer_name}」的纸盒/纸型失败（本次按打印机默认设置打印）：{exc}")
        return None


def restore_printer_settings(printer_name: str, snapshot) -> bool:
    """把打印机默认设置恢复成打印前的样子（snapshot 来自 set_temp_printer_settings）。

    返回是否**核验成功**。2026-10-11 审计 S5：原来只看 `SetPrinter` 有没有抛异常，
    于是"静默失败"（Windows 会忽略没设掩码的字段）会被当成成功，打印机的默认纸型
    就永久停在被临时改过的状态，而用户看不到任何提示。现在改成：写完**读回来比对**，
    对不上就保留凭据、明确提示，并留给下次启动补还原。
    """
    if not snapshot:
        return True
    want = {str(k): int(v) for k, v in dict(snapshot).items()}
    try:
        import win32print
        handle = win32print.OpenPrinter(printer_name)
        try:
            info = win32print.GetPrinter(handle, 2)
            dm = info.get("pDevMode")
            if dm is None:
                return False
            for f, v in want.items():
                try:
                    setattr(dm, f, int(v))
                except Exception:
                    continue
            info["pDevMode"] = dm
            win32print.SetPrinter(handle, 2, info, 0)
            back = win32print.GetPrinter(handle, 2).get("pDevMode")
            bad = []
            for f, v in want.items():
                try:
                    if int(getattr(back, f)) != int(v):
                        bad.append(f)
                except Exception:
                    bad.append(f)
        finally:
            try:
                win32print.ClosePrinter(handle)
            except Exception:
                pass
    except Exception as exc:
        _warn(f"恢复「{printer_name}」的打印机默认设置失败：{exc}"
              f"（凭据已保留，下次启动会再试一次）")
        return False
    if bad:
        _warn(f"恢复「{printer_name}」的打印机默认设置没完全生效（{', '.join(bad)} 仍是改后的值）："
              f"请在「打印机首选项」里手动改回，或重启程序让它自动再试一次")
        return False
    _clear_settings_marker()
    return True


def _restore_when_done(proc, printer_name: str, snapshot) -> None:
    """等 SumatraPDF 进程真正退出后再恢复打印机默认设置。

    「打印后不等待」以前是 Popen 完**立刻**恢复：作业还没被驱动读走就恢复了，
    纸盒/自定义纸型很可能根本没生效。这里改成守护线程等进程退出再恢复，
    界面照样不用等。
    """
    if not snapshot:
        return

    def worker():
        try:
            proc.wait(timeout=900)
        except Exception:
            pass
        restore_printer_settings(printer_name, snapshot)

    threading.Thread(target=worker, daemon=True).start()


def sumatra_path() -> str | None:
    """优先使用随程序自带的 SumatraPDF，其次系统已安装的。"""
    if _LOCAL_SUMATRA.exists():
        return str(_LOCAL_SUMATRA)
    for c in (r"C:\Program Files\SumatraPDF\SumatraPDF.exe",
              r"C:\Program Files (x86)\SumatraPDF\SumatraPDF.exe",
              os.path.join(os.environ.get("LOCALAPPDATA", ""), "SumatraPDF", "SumatraPDF.exe")):
        if c and os.path.exists(c):
            return c
    return None


def _print_settings_args(settings) -> str:
    """把界面参数翻译成 SumatraPDF 的 -print-settings。"""
    parts = []
    copies = clamp_copies(settings.get("份数", 1))
    parts.append(f"{copies}x")
    duplex = settings.get("单双面", "单面")
    if duplex == "双面（长边翻转）":
        parts.append("duplex")
    elif duplex == "双面（短边翻转）":
        parts.append("duplexshort")
    else:
        parts.append("simplex")
    parts.append("monochrome" if settings.get("色彩", "彩色") == "黑白（灰度）" else "color")
    paper = str(settings.get("纸张", "A4"))
    if paper == "跟随原文件":
        # 用 PDF 自己的页面尺寸打印，不强制纸型、不缩放
        parts.append("noscale")
    elif paper in _SUMATRA_PAPER_MAP:
        parts.append(f"paper={_SUMATRA_PAPER_MAP[paper]}")
        parts.append("fit")
    else:
        # SumatraPDF 不认这个纸型（A6 / 16开 / 32开 / 8开 / 信封DL / 信封C5 / 自定义…）。
        # 这种纸型是靠 `set_temp_printer_settings()` 临时改打印机默认纸型（DEVMODE）实现的，
        # 所以这里**绝不能再写 paper=A4** —— 那等于刚设好就拆掉，用户拿到的是 A4 出纸
        # （老代码 `paper_map.get(paper, "A4")` 就是这么把自定义纸型吃掉的）。
        # 只保留 fit：让内容缩放到驱动当前那张纸的可用区域。
        parts.append("fit")
    mode = str(settings.get("方向方式", "同文档（按每页方向）"))
    if mode.startswith("纵向"):
        parts.append("portrait")
    elif mode.startswith("横向"):
        parts.append("landscape")
    # 「同文档 / 同打印机」时不传方向，交给文档自身或打印机驱动决定
    return ",".join(parts)


def print_pdf(pdf_path: str, settings, printer_name: str = "",
              output_path: str = "", cancel_check=None) -> str:
    """把 PDF 静默发送到打印机。返回说明文字。

    output_path：给虚拟打印机（打印到 PDF 等）预指定输出文件，避免弹「另存为」。
    """
    return print_pdf_batch([pdf_path], settings, printer_name,
                           output_paths=[output_path] if output_path else None,
                           cancel_check=cancel_check)


# 名字里带这些词的，基本都是「打印成文件」的虚拟打印机，不是真出纸的设备
VIRTUAL_PRINTER_HINTS = ("pdf", "onenote", "xps", "fax", "虚拟", "virtual")
# 其中这两类「目的就是产出一个 PDF / XPS 文件」，程序可以自己直接写，不必绕打印机驱动
_WRITER_HINTS = ("pdf", "xps")
# 「只有打印机名字带 pdf/xps、驱动却不像虚拟打印」时，还要端口/驱动确实像虚拟打印才认，
# 否则可能是一台名字里带 "PDF" 的**实体**打印机（那种必须老老实实过驱动）。
_VIRTUAL_DRIVER_HINTS = ("virtual", "虚拟", "prompt", "nul:", "onenote",
                         "document writer", "打印到文件", "wps")


def is_virtual_printer(printer_name: str) -> bool:
    """判断是不是虚拟打印机（打印到 PDF / XPS / OneNote / 传真这类）。

    这类驱动有个共同毛病：不指定输出文件名就会**弹「另存为」对话框**，
    而且批量打多个文件时会一个接一个地弹，用户按取消还会继续弹下一个。
    所以对它们必须用 output=<文件> 把文件名提前喂给驱动。
    """
    return any(k in (printer_name or "").lower() for k in VIRTUAL_PRINTER_HINTS)


def writes_pdf_file(printer_name: str) -> bool:
    """这类虚拟打印机的目的就是「产出一个 PDF 文件」（打印到 PDF / XPS 等）。

    对它们最稳的做法是**程序自己直接把 PDF 写出来**，不要绕打印机驱动：
      · 程序手里本来就有 PDF，过一遍驱动纯属多余；
      · 驱动还慢（实测每个文件 1.5～1.8 秒）；
      · 而且驱动不一定认 output= 令牌 —— 本机实测「导出为WPS PDF」喂了
        output= 之后既不弹窗、也不产出任何文件，作业被静默吞掉（2026-10-08）。

    判定顺序（后两条是修审查报告 C13 时补的）：
      1. **驱动名**里写着 pdf / xps → 直接认（Microsoft Print to PDF、Adobe PDF、
         Foxit PDF、Kingsoft 的 PDF 打印机…）；
      2. 只有**打印机名字**里带 pdf / xps 时，还得看驱动或端口像不像虚拟打印
         （virtual / 虚拟 / prompt / nul: …）；否则可能是一台名字里带 "PDF" 的
         实体打印机 —— 那种自己写 PDF 就错了，必须过驱动；
      3. 查不到这台打印机（没装 / 名字是假的，例如单元测试里的假名字）→
         退回按名字判断，保持老行为。

    另外：EPS/PLT 绘图仪的驱动名里通常只有 `virtual`、没有 `pdf`/`xps`，
    它们**不该**被当成"产出 PDF"（老代码只看名字里的 `virtual`，会误判）——
    绘图仪要出的是图文件，不是 PDF。
    """
    info = _printer_info(printer_name)
    name = (printer_name or "").lower()
    driver = str(info.get("driver", "")).lower()
    if any(k in driver for k in _WRITER_HINTS):
        return True
    if not any(k in name for k in _WRITER_HINTS):
        return False
    if not info:                       # 查不到这台打印机 → 按名字判断
        return True
    port = str(info.get("port", "")).lower()
    return any(k in f"{driver} {port}" for k in _VIRTUAL_DRIVER_HINTS)


# 影响打印结果的参数：这些完全一样时才可以把多个文件合成一次打印
_PRINT_FIELDS = ("打印机", "份数", "单双面", "色彩", "纸张", "方向方式", "纸张来源",
                 "自定义纸宽毫米", "自定义纸高毫米", "逐份方式", "打印后不等待")


def print_signature(settings) -> tuple:
    """取打印相关参数的指纹，用来判断几个文件能不能合并成一次打印。"""
    return tuple(str(settings.get(k, "")) for k in _PRINT_FIELDS)


# SumatraPDF 的退出码 → 中文（官方文档里的定义）。
# 2026-10-11 审计：两份报告独立指出「打印失败原因永远是空白」——`-silent` 下
# stderr 通常是空的，用户只看到「打印失败（返回码 4）：」，不知道下一步做什么。
_SUMATRA_EXIT = {
    2: ("打不开这个文件",
        "文件可能已被删除、改名，或路径太长；也可能是文件本身损坏"),
    3: ("这份文档禁止打印",
        "作者在 PDF 里设置了「禁止打印」权限，需要先取得授权"),
    4: ("找不到这台打印机",
        "打印机可能已删除、改名，或打印中途被移除；请在界面上重新选一次打印机"),
    5: ("打印机驱动或设备出错",
        "检查打印机是否开机、在线、纸盒是否正常，必要时重装驱动"),
    6: ("被系统策略拦住",
        "组策略/权限限制不允许打印，请联系管理员"),
}


def _explain_exit(code: int, err: str = "") -> str:
    """把 SumatraPDF 的退出码翻成"用户看完知道干什么"的中文；未知码保留原文。"""
    try:
        hint = _SUMATRA_EXIT.get(int(code))
    except Exception:                                             # noqa: BLE001
        hint = None
    if not hint:
        return f"打印失败（返回码 {code}）：{err}"
    what, todo = hint
    text = f"打印失败：{what}（返回码 {code}）—— {todo}"
    if (err or "").strip():
        text += f"；驱动原话：{err.strip()}"
    return text


def print_pdf_batch(pdf_paths, settings, printer_name: str = "",
                    output_paths=None, cancel_check=None) -> str:
    """一次进程把多个 PDF 依次发到打印机。

    SumatraPDF 官方说明：`-print-to` 会「prints all files indicated on this
    command line」，退出码 0 表示全部打印成功，非 0 是第一个失败的类型。

    这条路子已在本机实测过（随包的是 SumatraPDF 3.6.1，不是文档对应的新版）：
      · 甲(3页) + 乙(7页) 一次调用 -> 退出码 0（全部成功）
      · 甲(3页) + 一个不存在的文件 -> 退出码 1
        后者是关键证据：如果它只处理命令行上的第一个文件，就永远发现不了
        第二个文件不存在，也就不会返回非 0。所以它确实逐个走完了整张清单。
      复现脚本：tests/验证_批量打印真机.py（只用「Microsoft Print to PDF」虚拟
      打印机，不碰实体机）。

    output_paths（可选）：给每个文件预先指定输出文件名，长度要和 pdf_paths 一致。
    这是给**虚拟打印机**（打印到 PDF / XPS 等）用的：不喂文件名，驱动就会弹
    「另存为」对话框，批量时一个接一个地弹，用户取消还会继续弹下一个，非常烦人。
    注意：`output=` 令牌是「一个作业写一个文件」，多个作业写同一个路径会互相打架，
    所以带 output_paths 时**不能**合成一次调用，只能一个文件一次调用。
    """
    paths = [str(Path(p).resolve()) for p in pdf_paths]
    if not paths:
        raise PrintError("没有要打印的 PDF")
    for p in paths:
        if not os.path.exists(p):
            raise PrintError(f"要打印的 PDF 不存在：{p}")
    exe = sumatra_path()
    if not exe:
        raise PrintError("未找到 SumatraPDF（tools\\SumatraPDF.exe），无法静默打印")
    printer = printer_name or settings.get("打印机", "") or default_printer()
    if not printer:
        raise PrintError("没有指定打印机，系统也没有默认打印机")

    if output_paths:
        if len(output_paths) != len(paths):
            raise PrintError("输出文件名个数和文件个数不一致")
        return _print_each_with_output(paths, list(output_paths), settings, printer, exe,
                                       cancel_check=cancel_check)

    # 纸盒与「SumatraPDF 不支持的纸型」通过临时改打印机默认设置实现，打印后恢复
    bin_id = pick_paper_source(settings, printer)
    paper_mm = None
    paper_name = str(settings.get("纸张", "A4"))
    if paper_name not in _SUMATRA_PAPER_MAP and paper_name != "跟随原文件":
        paper_mm = paper_size_mm(settings)
        # SumatraPDF 只认 _SUMATRA_PAPER_MAP 里那几种纸型，其余只能靠临时改驱动默认纸型。
        # 这件事必须让用户看见：他选的是 16开，程序实际做的是"把打印机默认纸型改成
        # 16开再打、打完恢复"，而 `_print_settings_args()` 那边也不能再传 paper=。
        if paper_mm:
            _warn(f"「{paper_name}」不是 SumatraPDF 能直接指定的纸型，已改为临时把"
                  f"「{printer}」的默认纸型设成 {paper_mm[0]:.0f}×{paper_mm[1]:.0f} 毫米"
                  f"（打印后恢复原设置）")
    saved = set_temp_printer_settings(printer, bin_id=bin_id, paper_mm=paper_mm)

    args = [exe, "-silent", "-print-to", printer,
            "-print-settings", _print_settings_args(settings)] + paths
    creationflags = 0
    if hasattr(subprocess, "CREATE_NO_WINDOW"):
        creationflags = subprocess.CREATE_NO_WINDOW
    extra = ""
    if len(paths) > 1:
        extra += f"，一次提交 {len(paths)} 个文件"
    if bin_id is not None:
        extra += "，纸盒已按设置选择"
    if paper_mm:
        extra += f"，自定义纸型 {paper_mm[0]:.0f}×{paper_mm[1]:.0f} 毫米"
    # 「打印后不等待」时恢复动作交给守护线程（等进程退出），不能在 finally 里抢先做。
    deferred = False
    try:
        if settings.get("打印后不等待", False):
            proc = subprocess.Popen(args, creationflags=creationflags)
            # 「不等待」只该省掉"等它打完"，**不该**连"活到底交出去没有"都不看。
            # 2026-10-11 审计 A8 实测（把 SumatraPDF 指向一个必然非 0 退出的程序）：
            # 勾了「不等待」时，老代码照样返回"已提交"→ 文件记成功 → 源文件被删/搬走，
            # 而作业根本没交出去 —— 这是**真丢文件**。这里给 2 秒窗口看它是否立刻失败。
            try:
                _early = proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                _early = None
            if _early is not None and _early != 0:
                _kill_tree(proc)
                raise PrintError(_explain_exit(_early, "")
                                 + "（已按「打印后不等待」提交，但程序立刻就退出了，"
                                   "本次没有打印成功 —— 源文件不会被动）")
            # 恢复必须等 SumatraPDF 真的把作业交给驱动之后再发生，
            # 否则纸盒/自定义纸型会来不及生效（老代码在这里有竞态）。
            _restore_when_done(proc, printer, saved)
            deferred = True
            return f"已提交到打印机：{printer}{extra}"
        code, _out, err_b = _run_with_cancel(args, timeout=600,
                                             creationflags=creationflags,
                                             cancel_check=cancel_check)
        if code != 0:
            err = err_b.decode("utf-8", "ignore")[:200]
            raise PrintError(_explain_exit(code, err))
        return f"已提交到打印机：{printer}{extra}"
    finally:
        if not deferred:
            restore_printer_settings(printer, saved)


def _print_each_with_output(paths, outputs, settings, printer, exe, cancel_check=None) -> str:
    """虚拟打印机专用：给每个文件指定输出名，一个文件一次调用，全程不弹对话框。

    为什么不能合成一次调用：`output=` 是「一个作业写一个文件」，
    多个作业写同一个路径会互相覆盖/失败（实测退出码会飘）。
    而虚拟打印机本来就该一个文件出一个 PDF，逐个来正好。
    """
    bin_id = pick_paper_source(settings, printer)
    paper_mm = None
    paper_name = str(settings.get("纸张", "A4"))
    if paper_name not in _SUMATRA_PAPER_MAP and paper_name != "跟随原文件":
        paper_mm = paper_size_mm(settings)
        if paper_mm:
            _warn(f"「{paper_name}」不是 SumatraPDF 能直接指定的纸型，已改为临时把"
                  f"「{printer}」的默认纸型设成 {paper_mm[0]:.0f}×{paper_mm[1]:.0f} 毫米"
                  f"（打印后恢复原设置）")
    saved = set_temp_printer_settings(printer, bin_id=bin_id, paper_mm=paper_mm)

    base = _print_settings_args(settings)
    creationflags = 0
    if hasattr(subprocess, "CREATE_NO_WINDOW"):
        creationflags = subprocess.CREATE_NO_WINDOW
    done, errors = 0, []
    try:
        for pdf, out in zip(paths, outputs):
            os.makedirs(os.path.dirname(os.path.abspath(out)) or ".", exist_ok=True)
            try:
                if os.path.exists(out):
                    os.remove(out)          # 驱动遇到已存在的目标文件容易失败
            except Exception:
                pass
            # `output=` 是**逗号分隔**的令牌之一：输出路径里只要有一个半角逗号，
            # 命令行就会被劈成 `output=D:\打印` + ` 临时\xx.pdf` 两个令牌，
            # 驱动要么报错、要么把文件写到别的名字上（实测拼出来的令牌确实会断）。
            # 文件名那一段 `safe_filename` 已经把逗号换掉了，
            # 但**输出目录**是用户自己选的，挡不住 —— 只能提前说清楚。
            if "," in out:
                _warn(f"输出路径里有半角逗号，虚拟打印机的文件名令牌会被截断：{out}\n"
                      f"    建议把「输出目录」改到一个不含逗号的位置"
                      f"（例如 D:\\打印输出\\），否则这一份可能写不出来")
            args = [exe, "-silent", "-print-to", printer,
                    "-print-settings", f"{base},output={out}", pdf]
            try:
                code, _out, err_b = _run_with_cancel(args, timeout=600,
                                                     creationflags=creationflags,
                                                     cancel_check=cancel_check)
                if code != 0:
                    err = err_b.decode("utf-8", "ignore")[:150]
                    errors.append(f"{Path(pdf).name}：{_explain_exit(code, err)}")
                else:
                    # 返回码 0 **不等于**产物真的写出来了：有的驱动会直接吞掉 `output=`
                    # （本文件上面自己记录过「导出为WPS PDF」这么干）。驱动落盘是异步的，
                    # 所以等一小会儿再查，查到非空文件才算这一份成功（2026-10-11 审计 A1）。
                    got = False
                    for _ in range(6):
                        try:
                            if os.path.isfile(out) and os.path.getsize(out) > 0:
                                got = True
                                break
                        except OSError as exc:
                            from . import errlog
                            errlog.note_once("打印：检查虚拟打印机产物时出错", exc)
                        time.sleep(0.3)
                    if got:
                        done += 1
                    else:
                        errors.append(f"{Path(pdf).name}：驱动报告成功，但没写出文件"
                                      f"（{Path(out).name} 不存在或是 0 字节 —— "
                                      f"该驱动可能不支持 output= 参数）")
            except PrintCancelled:
                raise                    # 取消要一路传出去，不能被下面那句吞成"某个文件失败"
            except Exception as exc:
                errors.append(f"{Path(pdf).name}（{exc}）")
        if errors and done == 0:
            raise PrintError("虚拟打印机输出失败：" + "；".join(errors[:3]))
        msg = f"已输出到 {printer}：{done} 个文件"
        if errors:
            msg += f"，{len(errors)} 个失败：" + "；".join(errors[:3])
        return msg
    finally:
        restore_printer_settings(printer, saved)


def open_printer_properties(printer_name: str) -> None:
    """打开打印机属性窗口（驱动高级设置）。"""
    if not printer_name:
        raise PrintError("请先选择打印机")
    creationflags = 0
    if hasattr(subprocess, "CREATE_NO_WINDOW"):
        creationflags = subprocess.CREATE_NO_WINDOW
    subprocess.Popen(["rundll32.exe", "printui.dll,PrintUIEntry", "/p", "/n", printer_name],
                     creationflags=creationflags)


def print_test_page(printer_name: str = "") -> str:
    """打印一张中文测试页。"""
    from . import pdfops
    from .models import PrintSettings
    from .config import OUT_DIR
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page()
    font = pdfops.CJK_FONT
    lines = ["小可批量打印助手 · 测试页", "", f"打印机：{printer_name or default_printer()}",
             "如果您能看到这页中文，说明打印链路正常。"]
    y = 120
    for t in lines:
        try:
            page.insert_text((72, y), t, fontsize=18 if y == 120 else 12,
                             fontfile=font, fontname="cjk")
        except Exception:
            try:
                page.insert_text((72, y), t, fontsize=12, fontname="china-s")
            except Exception:
                pass
        y += 40
    s = PrintSettings()
    s.set("份数", 1)
    pr = printer_name or default_printer()

    if writes_pdf_file(pr):
        # 打印到 PDF / XPS 这类虚拟打印机：直接写文件，别过驱动。
        # 过驱动的话文件会被驱动丢到它自己认的目录（本机实测「导出为WPS PDF」
        # 直接往桌面扔，用户会一脸问号），而且还要弹「另存为」。
        out = Path(str(OUT_DIR)) / "虚拟打印机输出" / "测试页.pdf"
        out.parent.mkdir(parents=True, exist_ok=True)
        doc.save(str(out))
        doc.close()
        return f"「{pr}」是打印到文件的虚拟打印机，测试页已直接输出：{out}"

    from .config import TMP_DIR
    out = str(TMP_DIR / "测试页.pdf")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    doc.save(out)
    doc.close()
    return print_pdf(out, s, printer_name)
