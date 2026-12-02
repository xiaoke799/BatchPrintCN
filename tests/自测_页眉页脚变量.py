# -*- coding: utf-8 -*-
"""页眉/页脚变量自测（2026-12-01）。

支持：{文件名} {日期} {时间} {页码} {总页数}
要点：
  · 变量在该有的上下文里展开，没有上下文的留空（不把 {文件名} 印到纸上）；
  · 页脚自己写了 {页码}/{总页数} 时不再自动追加「第 X 页 / 共 Y 页」；
  · 页眉在单文件排版阶段逐页盖，所以 {页码}/{文件名} 有值。

退出码：0 = 通过，1 = 有断言失败。
安全约定：纯内存，不打印、不碰用户文件。
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
os.chdir(str(BASE))

import pymupdf                                                    # noqa: E402

from app import pdfops                                            # noqa: E402
from app.models import PrintSettings                              # noqa: E402

PASSED = 0
FAILED = 0


def check(name: str, cond: bool, extra: str = ""):
    global PASSED, FAILED
    print(("  [通过] " if cond else "  [失败] ") + name
          + ((" —— " + str(extra)) if extra else ""))
    if cond:
        PASSED += 1
    else:
        FAILED += 1
    return bool(cond)


def s(**kw) -> PrintSettings:
    st = PrintSettings()
    for k, v in kw.items():
        st.set(k, v)
    return st


def flat(page) -> str:
    return re.sub(r"\s+", "", page.get_text())


def new_doc(pages: int = 1) -> pymupdf.Document:
    d = pymupdf.open()
    for _ in range(pages):
        p = d.new_page(width=595, height=842)
        p.insert_text((72, 100), "body", fontsize=12)
    return d


print("=== 1. 变量展开 ===")
check("{文件名}", pdfops._expand_vars("{文件名}", name="施工日志.xlsx") == "施工日志.xlsx")
check("{页码}/{总页数}", pdfops._expand_vars("{页码}/{总页数}", idx=3, total=9) == "3/9")
check("{日期} 是 YYYY-MM-DD",
      bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", pdfops._expand_vars("{日期}"))),
      pdfops._expand_vars("{日期}"))
check("{时间} 是 HH:MM",
      bool(re.fullmatch(r"\d{2}:\d{2}", pdfops._expand_vars("{时间}"))),
      pdfops._expand_vars("{时间}"))
check("不认识的变量原样保留", pdfops._expand_vars("{作者}") == "{作者}")
check("没有文件名上下文时留空", pdfops._expand_vars("A{文件名}B") == "AB")
check("没有页码上下文时留空", pdfops._expand_vars("第{页码}页") == "第页")
check("空文字还是空", pdfops._expand_vars("") == "")

print("\n=== 2. 页眉：文件名 / 日期 / 页码 都能展开 ===")
st = s(启用页眉页脚=True,
       页眉文字="{日期}  {文件名}  第 {页码}/{总页数} 页")
p = pymupdf.open().new_page(width=595, height=842)
pdfops._draw_header(p, st, "施工日志.xlsx", idx=2, total=5)
t = flat(p)
check("页眉里有文件名", "施工日志.xlsx" in t, t)
check("页眉里有页码", "第2/5页" in t, t)
check("页眉里有日期", bool(re.search(r"\d{4}-\d{2}-\d{2}", t)), t)

print("\n=== 3. 页脚：自己写了页码就不再自动追加 ===")
st3 = s(启用页眉页脚=True, 页脚文字="第 {页码} 页 / 共 {总页数} 页",
        页脚显示页码=True)
d3 = new_doc(3)
pdfops.apply_page_numbers(d3, st3)
t3 = flat(d3[0])
check("只出现一组「第」", t3.count("第") == 1, t3)
check("页码是 第 1 页 / 共 3 页", "第1页/共3页" in t3, t3)

print("\n=== 4. 页脚：自定义文字 + 自动页码 ===")
st4 = s(启用页眉页脚=True, 页脚文字="内部资料", 页脚显示页码=True)
d4 = new_doc(3)
pdfops.apply_page_numbers(d4, st4)
t4 = flat(d4[0])
check("自定义文字在", "内部资料" in t4, t4)
check("自动追加了页码", "第1页/共3页" in t4, t4)

print("\n=== 5. 页脚也能用 {文件名}（单文件输出时）===")
st5 = s(启用页眉页脚=True, 页脚文字="{文件名}", 页脚显示页码=False)
d5 = new_doc(1)
pdfops.apply_page_numbers(d5, st5, name="报告.docx")
t5 = flat(d5[0])
check("页脚里有文件名", "报告.docx" in t5, t5)

print("\n=== 6. 关闭开关时一个字都不加 ===")
st6 = s(启用页眉页脚=False, 页脚文字="{文件名}", 页脚显示页码=True)
d6 = new_doc(1)
pdfops.apply_page_numbers(d6, st6, name="不该出现.docx")
check("关闭后页面没有额外文字", flat(d6[0]) == "body", flat(d6[0]))

print(f"\n结果：通过 {PASSED}，失败 {FAILED}")
sys.exit(1 if FAILED else 0)
