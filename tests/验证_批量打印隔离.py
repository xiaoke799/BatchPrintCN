# -*- coding: utf-8 -*-
"""隔离测试：SumatraPDF 3.6.1 到底支不支持「一次调用打印多个文件」。

拆开两个变量：
  A) 多文件本身行不行  -> 打到 OneNote 的 nul: 端口（没有输出文件、不弹对话框、不碰实体机）
  B) 是不是 output= 令牌冲突 -> 打 Microsoft Print to PDF 时带/不带 output=
"""
import subprocess
import tempfile
from pathlib import Path

import pymupdf

ROOT = Path(__file__).resolve().parents[1]
EXE = ROOT / "tools" / "SumatraPDF.exe"
WORK = Path(tempfile.gettempdir()) / "批量打印助手_临时" / "批量验证"
WORK.mkdir(parents=True, exist_ok=True)

FONT = str(Path(r"C:\Windows\Fonts\simsun.ttc"))

# nul: 端口 -> 输出直接丢弃，最干净的中性靶子
NULL_PRINTER = "OneNote (Desktop)"
PDF_PRINTER = "Microsoft Print to PDF"


def make_pdf(path: Path, pages: int, tag: str) -> None:
    doc = pymupdf.open()
    for i in range(pages):
        pg = doc.new_page(width=595, height=842)
        pg.insert_text((72, 120), f"{tag}-{i+1}", fontsize=28, fontfile=FONT, fontname="cjk")
    doc.save(str(path))
    doc.close()


def run(label: str, printer: str, paths: list, settings: str) -> int:
    args = [str(EXE), "-silent", "-print-to", printer, "-print-settings", settings] + [str(p) for p in paths]
    cf = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        p = subprocess.run(args, capture_output=True, timeout=120, creationflags=cf)
        rc = p.returncode
        err = (p.stderr or b"").decode("utf-8", "ignore")[:200].strip()
    except subprocess.TimeoutExpired:
        rc, err = -999, "超时"
    print(f"  {label:44s} -> 退出码 {rc:5d}  {err}")
    return rc


def main() -> None:
    a = WORK / "甲.pdf"
    b = WORK / "乙.pdf"
    make_pdf(a, 3, "甲")
    make_pdf(b, 7, "乙")
    ghost = WORK / "不存在.pdf"
    ghost.unlink(missing_ok=True)

    print("=" * 76)
    print("A) 多文件本身行不行（靶子：OneNote 的 nul: 端口，无输出文件、无对话框）")
    print("=" * 76)
    run("A1 单文件", NULL_PRINTER, [a], "1x,simplex,color,fit")
    run("A2 两个有效文件", NULL_PRINTER, [a, b], "1x,simplex,color,fit")
    run("A3 有效 + 不存在", NULL_PRINTER, [a, ghost], "1x,simplex,color,fit")
    run("A4 三个文件（含一个不存在）", NULL_PRINTER, [a, b, ghost], "1x,simplex,color,fit")

    print()
    print("=" * 76)
    print("B) 是不是 output= 令牌和多文件冲突（靶子：Microsoft Print to PDF）")
    print("=" * 76)
    for tag, paths in (("单文件", [a]), ("两文件", [a, b])):
        out = WORK / f"出_{tag}.pdf"
        out.unlink(missing_ok=True)
        run(f"B 带 output= {tag}", PDF_PRINTER, paths, f"1x,simplex,color,fit,output={out}")

    print()
    print("=" * 76)
    print("C) -print-to-default（默认是 TOSHIBA 实体打印机 —— 只测参数解析，不发作业）")
    print("=" * 76)
    print("  跳过：不打实体机。")


if __name__ == "__main__":
    main()
