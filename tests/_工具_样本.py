# -*- coding: utf-8 -*-
"""测试固定样本生成器（2026-12-01 恢复时按调用方约定补写）。

原文件在 2026-12-01 的工作区清空事故中丢失，历史备份里也没有。
这里按各测试实际用到的键重建最小可用集合：

    A      3 页 A4 纵向 PDF（预览 / 命令行合并）
    B      2 页 A4 横向 PDF（命令行合并）
    R      8 页 PDF，每页带页码（小册子 / 封面页）
    S_ZIP  含 A、B 两个可打印文件的 zip（压缩包导入）

只保证"够测试用"，不追求和原样本像素级一致。
"""
from __future__ import annotations

import zipfile
from pathlib import Path

import pymupdf

BASE = Path(__file__).resolve().parent
SAMPLE_DIR = BASE / "样本"


def _make_pdf(path: Path, pages: int, landscape: bool = False) -> Path:
    if path.is_file():
        try:
            with pymupdf.open(str(path)) as d:
                if d.page_count == pages:
                    return path
        except Exception:
            pass
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = pymupdf.open()
    w, h = (842, 595) if landscape else (595, 842)
    for i in range(1, pages + 1):
        page = doc.new_page(width=w, height=h)
        page.insert_text((72, 110), f"样本 {path.stem}  第 {i} 页",
                         fontsize=22, fontname="china-s")
        page.insert_text((72, 160), f"这是测试用固定样本，共 {pages} 页。",
                         fontsize=12, fontname="china-s")
    doc.save(str(path))
    doc.close()
    return path


def ensure_samples(quiet: bool = False) -> dict[str, str]:
    """把固定样本备齐，返回 {键: 路径}。可重复调用。"""
    SAMPLE_DIR.mkdir(parents=True, exist_ok=True)
    a = _make_pdf(SAMPLE_DIR / "样本A_纵向3页.pdf", 3)
    b = _make_pdf(SAMPLE_DIR / "样本B_横向2页.pdf", 2, landscape=True)
    r = _make_pdf(SAMPLE_DIR / "样本R_8页.pdf", 8)

    z = SAMPLE_DIR / "样本S_打包.zip"
    if not z.is_file():
        with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.write(a, a.name)
            zf.write(b, b.name)

    samples = {"A": str(a), "B": str(b), "R": str(r), "S_ZIP": str(z)}
    if not quiet:
        print(f"样本就绪：{len(samples)} 项 -> {SAMPLE_DIR}")
    return samples


if __name__ == "__main__":
    print(ensure_samples())
