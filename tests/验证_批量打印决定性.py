# -*- coding: utf-8 -*-
"""决定性测试：SumatraPDF 是「真的逐个打印」，还是「只校验文件名、然后只打第一个」。

手法：造一个「文件存在、能打开，但 PDF 权限禁止打印」的丙.pdf。
  - 若 SumatraPDF 只做存在性校验 -> 命令行的第 2 个文件不会报错 -> 退出码 0
  - 若 SumatraPDF 真的逐个打开并打印 -> 第 2 个文件打印被拒 -> 退出码非 0

靶子仍是 OneNote 的 nul: 端口，不产生任何输出、不弹窗、不碰实体打印机。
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
NULL_PRINTER = "OneNote (Desktop)"


def make_pdf(path: Path, pages: int, tag: str) -> None:
    doc = pymupdf.open()
    for i in range(pages):
        pg = doc.new_page(width=595, height=842)
        pg.insert_text((72, 120), f"{tag}-{i+1}", fontsize=28, fontfile=FONT, fontname="cjk")
    doc.save(str(path))
    doc.close()


def make_no_print_pdf(path: Path) -> None:
    """能正常打开，但权限位禁止打印。"""
    doc = pymupdf.open()
    pg = doc.new_page(width=595, height=842)
    pg.insert_text((72, 120), "丙-禁止打印", fontsize=28, fontfile=FONT, fontname="cjk")
    doc.save(str(path), encryption=pymupdf.PDF_ENCRYPT_AES_256,
             owner_pw="owner", user_pw="", permissions=0)
    doc.close()
    # 校验：能打开、不报错，但确实禁止打印
    chk = pymupdf.open(str(path))
    print(f"    丙.pdf 自检 -> 可打开: {not chk.needs_pass}，允许打印: {chk.permissions & pymupdf.PDF_PERM_PRINT != 0}")
    chk.close()


def run(printer: str, paths: list, settings: str) -> int:
    args = [str(EXE), "-silent", "-print-to", printer, "-print-settings", settings] + [str(p) for p in paths]
    cf = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        p = subprocess.run(args, capture_output=True, timeout=120, creationflags=cf)
        return p.returncode
    except subprocess.TimeoutExpired:
        return -999


def main() -> int:
    a = WORK / "甲.pdf"
    b = WORK / "乙.pdf"
    c = WORK / "丙.pdf"
    make_pdf(a, 3, "甲")
    make_pdf(b, 7, "乙")
    make_no_print_pdf(c)

    print("=" * 78)
    s = "1x,simplex,color,fit"

    rc_c = run(NULL_PRINTER, [c], s)
    print(f"  标定 单独打「禁止打印的丙」        -> 退出码 {rc_c}   （非 0 才算标定成功）")

    rc_a = run(NULL_PRINTER, [a], s)
    rc_b = run(NULL_PRINTER, [b], s)
    rc_ab = run(NULL_PRINTER, [a, b], s)
    rc_ac = run(NULL_PRINTER, [a, c], s)
    rc_bc = run(NULL_PRINTER, [b, c], s)
    rc_abb = run(NULL_PRINTER, [a, b, b], s)

    print(f"  对照 单独打甲(3页)                -> 退出码 {rc_a}")
    print(f"  对照 单独打乙(7页)                -> 退出码 {rc_b}")
    print(f"  ①  甲 + 乙（都合法）             -> 退出码 {rc_ab}")
    print(f"  ②  甲 + 丙（丙禁止打印）         -> 退出码 {rc_ac}")
    print(f"  ③  乙 + 丙（丙禁止打印）         -> 退出码 {rc_bc}")
    print(f"  ④  甲 + 乙 + 乙（三个都合法）    -> 退出码 {rc_abb}")
    print("=" * 78)

    verdict = True
    if rc_ac == 0:
        print("❌ 结论：第 2 个文件被忽略了 —— 单个进程只打第一个文件，批量打印不可用！")
        verdict = False
    elif rc_ac == rc_c and rc_ac != 0:
        print(f"✅ 结论：甲+丙 的退出码({rc_ac}) 等于 单独打丙({rc_c})，")
        print("   说明 SumatraPDF 确实逐个打开并尝试打印了第 2 个文件，多文件批量有效。")
    else:
        print(f"⚠️  退出码 {rc_ac} 与标定值 {rc_c} 不一致，需要人看：可能第 2 个文件报的是别的错。")

    print()
    if rc_ab == 0 and rc_abb == 0:
        print("✅ 多个合法文件一次调用退出码为 0，与官方文档「exit code 0 only if all printed」一致。")
    else:
        print(f"⚠️  多个合法文件退出码 {rc_ab}/{rc_abb}，不为 0，需要复核。")
    return 0 if verdict else 2


if __name__ == "__main__":
    raise SystemExit(main())
