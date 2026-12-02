# -*- coding: utf-8 -*-
"""两级书签 + 自动目录页自测（2026-12-01）。

覆盖：
  · 目录页插在最前、条目/页码正确；
  · 书签页码按「目录页数 + 封面页数」偏移；
  · 正文页码从目录后第 1 页重新起算；
  · 「文件夹 → 文件」两级书签；同一文件夹时自动退化一级；
  · 条目多时目录自动分页；
  · 小册子模式不生成目录页（会被骑马订打散）。

退出码：0 = 通过，1 = 有断言失败。
安全约定：纯内存/临时目录，不打印、不碰用户文件。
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


def make(pages: int = 1, text: str = "x") -> pymupdf.Document:
    d = pymupdf.open()
    for _ in range(pages):
        p = d.new_page(width=595, height=842)
        p.insert_text((72, 100), text, fontname="china-s", fontsize=14)
    return d


def s(**kw) -> PrintSettings:
    st = PrintSettings()
    for k, v in kw.items():
        st.set(k, v)
    return st


NAMES = ["a.pdf", "b.pdf", "c.pdf"]

print("=== 1. 目录页：插在最前，书签页码偏移 ===")
st = s(合并时插入书签=True, 合并时生成目录页=True,
       启用页眉页脚=True, 页脚显示页码=True)
out, front = pdfops.merge_docs([make(1, "A"), make(1, "B"), make(1, "C")],
                               NAMES, st, return_front=True)
pdfops.apply_page_numbers(out, st, skip_front=front)
check("目录占 1 页", front == 1, front)
check("总页数 = 3 正文 + 1 目录", out.page_count == 4, out.page_count)
head = out[0].get_text()
check("第一页有「目 录」标题", "目" in head and "录" in head, head[:40].replace("\n", " "))
check("目录列出三个文件名", all(n in head for n in NAMES),
      [n for n in NAMES if n not in head])
toc = out.get_toc()
check("书签页码全部 +1", [r[2] for r in toc] == [2, 3, 4], toc)
flat1 = re.sub(r"\s+", "", out[1].get_text())
check("正文第 1 页的页脚是「第 1 页」", "第1页" in flat1,
      out[1].get_text()[:60].replace("\n", " "))
check("目录页本身不盖页码", "第 1 页" not in head)

print("\n=== 2. 封面 + 目录：书签页码 +2，正文页码仍从 1 起算 ===")
out2, front2 = pdfops.merge_docs([make(1, "A"), make(1, "B"), make(1, "C")],
                                 NAMES, st, front_extra=1, return_front=True)
pdfops.make_cover_page(out2, st, "资料汇编")
pdfops.apply_page_numbers(out2, st, skip_front=front2 + 1)
check("总页数 = 3 + 目录 1 + 封面 1", out2.page_count == 5, out2.page_count)
check("书签页码 = 正文页 + 2", [r[2] for r in out2.get_toc()] == [3, 4, 5],
      out2.get_toc())
check("封面不盖页码", "第 1 页" not in out2[0].get_text())
check("目录不盖页码", "第 1 页" not in out2[1].get_text())
flat2 = re.sub(r"\s+", "", out2[2].get_text())
check("正文第 1 页仍写「第 1 页」", "第1页" in flat2, flat2[:40])

print("\n=== 3. 两级书签：文件夹 → 文件 ===")
st3 = s(合并时插入书签=True, 书签按文件夹分组=True)
d3 = [make(1, "A1"), make(2, "A2"), make(1, "B1")]
n3 = ["A1.pdf", "A2.pdf", "B1.pdf"]
out3 = pdfops.merge_docs(d3, n3, st3, groups=["K0+100", "K0+100", "K0+200"])
toc3 = out3.get_toc()
check("层级是 1,2,2,1,2", [r[0] for r in toc3] == [1, 2, 2, 1, 2], toc3)
check("一级是文件夹名", toc3[0][1] == "K0+100" and toc3[3][1] == "K0+200", toc3)
# A1 1 页、A2 2 页 → B1 从第 4 页开始
check("页码正确（1/1/2/4/4）", [r[2] for r in toc3] == [1, 1, 2, 4, 4], toc3)

print("\n=== 4. 同一文件夹：自动退化一级，不出现空壳 ===")
out4 = pdfops.merge_docs([make(1, "A"), make(1, "B"), make(1, "C")],
                         NAMES, st3, groups=["K0+100", "K0+100", "K0+100"])
check("全部是一级书签", all(r[0] == 1 for r in out4.get_toc()),
      [r[0] for r in out4.get_toc()])
check("数量仍是 3 条", len(out4.get_toc()) == 3, out4.get_toc())

print("\n=== 5. 条目多时目录自动分页 ===")
many = [make(1, f"F{i}") for i in range(40)]
many_names = [f"{i:02d}.pdf" for i in range(40)]
out5, front5 = pdfops.merge_docs(many, many_names, st, return_front=True)
check("40 条目录分 2 页（每页 28 行）", front5 == 2, front5)
check("总页数 = 40 + 2", out5.page_count == 42, out5.page_count)
check("书签页码 = 正文页 + 2", out5.get_toc()[0][2] == 3, out5.get_toc()[0])
check("最后一页书签页码 = 40 + 2", out5.get_toc()[-1][2] == 42,
      out5.get_toc()[-1])

print("\n=== 6. 小册子模式：不生成目录页 ===")
st6 = s(合并时插入书签=True, 合并时生成目录页=True)
st6.set("装订成册（小册子）", True)
out6, front6 = pdfops.merge_docs([make(1, "A"), make(1, "B")],
                                 ["a.pdf", "b.pdf"], st6, return_front=True)
check("目录页数为 0", front6 == 0, front6)
check("正文没有被塞目录页", out6.page_count == 2, out6.page_count)

print("\n=== 7. 关闭开关时保持原行为 ===")
out7 = pdfops.merge_docs([make(1, "A"), make(1, "B")], ["a.pdf", "b.pdf"], s())
check("默认不生成目录页", out7.page_count == 2, out7.page_count)
check("默认一级书签", all(r[0] == 1 for r in out7.get_toc()), out7.get_toc())

print(f"\n结果：通过 {PASSED}，失败 {FAILED}")
sys.exit(1 if FAILED else 0)
