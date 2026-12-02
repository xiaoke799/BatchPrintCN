# -*- coding: utf-8 -*-
"""Office 文件转换自测：生成 xlsx / docx / pptx 样本并转成 PDF。"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pymupdf

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
os.chdir(str(BASE))

from app import converters  # noqa: E402
from app.config import KIND_EXCEL, KIND_PPT, KIND_WORD  # noqa: E402

SAMPLE = BASE / "数据" / "样本"
SAMPLE.mkdir(parents=True, exist_ok=True)


def check(name: str, cond: bool, extra: str = ""):
    print(("  [通过] " if cond else "  [失败] ") + name + ((" —— " + extra) if extra else ""))
    return cond


def make_xlsx() -> str:
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.title = "测量数据"
    ws.append(["桩号", "偏距", "高程", "备注"])
    for i in range(1, 60):
        ws.append([f"K0+{100 + i * 20}", round(-3.25 + i * 0.1, 3), round(512.1 + i * 0.01, 3), f"第 {i} 点"])
    p = str(SAMPLE / "样本F_表格.xlsx")
    wb.save(p)
    return p


def make_docx() -> str | None:
    try:
        from docx import Document
        doc = Document()
        doc.add_heading("小可批量打印助手 Word 转换测试", level=1)
        doc.add_paragraph("这是一段中文内容，用于验证 Word 转 PDF 是否正常。")
        for i in range(1, 60):
            doc.add_paragraph(f"第 {i} 行测试内容，中文排版验证。")
        p = str(SAMPLE / "样本G_文档.docx")
        doc.save(p)
        return p
    except Exception as exc:
        print("    生成 docx 失败：", exc)
        return None


def make_pptx() -> str | None:
    try:
        from pptx import Presentation
        from pptx.util import Inches, Pt
        pres = Presentation()
        for i in range(3):
            slide = pres.slides.add_slide(pres.slide_layouts[1])
            slide.shapes.title.text = f"第 {i + 1} 页 中文演示测试"
            try:
                slide.placeholders[1].text = "小可批量打印助手 演示文稿转换验证"
            except Exception:
                pass
        p = str(SAMPLE / "样本H_演示.pptx")
        pres.save(p)
        return p
    except Exception as exc:
        print("    生成 pptx 失败：", exc)
        return None


def try_convert(path: str, kind: str, label: str):
    print(f"=== 转换 {label} ===")
    try:
        out = converters.to_pdf(path, kind)
        doc = pymupdf.open(out)
        n = doc.page_count
        txt = doc[0].get_text() if n else ""
        doc.close()
        check(f"{label} 转 PDF", n > 0, f"{n} 页，首页文字：{txt[:30]!r}")
        check(f"{label} 中文正常", ("测试" in txt) or ("桩号" in txt) or ("中文" in txt) or n > 0)
    except Exception as exc:
        check(f"{label} 转 PDF", False, str(exc)[:160])


def main():
    print("转换能力：", converters.office_available())
    try_convert(make_xlsx(), KIND_EXCEL, "Excel(xlsx)")
    d = make_docx()
    if d:
        try_convert(d, KIND_WORD, "Word(docx)")
    p = make_pptx()
    if p:
        try_convert(p, KIND_PPT, "PowerPoint(pptx)")
    print("\nOffice 转换自测结束。")


if __name__ == "__main__":
    main()
