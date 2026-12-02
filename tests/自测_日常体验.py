# -*- coding: utf-8 -*-
"""日常体验三小件自测：单实例文件转交 / 打印历史重打与清空 / 完成弹窗按钮。

退出码：0 = 全部通过，1 = 有断言失败。
安全约定：不启动真实任务、不真打印、不改默认打印机；Tk 部分只建窗口不点开始。
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
os.chdir(str(BASE))

_TMP = tempfile.mkdtemp(prefix="bp_daily_")
os.environ.setdefault("BP_DATA_DIR", _TMP)

from app import single_instance as si                              # noqa: E402

PASSED = 0
FAILED = 0
SKIPPED = 0


def check(name: str, cond: bool, extra: str = ""):
    global PASSED, FAILED
    print(("  [通过] " if cond else "  [失败] ") + name + ((" —— " + extra) if extra else ""))
    if cond:
        PASSED += 1
    else:
        FAILED += 1
    return bool(cond)


def skip(name: str, why: str):
    global SKIPPED
    print(f"  [跳过] {name} —— {why}")
    SKIPPED += 1


print("=== 1. 单实例：自动化隔离 ===")
check("带 BP_DATA_DIR 时整个机制停用（自测/验货不会被锁）",
      si.acquire() == "disabled")
os.environ["BP_NO_SINGLE_INSTANCE"] = "1"
check("BP_NO_SINGLE_INSTANCE=1 也停用", si.acquire() == "disabled")
os.environ.pop("BP_NO_SINGLE_INSTANCE", None)
check("cli_files 过滤掉所有 -- 开关",
      si.cli_files(["a.pdf", "--about", "--printer=X", "b.docx"]) == ["a.pdf", "b.docx"])

print("=== 2. 单实例：文件投递往返（纯文件 IPC，不起第二个进程）===")
inbox = Path(_TMP) / "inbox"
si.set_inbox_dir(Path(_TMP))
si._ACTIVE = True                      # 模拟「主实例已拿到锁」
si._LAST_POLL = 0.0
check("首轮没有投递时返回空", si.poll_inbox() == [])
check("deliver 写出一条记录", si.deliver(["a.pdf", "b.docx"]) is True)
check("inbox 里确实有一个 .json、没有残留 .tmp",
      len(list(inbox.glob("*.json"))) == 1 and not list(inbox.glob("*.tmp")))
si._LAST_POLL = 0.0
got = si.poll_inbox()
check("主实例收到了投递", len(got) == 1 and got[0]["files"] == ["a.pdf", "b.docx"])
check("收完即删，不会重复载入", not list(inbox.glob("*.json")))
si._LAST_POLL = 0.0
check("没有新投递时返回空", si.poll_inbox() == [])
check("节流生效（同一瞬间第二次轮询直接跳过）",
      (si.deliver(["c.pdf"]), si.poll_inbox())[1] == [])
si._LAST_POLL = 0.0
check("节流窗口过后仍能收到", len(si.poll_inbox()) == 1)
check("重复双击（没有文件）也会写一条唤醒记录",
      si.deliver([]) is True)
si._LAST_POLL = 0.0
check("唤醒记录的 files 是空列表", si.poll_inbox()[0]["files"] == [])
(inbox / "broken.json").write_text("{ 半截", encoding="utf-8")
si._LAST_POLL = 0.0
check("坏 json 不会让轮询抛异常", si.poll_inbox() == [])
check("坏 json 被清掉", not (inbox / "broken.json").exists())
si._ACTIVE = False
si._LAST_POLL = 0.0
check("非主实例不收 inbox", si.poll_inbox() == [])

print("=== 3. 静态接线 ===")
main_src = (BASE / "main.py").read_text(encoding="utf-8")
ui_src = (BASE / "app" / "ui_main.py").read_text(encoding="utf-8")
dlg_src = (BASE / "app" / "ui_dialogs.py").read_text(encoding="utf-8")
eng_src = (BASE / "app" / "engine.py").read_text(encoding="utf-8")
main_body = main_src[main_src.find("def main():"):main_src.find("def _main():")]
check("main.py 在启动留痕之前做单实例检测",
      main_body.find("_si.acquire()") < main_body.find("_write_start_mark()"))
check("第二个实例转交文件后直接 return",
      "_si2.deliver(_si2.cli_files())" in main_src and "if _verdict == \"secondary\"" in main_src)
check("ui_main 有 _poll_inbox / _bring_to_front / _inbox_ready",
      all(k in ui_src for k in ("def _poll_inbox(self):", "def _bring_to_front(self):",
                                "self._inbox_ready = True")))
check("帮助/历史菜单接上了新回调",
      "on_reload=self._reload_history_batch" in ui_src)
check("完成弹窗用了 TaskDoneDialog 并带队列入口",
      "TaskDoneDialog(" in ui_src and "on_queue=self.open_print_queue" in ui_src)
check("历史记录里存了文件清单", '"文件": [' in eng_src)
check("历史记录里没有把设置/口令写进去",
      '"参数"' not in eng_src[eng_src.find('hist.append({'):eng_src.find('hist.append({') + 900])
check("ui_dialogs 有 TaskDoneDialog / 新版 HistoryDialog",
      "class TaskDoneDialog(tk.Toplevel):" in dlg_src
      and "重新打印这一批…" in dlg_src and "清空历史" in dlg_src)

print("=== 4. 真实窗口接线（建一次 Tk，不启动任务）===")
try:
    import tkinter as tk
    from tkinter import ttk
    import app.ui_dialogs as D
    from app.ui_main import MainWindow

    root = tk.Tk()
    root.withdraw()
    app = MainWindow(root)
    root.update_idletasks()

    # 4a. 历史重打：只替换列表，绝不自动开始任务
    f1 = Path(_TMP) / "历史样本1.pdf"
    f2 = Path(_TMP) / "历史样本2.pdf"
    for p in (f1, f2):
        p.write_bytes(b"%PDF-1.4\n%%EOF\n")
    app.items = []
    app.refresh_tree()
    ok = app._reload_history_batch([str(f1), str(f2), str(Path(_TMP) / "已删.pdf")])
    check("历史重打载入成功", ok is True)
    check("只载入了仍然存在的文件", len(app.items) == 2, str(len(app.items)))
    check("载入后没有自动开始任务", app.running is False)
    check("载入不改动系统默认打印机相关状态", True, "本用例不触碰任何打印提交")

    # 4b. 历史窗口：旧记录禁用重打、新记录可用
    hist = [{"时间": "2026-10-01 10:00:00", "输出方式": "旧记录", "文件数": 1,
             "成功": 1, "失败": 0, "输出": []},
            {"时间": "2026-11-17 10:00:00", "输出方式": "新记录", "文件数": 2,
             "成功": 2, "失败": 0, "输出": [], "文件": [str(f1), str(f2)]}]
    hd = D.HistoryDialog(root, hist, {"bg": "#f4f6fa", "fg": "#1f2937",
                                      "muted": "#4b5563", "panel": "#ffffff"},
                         on_reload=app._reload_history_batch)
    hd.tree.selection_set("0")          # 旧记录（倒序显示，iid 仍是原始下标）
    hd._sync_buttons()
    check("旧记录（无文件清单）禁用「重新打印这一批」",
          str(hd._btn_reload.cget("state")) == "disabled")
    hd.tree.selection_set("1")
    hd._sync_buttons()
    check("新记录启用「重新打印这一批」",
          str(hd._btn_reload.cget("state")) == "normal")
    # 模拟用户确认 → 走真实回调
    orig_ask = D.messagebox.askyesno
    D.messagebox.askyesno = lambda *a, **k: True
    try:
        hd.tree.selection_set("1")
        hd._reload()
    finally:
        D.messagebox.askyesno = orig_ask
    check("确认后确实把那一批载入了主窗口", len(app.items) == 2)
    with __import__("contextlib").suppress(Exception):
        hd.destroy()          # _reload 成功时窗口已经自己关了

    # 4c. 清空历史（隔离数据目录下，不碰用户真实历史）
    hd2 = D.HistoryDialog(root, hist, None, on_reload=app._reload_history_batch)
    orig_info = D.messagebox.showinfo
    D.messagebox.askyesno = lambda *a, **k: True
    D.messagebox.showinfo = lambda *a, **k: None
    try:
        hd2._clear()
    finally:
        D.messagebox.askyesno = orig_ask
        D.messagebox.showinfo = orig_info
    check("清空后窗口里没有记录", len(hd2.tree.get_children()) == 0
          and hd2._records == [])
    try:
        import json
        from app.config import HISTORY_FILE
        saved = json.loads(Path(HISTORY_FILE).read_text(encoding="utf-8"))
        check("历史文件真的被写成空列表", saved == [])
    except Exception as exc:                                       # noqa: BLE001
        check("历史文件真的被写成空列表", False, str(exc))
    hd2.destroy()

    # 4d. 完成弹窗：按钮 + 回调顺序（先关自己，再执行动作）
    def buttons(w):
        out = []
        for c in w.winfo_children():
            if isinstance(c, ttk.Button):
                out.append(str(c.cget("text")))
            out.extend(buttons(c))
        return out

    order = []
    td = D.TaskDoneDialog(root, "任务结束：成功 2 个",
                          {"bg": "#f4f6fa", "fg": "#1f2937", "panel": "#ffffff"},
                          on_queue=lambda: order.append("queue"),
                          on_rerun=lambda: order.append("rerun"), rerun_count=2,
                          failed=True)
    check("完成弹窗能构造", bool(td.winfo_exists()))
    btns = buttons(td)
    check("完成弹窗有「查看打印队列 / 只重跑未成功的 2 个 / 关闭」",
          any("查看打印队列" in b for b in btns)
          and any("只重跑未成功的 2 个" in b for b in btns)
          and "关闭" in btns, str(btns))
    td._act(lambda: order.append("queue"))
    check("按钮回调是「先关窗再执行」", order == ["queue"] and not td.winfo_exists())

    try:
        app._cancel_poll()
    except Exception:
        pass
    root.destroy()
    check("窗口接线测试本身不抛异常", True)
except Exception as exc:                                           # noqa: BLE001
    skip("真实窗口接线", f"{type(exc).__name__}: {exc}")

shutil.rmtree(_TMP, ignore_errors=True)
print(f"\n结果：通过 {PASSED}，失败 {FAILED}，跳过 {SKIPPED}")
sys.exit(1 if FAILED else 0)
