# -*- coding: utf-8 -*-
"""单实例锁 + 命令行文件转交（Windows 命名互斥体 + 文件投递）。

用户重复双击 exe、或者把文件拖到 exe 图标上时，Windows 会再起一个进程。
以前第二个进程会开第二个窗口，文件也只进新窗口 —— 现在：

  · 第一个进程持有命名互斥体 `Local\\XiaoKeBatchPrint_SingleInstance_v1`；
  · 第二个进程发现锁已存在，把命令行里的文件写进 `data\\inbox\\*.json`
    （哪怕没有文件，也写一条 wake 记录），然后**直接退出**，不建 Tk 窗口；
  · 第一个进程在主循环里每 ~1 秒收一次 inbox：把窗口置前、把文件加进当前列表。

为什么用「文件投递」而不是窗口消息 / 命名事件：
  · 不依赖窗口标题（标题带版本号，会变）、不依赖 HWND 查找，多显示器也稳；
  · 纯文件 IPC 可以在自测里完整复现，不需要真的起两个进程；
  · 第二个进程不碰 Tk，退出极快，也不会留下「上次启动未完成」的假证据。

自动化隔离（很重要）：`BP_DATA_DIR` / `BP_NO_SINGLE_INSTANCE` 任一存在时
**整个机制停用**。自测、探针、exe 验货都带 BP_DATA_DIR，它们会启动多个实例，
绝不能被锁挡住；用户正常使用不会设这两个变量。

互斥体由操作系统在进程退出时自动释放，不需要也不应该在 --selfcheck /
BP_AUTOCLOSE 这类直接 destroy 的早退路径上手工 CloseHandle。
"""

from __future__ import annotations

import ctypes
import json
import os
import threading
import time
import uuid
from ctypes import wintypes
from pathlib import Path

MUTEX_NAME = "Local\\XiaoKeBatchPrint_SingleInstance_v1"
ERROR_ALREADY_EXISTS = 183
POLL_INTERVAL = 0.8            # 秒；收 inbox 的节流
STALE_SECONDS = 3600           # 超过 1 小时的残留投递当垃圾清掉

_HANDLE = None                 # 持有互斥体句柄，防止被 GC 提前关掉
_ACTIVE = False                # 只有「主实例且锁生效」才收 inbox
_INBOX: Path | None = None
_LAST_POLL = 0.0
_LOCK = threading.Lock()


def set_inbox_dir(data_dir) -> None:
    """由 main.py 在拿到 config.DATA_DIR 后调用：两个进程必须用同一个目录。"""
    global _INBOX
    try:
        _INBOX = Path(data_dir) / "inbox"
    except Exception:
        _INBOX = None


def is_active() -> bool:
    return _ACTIVE


def acquire() -> str:
    """返回 'primary' / 'secondary' / 'disabled'。失败一律降级为 disabled，不拦启动。"""
    global _HANDLE, _ACTIVE
    if os.environ.get("BP_DATA_DIR") or os.environ.get("BP_NO_SINGLE_INSTANCE"):
        return "disabled"
    if os.name != "nt" or _INBOX is None:
        return "disabled"
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
        k32.CreateMutexW.restype = wintypes.HANDLE
        h = k32.CreateMutexW(None, False, MUTEX_NAME)
        err = ctypes.get_last_error()
        if not h:
            return "disabled"
        if err == ERROR_ALREADY_EXISTS:
            # 只借了一下句柄就还回去：锁仍归第一个进程所有
            try:
                k32.CloseHandle.argtypes = [wintypes.HANDLE]
                k32.CloseHandle(h)
            except Exception:
                pass
            return "secondary"
        _HANDLE = h
        _ACTIVE = True
        _ensure_inbox()
        _sweep_stale()
        return "primary"
    except Exception:                                              # noqa: BLE001
        return "disabled"


def _ensure_inbox() -> None:
    try:
        if _INBOX is not None:
            _INBOX.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass


def _sweep_stale() -> None:
    """清掉上次没被收走的旧投递（比如第二个进程写完、主进程立刻被强杀）。"""
    if _INBOX is None:
        return
    try:
        cutoff = time.time() - STALE_SECONDS
        for p in _INBOX.glob("*"):
            try:
                if p.is_file() and p.stat().st_mtime < cutoff:
                    p.unlink()
            except Exception:
                pass
    except Exception:
        pass


def deliver(files) -> bool:
    """第二个进程调用：写一条投递记录。原子写，避免主进程读到半截 json。"""
    if _INBOX is None:
        return False
    try:
        _ensure_inbox()
        rec = {"files": [str(f) for f in (files or [])],
               "wake": True, "time": time.time(), "pid": os.getpid()}
        name = f"{os.getpid()}_{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}"
        tmp = _INBOX / (name + ".tmp")
        final = _INBOX / (name + ".json")
        tmp.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
        os.replace(str(tmp), str(final))
        return True
    except Exception:                                              # noqa: BLE001
        return False


def poll_inbox() -> list[dict]:
    """主进程调用：取走全部投递记录（读完即删）。节流，坏记录也删掉，不卡主循环。"""
    if not _ACTIVE or _INBOX is None:
        return []
    global _LAST_POLL
    now = time.monotonic()
    with _LOCK:
        if now - _LAST_POLL < POLL_INTERVAL:
            return []
        _LAST_POLL = now
    out: list[dict] = []
    try:
        for p in sorted(_INBOX.glob("*.json")):
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(data, dict) and isinstance(data.get("files", []), list):
                    data["files"] = [str(f) for f in data.get("files", [])]
                    out.append(data)
            except Exception:                                      # noqa: BLE001
                pass                    # 半截 / 坏掉的 json 直接丢弃
            finally:
                try:
                    p.unlink()
                except Exception:
                    pass
    except Exception:                                              # noqa: BLE001
        return out
    return out


def cli_files(argv: list[str] | None = None) -> list[str]:
    """从命令行里挑出「文件路径」：跳过所有 --开关（--k=v 也算开关）。"""
    args = list(sys_argv() if argv is None else argv)
    return [a for a in args if a and not a.startswith("--")]


def sys_argv() -> list[str]:
    import sys
    return sys.argv[1:]
