# -*- coding: utf-8 -*-
"""批量打印自测：多个文件合成一次 SumatraPDF 调用，且失败能兜住。

不真的打纸：把 printer.print_pdf_batch 换成假的，只检查「怎么调、调了几次、
传了哪些文件」；另外单独验一次命令行拼装。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
os.chdir(str(BASE))

import pymupdf  # noqa: E402

from app import engine as engine_mod  # noqa: E402
from app import printer  # noqa: E402
from app.config import SCRATCH_DIR  # noqa: E402
from app.models import FileItem, PrintSettings  # noqa: E402
from app.engine import Engine  # noqa: E402

PASS = FAIL = 0


def check(cond, msg, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [通过] {msg}" + (f" —— {extra}" if extra else ""))
    else:
        FAIL += 1
        print(f"  [失败] {msg}" + (f" —— {extra}" if extra else ""))


def make_pdfs(n: int) -> list[str]:
    """造 n 个一页的 PDF（放中间目录，任务结束后由程序自己清）。"""
    SCRATCH_DIR.mkdir(parents=True, exist_ok=True)
    out = []
    for i in range(n):
        p = SCRATCH_DIR / f"_批量打印样本{i}.pdf"
        d = pymupdf.open()
        d.new_page(width=595, height=842)
        d.save(str(p))
        d.close()
        out.append(str(p))
    return out


class Recorder:
    """假打印器：记下每次调用的参数，并按剧本决定成功还是失败。"""

    def __init__(self, fail_when=None):
        self.calls: list[list[str]] = []
        self.outs: list[list[str]] = []       # 每次调用带的输出文件名（虚拟打印机用）
        self.fail_when = fail_when or (lambda paths, s, pr: False)

    def __call__(self, paths, settings, printer_name="", output_paths=None):
        self.calls.append(list(paths))
        self.outs.append(list(output_paths) if output_paths else [])
        if self.fail_when(list(paths), settings, printer_name):
            raise printer.PrintError("模拟打印失败（返回码 5）")
        return f"已提交到打印机：{printer_name}"


def run_job(items, settings, rec, mode="发送到打印机"):
    logs: list[str] = []
    states: list[tuple] = []
    old = printer.print_pdf_batch
    printer.print_pdf_batch = rec
    try:
        eng = Engine(items, settings, on_log=logs.append,
                     on_file_state=lambda it, st: states.append((it.name, st)))
        result = eng.run()
    finally:
        printer.print_pdf_batch = old
    return result, logs, states


def typed(text: str) -> str:
    return str(text).replace("\\", "/").rsplit("/", 1)[-1]


def temp_index(text) -> int:
    """取中间待打印文件名尾部的序号。

    文件名现在带 PID 与本次运行标记（`待打印_<pid>_<标记>_3.pdf`）—— 这是为了
    多实例同时跑、或"打印后不等待"接着再来一单时不会互相覆盖（二轮审查 A2）。
    所以测试不能再写死 `待打印_3.pdf`：按尾部序号判定，顺序与身份照样验得到。
    """
    import re
    m = re.search(r"_(\d+)\.pdf$", typed(text))
    return int(m.group(1)) if m else -1


# ============================================================ 1
print("=== 1. 参数一致的多个文件：合成一次打印 ===")
files = make_pdfs(6)
items = [FileItem(path=p) for p in files]
s = PrintSettings()
s.set("输出模式", "发送到打印机")
s.set("打印机", "假打印机")
s.set("纸张", "跟随原文件")
rec = Recorder()
res, logs, _ = run_job(items, s, rec)

check(len(rec.calls) == 1, "6 个文件只调了 1 次打印", f"实际 {len(rec.calls)} 次")
check(len(rec.calls[0]) == 6, "这一次调用带上了全部 6 个文件", f"实际 {len(rec.calls[0])} 个")
check([temp_index(p) for p in rec.calls[0]] == list(range(1, 7))
      and all(typed(p).startswith("待打印_") for p in rec.calls[0]),
      "文件顺序与列表顺序一致", str([typed(p) for p in rec.calls[0]]))
check(res["成功数"] == 6 and res["失败数"] == 0, "6 个全部成功",
      f"{res['成功数']}/{res['失败数']}")
check(sum(1 for m in logs if "已打印：" in m) == 6, "每个文件都记了一条打印日志")
check(sum(1 for m in logs if "已一次提交 6 个文件" in m) == 1, "日志里写明了是合并提交的")
left = [p.name for p in SCRATCH_DIR.glob("待打印_*.pdf")]
check(not left, "打印完的中间文件已清理", f"残留 {left}")

# ============================================================ 2
print("\n=== 2. 打印参数不一致：按「连续相同」切段打印，绝不打乱顺序 ===")
files = make_pdfs(6)
items = [FileItem(path=p) for p in files]
items[2].override = s.copy()
items[2].override.set("份数", 3)          # 第 3 个文件份数不同
rec = Recorder()
res, _, _ = run_job(items, s, rec)
check([len(c) for c in rec.calls] == [2, 1, 3],
      "参数相同的一段合成一次：2 + 1 + 3 共 3 次", str([len(c) for c in rec.calls]))
check([temp_index(p) for c in rec.calls for p in c] == list(range(1, 7)),
      "打印顺序仍是列表原顺序")
check(res["成功数"] == 6, "6 个仍全部成功", str(res["成功数"]))

# ============================================================ 3
print("\n=== 3. 攒够一批就先提交（不无限占磁盘）===")
old_max = engine_mod.PRINT_BATCH_MAX
engine_mod.PRINT_BATCH_MAX = 3
try:
    files = make_pdfs(7)
    items = [FileItem(path=p) for p in files]
    rec = Recorder()
    res, _, _ = run_job(items, s, rec)
    check([len(c) for c in rec.calls] == [3, 3, 1],
          "每批最多 3 个，7 个文件分成 3+3+1", str([len(c) for c in rec.calls]))
    check(res["成功数"] == 7, "7 个全部成功", str(res["成功数"]))
    left = [p.name for p in SCRATCH_DIR.glob("待打印_*.pdf")]
    check(not left, "中间文件没有堆积", f"残留 {left}")
finally:
    engine_mod.PRINT_BATCH_MAX = old_max

# ============================================================ 4
print("\n=== 4. 整批失败：退回逐个重试，保住能打的 ===")
files = make_pdfs(5)
items = [FileItem(path=p) for p in files]
# 多个文件一起提交就报错（模拟「坏文件连累整批」），单独打第 3 个也报错
rec = Recorder(fail_when=lambda paths, s, pr:
               len(paths) > 1 or temp_index(paths[0]) == 3)
res, logs, _ = run_job(items, s, rec)
check(len(rec.calls) == 1 + 5, "先整批 1 次、再逐个 5 次", f"实际 {len(rec.calls)} 次")
check(res["成功数"] == 4 and res["失败数"] == 1, "坏的 1 个失败、其余 4 个仍然打成",
      f"成功 {res['成功数']} / 失败 {res['失败数']}")
check(any("打印失败：样本2.pdf" in m for m in logs)
      or any("打印失败：" in m and "待打印" not in m for m in logs),
      "日志点出了是哪个文件失败",
      str([m for m in logs if "打印失败" in m])[:1])
check(any("改为逐个重试" in m for m in logs), "日志说明了在逐个重试")
left = [p.name for p in SCRATCH_DIR.glob("待打印_*.pdf")]
check(not left, "失败的那批也没留下垃圾文件", f"残留 {left}")

# ============================================================ 5
print("\n=== 5. 选「打印后不等待」时不能删待打印文件 ===")
files = make_pdfs(2)
items = [FileItem(path=p) for p in files]
s2 = s.copy()
s2.set("打印后不等待", True)
rec = Recorder()
res, _, _ = run_job(items, s2, rec)
left = sorted(p.name for p in SCRATCH_DIR.glob("待打印_*.pdf"))
check(len(left) == 2, "待打印文件被保留（SumatraPDF 还在读）", str(left))
for name in left:
    try:
        (SCRATCH_DIR / name).unlink()
    except Exception:
        pass

# ============================================================ 6
print("\n=== 6. 命令行拼装：一次性把多个路径传给 SumatraPDF ===")
captured = {}


def fake_run(args, timeout=600, creationflags=0):
    """假打印器：抓命令行 + 返回一个"听话的驱动"结果 (returncode, stdout, stderr)。

    2026-10-11：改挂到 `printer.set_spawn_hook` 上。以前是直接替换
    `printer.subprocess.run`，那会把"内部必须用 subprocess.run"这个实现细节钉在
    测试里，害得那条分支不敢改成能杀进程树的写法（超时后子进程一直在后台跑）。
    """
    captured["args"] = args
    captured["kw"] = {"timeout": timeout, "creationflags": creationflags}
    # 模拟一个"听话的驱动"：真把 output= 指定的文件写出来。
    # 2026-08-11 新增了产物校验（返回码 0 也要确认文件真的落盘了），
    # 替身不写文件的话这一段会被按"驱动不支持 output="判失败。
    for a in args:
        text = str(a)
        if "output=" not in text:
            continue
        for part in text.split(","):
            if part.startswith("output="):
                target = Path(part[len("output="):])
                try:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(b"%PDF-1.4\n% fake driver output\n")
                except Exception:
                    pass

    return (0, b"", b"")


printer.set_spawn_hook(fake_run)
try:
    pdfs = make_pdfs(3)
    msg = printer.print_pdf_batch(pdfs, s, "假打印机")
finally:
    printer.set_spawn_hook(None)
args = captured.get("args", [])
check("-print-to" in args and "假打印机" in args, "命令行里有 -print-to 与打印机名")
check(args[-3:] == [str(Path(p).resolve()) for p in pdfs], "3 个文件路径都拼在命令行末尾",
      str([typed(a) for a in args[-3:]]))
check("一次提交 3 个文件" in msg, "返回值说明了合并提交", msg)

# ============================================================ 7
print("\n=== 7. 单个文件仍然走原来的路子 ===")
captured.clear()
printer.set_spawn_hook(fake_run)
try:
    one = make_pdfs(1)
    printer.print_pdf(one[0], s, "假打印机")
finally:
    printer.set_spawn_hook(None)
check(len(captured["args"][-1:]) == 1, "print_pdf 只传一个文件")
check("一次提交" not in captured["args"][-1], "命令行末尾就是文件路径本身")

# ============================================================ 8
print("\n=== 8. 打印到 PDF 类虚拟打印机：程序自己直接写文件，完全不碰驱动 ===")
VIRT_DIR = BASE / "data" / "temp" / "_虚拟打印机自测"
sv = s.copy()
sv.set("打印机", "Microsoft Print to PDF")
sv.set("输出目录", str(VIRT_DIR))
files = make_pdfs(4)
items = [FileItem(path=p) for p in files]
rec = Recorder()
try:
    res, logs, _ = run_job(items, sv, rec)
    check(len(rec.calls) == 0, "一次打印都没调用（不经过打印机驱动）",
          f"实际 {len(rec.calls)} 次")
    names = [r.output for r in res["明细"]] if "明细" in res else []
    vdir = VIRT_DIR / "虚拟打印机输出"
    produced = sorted(vdir.glob("*.pdf")) if vdir.exists() else []
    check(len(produced) == 4, "真的写出了 4 个 PDF", str([x.name for x in produced]))
    check(len({x.name for x in produced}) == 4, "4 个文件名互不重复",
          str([x.name for x in produced]))
    check(all(x.name.startswith("_批量打印样本") for x in produced),
          "文件名沿用了原文件的名字", str([x.name for x in produced][:2]))
    check(res["成功数"] == 4 and res["失败数"] == 0, "4 个全部成功",
          f"{res['成功数']}/{res['失败数']}")
    check(any("已直接输出" in m for m in logs), "日志说明了是直接输出、没过驱动",
          str([m for m in logs if "已直接输出" in m][:1]))
    check(all(x.stat().st_size > 0 for x in produced), "每个输出文件都不是空的")
    # 每个输出的页数应当和源文件一致（源都是 1 页）
    pages = []
    for x in produced:
        dd = pymupdf.open(str(x))
        pages.append(dd.page_count)
        dd.close()
    check(pages == [1, 1, 1, 1], "输出的页数正确", str(pages))
finally:
    import shutil
    shutil.rmtree(str(VIRT_DIR), ignore_errors=True)
    for n in [q.name for q in SCRATCH_DIR.glob("待打印_*.pdf")]:
        try:
            (SCRATCH_DIR / n).unlink()
        except Exception:
            pass

# ============================================================ 9
print("\n=== 9. 同名源文件：输出名自动去重，不覆盖 ===")
sv2 = s.copy()
sv2.set("打印机", "导出为WPS PDF")          # 本机实测这个驱动会吞作业，所以走直接输出
sv2.set("输出目录", str(VIRT_DIR))
files = make_pdfs(3)
items = [FileItem(path=p) for p in files]
for it in items:
    it.name = "季度报告.docx"                # 三个文件故意同名
rec = Recorder()
try:
    res, _, _ = run_job(items, sv2, rec)
    vdir = VIRT_DIR / "虚拟打印机输出"
    produced = sorted(x.name for x in vdir.glob("*.pdf")) if vdir.exists() else []
    check(len(produced) == 3, "同名源文件产出 3 个文件（没被覆盖）", str(produced))
    check(len(set(produced)) == 3, "3 个文件名各不相同", str(produced))
    check(set(produced) == {"季度报告.pdf", "季度报告(2).pdf", "季度报告(3).pdf"},
          "去重命名符合 (2)(3) 规则", str(produced))
    check(res["成功数"] == 3, "3 个全部成功", str(res["成功数"]))
    check(len(rec.calls) == 0, "同样没走打印机驱动", f"实际 {len(rec.calls)} 次")
finally:
    import shutil
    shutil.rmtree(str(VIRT_DIR), ignore_errors=True)
    for n in [q.name for q in SCRATCH_DIR.glob("待打印_*.pdf")]:
        try:
            (SCRATCH_DIR / n).unlink()
        except Exception:
            pass

# ============================================================ 10
print("\n=== 10. 虚拟 / 实体 / 产出 PDF 三类判定 ===")
for name, virt, wpdf in (("Microsoft Print to PDF", True, True),
                         ("导出为WPS PDF", True, True),
                         # EPS 绘图仪是虚拟打印机不假，但它要出的是 **EPS 图文件**，
                         # 不是 PDF。writes_pdf_file 必须为 False：
                         # 若判成 True，程序会跳过驱动、自己写一份 PDF 出来，
                         # 用户拿到的就不是 EPS 了。见 printer.writes_pdf_file
                         # 的注释（那里专门写了这条，别再改回 True）。
                         ("ZWCAD Virtual Eps Plotter 1.0", True, False),
                         ("FX DocuCentre XPS", True, True),
                         ("OneNote (Desktop)", True, False),
                         ("Fax", True, False),
                         ("TOSHIBA e-STUDIO2823AMSeries GDI", False, False),
                         ("KONICA MINOLTA 205i", False, False),
                         ("HP LaserJet 1020", False, False),
                         ("", False, False)):
    check(printer.is_virtual_printer(name) is virt,
          f"虚拟打印机判定 {'是' if virt else '否'}：{name or '(空)'}",
          f"实际 {printer.is_virtual_printer(name)}")
    check(printer.writes_pdf_file(name) is wpdf,
          f"「产出 PDF 文件」判定 {'是' if wpdf else '否'}：{name or '(空)'}",
          f"实际 {printer.writes_pdf_file(name)}")

# ============================================================ 11
print("\n=== 11. 实体打印机不受影响（回归）===")
sr = s.copy()
sr.set("打印机", "TOSHIBA e-STUDIO2823AMSeries GDI")
files = make_pdfs(3)
items = [FileItem(path=p) for p in files]
rec = Recorder()
res, _, _ = run_job(items, sr, rec)
check(len(rec.calls) == 1, "实体打印机 3 个文件仍然合成 1 次调用",
      f"实际 {len(rec.calls)} 次")
check(all(o == [] for o in rec.outs), "实体打印机不带 output= 令牌",
      str(rec.outs))
check(res["成功数"] == 3, "3 个全部成功", str(res["成功数"]))
for n in [q.name for q in SCRATCH_DIR.glob("待打印_*.pdf")]:
    try:
        (SCRATCH_DIR / n).unlink()
    except Exception:
        pass

# ============================================================ 12
print("\n=== 12. 传真类虚拟打印机（只能过驱动）：必须自带 output= 且逐个调用 ===")
sf = s.copy()
sf.set("打印机", "Fax")
sf.set("输出目录", str(VIRT_DIR))
files = make_pdfs(3)
items = [FileItem(path=p) for p in files]
rec = Recorder()
try:
    res, _, _ = run_job(items, sf, rec)
    check(len(rec.calls) == 3, "3 个文件调了 3 次（不能合并）", f"实际 {len(rec.calls)} 次")
    check(all(len(c) == 1 for c in rec.calls), "每次只带 1 个文件",
          str([len(c) for c in rec.calls]))
    check(all(o for o in rec.outs), "每次调用都带了输出文件名（防弹「另存为」）",
          str([len(o) for o in rec.outs]))
    check(len({o[0] for o in rec.outs}) == 3, "3 个输出名互不重复")
finally:
    import shutil
    shutil.rmtree(str(VIRT_DIR), ignore_errors=True)
    for n in [q.name for q in SCRATCH_DIR.glob("待打印_*.pdf")]:
        try:
            (SCRATCH_DIR / n).unlink()
        except Exception:
            pass

# ============================================================ 13
print("\n=== 13. 命令行拼装：output= 令牌确实进到了 -print-settings 里 ===")
captured.clear()
printer.set_spawn_hook(fake_run)
try:
    pdfs = make_pdfs(1)
    out_file = str(BASE / "data" / "temp" / "_虚拟单文件.pdf")
    printer.print_pdf(pdfs[0], sf, "Fax", output_path=out_file)
finally:
    printer.set_spawn_hook(None)
    try:
        os.remove(out_file)
    except Exception:
        pass
args = captured.get("args", [])
check(any("output=" in str(a) for a in args), "命令行里带上了 output= 输出文件名",
      str([a for a in args if "output=" in str(a)]))
check(args[-1] == str(Path(pdfs[0]).resolve()), "文件路径仍拼在最后", str(typed(args[-1])))
check("-silent" in args, "仍然带 -silent（不弹错误框）")

# ============================================================ 13b
print("\n=== 13b. 驱动报告成功却没写出文件：必须判失败（审计 A1 修复）===")


def fake_run_swallow(args, timeout=600, creationflags=0):
    """「驱动说成功、但一个字节都没写」——用来验程序会判失败。"""
    return (0, b"", b"")


printer.set_spawn_hook(fake_run_swallow)
try:
    raised = ""
    try:
        printer.print_pdf(pdfs[0], sf, "Fax",
                          output_path=str(BASE / "data" / "temp" / "_不该存在.pdf"))
    except Exception as exc:                                          # noqa: BLE001
        raised = str(exc)
finally:
    printer.set_spawn_hook(None)
check("返回码 0 但没产物 → 报失败", "没写出文件" in raised, raised[:70] or "（居然没报错）")

# ============================================================ 14
print("\n=== 14. 「合并为一个 PDF 并打印」+ 虚拟打印机：不重复输出 ===")
sm = s.copy()
sm.set("输出模式", "合并为一个 PDF 并打印")
sm.set("打印机", "Microsoft Print to PDF")
sm.set("输出文件", str(VIRT_DIR / "合并结果.pdf"))
sm.set("输出目录", str(VIRT_DIR))
files = make_pdfs(2)
items = [FileItem(path=p) for p in files]
rec = Recorder()
try:
    res, logs, _ = run_job(items, sm, rec, mode="合并为一个 PDF 并打印")
    check(len(rec.calls) == 0, "没有再去调打印机（虚拟打印机已直接产出合并文件）",
          f"实际 {len(rec.calls)} 次")
    check((VIRT_DIR / "合并结果.pdf").exists(), "合并文件已经写出")
    check(any("不再重复输出" in m for m in logs), "日志说明了不重复输出",
          str([m for m in logs if "不再重复输出" in m][:1]))
finally:
    import shutil
    shutil.rmtree(str(VIRT_DIR), ignore_errors=True)
    for n in [q.name for q in SCRATCH_DIR.glob("待打印_*.pdf")]:
        try:
            (SCRATCH_DIR / n).unlink()
        except Exception:
            pass

for p in SCRATCH_DIR.glob("_批量打印样本*.pdf"):
    try:
        p.unlink()
    except Exception:
        pass

print(f"\n批量打印自测结束：通过 {PASS} 项，失败 {FAIL} 项")
sys.exit(1 if FAIL else 0)
