# -*- coding: utf-8 -*-
"""验证「文件里设好的纸张大小能否被正确识别并沿用」。

分别给 Word / PowerPoint / Excel / PDF 各自设一种纸张，检查：
1) 转成 PDF 后页面尺寸是否等于原设置；
2) 再走一遍排版（纸张=跟随原文件）后尺寸是否被改动；
3) 列表里显示的「页面尺寸」是否正确。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pymupdf

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
os.chdir(str(BASE))

from app import converters, pdfops  # noqa: E402
from app.config import KIND_EXCEL, KIND_PDF, KIND_PPT, KIND_WORD, MM_TO_PT  # noqa: E402
from app.models import PrintSettings  # noqa: E402

SAMPLE = BASE / "数据" / "样本"
SAMPLE.mkdir(parents=True, exist_ok=True)

CASES: list[tuple[str, str, object, float, float]] = []   # (说明, 路径, kind, 期望宽mm, 期望高mm)


def make_word_a3() -> str:
    from docx import Document
    from docx.shared import Mm
    doc = Document()
    sec = doc.sections[0]
    sec.page_width, sec.page_height = Mm(297), Mm(420)      # A3 纵向
    doc.add_heading("A3 纸张识别测试", level=1)
    doc.add_paragraph("这份 Word 被设成 A3 纵向，转换后应当仍是 297×420 毫米。")
    p = str(SAMPLE / "样本L_Word_A3.docx")
    doc.save(p)
    return p


def make_word_custom() -> str:
    from docx import Document
    from docx.shared import Mm
    doc = Document()
    sec = doc.sections[0]
    sec.page_width, sec.page_height = Mm(200), Mm(260)      # 自定义纸张
    doc.add_paragraph("自定义纸张 200×260 毫米，转换后应当保持。")
    p = str(SAMPLE / "样本M_Word_自定义纸.docx")
    doc.save(p)
    return p


def make_ppt_169() -> str:
    from pptx import Presentation
    from pptx.util import Inches
    pres = Presentation()
    pres.slide_width, pres.slide_height = Inches(13.333), Inches(7.5)   # 16:9
    s = pres.slides.add_slide(pres.slide_layouts[6])
    s.shapes.add_textbox(Inches(1), Inches(2), Inches(6), Inches(1)).text_frame.text = "16:9 宽屏测试"
    p = str(SAMPLE / "样本N_PPT_16比9.pptx")
    pres.save(p)
    return p


def make_excel_a5() -> str:
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.append(["桩号", "高程", "备注"])
    for i in range(1, 15):
        ws.append([f"K0+{100 + i * 20}", round(512.1 + i * 0.02, 3), "合格"])
    ws.page_setup.paperSize = 11        # 11 = A5
    ws.page_setup.orientation = "portrait"
    p = str(SAMPLE / "样本O_Excel_A5.xlsx")
    wb.save(p)
    return p


def make_pdf_letter() -> str:
    d = pymupdf.open()
    p = d.new_page(width=612, height=792)   # Letter 8.5x11 英寸
    p.insert_text((72, 100), "Letter 纸张测试", fontname="china-s", fontsize=16)
    path = str(SAMPLE / "样本P_PDF_Letter.pdf")
    d.save(path)
    d.close()
    return path


def make_pdf_mixed() -> str:
    """一份文档里既有纵向页也有横向页。"""
    d = pymupdf.open()
    p1 = d.new_page(width=595, height=842)      # A4 纵向
    p1.insert_text((72, 100), "第一页 纵向", fontname="china-s", fontsize=18)
    p2 = d.new_page(width=842, height=595)      # A4 横向
    p2.insert_text((72, 100), "第二页 横向", fontname="china-s", fontsize=18)
    path = str(SAMPLE / "样本Q_PDF_混合方向.pdf")
    d.save(path)
    d.close()
    return path


def size_mm(page) -> tuple[float, float]:
    return round(page.rect.width / MM_TO_PT, 1), round(page.rect.height / MM_TO_PT, 1)


def run_case(desc: str, path: str, kind, exp_w: float, exp_h: float) -> bool:
    s = PrintSettings()
    s.set("纸张", "跟随原文件")
    s.set("方向方式", "同文档（按每页方向）")
    print(f"\n--- {desc}（期望 {exp_w:.0f}×{exp_h:.0f} 毫米）---")
    try:
        pdf = converters.to_pdf(path, kind, s)
        d = pymupdf.open(pdf)
        w, h = size_mm(d[0])
        print(f"    转换后：{w}×{h} 毫米，{d.page_count} 页")
        ok1 = abs(w - exp_w) <= 4 and abs(h - exp_h) <= 4
        print(f"    [{'通过' if ok1 else '失败'}] 纸张被正确识别")

        laid = pdfops.layout_pdf(pdf, s, display_name=Path(path).name)
        w2, h2 = size_mm(laid[0])
        ok2 = abs(w2 - w) <= 1.5 and abs(h2 - h) <= 1.5
        print(f"    排版后：{w2}×{h2} 毫米 —— [{'通过' if ok2 else '失败'}] 未被程序改动")
        print(f"    列表显示：{w:.0f}×{h:.0f}毫米{'（横）' if w > h else ''}")
        laid.close()
        d.close()
        return ok1 and ok2
    except Exception as exc:
        print(f"    [失败] {exc}")
        return False


def main():
    print("========== 各类型文件的纸张识别验证 ==========")
    results = []
    results.append(run_case("Word 设为 A3 纵向", make_word_a3(), KIND_WORD, 297, 420))
    results.append(run_case("Word 设为自定义 200×260", make_word_custom(), KIND_WORD, 200, 260))
    results.append(run_case("PPT 设为 16:9 宽屏", make_ppt_169(), KIND_PPT, 338.7, 190.5))
    results.append(run_case("Excel 设为 A5 纵向", make_excel_a5(), KIND_EXCEL, 148, 210))
    results.append(run_case("PDF 为 Letter", make_pdf_letter(), KIND_PDF, 215.9, 279.4))
    results.append(run_case("PDF 混合方向（首纵）", make_pdf_mixed(), KIND_PDF, 210, 297))

    # 混合方向文档：两页尺寸必须各自保持
    print("\n--- 混合方向文档逐页检查 ---")
    s = PrintSettings()
    s.set("纸张", "跟随原文件")
    mixed = str(SAMPLE / "样本Q_PDF_混合方向.pdf")
    laid = pdfops.layout_pdf(mixed, s, display_name="混合")
    sizes = [size_mm(laid[i]) for i in range(laid.page_count)]
    print("    各页尺寸：", sizes)
    ok_mixed = (len(sizes) == 2
                and abs(sizes[0][0] - 210) <= 1 and abs(sizes[0][1] - 297) <= 1
                and abs(sizes[1][0] - 297) <= 1 and abs(sizes[1][1] - 210) <= 1)
    print(f"    [{'通过' if ok_mixed else '失败'}] 第 1 页纵向、第 2 页横向，各自保持")
    laid.close()
    results.append(ok_mixed)

    passed = sum(1 for r in results if r)
    print(f"\n结果：{passed}/{len(results)} 项通过")
    if passed < len(results):
        print("有项目失败，需要修复纸张识别逻辑。")


if __name__ == "__main__":
    main()
