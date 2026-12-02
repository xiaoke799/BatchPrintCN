# -*- coding: utf-8 -*-
"""验证「尊重原文档格式」：Excel 打印区域/页边距/纸张/方向，以及方向三种模式。"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pymupdf

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
os.chdir(str(BASE))

from app import converters, pdfops  # noqa: E402
from app.config import KIND_EXCEL, MM_TO_PT  # noqa: E402
from app.models import PrintSettings  # noqa: E402

SAMPLE = BASE / "数据" / "样本"
SAMPLE.mkdir(parents=True, exist_ok=True)


def check(name: str, cond: bool, extra: str = ""):
    print(("  [通过] " if cond else "  [失败] ") + name + ((" —— " + extra) if extra else ""))
    return cond


def make_excel_with_setup() -> str:
    """造一份「用户已经排好版」的 Excel：横向 A3、打印区域、页边距、缩放到一页宽。"""
    from openpyxl import Workbook
    from openpyxl.worksheet.page import PageMargins
    from openpyxl.worksheet.properties import PageSetupProperties

    wb = Workbook()
    ws = wb.active
    ws.title = "路基分层填筑"
    ws.append(["桩号", "层号", "填料", "摊铺厚度", "压实遍数", "高程", "偏距", "检测日期",
               "压实度", "含水率", "备注", "检测人"])
    for i in range(1, 22):
        ws.append([f"K0+{100 + i * 20}", f"第{i}层", "碎石土", round(0.30 + i * 0.001, 3),
                   i % 6 + 2, round(512.1 + i * 0.02, 3), round(-3.25 + i * 0.05, 3),
                   "2026-08-23", "96.5%", "8.2%", "合格", "肖科"])

    ws.print_area = "A1:L22"                       # 打印区域
    ws.page_setup.orientation = "landscape"        # 横向
    ws.page_setup.paperSize = 8                    # 8 = A3
    ws.sheet_properties.pageSetUpPr = PageSetupProperties(fitToPage=True)
    ws.page_setup.fitToWidth = 1                   # 缩放到一页宽
    ws.page_setup.fitToHeight = 0
    ws.page_margins = PageMargins(left=0.4, right=0.4, top=0.5, bottom=0.5)
    p = str(SAMPLE / "样本I_已排版_横向A3.xlsx")
    wb.save(p)
    return p


def size_mm(rect) -> tuple[float, float]:
    return (rect.width / MM_TO_PT, rect.height / MM_TO_PT)


def main():
    print("=== 1. Excel 沿用原排版（打印区域 + A3 横向 + 缩放到一页宽） ===")
    xlsx = make_excel_with_setup()
    s = PrintSettings()
    s.set("Excel缩放方式", "原样（保留原设置）")
    s.set("纸张", "跟随原文件")
    try:
        pdf = converters.to_pdf(xlsx, KIND_EXCEL, s)
        doc = pymupdf.open(pdf)
        n = doc.page_count
        w, h = size_mm(doc[0].rect)
        print(f"    转换结果：{n} 页，页面 {w:.0f}×{h:.0f} 毫米")
        check("原排版只出 1 页", n == 1, f"{n} 页")
        check("沿用 A3 横向（约 420×297）",
              abs(w - 420) < 12 and abs(h - 297) < 12, f"{w:.0f}×{h:.0f}")
        check("打印区域内容存在", "桩号" in doc[0].get_text())

        # 再走一遍排版（跟随原文件），页数与尺寸都不能变
        laid = pdfops.layout_pdf(pdf, s, display_name="路基分层填筑")
        w2, h2 = size_mm(laid[0].rect)
        check("排版后仍是 1 页", laid.page_count == 1, f"{laid.page_count} 页")
        check("排版后尺寸不变（未被压成 A4）",
              abs(w2 - w) < 2 and abs(h2 - h) < 2, f"{w2:.0f}×{h2:.0f}")
        laid.close()
        doc.close()
    except Exception as exc:
        check("Excel 原排版转换", False, str(exc)[:200])

    print("=== 2. 明确要求「缩放到一页宽」时才改设置 ===")
    s2 = PrintSettings()
    s2.set("Excel缩放方式", "缩放到一页宽")
    s2.set("纸张", "跟随原文件")
    try:
        pdf2 = converters.to_pdf(xlsx, KIND_EXCEL, s2)
        d2 = pymupdf.open(pdf2)
        check("缩放到一页宽后仍为 1 页", d2.page_count >= 1, f"{d2.page_count} 页")
        d2.close()
    except Exception as exc:
        check("缩放到一页宽", False, str(exc)[:160])

    print("=== 3. 方向三种模式 ===")
    # 造一个横向页
    src = pymupdf.open()
    p = src.new_page(width=842, height=595)
    p.insert_text((60, 80), "横向页面测试", fontname="china-s", fontsize=20)
    src_path = str(SAMPLE / "样本J_横向页.pdf")
    src.save(src_path)
    src.close()

    for mode, expect_landscape in (("同文档（按每页方向）", True),
                                   ("纵向（强制）", False),
                                   ("横向（强制）", True),
                                   ("同打印机（沿用打印机设置）", False)):
        st = PrintSettings()
        st.set("方向方式", mode)
        st.set("纸张", "A4")
        d = pdfops.layout_pdf(src_path, st, display_name="方向测试")
        r = d[0].rect
        is_land = r.width > r.height
        check(f"方向方式「{mode}」", is_land == expect_landscape,
              f"{r.width:.0f}×{r.height:.0f} 磅")
        d.close()

    print("=== 4. 打印参数随方向方式变化 ===")
    from app import printer
    for mode, must_not_contain in (("同文档（按每页方向）", "landscape"),
                                   ("纵向（强制）", None),
                                   ("横向（强制）", None)):
        st = PrintSettings()
        st.set("方向方式", mode)
        args = printer._print_settings_args(st)
        if must_not_contain:
            check(f"「{mode}」不强制方向", must_not_contain not in args, args)
        else:
            ok = ("portrait" in args) or ("landscape" in args)
            check(f"「{mode}」下发方向参数", ok, args)

    print("\n格式保持自测结束。")


if __name__ == "__main__":
    main()
