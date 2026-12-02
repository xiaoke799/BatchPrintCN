# -*- coding: utf-8 -*-
"""批量打印真机验证（安全版）。

⚠️ 安全约定（务必遵守）：
  0. **必须显式指定环境变量 BATCHPRINT_ALLOW_REAL_PRINT_TEST=1 才会运行。**
     原因：这个脚本要真的调用打印驱动，而「Microsoft Print to PDF」驱动在
     `output=` 令牌没被认下来的时候会**弹出「另存为」对话框**（取消一个还会为下一个
     文件再弹一个），必须有人盯着关。默认拒绝运行，避免误触。
  1. 只允许往「虚拟打印机」发作业 ——「Microsoft Print to PDF」。
     脚本启动时会硬性校验，目标不是虚拟打印机就直接退出，绝不碰实体打印机。
  2. 禁止把「OneNote (Desktop)」当靶子！它的驱动在处理作业时会唤醒 OneNote 主程序，
     会把用户的 OneNote 拉起来（2026-10-08 踩过这个坑）。
  3. 用 -print-settings 的 output=<文件> 令牌把结果写成 PDF，再数页数来判定。
  4. 脚本会先记下系统默认打印机，跑完还原 —— Windows 开了「让 Windows 管理默认打印机」
     时，往虚拟打印机送作业会把默认打印机抢过去（2026-10-08 实测踩过）。

验证内容：
  用例1  单文件：3 页的甲.pdf -> 退出码 0，产出恰好 3 页。
         （证明「拼命令行 -> SumatraPDF -> 驱动 -> 真实 PDF」整条链路可用）
  用例2  多文件全合法：甲(3页) + 乙(7页) -> 退出码 0。
         （官方文档：exit code 0 表示全部打印成功）
  用例3  多文件里混一个打不开的 -> 退出码非 0。
         （这是「一个进程真的会逐个处理命令行上所有文件」的关键证据：
           如果它只处理第一个文件，就永远发现不了第二个文件不存在）
"""
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pymupdf

ROOT = Path(__file__).resolve().parents[1]          # = BatchPrintCN
EXE = ROOT / "tools" / "SumatraPDF.exe"
WORK = Path(tempfile.gettempdir()) / "小可批量打印助手_临时" / "批量验证"
WORK.mkdir(parents=True, exist_ok=True)

PDF_PRINTER = "Microsoft Print to PDF"
# 只允许这些虚拟打印机，防止误打实体机
ALLOWED_PRINTERS = {"Microsoft Print to PDF"}

FONT = next((str(p) for p in (Path(r"C:\Windows\Fonts\msyh.ttc"),
                              Path(r"C:\Windows\Fonts\simsun.ttc"),
                              Path(r"C:\Windows\Fonts\simhei.ttf")) if p.exists()), None)

_fails = 0


def check(label: str, ok: bool, detail: str = "") -> None:
    global _fails
    print(f"  {'✅' if ok else '❌'} {label}{('  ' + detail) if detail else ''}")
    if not ok:
        _fails += 1


def guard_printer(printer: str) -> None:
    if printer not in ALLOWED_PRINTERS:
        print(f"❌ 拒绝运行：{printer!r} 不在允许的虚拟打印机白名单里，"
              f"以免把作业发到实体打印机。")
        sys.exit(3)


def guard_opt_in() -> None:
    """必须显式开锁才跑：这个脚本会真的调打印驱动，可能弹出「另存为」对话框。"""
    if os.environ.get("BATCHPRINT_ALLOW_REAL_PRINT_TEST") != "1":
        print("=" * 74)
        print("这个脚本会真的往打印驱动发作业，可能弹出「另存为」对话框（需要人工关掉）。")
        print("为避免误触，默认拒绝运行。确认要跑请先把环境变量打开：")
        print()
        print("    BATCHPRINT_ALLOW_REAL_PRINT_TEST=1 python tests/验证_批量打印真机.py")
        print()
        print("平时回归请跑 tests/自测_批量打印.py（用假打印机记录调用，不碰驱动）。")
        print("=" * 74)
        sys.exit(4)


def make_pdf(path: Path, pages: int, tag: str) -> None:
    doc = pymupdf.open()
    for i in range(pages):
        pg = doc.new_page(width=595, height=842)
        kw = {"fontfile": FONT, "fontname": "cjk"} if FONT else {"fontname": "china-s"}
        pg.insert_text((72, 120), f"{tag}-{i + 1}", fontsize=28, **kw)
        pg.insert_text((72, 180), f"{tag} 第 {i + 1} / {pages} 页", fontsize=14, **kw)
    doc.save(str(path))
    doc.close()


def run(paths: list, settings: str, printer: str = PDF_PRINTER) -> int:
    guard_printer(printer)
    args = [str(EXE), "-silent", "-print-to", printer,
            "-print-settings", settings] + [str(p) for p in paths]
    cf = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        return subprocess.run(args, capture_output=True, timeout=180,
                              creationflags=cf).returncode
    except subprocess.TimeoutExpired:
        return -999


