# -*- coding: utf-8 -*-
"""验证对标 Print Conductor 后补的功能：小册子、封面页、压缩包、命令行。

退出码（B27）：0 = 全部通过，1 = 有断言失败。
样本改为走 tests/_工具_样本.py 统一生成（B31）：以前这里直接用
tests/自测.py 生成的「样本A_纵向3页.pdf」，单独跑本脚本会因为找不到样本而失败。
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pymupdf

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
sys.path.insert(0, str(Path(__file__).resolve().parent))     # tests/ 下的工具模块
os.chdir(str(BASE))

from app import pdfops  # noqa: E402
from app.config import MM_TO_PT, OUT_DIR, TMP_DIR  # noqa: E402
from app.models import PrintSettings  # noqa: E402
from app.utils import extract_archive  # noqa: E402
from _工具_样本 import ensure_samples  # noqa: E402

PASSED = 0
FAILED = 0
SKIPPED = 0


def check(name: str, cond: bool, extra: str = ""):
    global PASSED, FAILED
    print(("  [通过] " if cond else "  [失败] ") + name + ((" —— " + extra) if extra else ""))
    if cond:
        PASSED += 1
    else:
        FAILED += 1
    return bool(cond)


def skip(name: str, why: str) -> None:
    global SKIPPED
    SKIPPED += 1
    print(f"  [跳过] {name} —— {why}")


def main() -> int:
    samples = ensure_samples()

    print("=== 1. 小册子（骑马订）排版 ===")
    eight = samples.get("R")
    if eight is None:
        skip("小册子排版", "样本R（8页.pdf）没造出来")
    else:
        try:
            s = PrintSettings()
            s.set("纸张", "跟随原文件")
            laid = pdfops.layout_pdf(str(eight), s, display_name="小册子测试")
            check("原始 8 页", laid.page_count == 8, f"{laid.page_count} 页")

            s2 = PrintSettings()
            s2.set("纸张", "跟随原文件")
            s2.set("装订成册（小册子）", True)
            book = pdfops.bookletize(laid, s2)
            w_mm = book[0].rect.width / MM_TO_PT
            h_mm = book[0].rect.height / MM_TO_PT
            check("小册子 8 页 → 4 张纸", book.page_count == 4, f"{book.page_count} 张")
            check("每张纸为原页宽的 2 倍（左右拼排）",
                  abs(w_mm - 420) < 12 and abs(h_mm - 297) < 6, f"{w_mm:.0f}×{h_mm:.0f} 毫米")
            txt0 = book[0].get_text()
            check("第一张纸上是「第 8 页 + 第 1 页」", "8" in txt0 and "1" in txt0,
                  repr(txt0.replace("\n", " ")[:40]))
            laid.close()
            book.close()
        except Exception as exc:  # noqa: BLE001
            # 单条用例抛异常不该把后面的用例一起带走（也别只留个 traceback）
            check("小册子排版", False, f"{type(exc).__name__}: {exc}")

    print("=== 2. 封面页 ===")
    if eight is None:
        skip("封面页", "样本R 不在")
    else:
        try:
            s3 = PrintSettings()
            s3.set("插入封面页", True)
            s3.set("封面页文字", "2026 年路基工程资料汇编")
            d3 = pdfops.layout_pdf(str(eight), s3, display_name="封面测试")
            pdfops.make_cover_page(d3, s3, "2026 年路基工程资料汇编")
            first = d3[0].get_text()
            check("封面页插在最前面", "路基工程资料汇编" in first, repr(first[:40]))
            check("页数 +1", d3.page_count == 9, f"{d3.page_count} 页")
            d3.close()
        except Exception as exc:  # noqa: BLE001
            check("封面页", False, f"{type(exc).__name__}: {exc}")

    print("=== 3. 压缩包导入 ===")
    zp = samples.get("S_ZIP")
    if zp is None:
        skip("压缩包导入", "样本S_打包.zip 没造出来")
    else:
        try:
            files = extract_archive(str(zp), str(TMP_DIR / "测试压缩包"))
            check("zip 展开出 2 个可打印文件", len(files) == 2,
                  str([Path(f).name for f in files]))
        except Exception as exc:  # noqa: BLE001
            check("zip 展开", False, str(exc)[:160])

    print("=== 4. 命令行自动执行 ===")
    a_pdf, b_pdf = samples.get("A"), samples.get("B")
    if a_pdf is None or b_pdf is None:
        skip("命令行 --start", "样本A/B 不在")
    else:
        out_pdf = str(OUT_DIR / "自测_命令行输出.pdf")
        if os.path.exists(out_pdf):
            os.remove(out_pdf)
        env = dict(os.environ)
        env["BP_AUTOCLOSE"] = "12"
        # 必须显式给 --mode：2026-10-11 实测，不给就沿用 data\设置.json 里上次保存的
        # 输出方式 —— 那可能是「发送到打印机」，于是一批脚本跑下去默认打印机真的出纸，
        # 而这个测试也就变成了"测的是设置文件当时的状态"，不是测命令行功能本身。
        cmd = [sys.executable, "main.py", str(a_pdf), str(b_pdf),
               "--copies=1", "--paper=跟随原文件", f"--out={out_pdf}",
               "--mode=合并打印到同一个 PDF 文件", "--start"]
        proc = subprocess.run(cmd, capture_output=True, timeout=180, env=env)
        ok = os.path.exists(out_pdf)
        check("命令行 --start 自动生成 PDF", ok,
              out_pdf if ok else (proc.stderr or b"").decode("utf-8", "ignore")[-300:])
        if ok:
            d = pymupdf.open(out_pdf)
            check("命令行输出页数正确（3+2=5 页）", d.page_count == 5, f"{d.page_count} 页")
            d.close()

    print(f"\n新增功能自测结束：通过 {PASSED} 项，失败 {FAILED} 项，跳过 {SKIPPED} 项。")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
