# -*- coding: utf-8 -*-
"""回归：打印提速（免重排 / 快保存 / 首批早提交）与「合并成一个文件输出」。

每一条都对着 2026-10-11 这次改动的具体风险来写：
  · 免重排省的是时间，但**绝不能改变输出内容**（页数、文本都要一样）；
  · 快保存只许用在"打完就删"的中间文件上，正式交付文件必须还是老样子；
  · 「合并成一个文件输出」要**不管什么打印机**都出一个文件；
  · 打印队列收尾绝不能删掉用户的源文件。

用法：python tests\\自测_打印提速与合并.py
退出码：0=通过 1=有失败
"""
from __future__ import annotations

import os
import shutil
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.chdir(str(BASE))

import pymupdf  # noqa: E402

from app import engine as eng_mod, pdfops, printer  # noqa: E402
from app.config import OUT_DIR, SCRATCH_DIR  # noqa: E402
from app.models import FileItem, PrintSettings  # noqa: E402

PASSED = 0
FAILED = 0
WORK = BASE / "data" / "temp" / "_提速合并自测"


def check(label: str, got, want=True) -> None:
    global PASSED, FAILED
    if got == want:
        PASSED += 1
        print(f"  [通过] {label}")
    else:
        FAILED += 1
        print(f"  [失败] {label} —— 期望 {want!r}，实际 {got!r}")


def fresh_work():
    shutil.rmtree(str(WORK), ignore_errors=True)
    WORK.mkdir(parents=True, exist_ok=True)
    return WORK


def make_pdf(path, pages=3, tag="x"):
    d = pymupdf.open()
    for i in range(pages):
        p = d.new_page(width=595, height=842)
        p.insert_text((72, 100), f"{tag} 第{i+1}页", fontname="china-s", fontsize=16)
    d.save(str(path))
    d.close()
    return str(path)


def plain_settings(**kw):
    s = PrintSettings()
    for k, v in kw.items():
        s.set(k, v)
    return s


# ============================================================ 1
print("=== 1. 免重排判定：什么都没改才跳过，任何一处改动都得老老实实重排 ===")
base = plain_settings(纸张="跟随原文件")
check("默认参数（跟随原文件、无水印页眉拼版旋转灰度页码范围）→ 免重排",
      eng_mod._layout_is_noop(base), True)
for key, val, why in (
        ("纸张", "A4", "固定纸型要把每页重排到那张纸"),
        ("每张纸页数", 2, "拼版"),
        ("旋转角度", 90, "旋转"),
        ("色彩", "黑白（灰度）", "黑白要逐页栅格化"),
        ("页码范围", "1-2", "只打部分页"),
        ("跳过空白页", True, "跳过空白页"),
        ("启用水印", True, "水印"),
        ("启用页眉页脚", True, "页眉页脚"),
):
    s2 = plain_settings(纸张="跟随原文件")
    s2.set(key, val)
    check(f"{key}={val!r} → 必须重排（{why}）", eng_mod._layout_is_noop(s2), False)
check("份数已经折进 PDF（按页逐份 3 份）→ 必须重排",
      eng_mod._layout_is_noop(base, copies_eff=1, page_copies=3), False)
# 拿不准的输入不能误判成"免重排"
class Broken:
    def get(self, k, d=""):
        raise RuntimeError("坏的设置对象")
check("设置对象坏了 → 保守判定为重排（不能因为异常就跳过）",
      eng_mod._layout_is_noop(Broken()), False)

# ============================================================ 2
print("\n=== 2. 免重排不能改变输出内容（页数与文字都要一样）===")
w = fresh_work()
src = make_pdf(w / "内容.pdf", pages=4, tag="正文")
for tag, st in (("免重排", plain_settings(启用页眉页脚=False)),
                ("强制重排", plain_settings(启用页眉页脚=True))):
    sd = plain_settings(输出模式="每个文件单独输出 PDF", 输出目录=str(w / ("out_" + str(tag))))
    sd.set("启用页眉页脚", bool(st.get("启用页眉页脚")))
    sd.set("页脚显示页码", True)
    r = eng_mod.Engine([FileItem(path=src)], sd).run()
    f = (r["输出"] or [""])[0]
    ok = os.path.exists(f)
    n = pymupdf.open(f).page_count if ok else -1
    txt = pymupdf.open(f)[0].get_text() if ok else ""
    check(f"{tag}：输出仍是 4 页", n, 4)
    check(f"{tag}：正文文字还在", ("正文 第1页" in txt), True)