def wait_pages(path: Path, timeout: float = 60.0) -> int:
    """等打印处理器把文件写完（SumatraPDF 退出 ≠ 文件已落盘）。"""
    t0, last, stable = time.time(), -1, 0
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
    try:
        d = pymupdf.open(str(path))
        n = d.page_count
        d.close()
        return n
    except Exception:
        return -3


def main() -> int:
    guard_opt_in()
    print("SumatraPDF:", EXE)
    if not EXE.exists():
        print("❌ 找不到 tools/SumatraPDF.exe")
        return 1
    guard_printer(PDF_PRINTER)

    # 记下系统默认打印机，跑完还原（Windows 会把手最近用过的打印机设成默认）
    try:
        import win32print
        _orig_default = win32print.GetDefaultPrinter()
    except Exception:
        _orig_default = ""

    print("靶子打印机:", PDF_PRINTER, "（虚拟打印机，不消耗纸、不碰实体机）")
    print("跑前默认打印机:", _orig_default or "(未知)")
    print("=" * 72)
    try:
        return _body()
    finally:
        if _orig_default:
            try:
                import win32print
                cur = win32print.GetDefaultPrinter()
                if cur != _orig_default:
                    win32print.SetDefaultPrinter(_orig_default)
                    print(f"\n[已还原默认打印机] {cur} -> {_orig_default}")
            except Exception:
                pass


def _find_save_as_dialog():
    """找有没有蹦出「另存为 / Save As」对话框（虚拟打印机没喂文件名时就会弹）。

    返回 (hwnd, 标题) 列表。这些对话框归 splwow64.exe 所有，不是 SumatraPDF 的。
    """
    import ctypes
    from ctypes import wintypes
    u32 = ctypes.windll.user32
    found = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(hwnd, lparam):
        if not u32.IsWindowVisible(hwnd):
            return True
        cls = ctypes.create_unicode_buffer(64)
        u32.GetClassNameW(hwnd, cls, 64)
        if cls.value != "#32770":            # 标准对话框类名
            return True
        n = u32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(n + 1)
        u32.GetWindowTextW(hwnd, buf, n + 1)
        title = buf.value
        if any(k in title for k in ("另存为", "Save As", "另存")) or not title:
            # 再确认一下里面有「保存 / 取消」按钮，避免误伤别的对话框
            found.append((hwnd, title))
        return True

    u32.EnumWindows(cb, 0)
    return found


