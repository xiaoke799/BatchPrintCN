# -*- coding: utf-8 -*-
"""暂停 / 继续 自测。

要证明的四件事：
1. 暂停真的停在「文件与文件之间」——暂停后不再有新文件开始处理，继续后能跑完；
2. 正在处理的那个文件会做完再停（不会做一半扔下）；
3. 暂停状态下点「取消」照样能退出，不会卡死；
4. 界面按钮文字 / 事件接线正确（暂停 ↔ 继续，F9 已绑定）。

注意：暂停用「回调里置位」触发，而不是 sleep 等一段时间——
样本很小、几十毫秒就跑完一个文件，靠计时去卡点必然是竞态。
"""

from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path

import pymupdf

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
os.chdir(str(BASE))

from app.config import TMP_DIR  # noqa: E402
from app.engine import Engine, JobCancelled  # noqa: E402
from app.models import FileItem, PrintSettings  # noqa: E402

SAMPLE = BASE / "数据" / "样本"
SAMPLE.mkdir(parents=True, exist_ok=True)
OUT = TMP_DIR / "暂停自测"

passed = 0
failed = 0


def check(name: str, cond: bool, extra: str = ""):
    global passed, failed
    print(("  [通过] " if cond else "  [失败] ") + name + ((" —— " + extra) if extra else ""))
    if cond:
        passed += 1
    else:
        failed += 1
    return cond


def make_samples(n: int = 6) -> list[str]:
    paths = []
    for i in range(1, n + 1):
        d = pymupdf.open()
        for p in range(i):
            page = d.new_page(width=595, height=842)
            page.insert_text((72, 100), f"样本 {i} 第 {p + 1} 页",
                             fontname="china-s", fontsize=24)
        path = str(SAMPLE / f"样本S_暂停{i}.pdf")
        d.save(path)
        d.close()
        paths.append(path)
    return paths


def base_settings() -> PrintSettings:
    s = PrintSettings()
    s.set("输出模式", "每个文件单独输出 PDF")
    s.set("输出目录", str(OUT))
    s.set("纸张", "跟随原文件")
    s.set("份数", 1)
    return s


def clean_out():
    OUT.mkdir(parents=True, exist_ok=True)
    for f in OUT.glob("*.pdf"):
        try:
            f.unlink()
        except Exception:
            pass


def run_job(paths, pause, cancel=None, on_log=None, on_state=None, box=None,
            wait_first: bool = True):
    """在后台线程跑一次任务，返回 (线程, 结果箱)。"""
    box = box if box is not None else {}
    items = [FileItem(path=p) for p in paths]
    eng = Engine(items, base_settings(),
                 on_log=on_log or (lambda m: None),
                 on_file_state=on_state or (lambda item, st: None),
                 should_cancel=(cancel.is_set if cancel is not None else (lambda: False)),
                 should_pause=pause.is_set)

    def work():
        try:
            box["res"] = eng.run()
            box["done"] = True
        except JobCancelled:
            box["cancelled"] = True
        except Exception as exc:  # noqa: BLE001
            box["err"] = repr(exc)

    t = threading.Thread(target=work, daemon=True)
    t.start()
    return t, box


