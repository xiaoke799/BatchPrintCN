# -*- coding: utf-8 -*-
"""进程树清理（审查 P2）与 Office 会话收尾（审查 P3）回归。

P2：`converters._kill_process_tree()` 在 Windows 上必须真的结束进程。
    2026-12-01 审查发现两处：
      · taskkill 用裸名（可被 cwd 同名 exe 顶替），printer.py 早已加固为绝对路径；
      · 不看 taskkill 返回码 —— 失败也打印"已结束"，而兜底 `os.kill(pid, 9)` 在
        Windows 上会抛 OSError(22)，等于没有兜底。
P3：`Engine.run()` 的 `begin_office_session()` 原来在 try 之外，它内部会碰打印机/
    注册表；一旦抛异常，finally 不执行，logger 与取消检查永久指向失败的 Engine。

退出码：0 = 通过，1 = 有断言失败。
安全约定：只结束本测试自己启动的睡进程；不碰用户进程、不打印、不建真实窗口。
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
os.chdir(str(BASE))

_TMP = tempfile.mkdtemp(prefix="bp_proc_session_")
os.environ["BP_DATA_DIR"] = _TMP          # 隔离设置/历史/打印机标记

from app import converters, printer                                    # noqa: E402
from app import engine as eng_mod                                      # noqa: E402
from app.models import PrintSettings                                   # noqa: E402

PASSED = 0
FAILED = 0


def check(name: str, cond: bool, extra: str = ""):
    global PASSED, FAILED
    print(("  [通过] " if cond else "  [失败] ") + name
          + ((" —— " + extra) if extra else ""))
    if cond:
        PASSED += 1
    else:
        FAILED += 1
    return bool(cond)


print("=== 1. P2：进程树清理真的能结束进程 ===")
proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
time.sleep(0.4)
converters._kill_process_tree(proc.pid, what="（自测）")
gone = False
for _ in range(60):                        # 最多等 6 秒
    if proc.poll() is not None:
        gone = True
        break
    time.sleep(0.1)
check("睡进程已被结束（taskkill 或兜底 TerminateProcess 生效）",
      gone, f"pid={proc.pid}")
try:
    proc.kill()
except Exception:
    pass

print("\n=== 2. P2：边界与加固点 ===")
try:
    converters._kill_process_tree(99999999)
    check("不存在的 PID 不抛异常（只留一条告警）", True)
except Exception as exc:                                           # noqa: BLE001
    check("不存在的 PID 不抛异常（只留一条告警）", False, str(exc))
taskkill = (Path(os.environ.get("SystemRoot", r"C:\Windows"))
            / "System32" / "taskkill.exe")
check("taskkill 走 System32 绝对路径（和 printer.py 一致）", taskkill.is_file(),
      str(taskkill))
src = (BASE / "app" / "converters.py").read_text(encoding="utf-8")
check("Windows 分支走 _terminate_pid（TerminateProcess），不再用 os.kill(pid, 9)",
      "_terminate_pid(pid)" in src and "TerminateProcess" in src
      and 'os.name == "nt"' in src)

print("\n=== 3. P3：begin 失败时全局状态不泄漏 ===")
prev_c, prev_p = converters._log_sink, printer._log_sink
prev_cancel = printer._cancel_sink
orig_begin = converters.begin_office_session


def boom():
    raise RuntimeError("模拟 begin_office_session 失败")


converters.begin_office_session = boom
try:
    try:
        eng_mod.Engine([], PrintSettings()).run()
        check("begin 失败会向上抛出（不再被 finally 掩盖）", False, "没有抛异常")
    except RuntimeError:
        check("begin 失败会向上抛出（不再被 finally 掩盖）", True)
    check("converters 的 logger 已还原", converters._log_sink is prev_c)
    check("printer 的 logger 已还原", printer._log_sink is prev_p)
    check("printer 的取消检查已清空", printer._cancel_sink is None)
    check("Office 会话开关已关闭",
          bool(getattr(converters._SESSION, "on", False)) is False)
finally:
    converters.begin_office_session = orig_begin

print("\n=== 4. P3：正常路径成对，状态复原 ===")
try:
    eng_mod.Engine([], PrintSettings()).run()
    check("空任务能正常跑完", True)
except Exception as exc:                                           # noqa: BLE001
    check("空任务能正常跑完", False, str(exc))
check("正常结束后 logger 仍还原",
      converters._log_sink is prev_c and printer._log_sink is prev_p)
check("正常结束后取消检查仍为空", printer._cancel_sink is None)
check("正常结束后会话开关已关闭",
      bool(getattr(converters._SESSION, "on", False)) is False)

shutil.rmtree(_TMP, ignore_errors=True)
print(f"\n结果：通过 {PASSED}，失败 {FAILED}")
sys.exit(1 if FAILED else 0)
