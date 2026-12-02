# -*- coding: utf-8 -*-
"""静默异常收敛自测：留痕去重 / 关键路径不再纯吞 / 诊断包脱敏 / 死代码修复。

退出码：0 = 全部通过，1 = 有断言失败。
安全约定：不真打印、不改默认打印机；所有文件操作都在隔离的 BP_DATA_DIR 里。
"""

from __future__ import annotations

import ast
import json
import os
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
os.chdir(str(BASE))

_TMP = tempfile.mkdtemp(prefix="bp_errlog_")
os.environ.setdefault("BP_DATA_DIR", _TMP)
os.environ.setdefault("BP_NO_ERROR_DIALOG", "1")

from app import errlog                                             # noqa: E402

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


def log_text() -> str:
    try:
        return errlog.LOG_PATH.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return ""


print("=== 1. note_once：留痕且去重、不弹窗 ===")
shown: list[str] = []
orig_fn = errlog._log_fn
errlog._log_fn = lambda m: shown.append(m)
notified = []
orig_notify = errlog._notify
errlog._notify = lambda *a, **k: notified.append(a)
try:
    errlog.reset_notes()
    b1 = errlog.note_once("自测点", ValueError("第一次"))
    b2 = errlog.note_once("自测点", ValueError("第二次（不该再写）"))
    b3 = errlog.note_once("自测点", OSError("换一种异常"))
    check("第一次留下证据", bool(b1))
    check("同一处同一异常类型只记一次", b2 == "")
    check("换一种异常类型会再记一次", bool(b3))
    check("界面只回显 2 行，不刷屏", len(shown) == 2, str(shown))
    check("落盘内容带异常类型与信息",
          "ValueError: 第一次" in log_text() and "OSError: 换一种异常" in log_text())
    check("note_once 不弹错误框", notified == [])
finally:
    errlog._log_fn = orig_fn
    errlog._notify = orig_notify

print("=== 2. 关键路径：日志通道自己坏了也要留痕 ===")
from app import converters, printer                                # noqa: E402


def broken_sink(_m):
    raise RuntimeError("sink broken")


for mod, label, where in ((converters, "转换", "转换：日志回调出错"),
                          (printer, "打印", "打印：日志回调出错")):
    orig = mod._log_sink
    errlog.reset_notes()
    try:
        mod.set_logger(broken_sink)
        mod._warn("这条消息送不出去")
        check(f"{label}模块的日志回调异常已落盘", where in log_text())
    finally:
        mod.set_logger(orig)

print("=== 3. 各处静默吞点确实补上了留痕（静态核对）===")
sites = {
    "app/printer.py": ["打印：取消检查回调出错", "打印：结束 SumatraPDF 进程树失败",
                       "打印：兜底结束进程失败", "打印：检查虚拟打印机产物时出错",
                       "打印：日志回调出错"],
    "app/converters.py": ["转换：日志回调出错", "转换：结束外部组件进程树失败"],
    "app/engine.py": ["收尾：删除中间 PDF 失败", "收尾：删除待打印文件失败"],
    "app/pdfops.py": ["保存 PDF：清理临时文件失败"],
}
for rel, keys in sites.items():
    src = (BASE / rel).read_text(encoding="utf-8")
    for k in keys:
        check(f"{rel} 补上了「{k}」", f'errlog.note_once("{k}"' in src)

dlg = (BASE / "app" / "ui_dialogs.py").read_text(encoding="utf-8")
# 用 AST 判定「真的调用了 errlog.log」：注释里提到这个函数名不算数
bad_calls = [n for n in ast.walk(ast.parse(dlg))
             if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
             and n.func.attr == "log" and isinstance(n.func.value, ast.Name)
             and n.func.value.id == "errlog"]
check("ui_dialogs 里那行死代码 errlog.log() 已清除", not bad_calls,
      f"还剩 {len(bad_calls)} 处")
check("改成了真实存在的 note_once", "errlog.note_once(\"打开许可证文件夹失败\"" in dlg)
check("errlog 模块确实没有 log()（原死代码的根因）", not hasattr(errlog, "log"))
check("errlog 模块有 note_once / reset_notes",
      hasattr(errlog, "note_once") and hasattr(errlog, "reset_notes"))

