# -*- coding: utf-8 -*-
"""统一的异常收口：窗口版没有控制台，异常不落盘就等于凭空消失。

为什么要这个模块
    PyInstaller 打包用的是 `--windowed`（runw.exe 引导器），**没有控制台**：
      · Tk 回调里抛异常 —— Tk 默认把 traceback 写到 stderr，而窗口版里 stderr
        没有接收方：用户看到的是"点了没反应"，日志里一个字都没有，事后完全无法排查；
      · 子线程里抛异常 —— Python 默认同样只打 stderr（引擎那条路 `_run_worker`
        已经兜住了，但别处新起的线程没有兜底）；
      · 启动期抛异常 —— 窗口还没建起来，用户只看到程序闪一下就没了。

    这里把三条路统一收口（`install()`）：
      1. `sys.excepthook`              —— 主线程未捕获的异常；
      2. `threading.excepthook`        —— 子线程未捕获的异常（Python 3.8+）；
      3. `root.report_callback_exception` —— Tk 回调里未捕获的异常。
    统一动作：**落盘**到 `data\\logs\\错误日志.txt`（带时间戳与完整 traceback，
    超过 2 MB 自动轮转一次）→ 尽量回显到界面日志 → 弹出一次提示（同一种错误
    只弹一次，避免回调反复出错时把用户淹没）。设 `BP_NO_ERROR_DIALOG=1` 可只落盘
    不弹窗（自动化测试用）。

用法
    from app import errlog
    errlog.install(root=root, log_fn=app.log)     # 建好窗口之后装一次
    errlog.record("转换失败", errlog.full_traceback())   # 需要主动记一笔时
"""

from __future__ import annotations

import os
import sys
import threading
import time
import traceback
from pathlib import Path

from .config import LOG_DIR

LOG_PATH: Path = Path(LOG_DIR) / "错误日志.txt"
MAX_BYTES = 2 * 1024 * 1024          # 超过就轮转成 错误日志.1.txt

_lock = threading.Lock()
_seen: set[str] = set()              # 已弹过窗的错误指纹
_installed = False                        # 兼容保留：不再参与判断（见 install 的说明）
_excepthook_done = False                  # 主线程兜底 hook 装没装
_thread_hook_done = False                 # 子线程 hook 装没装
_tk_hook_flag = [False]                   # Tk 回调 hook 装没装（列表是为了就地改）
_log_fn = None                       # 界面日志回调（可选）
_root = None                         # 主窗口（只用来判断"界面起来了没有"）
_pending: list[str] = []             # 子线程攒下、等主线程弹的错误提示
_pending_lock = threading.Lock()


def _on_main_thread() -> bool:
    return threading.current_thread() is threading.main_thread()


def full_traceback(exc: BaseException | None = None) -> str:
    """拿完整 traceback 文本（exc 为 None 时取当前正在处理的异常）。"""
    if exc is None:
        return traceback.format_exc()
    return "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))


def _rotate_if_big() -> None:
    try:
        if LOG_PATH.exists() and LOG_PATH.stat().st_size > MAX_BYTES:
            old = LOG_PATH.with_name("错误日志.1.txt")
            if old.exists():
                old.unlink()
            LOG_PATH.rename(old)
    except OSError:
        pass


def record(where: str, text: str) -> str:
    """把一段错误信息落盘（并尽量回显到界面日志）。返回写进去的文本。"""
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    body = f"\n===== [{stamp}] {where} =====\n{text.rstrip()}\n"
    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with _lock:
            _rotate_if_big()
            with open(LOG_PATH, "a", encoding="utf-8") as fh:
                fh.write(body)
    except OSError:
        pass                          # 连日志都写不了也不能再抛，否则就是死循环
    if _log_fn is not None:
        try:
            first = (text.strip().splitlines() or [""])[0]
            _log_fn(f"⚠ {where}：{first}（详情见 data\\logs\\错误日志.txt）")
        except Exception:
            pass
    return body


_note_seen: set[str] = set()


def note_once(where: str, exc: BaseException | None = None) -> str:
    """给「静默吞掉、但值得留证据」的异常补一笔；同一处 + 同一异常类型只记一次。

    为什么需要去重：批量打印 300 个文件时，同一个清理失败可能重复几百次，
    逐条落盘会把 2MB 日志冲爆、界面也刷屏。记一次就够定位问题了。
    和 handle() 不同：这里**不弹窗**，只是落盘 + 回显一行界面日志。
    """
    key = f"{where}|{type(exc).__name__ if exc is not None else ''}"
    with _lock:
        if key in _note_seen:
            return ""
        _note_seen.add(key)
    text = f"{type(exc).__name__}: {exc}" if exc is not None else where
    return record(where, text)


def reset_notes() -> None:
    """自测用：清空去重集合，让同一个错误能再记一次。"""
    with _lock:
        _note_seen.clear()