def main():
    paths = make_samples(6)
    print(f"样本：{len(paths)} 个 PDF")

    # ================================================================ 1
    print("=== 1. 第 2 个文件做完后暂停：不再往下走，继续后跑完 ===")
    clean_out()
    pause = threading.Event()
    done: list[str] = []
    logs: list[str] = []

    def on_state(item, st):
        if st.startswith("完成"):
            done.append(item.name)
            if len(done) == 2:
                pause.set()          # 第 2 个刚做完就按「暂停」（确定性触发，不靠计时）

    t0 = time.time()
    t, box = run_job(paths, pause, on_log=logs.append, on_state=on_state)
    deadline = time.time() + 30
    while len(done) < 2 and time.time() < deadline:
        time.sleep(0.02)
    check("前 2 个文件已完成", len(done) == 2, f"{len(done)} 个")

    time.sleep(1.2)                  # 等足够久，证明它确实停住了
    check("暂停后没有第 3 个文件开始处理", len(done) == 2, f"仍是 {len(done)} 个")
    check("任务没结束", not box.get("done") and not box.get("cancelled"))
    check("日志写明已暂停", any("已暂停" in x for x in logs))

    pause.clear()                    # 点「继续」
    t.join(timeout=60)
    wall = time.time() - t0
    res = box.get("res") or {}
    check("继续后正常跑完", box.get("done") is True)
    check("6 个文件全部成功", res.get("成功数") == 6 and res.get("失败数") == 0,
          f"成功 {res.get('成功数')} / 失败 {res.get('失败数')}")
    check("统计到暂停时长 ≥ 1 秒", res.get("暂停秒数", 0) >= 1.0,
          f"{res.get('暂停秒数', 0):.2f} 秒")
    check("摘要里标注了暂停时长", "其中暂停" in res.get("摘要", ""), res.get("摘要", ""))
    check("耗时扣掉了暂停时间（比墙钟短）",
          res.get("耗时", wall) < wall - res.get("暂停秒数", 0) + 0.5,
          f"净耗时 {res.get('耗时', 0):.2f}s，墙钟 {wall:.2f}s，暂停 {res.get('暂停秒数', 0):.2f}s")
    check("输出文件 6 个", len(sorted(OUT.glob("*.pdf"))) == 6)

    # ================================================================ 2
    print("=== 2. 文件处理到一半按暂停：当前这个做完才停 ===")
    clean_out()
    pause2 = threading.Event()
    done2: list[str] = []
    logs2: list[str] = []

    def on_state2(item, st):
        if st.startswith("完成"):
            done2.append(item.name)

    def on_log2(m):
        logs2.append(m)
        # 日志「转换：样本S_暂停3.pdf」——第 3 个文件刚开始处理时按暂停
        if "转换：样本S_暂停3.pdf" in m:
            pause2.set()

    t2, box2 = run_job(paths, pause2, on_log=on_log2, on_state=on_state2)
    deadline = time.time() + 30
    while len(done2) < 3 and time.time() < deadline:
        time.sleep(0.02)
    time.sleep(0.8)
    check("正在处理的那个文件被放行做完（共 3 个）", len(done2) == 3, f"{len(done2)} 个")
    check("之后第 4 个没有开始", len(done2) == 3)
    pause2.clear()
    t2.join(timeout=60)
    check("继续后 6 个全部完成", (box2.get("res") or {}).get("成功数") == 6)
    check("第二个文件之后才停的（说明不是当场掐断）",
          any("已暂停" in x for x in logs2) and len(done2) == 6)

    # ================================================================ 3
    print("=== 3. 暂停状态下点取消：立刻退出，不卡死 ===")
    clean_out()
    pause3 = threading.Event()
    cancel3 = threading.Event()
    pause3.set()                     # 一开始就暂停
    t3, box3 = run_job(paths, pause3, cancel=cancel3)
    time.sleep(1.0)
    check("暂停中任务没有结束", not box3.get("done") and not box3.get("cancelled"))
    cancel3.set()
    t3.join(timeout=20)
    check("暂停中点取消没有卡死", not t3.is_alive())
    check("抛出的是「任务已取消」", box3.get("cancelled") is True, str(box3))

    # ================================================================ 4
    print("=== 4. 界面按钮接线 ===")
    try:
        import tkinter as tk
        from main import _set_dpi_aware
        _set_dpi_aware()
        from app.ui_main import MainWindow
        root = tk.Tk()
        app = MainWindow(root)
        for _ in range(8):
            root.update()
        root.withdraw()
        check("按钮初始不可用", str(app.btn_pause["state"]) == "disabled")
        check("按钮初始文字是「暂停」", "暂停" in app.btn_pause["text"])
        check("F9 已绑定", bool(root.bind("<F9>")))
        app.running = True
        app.btn_pause.configure(state="normal")
        app.toggle_pause()
        check("点暂停 → 事件置位", app.pause_event.is_set())
        check("点暂停 → 文字变「继续」", "继续" in app.btn_pause["text"])
        app.toggle_pause()
        check("再点 → 事件复位", not app.pause_event.is_set())
        check("再点 → 文字回「暂停」", "暂停" in app.btn_pause["text"])
        app.pause_event.set()
        app.cancel_job()
        check("取消时顺手清掉暂停状态", not app.pause_event.is_set())
        app._job_finished()
        check("收尾后按钮归位为不可用", str(app.btn_pause["state"]) == "disabled")
        check("收尾后文字回「暂停」", "暂停" in app.btn_pause["text"])
        root.destroy()
    except Exception as exc:  # noqa: BLE001
        check("界面按钮接线", False, repr(exc))

    print(f"\n暂停 / 继续自测结束：通过 {passed} 项，失败 {failed} 项")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