# ============================================================ 3
print("\n=== 3. 快保存只许用在中间文件上：产物能打开、页数一致，且不改正式保存 ===")
w2 = fresh_work()
big = make_pdf(w2 / "大.pdf", pages=40, tag="多页")
s_doc = pymupdf.open(big)
fast_out = str(w2 / "fast.pdf")
t_fast = time.perf_counter()
pdfops.save_pdf(s_doc, fast_out, None, fast=True)
t_fast = time.perf_counter() - t_fast
d_fast = pymupdf.open(fast_out)
check("fast 档产物能打开", d_fast.page_count, 40)
d_fast.close()
s_doc.close()
s_doc2 = pymupdf.open(big)
normal_out = str(w2 / "normal.pdf")
pdfops.save_pdf(s_doc2, normal_out, None, fast=False)
s_doc2.close()
check("正式保存（fast=False）页数一致", pymupdf.open(normal_out).page_count, 40)
check("两份产物页数相同（快档只是省了整理，不是少存东西）",
      pymupdf.open(fast_out).page_count, pymupdf.open(normal_out).page_count)
print(f"        fast 档耗时 {t_fast*1000:.0f} ms（本项只验正确性，不设阈值）")
# 带打开口令时**不能**走快档（快档不加密，会把该加密的文件写成明文）
sp = plain_settings(打开密码="abc123")
s_enc = pymupdf.open(big)
enc_out = str(w2 / "enc.pdf")
pdfops.save_pdf(s_enc, enc_out, sp, fast=True)
s_enc.close()
check("设了打开密码时，即使传 fast=True 也仍然加密", pymupdf.open(enc_out).needs_pass, True)
# 保留权限时同理
s_perm = pymupdf.open(big)
perm_out = str(w2 / "perm.pdf")
pdfops.save_pdf(s_perm, perm_out, None, keep_permissions=0, fast=True)
s_perm.close()
check("要保留权限限制时也不走快档", pymupdf.open(perm_out).needs_pass, False)

# ============================================================ 4
print("\n=== 4. 「合并成一个文件输出」：不管什么打印机都出一个文件 ===")
w3 = fresh_work()
files = [make_pdf(w3 / f"样本{i}.pdf", pages=2, tag=f"样本{i}") for i in range(4)]
real_printer = printer.default_printer() or "假打印机"
print(f"        （本机默认打印机：{real_printer}）")


def run_merge(pr, out_file, merge=True):
    calls = []
    real = printer.print_pdf_batch
    printer.print_pdf_batch = lambda paths, s, pname="", output_paths=None, cancel_check=None: (
        calls.append(len(paths)) or "ok")
    try:
        s = plain_settings(输出模式="发送到打印机", 打印机=pr,
                           合并成一个文件输出=merge, 输出文件=out_file)
        r = eng_mod.Engine([FileItem(path=p) for p in files], s).run()
    finally:
        printer.print_pdf_batch = real
    return r, calls


# 4a 真实打印机（不产出 PDF 文件）
out_a = str(w3 / "合并_真实打印机.pdf")
r_a, calls_a = run_merge(real_printer, out_a, merge=True)
if printer.writes_pdf_file(real_printer):
    print("        （本机默认打印机本身就是写 PDF 的虚拟打印机，改用一个真实打印机名来验证）")
    real_printer = "TOSHIBA e-STUDIO2823AMSeries GDI"
    out_a = str(w3 / "合并_真实打印机2.pdf")
    r_a, calls_a = run_merge(real_printer, out_a, merge=True)
check(f"真实打印机「{real_printer}」也生成了一个合并文件", os.path.exists(out_a), True)
if os.path.exists(out_a):
    check("4 个文件 × 2 页 = 8 页", pymupdf.open(out_a).page_count, 8)
check("只提交 1 次打印作业（4 个文件合成一份，而不是 4 份）", calls_a, [1])
check("4 个文件都算成功", (r_a["成功数"], r_a["失败数"]), (4, 0))
check("结果里带回了合并文件路径", r_a.get("合并文件"), out_a)
# 历史里要记**用户在界面上选的**那个输出方式（4a 刚跑完，现在查才是这一单）
from app.config import load_history                                    # noqa: E402
hist = load_history()
last_a = hist[-1] if hist else {}
check("历史里写「发送到打印机（已合并为一个文件）」，不冒出用户没选过的方式",
      str(last_a.get("输出方式", "")).startswith("发送到打印机")
      and ("已合并为一个文件" in str(last_a.get("输出方式", ""))), True)

# 4b 写 PDF 的虚拟打印机：不再重复过一遍驱动
out_b = str(w3 / "合并_虚拟打印机.pdf")
r_b, calls_b = run_merge("Microsoft Print to PDF", out_b, merge=True)
check("虚拟打印机：合并文件已生成", os.path.exists(out_b), True)
check("虚拟打印机：不再重复调驱动（0 次）", calls_b, [])