print("=== 4. 静默异常总量确实下降（AST 统计）===")
def silent_count(path: Path) -> int:
    """数「except 体只有 pass」的处理器（含 except: pass 与带注释的变体）。"""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except Exception:
        return 0
    n = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.ExceptHandler):
            body = [s for s in node.body if not (isinstance(s, ast.Expr)
                                                 and isinstance(s.value, ast.Constant)
                                                 and isinstance(s.value.value, str))]
            if body and all(isinstance(s, ast.Pass) for s in body):
                n += 1
    return n


app_files = sorted((BASE / "app").glob("*.py"))
total = sum(silent_count(p) for p in app_files)
print(f"  · 当前 app/ 下纯 pass 的 except：{total} 处"
      "（含本轮新增模块里「坏了也不影响主流程」的兜底）")
# 审计基线（2026-10-10 清单）里这四个高风险文件的纯吞点：15+31+9+15 = 70
high = {rel: silent_count(BASE / rel) for rel in
        ("app/printer.py", "app/converters.py", "app/engine.py", "app/pdfops.py")}
print("  · 高风险四件套：" + "，".join(f"{Path(k).name}={v}" for k, v in high.items()))
check("高风险四件套的纯吞点从 70 处降下来了", sum(high.values()) < 70, str(high))
for rel, n in high.items():
    baseline = {"app/printer.py": 15, "app/converters.py": 31,
                "app/engine.py": 9, "app/pdfops.py": 15}[rel]
    check(f"{Path(rel).name} 没有新增静默吞点（基线 {baseline}）", n <= baseline,
          f"现在 {n}")

print("=== 5. 诊断包：历史 / 自检报告里的用户名要脱敏 ===")
diag = (BASE / "app" / "diagnose.py").read_text(encoding="utf-8")
check("打包时对历史记录做脱敏而非原样写入", "_mask_user(raw)" in diag
      and "数据/历史记录.json" in diag)
check("怎么用.txt 说明了新增的脱敏口径", "历史与自检报告里的本机用户名也已隐去" in diag)
try:
    from app import config, diagnose
    home = os.environ.get("USERPROFILE", "")
    secret_dir = str(Path(home) / "私人项目" / "合同") if home else r"C:\Users\某人\合同"
    config.HISTORY_FILE.write_text(
        json.dumps([{"时间": "2026-11-17 10:00:00", "文件": [secret_dir + r"\a.docx"]}],
                   ensure_ascii=False), encoding="utf-8")
    config.CONFIG_FILE.write_text(
        json.dumps({"PDF打开密码": "mypassword123", "输出模式": "默认"}, ensure_ascii=False),
        encoding="utf-8")
    zip_path = diagnose.build_bundle(dest_dir=str(Path(_TMP) / "out"))
    with zipfile.ZipFile(zip_path) as z:
        names = z.namelist()
        hist = z.read("数据/历史记录.json").decode("utf-8", errors="replace") \
            if "数据/历史记录.json" in names else ""
        settings = z.read("数据/设置.json").decode("utf-8", errors="replace") \
            if "数据/设置.json" in names else ""
    check("诊断包里真的有历史记录", bool(hist))
    check("历史记录里的本机用户主目录被隐去",
          bool(home) and home not in hist and "%用户%" in hist)
    check("设置里的 PDF 口令仍被清空", "mypassword123" not in settings)
except Exception as exc:                                           # noqa: BLE001
    check("诊断包脱敏端到端", False, f"{type(exc).__name__}: {exc}")

print("=== 6. 备用打印通道评估（事实核对，本轮不落地）===")
prn = (BASE / "app" / "printer.py").read_text(encoding="utf-8")
check("实体打印仍只有 SumatraPDF 一条通道",
      "-print-to" in prn and "StartDoc" not in prn and "win32ui" not in prn)
check("没有半成品 GDI 代码混进包里",
      all(k not in prn for k in ("CreateDC(", "StartPage(", "BitBlt(")))

shutil.rmtree(_TMP, ignore_errors=True)
print(f"\n结果：通过 {PASSED}，失败 {FAILED}，跳过 {SKIPPED}")
sys.exit(1 if FAILED else 0)
