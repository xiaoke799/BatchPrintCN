# -*- coding: utf-8 -*-
"""速度基准：把各环节耗时量出来，优化前后跑同一份脚本对比。

用法：
    python tests/基准_速度.py          # 全部
    python tests/基准_速度.py 启动      # 只跑某一组
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pymupdf

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
os.chdir(str(BASE))

SAMPLE = BASE / "数据" / "样本"
BENCH = BASE / "数据" / "临时" / "基准"
ROW: list[tuple[str, float, str]] = []


def t(label: str, fn, repeat: int = 1, note: str = ""):
    """跑一次（或 repeat 次取平均），记录耗时。"""
    fn()                      # 预热（首次有 import / 缓存开销，不计入）
    best = None
    for _ in range(repeat):
        t0 = time.perf_counter()
        fn()
        dt = time.perf_counter() - t0
        best = dt if best is None else min(best, dt)
    ROW.append((label, best, note))
    print(f"  {label:38s} {best * 1000:8.1f} ms   {note}")
    return best


def section(name: str):
    print(f"\n=== {name} ===")


# ---------------------------------------------------------------- 造样本
def make_samples():
    BENCH.mkdir(parents=True, exist_ok=True)
    big = BENCH / "基准_100页.pdf"
    if not big.exists():
        d = pymupdf.open()
        for i in range(100):
            p = d.new_page(width=595, height=842)
            p.insert_text((72, 100), f"第 {i + 1} 页 基准测试 DDDDD", fontname="china-s", fontsize=20)
            p.draw_rect(pymupdf.Rect(60, 140, 520, 700), width=1)
        d.save(str(big))
        d.close()

    txt = BENCH / "基准_2000行.txt"
    if not txt.exists():
        txt.write_text("\n".join(f"第 {i} 行：这是一段用于基准测试的中文文本内容 abcdefg 0123456789"
                                 for i in range(2000)), encoding="utf-8")

    png = BENCH / "基准_大图.png"
    if not png.exists():
        from PIL import Image
        img = Image.new("RGB", (2400, 1600), (240, 245, 255))
        for x in range(0, 2400, 40):
            for y in range(0, 1600, 40):
                img.putpixel((x, y), (30, 90, 200))
        img.save(png)
    return str(big), str(txt), str(png)


# ---------------------------------------------------------------- 各组
def group_startup():
    section("1. 启动")
    # 建窗/销毁放在子进程里做：既避免 Tk 反复建销毁产生的噪音，也更接近真实启动
    child = r'''
import sys, time, os
sys.path.insert(0, r"%s")
os.chdir(r"%s")
from main import _set_dpi_aware; _set_dpi_aware()
t0 = time.perf_counter()
import tkinter as tk
from app.ui_main import MainWindow
t_imp = time.perf_counter()
root = tk.Tk()
root.geometry("1280x820+0+0")
app = MainWindow(root)
for _ in range(8):
    root.update()
t_build = time.perf_counter()
print("IMPORT %%.1f" %% ((t_imp - t0) * 1000))
print("BUILD %%.1f" %% ((t_build - t_imp) * 1000))
root.destroy()
''' % (str(BASE), str(BASE))
    child_file = BENCH / "_启动计时.py"
    BENCH.mkdir(parents=True, exist_ok=True)
    child_file.write_text(child, encoding="utf-8")

    subprocess.run([sys.executable, str(child_file)], capture_output=True, cwd=str(BASE))  # 预热
    best_imp = best_build = best_total = None
    for _ in range(3):
        t0 = time.perf_counter()
        r = subprocess.run([sys.executable, str(child_file)], capture_output=True, cwd=str(BASE))
        total = time.perf_counter() - t0
        out = r.stdout.decode("utf-8", "ignore")
        imp = float(out.split("IMPORT")[1].split()[0]) if "IMPORT" in out else 0
        bld = float(out.split("BUILD")[1].split()[0]) if "BUILD" in out else 0
        best_imp = imp if best_imp is None else min(best_imp, imp)
        best_build = bld if best_build is None else min(best_build, bld)
        best_total = total if best_total is None else min(best_total, total)

    print(f"  {'解释器 + import 全部依赖':38s} {best_imp:8.1f} ms")
    print(f"  {'建窗 + 首屏（MainWindow 构造）':38s} {best_build:8.1f} ms")
    print(f"  {'合计（冷启动到首屏可用）':38s} {best_imp + best_build:8.1f} ms"
          f"   [整进程 {best_total * 1000:.0f} ms]")
    ROW.append(("启动：import 依赖", best_imp / 1000, ""))
    ROW.append(("启动：建窗+首屏", best_build / 1000, ""))
    ROW.append(("启动：合计", (best_imp + best_build) / 1000, ""))


def group_probe():
    section("2. 能力探测 / 打印机枚举")
    from app import converters, printer
    t("office_available()（探测 Office/WPS）", converters.office_available, repeat=2)
    t("list_printers()", printer.list_printers, repeat=3)
    dp = printer.default_printer()
    t("list_paper_sources(默认打印机)", lambda: printer.list_paper_sources(dp), repeat=3,
      note=f"打印机={dp[:18]}")


def group_convert():
    section("3. 转换（→PDF）")
    from app import converters
    from app.config import KIND_EXCEL, KIND_IMAGE, KIND_PDF, KIND_TEXT, KIND_WORD
    big, txt, png = make_samples()
    s = None
    from app.models import PrintSettings
    s = PrintSettings()

    t("PDF 直通（100 页）", lambda: converters.to_pdf(big, KIND_PDF, s), repeat=3)
    t("图片 →PDF（2400×1600）", lambda: converters.to_pdf(png, KIND_IMAGE, s), repeat=3)
    t("文本 →PDF（2000 行）", lambda: converters.to_pdf(txt, KIND_TEXT, s), repeat=3)

    xlsx = SAMPLE / "样本F_表格.xlsx"
    if xlsx.exists():
        wins = []
        for i in range(3):
            t0 = time.perf_counter()
            converters.to_pdf(str(xlsx), KIND_EXCEL, s)
            wins.append(time.perf_counter() - t0)
        print(f"  {'Excel→PDF 连做 3 次（每次单独起 Office）':38s} "
              f"{wins[0] * 1000:8.0f} / {wins[1] * 1000:.0f} / {wins[2] * 1000:.0f} ms")
        ROW.append(("Excel→PDF 第1次", wins[0], "含起 Office 进程"))
        ROW.append(("Excel→PDF 第2次", wins[1], "含起 Office 进程"))
        ROW.append(("Excel→PDF 第3次", wins[2], "含起 Office 进程"))

    docx = SAMPLE / "样本G_文档.docx"
    if docx.exists():
        t("Word→PDF", lambda: converters.to_pdf(str(docx), KIND_WORD, s))


def group_layout():
    section("4. 排版（layout_pdf）")
    from app import pdfops, utils
    from app.models import PrintSettings
    big, _, _ = make_samples()
    kind = utils.file_kind(big)

    s1 = PrintSettings()
    s1.set("纸张", "跟随原文件")
    t("100 页 · 跟随原文件（默认）", lambda: pdfops.layout_pdf(big, s1, display_name="基准").close(),
      repeat=3)

    s2 = PrintSettings()
    s2.set("纸张", "A4")
    s2.set("缩放方式", "适应纸张")
    t("100 页 · A4 适应纸张", lambda: pdfops.layout_pdf(big, s2, display_name="基准").close(),
      repeat=3)

    s3 = PrintSettings()
    s3.set("纸张", "A4")
    s3.set("每张纸页数", 4)
    t("100 页 · 4 合 1", lambda: pdfops.layout_pdf(big, s3, display_name="基准").close(), repeat=3)

    s4 = PrintSettings()
    s4.set("纸张", "A4")
    s4.set("色彩", "黑白（灰度）")
    s4.set("页码范围", "1-20")
    t("20 页 · 黑白灰度渲染", lambda: pdfops.layout_pdf(big, s4, display_name="基准").close(),
      repeat=2, note="逐页栅格化，天生慢")


def group_merge():
    section("5. 合并与保存")
    from app import pdfops
    from app.models import PrintSettings
    big, _, _ = make_samples()
    s = PrintSettings()
    s.set("纸张", "跟随原文件")

    docs = [pdfops.layout_pdf(big, s, display_name=f"文档{i}") for i in range(3)]

    def merge():
        out = pdfops.merge_docs(docs, ["a", "b", "c"], s)
        n = out.page_count
        out.close()
        return n

    t("合并 3×100 页（含书签）", merge, repeat=3)

    out_file = str(BENCH / "基准_合并输出.pdf")
    doc = pdfops.merge_docs(docs, ["a", "b", "c"], s)

    def save():
        pdfops.save_pdf(doc, out_file, s)

    t("保存 300 页 PDF 到磁盘", save, repeat=3,
      note=f"{os.path.getsize(out_file) / 1024 / 1024:.1f} MB" if os.path.exists(out_file) else "")
    doc.close()
    for d in docs:
        d.close()


def group_print():
    section("6. 打印链路（不真打，只量开销）")
    from app import printer
    from app.models import PrintSettings
    dp = printer.default_printer()
    s = PrintSettings()
    s.set("打印机", dp)
    s.set("纸张", "A4")

    t("pick_paper_source（查纸盒）", lambda: printer.pick_paper_source(s, dp), repeat=5)
    t("set_temp + restore 打印机设置",
      lambda: printer.restore_printer_settings(dp, printer.set_temp_printer_settings(dp, bin_id=None)),
      repeat=3, note="无操作时为空跑")

    exe = printer.sumatra_path()
    if not exe:
        print("  没找到 SumatraPDF，跳过进程开销测量")
        return
    pdf = str(BENCH / "基准_1页小文件.pdf")
    d = pymupdf.open()
    d.new_page()
    d.save(pdf)
    d.close()

    # 用一个不存在的打印机名，让它快速失败退出——只量"起一个 Sumatra 进程"的固定开销
    def one_spawn():
        subprocess.run([exe, "-silent", "-print-to", "不存在的打印机_基准", pdf],
                       capture_output=True, timeout=60)

    t("SumatraPDF 起进程（打印 1 个文件的固定开销）", one_spawn, repeat=3)

    def five_files_one_spawn():
        subprocess.run([exe, "-silent", "-print-to", "不存在的打印机_基准",
                        pdf, pdf, pdf, pdf, pdf], capture_output=True, timeout=60)

    t("SumatraPDF 起一次进程 + 传 5 个文件", five_files_one_spawn, repeat=3)


def main():
    only = sys.argv[1] if len(sys.argv) > 1 else ""
    groups = [("启动", group_startup), ("探测", group_probe), ("转换", group_convert),
              ("排版", group_layout), ("合并", group_merge), ("打印", group_print)]
    for name, fn in groups:
        if only and only not in name:
            continue
        try:
            fn()
        except Exception as exc:  # noqa: BLE001
            print(f"  !! {name} 组出错：{exc!r}")

    print("\n===== 汇总（毫秒，越小越好）=====")
    for label, sec, note in sorted(ROW, key=lambda r: -r[1]):
        print(f"{sec * 1000:9.1f}  {label}" + (f"   [{note}]" if note else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