# 4c 负向对照：不勾选时行为不变
out_c = str(w3 / "不合并.pdf")
r_c, calls_c = run_merge(real_printer, out_c, merge=False)
check("不勾选：不生成合并文件", os.path.exists(out_c), False)
check("不勾选：4 个文件攒成一批提交（原行为）", sum(calls_c), 4)
# 4d 负向对照的另一半：不勾选时历史里就不该出现"已合并"字样
hist2 = load_history()
last2 = hist2[-1] if hist2 else {}
check("不勾选时历史里不写「已合并为一个文件」",
      ("已合并为一个文件" in str(last2.get("输出方式", ""))), False)

# ============================================================ 5
print("\n=== 5. 首批早提交：打印机不用等满 20 个文件才开始出纸 ===")
check("首批门槛比常规门槛小", eng_mod.PRINT_BATCH_FIRST < eng_mod.PRINT_BATCH_MAX, True)
w4 = fresh_work()
many = [make_pdf(w4 / f"m{i:02d}.pdf", pages=1, tag=f"m{i}") for i in range(14)]
calls5 = []
real5 = printer.print_pdf_batch
printer.print_pdf_batch = lambda paths, s, pname="", output_paths=None, cancel_check=None: (
    calls5.append(len(paths)) or "ok")
try:
    eng_mod.Engine([FileItem(path=p) for p in many],
                   plain_settings(输出模式="发送到打印机", 打印机=real_printer)).run()
finally:
    printer.print_pdf_batch = real5
check("14 个文件：首批先交 6 个（不是干等 14 个）", calls5[0], eng_mod.PRINT_BATCH_FIRST)
check("总文件数没变", sum(calls5), 14)

# 自测把 PRINT_BATCH_MAX 改小时，首批也要跟着变小（否则这条断言会测出 6+1）
old_max = eng_mod.PRINT_BATCH_MAX
eng_mod.PRINT_BATCH_MAX = 3
try:
    calls6 = []
    printer.print_pdf_batch = lambda paths, s, pname="", output_paths=None, cancel_check=None: (
        calls6.append(len(paths)) or "ok")
    try:
        eng_mod.Engine([FileItem(path=p) for p in many[:7]],
                       plain_settings(输出模式="发送到打印机", 打印机=real_printer)).run()
    finally:
        printer.print_pdf_batch = real5
    check("把攒批上限临时改成 3 时，7 个文件分成 3+3+1", calls6, [3, 3, 1])
finally:
    eng_mod.PRINT_BATCH_MAX = old_max

# ============================================================ 6
print("\n=== 6. 提交后队列校验：超时不该拖成 6 秒 ===")
check("校验超时已收到 2 秒（小作业进队即出队时不白等）",
      eng_mod.Engine.QUEUE_VERIFY_TIMEOUT <= 2.0, True)

# ============================================================ 7
print("\n=== 7. 打印队列收尾绝不能删掉用户的源文件 ===")
w5 = fresh_work()
user_file = make_pdf(w5 / "用户的原文件.pdf", pages=2, tag="用户")
eng = eng_mod.Engine([], plain_settings(输出模式="发送到打印机", 打印机=real_printer))
eng.print_queue.append((FileItem(path=user_file), eng_mod.JobResult(file_path=user_file),
                        user_file, (), plain_settings(), real_printer, ""))
real7 = printer.print_pdf_batch
printer.print_pdf_batch = lambda *a, **k: "ok"
try:
    eng._flush_print_queue()
finally:
    printer.print_pdf_batch = real7
check("排队里是用户自己的文件时，打印完**不会**被删掉", os.path.exists(user_file), True)
# 对照：程序自己产生的中间文件还是要被回收
tmp_file = make_pdf(str(SCRATCH_DIR / "待打印_自测_应该被删.pdf"), pages=1, tag="tmp")
eng2 = eng_mod.Engine([], plain_settings(输出模式="发送到打印机", 打印机=real_printer))
eng2.print_queue.append((FileItem(path=tmp_file), eng_mod.JobResult(file_path=tmp_file),
                         tmp_file, (), plain_settings(), real_printer, ""))
printer.print_pdf_batch = lambda *a, **k: "ok"
try:
    eng2._flush_print_queue()
finally:
    printer.print_pdf_batch = real7
check("程序自己的待打印中间文件仍然会被回收", os.path.exists(tmp_file), False)

print(f"\n打印提速与合并自测结束：通过 {PASSED} 项，失败 {FAILED} 项")
sys.exit(0 if FAILED == 0 else 1)
