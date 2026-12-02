# -*- coding: utf-8 -*-
"""「重跑未成功项」自测：成功判定 / 待重跑过滤 / 启动与弹窗接线。

退出码（B27）：0 = 全部通过，1 = 有断言失败。

安全约定：本测试**不启动任何真实任务**——第 3 部分先把 `start_job` 换成记录器，
再触发「任务完成（有失败项）」的弹窗路径，验证它确实调用了
`start_job(only_pending=True)`；不会转换、不会打印、不会碰打印机。
"""

from __future__ import annotations

import contextlib
import os
import shutil
import sys
import tempfile
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
sys.path.insert(0, str(Path(__file__).resolve().parent))     # tests/ 下的工具模块
os.chdir(str(BASE))

from app.models import FileItem, pending_items  # noqa: E402

PASSED = 0
FAILED = 0
SKIPPED = 0

_TMP = Path(__import__("app.utils", fromlist=["safe_mkdtemp"]).safe_mkdtemp(
    __import__("app.config", fromlist=["TMP_DIR"]).TMP_DIR, prefix="bp_retry_"))


def check(name: str, cond: bool, extra: str = ""):
    global PASSED, FAILED
    print(("  [通过] " if cond else "  [失败] ") + name + ((" —— " + extra) if extra else ""))
    if cond:
        PASSED += 1
    else:
        FAILED += 1
    return bool(cond)


def skip(name: str, why: str) -> None:
    global SKIPPED
    SKIPPED += 1
    print(f"  [跳过] {name} —— {why}")


def make_item(status: str = "待处理") -> FileItem:
    p = _TMP / f"样本_{status[:2]}_{len(list(_TMP.iterdir()))}.pdf"
    p.write_bytes(b"%PDF-1.4\n%%EOF\n")
    item = FileItem(path=str(p))
    item.status = status
    return item


def main() -> int:
    print("== 重跑未成功项自测 ==")

    # ---- 1. 成功判定 ----
    check("「完成（N 页）」算成功", make_item("完成（3 页）").succeeded)
    check("「完成」算成功", make_item("完成").succeeded)
    for st in ("失败", "待处理", "已取消", "处理中"):
        check(f"「{st}」不算成功", not make_item(st).succeeded)

    # ---- 2. 待重跑过滤 ----
    a, b, c, d = (make_item("完成（1 页）"), make_item("失败"),
                  make_item("待处理"), make_item("完成（9 页）"))
    pend = pending_items([a, b, c, d])
    check("过滤只留未成功的（失败 + 待处理）", pend == [b, c],
          f"实际 {[i.status for i in pend]}")
    check("全部成功时过滤结果为空", pending_items([a, d]) == [])

    # ---- 3. 界面接线（不启动真任务）----
    try:
        import tkinter as tk
        import app.ui_main as U
        from app.ui_main import MainWindow

        root = tk.Tk()
        root.withdraw()
        app = MainWindow(root)
        root.update_idletasks()

        infos, calls, made = [], [], []
        orig_info = U.messagebox.showinfo
        orig_warn = U.messagebox.showwarning
        orig_done = U.TaskDoneDialog
        click_rerun = [False]

        class FakeDone:
            """替身：记录按钮接线，按开关模拟用户点「只重跑未成功的 N 个」。

            完成弹窗现在是中文按钮的自定义对话框（TaskDoneDialog），不再走
            messagebox.askyesno；这里只验接线，不真的建窗口、不真的打印。
            """
            def __init__(self, master, message, theme=None, **kw):
                made.append(kw)
                if click_rerun[0] and kw.get("on_rerun"):
                    kw["on_rerun"]()

        U.messagebox.showinfo = lambda *x, **k: infos.append(x)
        U.messagebox.showwarning = lambda *x, **k: None
        U.TaskDoneDialog = FakeDone
        try:
            # 3a. 全部成功：走真实 start_job，但必须在"过滤"处早退，不启动任何任务
            app.items = [make_item("完成（2 页）"), make_item("完成（5 页）")]
            t_before = getattr(app, "_worker_thread", None)
            app.start_job(only_pending=True)
            check("全部成功时拒绝重跑（不启动任务）",
                  app.running is False
                  and getattr(app, "_worker_thread", None) is t_before
                  and not app.cancel_event.is_set())
            check("拒绝时给了明确提示",
                  any("没有未成功" in str(x) for x in infos), str(infos[-1:]))

            # 3b. 完成弹窗：失败数>0 + 点「只重跑未成功项」→ start_job(only_pending=True)
            orig_start = app.start_job
            app.start_job = lambda only_pending=False: calls.append(only_pending)
            app.items = [make_item("完成（1 页）"), make_item("失败")]
            made.clear()
            click_rerun[0] = True
            done_msg = {"摘要": "任务结束：成功 1 个，失败 1 个",
                        "输出": [], "失败数": 1, "成功数": 1, "预计用纸": 1}
            app.q.put(("done", done_msg))
            app._poll_queue()
            check("完成弹窗给出「只重跑未成功项」按钮",
                  bool(made) and callable(made[-1].get("on_rerun"))
                  and made[-1].get("rerun_count") == 1, str(made[-1:]))
            check("完成弹窗带「查看打印队列」入口",
                  bool(made) and callable(made[-1].get("on_queue")))
            check("点重跑 → 调 start_job(only_pending=True)", calls == [True], str(calls))

            # 3c. 不点重跑 → 不启动任务
            calls.clear()
            click_rerun[0] = False
            app.q.put(("done", done_msg))
            app._poll_queue()
            check("不点重跑 → 不启动任务", calls == [] and len(made) == 2, str(calls))

            # 3d. 无失败项时不该出现重跑按钮
            calls.clear()
            made.clear()
            ok_msg = {"摘要": "任务结束：成功 2 个，失败 0 个",
                      "输出": [], "失败数": 0, "成功数": 2, "预计用纸": 1}
            app.q.put(("done", ok_msg))
            app._poll_queue()
            check("无失败项 → 不给重跑按钮、不重跑",
                  bool(made) and made[-1].get("on_rerun") is None and calls == [],
                  f"calls={calls} made={len(made)}")
            app.start_job = orig_start
        finally:
            U.messagebox.showinfo = orig_info
            U.messagebox.showwarning = orig_warn
            U.TaskDoneDialog = orig_done
        with contextlib.suppress(Exception):
            app._job_finished()          # 手工收尾，解锁按钮
        root.update()
        root.destroy()
        check("界面接线测试本身不抛异常", True)
    except tk.TclError as exc:
        skip("界面接线", f"无图形环境：{exc}")
    except Exception as exc:
        check("界面接线", False, repr(exc))

    shutil.rmtree(_TMP, ignore_errors=True)
    print(f"\n结果：通过 {PASSED}，失败 {FAILED}，跳过 {SKIPPED}")
    return 0 if FAILED == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