def _signature(where: str, exc: BaseException) -> str:
    tb = exc.__traceback__
    line = ""
    while tb is not None:                       # 取最内层那一帧当指纹
        line = f"{tb.tb_frame.f_code.co_filename}:{tb.tb_lineno}"
        tb = tb.tb_next
    return f"{where}|{type(exc).__name__}|{line}"


def _notify(where: str, exc: BaseException, text: str) -> None:
    """弹一次错误提示（同一种错误只弹一次；测试可用环境变量关掉）。

    **子线程不能直接碰 Tk**：在子线程里调 `root.after(0, ...)` 会抛
    `RuntimeError: main thread is not in main loop`（实测），异常被吞掉就变成
    "报错弹窗凭空消失"；直接调 `messagebox.showerror` 更糟 —— 整个界面挂死
    （实测 60 秒不退出，加 BP_NO_ERROR_DIALOG 的对照组 0.4 秒正常退出）。
    所以子线程只把"要弹的窗"写进队列，主线程的事件循环定期调用 `pump()` 来弹。
    """
    if os.environ.get("BP_NO_ERROR_DIALOG"):
        return
    sig = _signature(where, exc)
    with _lock:
        if sig in _seen:
            return
        _seen.add(sig)
    msg = (f"{where} 出错，操作可能没有完成。\n\n"
           f"{type(exc).__name__}: {exc}\n\n"
           f"完整报错已记到：\n{LOG_PATH}\n"
           f"（同一种错误本次运行只提示一次）")[:1500]

    if _on_main_thread():
        _show(msg)
        return
    if _root is None:
        return                        # 窗口还没建起来：只落盘，不冒险碰 Tk
    with _pending_lock:
        if len(_pending) < 5:          # 出错连环爆时别把队列堆满
            _pending.append(msg)


def _show(msg: str) -> None:
    try:
        from tkinter import messagebox
        messagebox.showerror("出错了", msg)
    except Exception:
        pass                          # 连弹窗都失败就只留日志


def pump() -> None:
    """主线程定期调用（界面里挂在 _poll_queue 上）：把子线程攒下的报错弹出来。

    界面没有跑起来时没人调用它也不要紧 —— 错误已经落盘，
    `data\\logs\\错误日志.txt` 里一定有完整 traceback。
    """
    if _pending:
        with _pending_lock:
            items, _pending[:] = list(_pending), []
        for msg in items:
            _show(msg)


def handle(where: str, exc: BaseException) -> str:
    """记录 + 提示，返回落盘文本。三个 hook 都走它。"""
    text = full_traceback(exc)
    record(where, text)
    _notify(where, exc, text)
    return text


def _excepthook(exc_type, exc, tb) -> None:
    if issubclass(exc_type, KeyboardInterrupt):
        sys.__excepthook__(exc_type, exc, tb)
        return
    handle("未捕获的主线程异常", exc)


def _thread_excepthook(args) -> None:
    if issubclass(args.exc_type, SystemExit):
        return
    handle(f"子线程 {args.thread.name if args.thread else '?'} 异常", args.exc_value)


def install(root=None, log_fn=None) -> None:
    """装好三个 hook。root 给了就连 Tk 回调异常一起收，并登记主窗口用于弹窗。

    **三个 hook 各自幂等**：`install_startup_hook()` 会先装好前两个，之后这里
    再补上 Tk 回调那个。以前是一个 `_installed` 布尔位统管三件事 —— 启动钩子
    先跑过之后，这里就整段 return，结果 Tk 回调与子线程两个 hook **压根没装上**
    （窗口版没有控制台，这两类异常就彻底没人管了）。各管各的才不会再漏。
    """
    global _log_fn, _root
    if log_fn is not None:
        _log_fn = log_fn
    if root is not None:
        _root = root
    _install_basic_hooks()
    if root is not None and not _tk_hook_installed():
        def _tk_report(exc_type, exc, tb):     # Tk 回调
            handle("界面操作异常", exc)
        try:
            root.report_callback_exception = _tk_report
            _mark_tk_hook()
        except Exception:
            pass


def install_startup_hook() -> None:
    """窗口还没建起来时也要收异常（启动失败至少留下证据）。

    子线程 hook 也在这里装：主窗口初始化时就会拉起后台线程（比如探测 Office），
    那些线程的异常同样要落盘 —— 这一步不需要 root，只是不弹窗而已。
    """
    _install_basic_hooks()


def _install_basic_hooks() -> None:
    global _excepthook_done, _thread_hook_done
    if not _excepthook_done:
        sys.excepthook = _excepthook
        _excepthook_done = True
    if not _thread_hook_done and hasattr(threading, "excepthook"):
        threading.excepthook = _thread_excepthook
        _thread_hook_done = True


def _tk_hook_installed() -> bool:
    return _tk_hook_flag[0]


def _mark_tk_hook() -> None:
    _tk_hook_flag[0] = True
