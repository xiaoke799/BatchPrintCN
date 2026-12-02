# -*- coding: utf-8 -*-
"""「每个文件夹合并成一个 PDF」自测：分组 / 命名 / 页数 / 书签 / 冲突。

退出码：0 = 通过，1 = 有断言失败。
安全约定：只在临时目录里转换与输出，不打印、不碰用户的文件夹。
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
os.chdir(str(BASE))

_TMP = tempfile.mkdtemp(prefix="bp_folder_merge_")
os.environ["BP_DATA_DIR"] = str(Path(_TMP) / "data")

import pymupdf                                                    # noqa: E402

from app import engine                                            # noqa: E402
from app.models import FileItem, PrintSettings                    # noqa: E402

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


def make_pdf(path: Path, pages: int = 1, tag: str = "x") -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    d = pymupdf.open()
    for i in range(pages):
        p = d.new_page(width=595, height=842)
        p.insert_text((72, 100), f"{tag} 第{i+1}页", fontname="china-s", fontsize=14)
    d.save(str(path))
    d.close()
    return str(path)


def settings(**kw) -> PrintSettings:
    s = PrintSettings()
    for k, v in kw.items():
        s.set(k, v)
    return s


def pages(path: Path) -> int:
    d = pymupdf.open(str(path))
    n = d.page_count
    d.close()
    return n


IN = Path(_TMP) / "in"
a1 = make_pdf(IN / "A" / "K0+100" / "a1.pdf", 2, "a1")
a2 = make_pdf(IN / "A" / "K0+100" / "a2.pdf", 3, "a2")
b1 = make_pdf(IN / "B" / "K0+200" / "b1.pdf", 1, "b1")
top = make_pdf(IN / "top.pdf", 1, "top")
items = [FileItem(path=p) for p in (a1, a2, b1, top)]

print("=== 1. 每个文件夹一个 PDF，落回各自文件夹 ===")
fallback = Path(_TMP) / "指定输出"
s = settings(**{
    "输出模式": "每个文件夹合并成一个 PDF",
    "输出文件": str(Path(_TMP) / "不该用到.pdf"),
    "合并输出到输入目录": True,
    "输出目录": str(fallback),
})
r = engine.Engine(items, s).run()
outs = [Path(p) for p in (r.get("输出") or [])]
check("输出 3 个文件（3 个文件夹）", len(outs) == 3, str(outs))
want_a = IN / "A" / "K0+100" / "K0+100.pdf"
want_b = IN / "B" / "K0+200" / "K0+200.pdf"
check("K0+100 合并在自己文件夹里", want_a.is_file(), str(want_a))
check("K0+200 合并在自己文件夹里", want_b.is_file(), str(want_b))
check("顶层文件合并在顶层文件夹", (IN / (IN.name + ".pdf")).is_file())
check("指向的输出路径都真实存在", all(p.is_file() for p in outs), str(outs))
if want_a.is_file():
    n_a = pages(want_a)
    check("K0+100：2+3=5 页", n_a == 5, str(n_a))
    d = pymupdf.open(str(want_a))
    toc = d.get_toc()
    d.close()
    check("书签是本组的两个文件（不是全部 4 个）", len(toc) == 2, str(toc))
    check("书签标题是文件名", all("a1.pdf" in t[1] or "a2.pdf" in t[1] for t in toc))
if want_b.is_file():
    n_b = pages(want_b)
    check("K0+200：1 页", n_b == 1, str(n_b))
check("没有往「输出目录」里写东西", not fallback.exists()
      or not any(fallback.iterdir()))

print("\n=== 2. 关掉「合并输出到输入目录」→ 统一放到输出目录 ===")
fallback2 = Path(_TMP) / "统一输出"
s2 = settings(**{
    "输出模式": "每个文件夹合并成一个 PDF",
    "合并输出到输入目录": False,
    "输出目录": str(fallback2),
})
r2 = engine.Engine(items, s2).run()
outs2 = [Path(p) for p in (r2.get("输出") or [])]
check("仍然输出 3 个文件", len(outs2) == 3, str(outs2))
check("全部落在统一输出目录",
      all(p.parent == fallback2 for p in outs2), str([str(p) for p in outs2]))
check("文件名仍是文件夹名",
      (fallback2 / "K0+100.pdf").is_file() and (fallback2 / "K0+200.pdf").is_file())

print("\n=== 3. 两个文件夹同名：自动加序号，不互相覆盖 ===")
x1 = make_pdf(Path(_TMP) / "同名甲" / "K0+300" / "x1.pdf", 1, "x1")
x2 = make_pdf(Path(_TMP) / "同名乙" / "K0+300" / "x2.pdf", 1, "x2")
s3 = settings(**{
    "输出模式": "每个文件夹合并成一个 PDF",
    "合并输出到输入目录": False,
    "输出目录": str(fallback2),
})
engine.Engine([FileItem(path=x1), FileItem(path=x2)], s3).run()
names = sorted(p.name for p in fallback2.glob("K0+300*.pdf"))
check("同名文件夹不会互相覆盖（K0+300 与 K0+300 (1)）",
      names == ["K0+300 (1).pdf", "K0+300.pdf"], str(names))

print("\n=== 4. 一个文件夹里只有一个文件也照常输出 ===")
check("单文件文件夹也有产物", (IN / "B" / "K0+200" / "K0+200.pdf").is_file())

shutil.rmtree(_TMP, ignore_errors=True)
print(f"\n结果：通过 {PASSED}，失败 {FAILED}")
sys.exit(1 if FAILED else 0)
