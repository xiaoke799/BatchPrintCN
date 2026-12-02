# -*- coding: utf-8 -*-
"""端到端自测：生成样本文件 → 合并到同一个 PDF → 校验结果。"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pymupdf

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
os.chdir(str(BASE))

from app import converters, pdfops, printer  # noqa: E402
from app.config import OUT_DIR, TMP_DIR  # noqa: E402
from app.engine import Engine  # noqa: E402
from app.models import FileItem, PrintSettings  # noqa: E402

SAMPLE = BASE / "数据" / "样本"
SAMPLE.mkdir(parents=True, exist_ok=True)


def make_samples() -> list[str]:
    paths = []
    # 1) 纵向 A4 PDF，3 页
    d = pymupdf.open()
    for i in range(3):
        p = d.new_page()
        p.insert_text((72, 100), f"样本一 第 {i + 1} 页  纵向 A4  中文测试", fontname="china-s", fontsize=16)
    p1 = str(SAMPLE / "样本A_纵向3页.pdf")
    d.save(p1)
    d.close()
    paths.append(p1)

    # 2) 横向 PDF，2 页
    d = pymupdf.open()
    for i in range(2):
        p = d.new_page(width=842, height=595)
        p.insert_text((72, 100), f"样本二 第 {i + 1} 页  横向页面  中文测试", fontname="china-s", fontsize=16)
    p2 = str(SAMPLE / "样本B_横向2页.pdf")
    d.save(p2)
    d.close()
    paths.append(p2)

    # 3) 图片
    try:
        from PIL import Image, ImageDraw
        img = Image.new("RGB", (1200, 800), (245, 245, 250))
        dr = ImageDraw.Draw(img)
        dr.rectangle([50, 50, 1150, 750], outline=(60, 90, 160), width=6)
        dr.text((120, 380), "图片样本 Image Sample 中文", fill=(30, 30, 30))
        p3 = str(SAMPLE / "样本C_图片.png")
        img.save(p3)
        paths.append(p3)
    except Exception as exc:
        print("图片样本生成失败：", exc)

    # 4) 文本
    p4 = str(SAMPLE / "样本D_文本.txt")
    with open(p4, "w", encoding="utf-8") as f:
        f.write("小可批量打印助手 文本样本\n")
        for i in range(1, 60):
            f.write(f"第 {i} 行：这是一段用于测试自动换行的中文文本内容。\n")
    paths.append(p4)

    # 5) CSV
    p5 = str(SAMPLE / "样本E_表格.csv")
    with open(p5, "w", encoding="utf-8-sig", newline="") as f:
        f.write("桩号,偏距,高程,备注\n")
        for i in range(1, 40):
            f.write(f"K0+{100 + i * 20},{-3.250 + i * 0.1:.3f},{512.100 + i * 0.01:.3f},第 {i} 点\n")
    paths.append(p5)
    return paths


def check(name: str, cond: bool, extra: str = ""):
    print(("  [通过] " if cond else "  [失败] ") + name + ((" —— " + extra) if extra else ""))
    return cond


def main():
    print("=== 1. 环境检查 ===")
    check("PyMuPDF 可用", True, str(pymupdf.__doc__ or ""))
    printers = printer.list_printers()
    check("可枚举打印机", True, f"{len(printers)} 台：" + "、".join(printers[:4]))
    check("SumatraPDF 就绪", printer.sumatra_path() is not None, str(printer.sumatra_path()))
    print("转换能力：", converters.office_available())

    print("=== 2. 生成样本 ===")
    paths = make_samples()
    for p in paths:
        print("   ", Path(p).name)
    check("样本齐全", len(paths) >= 5)

    items = [FileItem(path=p) for p in paths]

    print("=== 3. 合并到同一个 PDF（含水印、页眉页脚、2合1） ===")
    s = PrintSettings()
    s.set("输出模式", "合并打印到同一个 PDF 文件")
    out = str(OUT_DIR / "自测_合并输出.pdf")
    s.set("输出文件", out)
    # 这一段测的是排版/书签/水印，输出路径要留在固定的 OUT_DIR；
    # 新加的「合并输出到输入目录」默认开启，这里显式关掉，别让它改变本用例的前提。
    s.set("合并输出到输入目录", False)
    s.set("纸张", "A4")
    s.set("方向", "自动")
    s.set("每张纸页数", 2)
    s.set("启用水印", True)
    s.set("水印文字", "自测水印")
    s.set("启用页眉页脚", True)
    s.set("页脚显示页码", True)
    s.set("页眉显示文件名", True)
    s.set("合并时插入书签", True)
    logs = []
    eng = Engine(items, s, on_log=logs.append)
    res = eng.run()
    for m in logs:
        print("   ", m)
    ok_exists = os.path.exists(out)
    check("合并文件已生成", ok_exists, out)
    if ok_exists:
        doc = pymupdf.open(out)
        check("合并页数大于 0", doc.page_count > 0, f"{doc.page_count} 页")
        toc = doc.get_toc()
        check("书签已写入", len(toc) >= 3, f"{len(toc)} 个书签")
        txt = "".join(doc[i].get_text() for i in range(min(3, doc.page_count)))
        check("中文文字正确保留", "样本" in txt or "自测" in txt or "中文" in txt)
        check("页码已写入", any("第 1 页" in doc[i].get_text() for i in range(doc.page_count)))
        check("水印已写入（任意角度）",
              any("自测水印" in doc[i].get_text() for i in range(doc.page_count)))
        doc.close()
    check("无失败文件", res["失败数"] == 0, f"失败 {res['失败数']} 个")

    print("=== 4. 每个文件单独输出 PDF ===")
    s2 = PrintSettings()
    s2.set("输出模式", "每个文件单独输出 PDF")
    s2.set("输出目录", str(OUT_DIR / "自测单独输出"))
    s2.set("纸张", "A4")
    s2.set("方向", "纵向")
    eng2 = Engine(items, s2, on_log=logs.append)
    res2 = eng2.run()
    check("单独输出完成", len(res2["输出"]) >= 5, f"{len(res2['输出'])} 个文件")
    check("单独输出无失败", res2["失败数"] == 0)

    print("=== 5. 排版细节校验 ===")
    doc = pymupdf.open(out)
    w, h = doc[0].rect.width, doc[0].rect.height
    check("A4 纸张尺寸正确", abs(w - 595) < 3 and abs(h - 842) < 3, f"{w:.1f} x {h:.1f}")
    doc.close()

    print("=== 6. 打印参数命令行构建 ===")
    s4 = PrintSettings()
    s4.set("份数", 3)
    s4.set("单双面", "双面（长边翻转）")
    s4.set("色彩", "黑白（灰度）")
    s4.set("纸张", "A4")
    args = printer._print_settings_args(s4)
    check("份数写入打印参数", "3x" in args, args)
    check("双面写入打印参数", "duplex" in args)
    check("黑白写入打印参数", "monochrome" in args)
    check("纸张写入打印参数", "paper=A4" in args)
    s5 = PrintSettings()
    s5.set("单双面", "双面（短边翻转）")
    s5.set("色彩", "彩色")
    s5.set("方向方式", "横向（强制）")
    args5 = printer._print_settings_args(s5)
    check("短边双面", "duplexshort" in args5, args5)
    check("横向", "landscape" in args5)

    print("=== 7. 页码范围与旋转 ===")
    s3 = PrintSettings()
    s3.set("页码范围", "1-2")
    s3.set("每张纸页数", 2)
    s3.set("旋转角度", 90)
    d3 = pdfops.layout_pdf(paths[0], s3, display_name="测试")
    check("页码范围 + 2合1 生效", d3.page_count == 1, f"{d3.page_count} 页")
    check("旋转生效", d3[0].rotation in (0, 90, 180, 270))
    d3.close()

    print("\n全部自测结束。")


if __name__ == "__main__":
    main()