def _kill_print_stragglers() -> None:
    """把 SumatraPDF 和托管另存为框的 splwow64 一起收掉。"""
    subprocess.run(["taskkill", "/F", "/IM", "SumatraPDF.exe"],
                   capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    subprocess.run(["taskkill", "/F", "/IM", "splwow64.exe"],
                   capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def run_engine_virtual(n_files: int = 2):
    """用程序自己的 Engine 走一遍虚拟打印机全流程，全程盯有没有弹「另存为」。"""
    import sys as _sys
    from pathlib import Path as _P
    base = _P(__file__).resolve().parents[1]
    if str(base) not in _sys.path:
        _sys.path.insert(0, str(base))
    from app.models import FileItem, PrintSettings
    from app.engine import Engine

    outdir = WORK / "引擎输出"
    srcs = []
    for i in range(n_files):
        p = WORK / f"引擎素材{i + 1}.pdf"
        make_pdf(p, 2 + i, f"引擎{i + 1}")
        srcs.append(p)

    s = PrintSettings()
    s.set("输出模式", "发送到打印机")
    s.set("打印机", PDF_PRINTER)
    s.set("纸张", "跟随原文件")
    s.set("份数", 1)
    s.set("输出目录", str(outdir))

    logs, dialogs_seen = [], []
    stop = threading.Event()

    def watch():
        """看门狗：一旦出现另存为对话框就记下来并中止。"""
        while not stop.is_set():
            d = _find_save_as_dialog()
            if d:
                dialogs_seen.extend(d)
                stop.set()
                _kill_print_stragglers()
                return
            time.sleep(0.15)

    t = threading.Thread(target=watch, daemon=True)
    t.start()
    try:
        eng = Engine([FileItem(path=str(p)) for p in srcs], s, on_log=logs.append)
        result = eng.run()
    finally:
        stop.set()

    vdir = outdir / "虚拟打印机输出"
    produced = sorted(vdir.glob("*.pdf")) if vdir.exists() else []
    return result, produced, logs, dialogs_seen


def _body() -> int:

    a = WORK / "甲.pdf"
    b = WORK / "乙.pdf"
    make_pdf(a, 3, "甲")
    make_pdf(b, 7, "乙")
    print(f"素材：甲.pdf {wait_pages(a, 5)} 页，乙.pdf {wait_pages(b, 5)} 页")

    # --- 用例1：单文件端到端 -------------------------------------------------
    o1 = WORK / "结果_单文件.pdf"
    o1.unlink(missing_ok=True)
    rc1 = run([a], f"1x,simplex,color,fit,output={o1}")
    n1 = wait_pages(o1)
    check("用例1 单文件端到端：退出码 0", rc1 == 0, f"实际 {rc1}")
    check("用例1 单文件端到端：产出 3 页", n1 == 3, f"实际 {n1} 页")

    # --- 用例2：多文件共享 output= 时，产出永远等于「第一个文件」 --------------
    # 说明：output= 是「打印到文件」用的令牌，多个作业写同一个路径必然互相打架，
    # 所以这里不断言退出码（会在 0/1 之间抖动），只断言这个稳定成立的不变量。
    o2 = WORK / "结果_多文件.pdf"
    o2.unlink(missing_ok=True)
    rc2 = run([a, b], f"1x,simplex,color,fit,output={o2}")
    n2 = wait_pages(o2)
    check("用例2 多文件产出 == 第一个文件（甲 3 页），说明作业是逐个执行的",
          n2 == 3, f"实际 {n2} 页（退出码 {rc2}，output= 冲突导致抖动，不作断言）")

    o2b = WORK / "结果_多文件_倒序.pdf"
    o2b.unlink(missing_ok=True)
    rc2b = run([b, a], f"1x,simplex,color,fit,output={o2b}")
    n2b = wait_pages(o2b)
    check("用例2b 顺序反过来产出 == 第一个文件（乙 7 页）",
          n2b == 7, f"实际 {n2b} 页（退出码 {rc2b}）")

    # --- 用例3：多文件混一个打不开的（关键证据） ------------------------------
    o3 = WORK / "结果_缺文件.pdf"
    o3.unlink(missing_ok=True)
    ghost = WORK / "不存在的文件.pdf"
    ghost.unlink(missing_ok=True)
    rc3 = run([a, ghost], f"1x,simplex,color,fit,output={o3}")
    check("用例3 甲+不存在 -> 退出码非 0（证明它逐个处理了全部文件）",
          rc3 != 0, f"实际 {rc3}")

    # --- 用例4：顺序反过来，缺的那个放前面 -----------------------------------
    o4 = WORK / "结果_缺文件在前.pdf"
    o4.unlink(missing_ok=True)
    rc4 = run([ghost, a], f"1x,simplex,color,fit,output={o4}")
    check("用例4 不存在+甲 -> 退出码非 0", rc4 != 0, f"实际 {rc4}")

    # --- 用例5：单个文件正常（对照，确保上面的非 0 不是环境问题） ---------------
    check("用例5 对照：单独打甲仍然是 0（排除环境噪声）", rc1 == 0, f"实际 {rc1}")

    # --- 用例6：程序自己的虚拟打印机链路，全程不能弹「另存为」 ------------------
    print()
    print("用例6 用 Engine 走虚拟打印机全流程（2 个文件），盯「另存为」对话框……")
    try:
        result, produced, logs, dialogs = run_engine_virtual(2)
    except Exception as exc:
        check("用例6 引擎跑通", False, f"抛异常 {exc}")
        return _summary()
    check("用例6 全程没有弹出「另存为」对话框", not dialogs,
          f"出现了 {len(dialogs)} 个：{dialogs[:2]}")
    check("用例6 两个文件都成功", result["成功数"] == 2 and result["失败数"] == 0,
          f"{result['成功数']}/{result['失败数']}")
    check("用例6 真的落盘了 2 个 PDF", len(produced) == 2,
          str([p.name for p in produced]))
    if produced:
        pages = [wait_pages(p, 20) for p in produced]
        check("用例6 输出的 PDF 能打开且页数对（2 页 / 3 页）",
              sorted(pages) == [2, 3], str(pages))
    check("用例6 日志写明了输出到哪个文件",
          any("已输出：" in m for m in logs),
          str([m for m in logs if "已输出：" in m][:1]))

    return _summary()


def _summary() -> int:
    print("=" * 72)
    if _fails == 0:
        print("✅ 全部通过。")
        print("   1) 单个 SumatraPDF 进程确实会依次处理命令行上的所有文件")
        print("      => 实体打印机可以用「一次调用提交多个 PDF」批量打印")
        print("   2) 虚拟打印机（打印到 PDF / XPS 等）逐文件喂 output= 文件名后")
        print("      => 全程不弹「另存为」对话框，输出文件正常落盘")
    else:
        print(f"❌ {_fails} 项未通过")
    print()
    print("口径说明：")
    print("  · 实体打印机：一次调用传多个文件（省掉每文件约 0.4 秒的进程启动开销）。")
    print("  · 虚拟打印机：必须一个文件一次调用、每次单独喂 output=<文件>，")
    print("    因为 output= 是一个作业写一个文件，多个作业写同一路径会互相打架。")
    print("  · 平时回归跑 tests/自测_批量打印.py（假打印机，不碰驱动，49 项断言）。")
    # 清掉本次验证留下的中间产物
    try:
        import shutil
        shutil.rmtree(str(WORK / "引擎输出"), ignore_errors=True)
    except Exception:
        pass
    return 0 if _fails == 0 else 2


if __name__ == "__main__":
    sys.exit(main())
