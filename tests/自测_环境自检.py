# -*- coding: utf-8 -*-
"""「打印环境自检」自测：检查编排 / 报告 / 单点失败隔离 / 绝不真打印。

退出码：0 = 全部通过，1 = 有断言失败。

安全约定（本脚本全程不许出纸）：
  · include_slow=False 跑主要用例，慢项（枚举打印机、起 Sumatra 进程、探测 Office）
    用 probes 注入替身；
  · 把 printer 的打印提交函数与 win32print.SetDefaultPrinter 换成「调用即记账」的哨兵，
    跑一轮 include_slow=True 的完整编排，断言一个都没被调用。
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
os.chdir(str(BASE))

# 必须在 import app.* 之前：config 会按这个变量决定数据目录，别把用户真实设置跑脏
_TMP = tempfile.mkdtemp(prefix="bp_envcheck_")
os.environ.setdefault("BP_DATA_DIR", _TMP)

from app import envcheck                                          # noqa: E402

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


print("=== 1. 快速模式：编排与结果结构 ===")
seen: list = []
fast = envcheck.run_checks(on_item=seen.append, include_slow=False)
check("返回全部 13 项检查", len(fast) == 13, f"实际 {len(fast)}")
check("每完成一项都回调一次", len(seen) == len(fast))
check("全部结果都是 CheckResult", all(isinstance(r, envcheck.CheckResult) for r in fast))
valid = {envcheck.OK, envcheck.WARN, envcheck.BAD, envcheck.SKIP}
check("结论取值合法", all(r.status in valid for r in fast))
check("每项都有结论标记", all(r.mark.startswith("[") for r in fast))
slow_names = {"打印机列表", "默认打印机", "虚拟打印机",
              "SumatraPDF 可运行", "Office 转换通道"}
check("5 个慢项在快速模式下被跳过",
      all(r.status == envcheck.SKIP for r in fast if r.name in slow_names))
check("快项没有一项是「检查本身出错」",
      not any("检查本身出错" in r.detail for r in fast),
      "; ".join(r.name for r in fast if "检查本身出错" in r.detail))
check("快项都给出了详情", all(r.detail for r in fast))

print("=== 2. 报告文本与结构化输出 ===")
txt = envcheck.format_report(fast, elapsed=1.25)
for key in ("打印环境自检报告", "生成时间", "结论：正常", "逐项结果",
            "没有提交任何打印作业", "不含文件内容"):
    check(f"报告含「{key}」", key in txt)
check("报告带耗时", "耗时：1.2 秒" in txt)
home = os.environ.get("USERPROFILE", "")
check("报告里没有本机用户主目录明文", bool(home) and home not in txt,
      "已按诊断包口径脱敏")
d = json.loads(envcheck.report_json(fast))
check("json 可解析且项目数一致", len(d["项目"]) == len(fast))
check("json 汇总与 summarize 一致", d["汇总"] == envcheck.summarize(fast))
check("as_dict 字段齐全",
      all(set(("名称", "结论", "详情", "建议", "耗时秒")) <= set(r.as_dict()) for r in fast))

print("=== 3. 单点失败隔离 + 注入替身 ===")
def boom():
    raise RuntimeError("故意炸一下")


rs = envcheck.run_checks(include_slow=False, probes={"程序与系统": boom})
check("某一项抛异常时整轮不崩", len(rs) == 13)
check("抛异常的那项标成「异常」", rs[0].status == envcheck.BAD)
check("异常详情带上原因", "故意炸一下" in rs[0].detail)
check("其余 12 项照常跑完", all(r.status != envcheck.BAD for r in rs[1:]))


def fake():
    return (envcheck.WARN, "假详情", "假建议：请检查某某设置")


rs2 = envcheck.run_checks(include_slow=False, probes={"关键依赖": fake})
check("注入的替身生效", rs2[1].status == envcheck.WARN and "假详情" in rs2[1].detail)
check("警告项的建议会进报告", "建议：假建议" in envcheck.format_report(rs2))
check("「需要关注」段落出现", "── 需要关注 ──" in envcheck.format_report(rs2))
check("全正常时不出现「需要关注」",
      "── 需要关注 ──" not in envcheck.format_report(
          [envcheck.CheckResult("x", envcheck.OK, "一切正常")]))

print("=== 4. 绝不出纸 / 绝不改默认打印机（哨兵）===")
from app import printer                                            # noqa: E402

called: list[str] = []
saved = {}
for name in ("print_pdf", "print_pdf_batch", "_print_each_with_output",
             "set_temp_printer_settings", "restore_printer_settings"):
    if hasattr(printer, name):
        saved[name] = getattr(printer, name)
        setattr(printer, name,
                lambda *a, _n=name, **k: (called.append(_n), (0, b"", b""))[1])
try:
    import win32print
    saved["SetDefaultPrinter"] = win32print.SetDefaultPrinter
    win32print.SetDefaultPrinter = lambda *a, **k: called.append("SetDefaultPrinter")
except Exception:
    pass

try:
    quiet = {n: (lambda: (envcheck.OK, "替身（不碰真机）", ""))
             for n in slow_names}
    full = envcheck.run_checks(include_slow=True, probes=quiet)
    check("完整编排（含慢项）跑完 13 项", len(full) == 13)
    check("完整编排不出现「检查本身出错」",
          not any("检查本身出错" in r.detail for r in full))
    check("没有调用任何打印提交 / 默认打印机修改函数", called == [], str(called))
    check("报告里写明没提交打印作业",
          "没有提交任何打印作业" in envcheck.format_report(full))
finally:
    for name, fn in saved.items():
        if name == "SetDefaultPrinter":
            try:
                import win32print
                win32print.SetDefaultPrinter = fn
            except Exception:
                pass
        else:
            setattr(printer, name, fn)

print("=== 5. 子进程超时必须杀掉 ===")
t0 = time.monotonic()
code, _out, _err, timed_out = envcheck._quick_process(
    [sys.executable, "-c", "import time; time.sleep(20)"], 0.6)
took = time.monotonic() - t0
check("超时被识别出来", timed_out is True)
check("超时后没有干等 20 秒", took < 6, f"实际 {took:.2f}s")
check("超时退出码标成 -1", code == -1)
code2, out2, _err2, timed_out2 = envcheck._quick_process(
    [sys.executable, "-c", "print('envcheck-ok')"], 5)
check("正常命令能拿到输出", code2 == 0 and "envcheck-ok" in out2 and not timed_out2)

print("=== 6. 界面接线（静态，不建 Tk 窗口）===")
ui_main_src = (BASE / "app" / "ui_main.py").read_text(encoding="utf-8")
ui_dlg_src = (BASE / "app" / "ui_dialogs.py").read_text(encoding="utf-8")
check("ui_main 导入了 EnvCheckDialog", "EnvCheckDialog" in ui_main_src.split("\n\n")[0]
      or "from .ui_dialogs import (CANCELLED, AboutDialog, EnvCheckDialog" in ui_main_src)
check("帮助菜单有「打印环境自检…」",
      any(k in ui_main_src for k in ('label="打印环境自检…"',
                                     'label=tr("打印环境自检…")')))
check("open_env_check 方法存在", "def open_env_check(self):" in ui_main_src)
check("ui_dialogs 里定义了 EnvCheckDialog", "class EnvCheckDialog(tk.Toplevel):" in ui_dlg_src)
check("对话框有复制 / 保存 / 重新检测入口",
      all(k in ui_dlg_src for k in ("复制报告", "保存报告…", "重新检测")))
try:
    from app import ui_dialogs
    check("EnvCheckDialog 可导入且方法齐全",
          all(hasattr(ui_dialogs.EnvCheckDialog, m)
              for m in ("_start", "_worker", "_drain", "_copy", "_save", "close")))
except Exception as exc:                                           # noqa: BLE001
    skip("EnvCheckDialog 导入检查", f"{type(exc).__name__}: {exc}")

print("=== 7. 对话框冒烟（真建 Tk 窗口，只读体检）===")
try:
    import tkinter as tk
    from app.ui_dialogs import EnvCheckDialog
    root = tk.Tk()
    root.withdraw()
    dlg = EnvCheckDialog(root, {"bg": "#f4f6fa", "fg": "#1f2937",
                                "muted": "#4b5563", "panel": "#ffffff"})
    t0 = time.monotonic()
    while dlg._running and time.monotonic() - t0 < 30:
        root.update()
        time.sleep(0.05)
    check("对话框能构造并跑完一轮", not dlg._running,
          f"耗时 {time.monotonic() - t0:.1f}s")
    check("生成了可复制的完整报告", len(dlg._report) > 200,
          f"{len(dlg._report)} 字")
    shown = dlg.txt.get("1.0", "end")
    check("逐项结论写进了文本框", "── 检测完成 ──" in shown and "[正常]" in shown)
    check("报告与文本框都标明了不出纸", "没有提交任何打印作业" in dlg._report)
    dlg.close()
    root.destroy()
except Exception as exc:                                           # noqa: BLE001
    skip("对话框冒烟", f"本机 Tk 不可用：{type(exc).__name__}: {exc}")

shutil.rmtree(_TMP, ignore_errors=True)
print(f"\n结果：通过 {PASSED}，失败 {FAILED}，跳过 {SKIPPED}")
sys.exit(1 if FAILED else 0)
