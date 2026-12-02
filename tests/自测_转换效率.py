# -*- coding: utf-8 -*-
"""转换效率回归自测：Office 通道不可用时，整批文件只付一次 LibreOffice 冷启动。

来由（2026-10-10 实测）：
    LibreOffice 每次命令行调用都要付一遍冷启动（本机约 2.6 秒），真正的转换只要
    0.2 秒。逐个转 5 个 xlsx = 14.10 秒；一条命令批量转 = 3.77 秒（快 3.7 倍）。
    而"Office 通道不可用"（没装 Office/WPS，或它卡死被拉黑）恰恰是**整批**都会
    落到 LibreOffice 的场景 —— 119 个文件逐个转就是 5 分钟起步（老机器上 40 分钟，
    原代码注释里自己算过这个数）。

这轮做的事：`Engine._prebake_office()` 在发现"这一类的 Office 通道已经确定没戏"
时，把后面同类文件交给**一次** LibreOffice 调用；Office 好用时一个字都不改。
本文件就是那条规则的看门人。

退出码：0 = 全部通过，1 = 有断言失败。
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
os.chdir(str(BASE))

# 本文件量的是「批量预转换只付一次 LibreOffice 冷启动」。转换结果缓存命中时
# 文件根本不会进 jobs，测出来的就不再是冷启动次数了 —— 所以这里必须关缓存。
os.environ["BP_DISABLE_CONV_CACHE"] = "1"

from app import converters                                            # noqa: E402
from app.engine import Engine                                         # noqa: E402
from app.models import FileItem, PrintSettings                        # noqa: E402
from app.utils import safe_mkdtemp                                    # noqa: E402

PASS = 0
FAIL = 0
N = 5


def ok(cond: bool, name: str, extra: str = "") -> bool:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ✅ {name}")
    else:
        FAIL += 1
        print(f"  ❌ {name}" + (f"  ← {extra}" if extra else ""))
    return bool(cond)


def make_xlsx(folder: Path, n: int = N, rows: int = 80) -> list[str]:
    from openpyxl import Workbook
    out = []
    for i in range(n):
        p = folder / f"效率样本_{i + 1}.xlsx"
        wb = Workbook()
        ws = wb.active
        ws.title = f"表{i + 1}"
        for r in range(1, rows + 1):
            ws.cell(row=r, column=1, value=f"第{r}行 工程内容")
            ws.cell(row=r, column=2, value=r * 2.5)
        wb.save(str(p))
        out.append(str(p))
    return out


class Counter:
    """把某个函数包一层计数（不改行为），用来判断"调了几次"。"""

    def __init__(self, fn):
        self.fn = fn
        self.calls = 0
        self.args: list = []

    def __call__(self, *a, **kw):
        self.calls += 1
        self.args.append(a)
        return self.fn(*a, **kw)


def run_engine(files: list[str], mode: str = "每个文件单独输出 PDF"):
    logs: list[str] = []
    items = [FileItem(path=p) for p in files]
    s = PrintSettings()
    s.set("输出模式", mode)
    eng = Engine(items, s, on_log=logs.append)
    result = eng.run()
    return result, logs


def main() -> int:
    tmp = Path(safe_mkdtemp(__import__("app.config", fromlist=["TMP_DIR"]).TMP_DIR,
                            prefix="效率自测_"))
    print(f"临时目录：{tmp}")
    files = make_xlsx(tmp)

    print("\n【1】Office 通道不可用：5 个文件应当只调一次 LibreOffice")
    real_batch = converters.libreoffice_batch
    real_single = converters._libreoffice_run
    real_dead = converters.com_dead_for
    batch = Counter(real_batch)
    single = Counter(real_single)
    converters.libreoffice_batch = batch
    converters._libreoffice_run = single
    converters.com_dead_for = lambda kind: True          # 假装没装 Office / 已被拉黑
    try:
        t0 = time.time()
        result, logs = run_engine(files)
        dt = time.time() - t0
    finally:
        converters.libreoffice_batch = real_batch
        converters._libreoffice_run = real_single
        converters.com_dead_for = real_dead
    ok(batch.calls == 1, f"整批只调了 {batch.calls} 次 libreoffice_batch（期望 1 次）",
       f"实际 {batch.calls}")
    ok(single.calls == 0, "没有走单文件转换路径（_libreoffice_run 0 次）",
       f"实际 {single.calls}")
    ok(len(batch.args[0][0]) == N,
       f"一次调用带上了全部 {N} 个文件", f"{len(batch.args[0][0]) if batch.args else 0}")
    ok(result.get("成功数") == N and result.get("失败数") == 0,
       f"任务结果：成功 {N} / 失败 0",
       f"实际成功 {result.get('成功数')} 失败 {result.get('失败数')}")
    ok(len(result.get("明细", [])) == N, "明细里 5 个文件都在",
       f"{len(result.get('明细', []))}")
    ok(any("批量预转换完成" in m for m in logs),
       "日志里能看到「批量预转换完成」", "；".join(logs[-3:])[:120])
    ok(dt < 2.6 * N, f"总耗时 {dt:.1f} 秒 < 逐个转的冷启动总和 {2.6 * N:.1f} 秒",
       f"{dt:.1f}s")
    print(f"     （实测：{N} 个文件共 {dt:.1f} 秒；逐个转约 {2.6 * N:.1f} 秒）")

    print("\n【2】Office 通道正常时不启用批量（既有路径一个字都不改）")
    batch2 = Counter(real_batch)
    converters.libreoffice_batch = batch2
    converters.com_dead_for = lambda kind: False         # 假装 Office 好用
    try:
        result2, logs2 = run_engine(files)
    finally:
        converters.libreoffice_batch = real_batch
        converters.com_dead_for = real_dead
    ok(batch2.calls == 0, "Office 可用时完全不碰批量预转换", f"实际 {batch2.calls} 次")
    ok(not any("批量预转换" in m for m in logs2), "日志里也没有批量预转换字样")

    print("\n【3】批量里混进转不了的文件：一坏不拖累全批，坏的单独重试")
    # 用"文件不在了"当坏样本：这是**确定性**的失败（LibreOffice 其实很宽容，
    # 连改名成 .xlsx 的文本文件都能转出来，拿它测不出隔离性）。
    # 契约：批量里坏的跳过，好的照样成功，坏的那个回到单文件路径去失败。
    bad = tmp / "不存在的文件_已被删掉.xlsx"
    mixed = files[:3] + [str(bad)] + files[3:]          # 6 个：5 好 + 1 坏
    batch3 = Counter(real_batch)
    converters.libreoffice_batch = batch3
    converters.com_dead_for = lambda kind: True
    try:
        result3, logs3 = run_engine(mixed)
    finally:
        converters.libreoffice_batch = real_batch
        converters.com_dead_for = real_dead
    jobs3 = batch3.args[0][0] if batch3.args else []
    ok(batch3.calls == 1, "仍然只调一次批量", f"实际 {batch3.calls}")
    ok(len(jobs3) == 6, "6 个 Office 文件都交给批量（文件没了无法预判）",
       f"实际 {len(jobs3)}")
    ok(any("没法转换" in m or "文件不在了" in m or "跳过" in m for m in logs3),
       "日志说明了跳过了哪个文件", "；".join(logs3[:3])[:140])
    ok(result3.get("成功数") == 5 and result3.get("失败数") == 1,
       "坏的那个单独判失败（失败 1），其余 5 个照常成功",
       f"实际成功 {result3.get('成功数')} 失败 {result3.get('失败数')}")

    print("\n【4】safe_mkdtemp 建出来的目录必须真能写（这一轮抓到的坑）")
    d = Path(safe_mkdtemp(tmp, prefix="可写性_"))
    try:
        (d / "写一个.txt").write_text("x", encoding="utf-8")
        wrote = True
    except OSError as exc:
        wrote = False
        print(f"     失败原因：{exc}")
    ok(wrote, "safe_mkdtemp 的目录里能建文件")
    ok(os.path.isdir(d), "safe_mkdtemp 返回的是目录")
    import tempfile
    d2 = Path(tempfile.mkdtemp(dir=str(tmp), prefix="对照_mkdtemp_"))
    try:
        (d2 / "写一个.txt").write_text("x", encoding="utf-8")
        ref = True
    except OSError:
        ref = False
    print(f"     （对照：tempfile.mkdtemp 建的同级目录可写={ref}；"
          f"本机受限时为 False，正是不能用它的原因之一）")

    print("\n【5】批量结果与逐个结果一致（页数、可打开）")
    import pymupdf
    one_by_one = []
    for f in files[:3]:
        out = converters._tmp_pdf(f)
        one_by_one.append(converters._libreoffice(f, out))
    jobs = [(i, f, "原样（保留原设置）", False) for i, f in enumerate(files[:3])]
    got = real_batch(jobs)
    same = True
    for key, pdf in got.items():
        try:
            docs_equal = pymupdf.open(pdf).page_count == pymupdf.open(
                one_by_one[key]).page_count
        except Exception:
            docs_equal = False
        same = same and docs_equal
    ok(len(got) == 3, f"批量转出 3 个（实际 {len(got)}）")
    ok(same, "每个文件的页数与逐个转换完全一致")
    for p in one_by_one + list(got.values()):
        try:
            os.remove(p)
        except OSError:
            pass

    import shutil
    shutil.rmtree(tmp, ignore_errors=True)
    print(f"\n转换效率自测结束：通过 {PASS} 项，失败 {FAIL} 项")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
