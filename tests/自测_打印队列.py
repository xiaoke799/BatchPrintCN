# -*- coding: utf-8 -*-
"""打印队列监控自测：状态翻译 / 字段规整 / 枚举与控制函数的错误路径 / 对话框。

退出码（与 tests\\运行全部自测.py 一致）：0 = 全部通过，1 = 有断言失败。

这里**不会真的往打印机发任何东西**：
  · 枚举只是读取（不会产生作业）；
  · 控制函数只对"不存在的作业号"调用，验证的是错误路径；
  · 对话框用空打印机列表构建、用合成数据渲染，不发真实查询。
"进队一个真作业再取消它"的动作放在 tests\\验证_队列真机.py，
需要 BATCHPRINT_ALLOW_REAL_PRINT_TEST=1 才跑，默认不跑。
"""

from __future__ import annotations

import datetime
import os
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
sys.path.insert(0, str(Path(__file__).resolve().parent))     # tests/ 下的工具模块
os.chdir(str(BASE))

from app import printer  # noqa: E402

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


def skip(name: str, why: str) -> None:
    global SKIPPED
    SKIPPED += 1
    print(f"  [跳过] {name} —— {why}")


def main() -> int:
    print("== 打印队列监控自测 ==")

    # ---- 1. 状态位翻译 ----
    check("状态 0 → 等待中", printer.job_status_text(0) == "等待中")
    check("0x10 → 正在打印", printer.job_status_text(0x10) == "正在打印")
    check("0x11 两个位都要翻出来", printer.job_status_text(0x11) == "正在打印、已暂停",
          printer.job_status_text(0x11))
    check("0x40 → 缺纸", printer.job_status_text(0x40) == "缺纸")
    check("没有中文可翻时用驱动文字", printer.job_status_text(0, "Spooling") == "Spooling")

    # ---- 2. 字段规整（合成数据，覆盖 2 级 / 1 级两种信息形态） ----
    raw2 = {"JobId": 7, "pDocument": "报告.docx", "Status": 0x10, "TotalPages": 12,
            "PagesPrinted": 3, "Size": 2048, "pUserName": "X", "Position": 2,
            "Submitted": datetime.datetime(2026, 10, 10, 15, 30, 5)}
    j = printer.normalize_job(raw2, "测试打印机甲")
    check("JobId 解析", j["job_id"] == 7)
    check("文档名解析", j["document"] == "报告.docx")
    check("状态翻译", j["status_text"] == "正在打印")
    check("大小格式化", j["size_text"] == "2.0 KB", j["size_text"])
    check("页数 / 已打页", j["pages"] == 12 and j["pages_printed"] == 3)
    check("提交时间格式化", j["submitted_text"] == "10-10 15:30:05", j["submitted_text"])
    # spooler 给的是 UTC（带时区）时间 —— 必须转本地再显示（否则差 8 小时）
    utc = datetime.datetime(2026, 10, 10, 8, 30, 5, tzinfo=datetime.timezone.utc)
    expect_local = utc.astimezone().strftime("%m-%d %H:%M:%S")
    got_local = printer.normalize_job(
        {"JobId": 8, "Submitted": utc}, "P")["submitted_text"]
    check("带时区的 UTC 提交时间转本地", got_local == expect_local,
          f"实际 {got_local}，期望 {expect_local}")
    raw1 = {"JobId": 1, "pDocument": "x.pdf", "Status": 0, "TotalPages": 1}
    j1 = printer.normalize_job(raw1, "测试打印机乙")     # 1 级信息：没有 Size / Submitted
    check("1 级信息缺字段不报错", j1["size_text"] == "" and j1["submitted_text"] == "")
    check("驱动字段名变体 Document 也能认",
          printer.normalize_job({"JobId": 2, "Document": "y.pdf"}, "P")["document"] == "y.pdf")
    bad = printer.normalize_job({"JobId": "甲", "TotalPages": "十二", "PagesPrinted": None,
                                 "Status": "怪", "Position": "一"}, "P")
    check("畸形数值字段不抛异常、回默认值（一条坏记录不连累整个列表）",
          bad["job_id"] == 0 and bad["pages"] == 0 and bad["pages_printed"] == 0
          and bad["position"] == 0 and bad["status_text"] == "等待中")

    # ---- 3. 真机枚举（只读）与控制函数的错误路径 ----
    names = printer.list_printers()
    if names:
        real = printer.default_printer() or names[0]
        try:
            jobs = printer.queue_jobs(real)
            check(f"枚举「{real}」队列不报错（当前 {len(jobs)} 个作业）",
                  isinstance(jobs, list))
        except Exception as exc:
            check(f"枚举「{real}」队列", False, repr(exc))
        # 假名字：必须抛带中文说明的 PrintError，而不是别的异常
        try:
            printer.queue_jobs("不存在的打印机_自测用")
            check("假打印机名应抛 PrintError", False, "居然没报错")
        except printer.PrintError as exc:
            check("假打印机名 → 中文 PrintError", "无法打开打印机" in str(exc), str(exc))
        except Exception as exc:
            check("假打印机名 → 应是 PrintError", False, repr(exc))
        # 控制命令：对不存在的作业号操作（不会碰到任何真实作业）
        try:
            printer.control_job(real, 999999, "pause")
            check("控制不存在的作业应报错", False, "居然没报错")
        except printer.PrintError as exc:
            check("控制不存在作业 → PrintError", "作业 999999" in str(exc), str(exc))
        except Exception as exc:
            check("控制不存在作业 → 应是 PrintError", False, repr(exc))
        try:
            printer.control_job(real, 1, "不存在的操作")
            check("非法操作名应报错", False)
        except printer.PrintError as exc:
            check("非法操作名 → PrintError", "不支持" in str(exc))

        # ---- 3.5 提交后校验：轻量快照 + 等待新作业 ----
        ids = printer.queue_job_ids(real)
        check("queue_job_ids 返回作业号集合（或 None=读不到）",
              ids is None or isinstance(ids, set), repr(ids))
        check("queue_job_ids 假打印机名 → None（安静跳过，不抛异常）",
              printer.queue_job_ids("不存在的打印机_自测用") is None)
        if ids is not None:
            t0 = time.time()
            r = printer.wait_for_new_job(real, ids, timeout=1.0)
            check("没有新作业时 wait_for_new_job 超时返回 False（不误报）",
                  r is False and (time.time() - t0) >= 0.9, repr(r))

        # ---- 3.6 引擎侧：提交后校验的跳过规则（只读，不提交任何作业） ----
        try:
            from app.engine import Engine
            from app.models import PrintSettings
            eng = Engine([], PrintSettings())
            s1 = PrintSettings()
            check("引擎：普通提交 → 提交前会抓队列快照（集合）",
                  isinstance(eng._queue_ids_before(real, s1), set))
            s2 = PrintSettings()
            s2.set("打印后不等待", True)
            check("引擎：「打印后不等待」→ 跳过校验（None）",
                  eng._queue_ids_before(real, s2) is None)
            eng._queue_verify_disabled = True
            check("引擎：本单已关掉校验 → 不再读队列（None）",
                  eng._queue_ids_before(real, PrintSettings()) is None)
        except Exception as exc:
            check("引擎侧跳过规则", False, repr(exc))
    else:
        skip("真机枚举 / 控制错误路径", "系统里没有打印机")
        skip("提交后校验函数", "系统里没有打印机")

    # ---- 4. 动作字典完整性 ----
    check("动作字典覆盖四个操作",
          set(printer.JOB_ACTION_LABELS) == {"pause", "resume", "cancel", "restart"})

    # ---- 5. 对话框：构建 + 合成数据渲染 + 消息队列 ----
    try:
        import tkinter as tk
        from app.ui_dialogs import PrintQueueDialog
        root = tk.Tk()
        root.withdraw()
        dlg = PrintQueueDialog(root, [], "打印机甲")     # 空列表：不发任何真实查询
        root.update_idletasks()
        check("默认选项回退到「所有打印机」（当前打印机不在列表里）",
              dlg._target_var.get() == "所有打印机")
        dlg._render([j, j1])
        check("渲染两行作业", len(dlg.tree.get_children()) == 2,
              f"实际 {len(dlg.tree.get_children())}")
        dlg._render([j])
        check("作业消失后行被移除", len(dlg.tree.get_children()) == 1,
              f"实际 {len(dlg.tree.get_children())}")
        # 正常消息（带目标与取数序号）→ 清空列表 + 状态栏时间
        dlg._q.put(("jobs", [], [], dlg._target_var.get(), dlg._active_seq))
        dlg._drain()
        check("空队列消息清空列表", len(dlg.tree.get_children()) == 0)
        check("状态栏显示刷新时间", "最后刷新" in dlg._stat_var.get(), dlg._stat_var.get())
        # 过期序号（看门狗重取过之后的旧结果）→ 作废，不许把旧数据画上去
        dlg._render([j])
        dlg._q.put(("jobs", [], [], dlg._target_var.get(), dlg._active_seq + 999))
        dlg._drain()
        check("过期取数结果被丢弃（不误清/误画列表）",
              len(dlg.tree.get_children()) == 1, f"实际 {len(dlg.tree.get_children())}")
        # 目标不一致（用户换了打印机，旧目标的结果才回来）→ 同样作废
        dlg._q.put(("jobs", [], [], "别的打印机", dlg._active_seq))
        dlg._drain()
        check("换打印机后的旧结果被丢弃",
              len(dlg.tree.get_children()) == 1, f"实际 {len(dlg.tree.get_children())}")
        # 读取失败 → 状态栏点名是哪台
        dlg._q.put(("jobs", [], ["打印机乙：无法打开打印机"],
                    dlg._target_var.get(), dlg._active_seq))
        dlg._drain()
        check("读取失败显示在状态栏", "读取失败" in dlg._stat_var.get(), dlg._stat_var.get())
        # 看门狗：取数线程失联超过 90 秒 → 解锁，别锁死自动刷新
        dlg._fetching = True
        dlg._last_fetch = time.monotonic() - 120
        dlg._check_stale_fetch()
        check("取数失联 120 秒后被看门狗解锁", dlg._fetching is False)
        # Ctrl+A 全选（提示里承诺过，Treeview 默认没有这个绑定）
        dlg._render([j, j1])
        dlg._select_all()
        check("Ctrl+A 能全选", len(dlg.tree.selection()) == 2,
              f"实际 {len(dlg.tree.selection())}")
        dlg.close()
        root.update()
        root.destroy()
        check("打开 / 关闭对话框不抛异常", True)
    except tk.TclError as exc:
        skip("对话框构建", f"无图形环境：{exc}")
    except Exception as exc:
        check("对话框构建", False, repr(exc))

    print(f"\n结果：通过 {PASSED}，失败 {FAILED}，跳过 {SKIPPED}")
    return 0 if FAILED == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
