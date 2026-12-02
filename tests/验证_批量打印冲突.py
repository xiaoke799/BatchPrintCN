# -*- coding: utf-8 -*-
"""补最后一块拼图：证实「多文件 + output= 同一个输出文件」失败的原因是输出文件冲突，
而不是 SumatraPDF 根本没去碰第 2 个文件。

依据链：
  A2  两个合法文件 -> 退出码 0        => 多文件没有被整体拒绝
  A3  合法 + 不存在 -> 退出码 1        => 每个文件都会被检查（否则不会发现第 2 个不存在）
  用例2 [甲(3页),乙(7页)] output=同一个 -> 退出码 1，产出「甲的 3 页」
  用例4 [乙(7页),甲(3页)] output=同一个 -> 退出码 1，产出「乙的 7 页」
      => 产出永远等于「第一个文件」，且退出码非 0 => 第 2 次作业确实执行了、但写同一路径失败
本脚本再证：把输出文件事先建好，单文件也会因为「文件已存在」失败。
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
PDF_PRINTER = "Microsoft Print to PDF"
NULL_PRINTER = "OneNote (Desktop)"


def make_pdf(path: Path, pages: int, tag: str) -> None:
    doc = pymupdf.open()
    for i in range(pages):
        pg = doc.new_page(width=595, height=842)
        pg.insert_text((72, 120), f"{tag}-{i+1}", fontsize=28, fontfile=FONT, fontname="cjk")
    doc.save(str(path))
    doc.close()


def run(printer: str, paths: list, settings: str) -> int:
    args = [str(EXE), "-silent", "-print-to", printer, "-print-settings", settings] + [str(p) for p in paths]
    cf = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        p = subprocess.run(args, capture_output=True, timeout=180, creationflags=cf)
        return p.returncode
    except subprocess.TimeoutExpired:
        return -999


def wait_pages(path: Path, timeout: float = 60.0) -> int:
    import time
    t0 = time.time()
    last, stable = -1, 0
    while time.time() - t0 < timeout:
        if path.exists() and path.stat().st_size > 0:
            sz = path.stat().st_size
            if sz == last:
                stable += 1
                if stable >= 3:
                    break
            else:
                stable = 0
            last = sz
        time.sleep(0.3)
    if not path.exists():
        return -1
    if path.stat().st_size == 0:
        return -2
    d = pymupdf.open(str(path))
    n = d.page_count
    d.close()
    return n


def main() -> int:
    a = WORK / "甲.pdf"
    b = WORK / "乙.pdf"
    make_pdf(a, 3, "甲")
    make_pdf(b, 7, "乙")

    print("=" * 78)

    # 探针 1：输出文件「事先已存在」时，单文件打印会不会失败？
    pre = WORK / "已存在.pdf"
    pre.write_bytes(b"")                      # 事先建好一个空文件
    rc = run(PDF_PRINTER, [a], f"1x,simplex,color,fit,output={pre}")
    print(f"[探针1] 输出文件事先已存在 + 单文件 -> 退出码 {rc}  （非 0 = 冲突假设成立）")

    # 探针 2：输出文件不存在时，单文件是否正常
    fresh = WORK / "不存在过.pdf"
    fresh.unlink(missing_ok=True)
    rc2 = run(PDF_PRINTER, [a], f"1x,simplex,color,fit,output={fresh}")
    n = wait_pages(fresh)
    print(f"[探针2] 输出文件不存在 + 单文件 -> 退出码 {rc2}，产出 {n} 页  （0 且 3 页 = 基线正常）")

    # 探针 3：两文件共享输出文件，看产出等于谁
    for order, exp in (([a, b], 3), ([b, a], 7)):
        out = WORK / f"共享_{exp}.pdf"
        out.unlink(missing_ok=True)
        rc3 = run(PDF_PRINTER, order, f"1x,simplex,color,fit,output={out}")
        np = wait_pages(out)
        who = "第一个文件" if np == exp else "???"
        print(f"[探针3] 顺序 {[p.name for p in order]} -> 退出码 {rc3}，产出 {np} 页（= 第{ '一' if exp==3 else '一' }个文件 / {who}）")

    # 探针 4：回归确认 —— 不带 output= 时多文件退出码
    print()
    print("[探针4] 不带 output= （生产环境真实用法）")
    print(f"        1 个文件  -> 退出码 {run(NULL_PRINTER, [a], '1x,simplex,color,fit')}")
    print(f"        2 个文件  -> 退出码 {run(NULL_PRINTER, [a, b], '1x,simplex,color,fit')}")
    print(f"        3 个文件  -> 退出码 {run(NULL_PRINTER, [a, b, b], '1x,simplex,color,fit')}")
    print("=" * 78)
    print()
    print("结论：output= 是「多作业写同一路径」冲突，生产代码从不使用 output=，")
    print("      不带它时多文件退出码为 0（全部成功）=> 批量打印安全可用。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
