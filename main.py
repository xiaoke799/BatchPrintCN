# -*- coding: utf-8 -*-
"""小可批量打印助手 —— 程序入口。"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def _set_dpi_aware():
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)  # type: ignore[attr-defined]
    except Exception:
        try:
            import ctypes
            ctypes.windll.user32.SetProcessDPIAware()  # type: ignore[attr-defined]
        except Exception:
            pass


def _make_root():
    """优先用支持拖放的 Tk（tkinterdnd2），不可用时退回标准 Tk。"""
    import tkinter as tk
    try:
        from tkinterdnd2 import TkinterDnD
        return TkinterDnD.Tk()
    except Exception:
        return tk.Tk()


def _fatal(root, exc: BaseException) -> None:
    """窗口都没建起来时的兜底：写日志 + 给一句人话，而不是闪一下就没了。"""
    from tkinter import messagebox

    from app import errlog
    errlog.handle("启动失败", exc)
    hint = ("\n\n可以试试：\n"
            "1) 把 data\\设置.json 改名或删掉，程序会用默认设置重建；\n"
            "2) 双击「启动.bat」运行源码版，能看到完整报错；\n"
            f"3) 完整报错也已记到：{errlog.LOG_PATH}")
    try:
        root.withdraw()
        # 自动化测试（BP_NO_ERROR_DIALOG=1）下不弹窗，只落盘
        if not os.environ.get("BP_NO_ERROR_DIALOG"):
            messagebox.showerror("启动失败", (f"{type(exc).__name__}: {exc}" + hint)[:1800])
        else:
            print("启动失败（已落盘）：", type(exc).__name__, exc)
    except Exception:
        pass
    try:
        root.destroy()
    except Exception:
        pass


_LAST_START_NOTE = ""          # 上次启动没走完时的说明（main() 里填，界面起来后展示）


def _logs_dir():
    """启动期日志目录（故意不 import app.config：卡在导入阶段时这里也得能写）。

    2026-10-11 第二轮：也认 `BP_DATA_DIR`（自测/探针/验货用它隔离数据目录）。
    以前只按 exe 所在目录算，于是**每跑一次自动化验货，就往交付物文件夹里写**
    `data\\logs\\启动.txt`，杀进程时还会留下"上次启动未完成.txt"标记 ——
    下一次用户双击绿色版就会看到「上次启动没走完」的提示，而真正的原因只是
    我们在他拿到之前跑过一次测试。`app.config` 里 DATA_DIR 早就认这个环境变量了，
    这里补齐，隔离才是真隔离。
    """
    from pathlib import Path as _P
    override = os.environ.get("BP_DATA_DIR")
    if override:
        d = _P(override) / "logs"
        d.mkdir(parents=True, exist_ok=True)
        return d
    if getattr(sys, "frozen", False):
        base = _P(sys.executable).resolve().parent
    else:
        base = _P(__file__).resolve().parent
    d = base / "data" / "logs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _crumb(step: str) -> None:
    """启动面包屑：把"走到哪一步了"记进 data\\logs\\启动.txt。

    来由（2026-10-10 用户报「运行不了，解压的也运行不了，还删除不了」）：
    窗口版没有控制台，一旦启动过程卡住（比如问 Windows 要打印机列表时打印机离线），
    用户只看到"双击没反应"，进程却还在 —— exe 被占用，文件夹也删不掉，而现场
    一点线索都没留下。这里每走一步记一行**带毫秒**的时间，卡住时最后一行就是卡点。

    故意不 import app.config：万一卡在导入阶段，这里也得能写出来。
    """
    try:
        import time as _t
        p = _logs_dir() / "启动.txt"
        if p.exists() and p.stat().st_size > 256 * 1024:      # 留最近的一小段就够
            p.unlink()
        now = _t.time()
        with open(p, "a", encoding="utf-8") as f:
            f.write("%s.%03d  pid=%d  %s\n" % (
                _t.strftime("%Y-%m-%d %H:%M:%S"), int(now * 1000) % 1000, os.getpid(), step))
    except Exception:
        pass


def _start_mark_path():
    return _logs_dir() / "上次启动未完成.txt"


def _read_last_start() -> str:
    """上次启动没走完吗？返回"上次停在哪一步"的最后一行（没有就返回空串）。

    为什么需要它（2026-10-10 真机事故的复盘）：启动空转时进程活着、没有窗口，
    用户只会说"运行不了"；下一次启动往往一切正常，于是现场只留在 data\\logs 里，
    普通用户不会去翻、也不知道该发哪个文件 —— 开发者一直在盲飞。
    所以：启动时先落一个"未完成"标记，**走到事件循环才清掉**；下次启动看到标记，
    就把上次卡在哪一步、以及当时抓到的调用栈末尾直接讲给用户听。
    """
    try:
        p = _start_mark_path()
        if not p.is_file():
            return ""
        text = p.read_text(encoding="utf-8", errors="replace").strip()
        return text.splitlines()[-1] if text else "（没有记录到具体步骤）"
    except Exception:
        return ""


def _write_start_mark() -> None:
    """落"本次启动尚未完成"的标记（pid + 时间 + 走到哪一步会不断被 _crumb 覆盖）。"""
    try:
        import time as _t
        p = _start_mark_path()
        with open(p, "w", encoding="utf-8") as f:
            f.write("%s  pid=%d  启动中（还没到主窗口）\n" % (
                _t.strftime("%Y-%m-%d %H:%M:%S"), os.getpid()))
    except Exception:
        pass


def _clear_start_mark() -> None:
    try:
        p = _start_mark_path()
        if p.exists():
            p.unlink()
    except Exception:
        pass


def _stack_watchdog(root, done_flag: dict) -> None:
    """启动看门狗：20 秒还没看到主窗口，就把**所有线程的调用栈**写下来。

    来由（2026-10-10 用户报「运行不了，解压的也运行不了，还删除不了」）：
    现场抓到 5 个进程，全部**没有窗口**，每个都烧掉了 500 多秒 CPU ——
    这不是"等 I/O 卡住"，是启动过程里在**空转**。可这种空转在我这边复现不出来
    （同一个 exe、同一个目录，我这边 2 秒出窗、CPU 几乎不涨），
    所以必须让程序自己在出问题时交出"正在执行哪一行"。

    面包屑（data\\logs\\启动.txt）只能说明"卡在哪一步"，这份堆栈直接指出
    "卡在哪个函数的哪一行"，能不能修就看它了。
    """
    import threading
    import time as _t
    import traceback as _tb

    def watch():
        for wait in (20, 25, 30):                    # 20 秒后每 5 秒补一份，最多 3 份
            _t.sleep(wait if wait == 20 else 5)
            if done_flag.get("ok"):
                return
            try:
                p = _logs_dir() / "启动卡住_堆栈.txt"
                frames = sys._current_frames()
                names = {t.ident: t.name for t in threading.enumerate()}
                with open(p, "a", encoding="utf-8") as f:
                    f.write("\n===== %s  主窗口还没出来，抓一次所有线程的调用栈 =====\n"
                            % _t.strftime("%Y-%m-%d %H:%M:%S"))
                    for tid, frame in frames.items():
                        f.write("\n--- 线程 %s（id=%s）---\n"
                                % (names.get(tid, "?"), tid))
                        f.write("".join(_tb.format_stack(frame)))
            except Exception:
                pass

    threading.Thread(target=watch, daemon=True).start()


def main():
    """入口：任何没被兜住的异常都要留下证据（窗口版没有控制台）。"""
    # 单实例检测必须在**所有启动留痕之前**：第二个进程要直接退出，不能落
    # 「本次启动未完成」标记（否则下次正常启动会误弹提示），也不能污染 启动.txt。
    # 检测本身出任何问题都降级为「不启用」，绝不拦住启动。
    try:
        from app import config as _cfg, single_instance as _si
        _si.set_inbox_dir(_cfg.DATA_DIR)
        _verdict = _si.acquire()
    except Exception as _exc:                          # noqa: BLE001 —— 降级即可
        _verdict = "disabled"
        _crumb("启动：单实例检测不可用（已降级）：%s" % _exc)
    if _verdict == "secondary":
        # 已有窗口在跑：把命令行里的文件（拖到 exe 图标 / 右键打开方式）
        # 转交给它；哪怕没有文件也写一条 wake 记录，让它把窗口置前。
        try:
            from app import single_instance as _si2
            _si2.deliver(_si2.cli_files())
        except Exception:
            pass
        return

    # 先看上次启动有没有走完（读完就作废），再落本次的"未完成"标记 ——
    # 顺序不能反：反过来会把上次的证据覆盖掉。
    global _LAST_START_NOTE
    _LAST_START_NOTE = _read_last_start()
    _write_start_mark()
    _crumb("启动：进程起来了（%s）" % " ".join(
        f"{k}={os.environ.get(k) or '（空）'}" for k in ("TMP", "TEMP")))
    _crumb("启动：cwd=%s" % os.getcwd())
    try:
        _main()
    except BaseException as exc:                # noqa: BLE001 —— 最后一层网
        try:
            from app import errlog
            errlog.handle("启动失败", exc)
            if not os.environ.get("BP_NO_ERROR_DIALOG"):
                import tkinter as tk
                from tkinter import messagebox
                r = tk.Tk()
                r.withdraw()
                messagebox.showerror("启动失败", f"{type(exc).__name__}: {exc}"[:1800])
                r.destroy()
        except Exception:
            pass
        raise SystemExit(1)


def _main():
    _crumb("启动：开始初始化（DPI）")
    # 看门狗：万一启动过程空转/卡住，20 秒后把调用栈写进 data\logs\启动卡住_堆栈.txt
    _started = {"ok": False}
    _stack_watchdog(None, _started)
    _set_dpi_aware()
    import tkinter as tk

    # 依赖自检：缺失时弹窗提示，而不是静默退出
    _crumb("启动：自检 pymupdf / PIL")
    missing = []
    for mod, pkg in (("pymupdf", "PyMuPDF"), ("PIL", "Pillow")):
        try:
            __import__(mod)
        except Exception:
            missing.append(pkg)
    if missing:
        _crumb("启动：缺组件 -> 弹窗后退出：%s" % "、".join(missing))
        root = tk.Tk()
        root.withdraw()
        from tkinter import messagebox
        messagebox.showerror(
            "缺少运行组件",
            "缺少必要组件：" + "、".join(missing) +
            "\n\n请双击项目目录下的「安装依赖.bat」自动安装，\n"
            "或手动执行：\n  pip install pymupdf pillow")
        root.destroy()
        return

    # 这一步会把 app.config / app.ui_main 全导进来（临时目录探测、主题、
    # 勾选框图标都在这里面），是"卡在导入阶段"时最值得盯的一步。
    _crumb("启动：导入界面模块（app.ui_main）")
    from app import errlog
    from app.ui_main import MainWindow
    try:
        from app.config import TEMP_FIX_NOTE
        _crumb("启动：临时目录状态=%s" % (TEMP_FIX_NOTE or "正常"))
    except Exception:
        pass

    _crumb("启动：创建 Tk 根窗口")
    root = _make_root()
    # 窗口版没有控制台：Tk 回调/子线程里的异常必须收口，否则用户只看到"点了没反应"
    errlog.install_startup_hook()
    try:
        _crumb("启动：开始搭主窗口（打印机/纸盒查询已改成后台，不阻塞这里）")
        app = MainWindow(root)
    except Exception as exc:
        _crumb("启动：搭主窗口失败 -> %s: %s" % (type(exc).__name__, exc))
        _fatal(root, exc)
        return
    _crumb("启动：主窗口建好了，进入事件循环")
    _started["ok"] = True          # 看门狗可以收工了
    _clear_start_mark()            # 本次启动走完了：撤掉"未完成"标记
    errlog.install(root=root, log_fn=app.log)

    # 命令行调用时（带了文件或参数），把界面日志**同步打到控制台**。
    # 2026-10-11：无人值守跑 --start 时控制台一片空白，任务失败/卡住完全看不出来，
    # 排查只能靠猜。日志是界面里的队列投递，最终都会回到 app.log，这里挂一层即可。
    if sys.argv[1:]:
        _ui_log = app.log

        def _log_echo(msg, _orig=_ui_log):
            _orig(msg)
            try:
                print(msg, flush=True)
            except Exception:                                         # noqa: BLE001
                pass
        app.log = _log_echo

    # 上次启动没走完（多半就是"双击没反应"那次）：这次一定要告诉用户，
    # 而不是让它烂在 data\logs 里。弹窗放在事件循环起来之后，别挡住启动。
    if _LAST_START_NOTE:
        app.log("⚠ " + _LAST_START_NOTE.replace("\n", " "))

        def _tell_last_start():
            if os.environ.get("BP_NO_ERROR_DIALOG") or os.environ.get("BP_NO_START_NOTE"):
                return
            try:
                from tkinter import messagebox
                messagebox.showwarning("上次启动没有正常完成", _LAST_START_NOTE, parent=root)
            except Exception:
                pass

        root.after(600, _tell_last_start)

    # 回收上次运行残留的中间文件。
    # `cleanup_stale_temp` 一直存在，但**全项目没有一个调用点**（二轮审查 A4：
    # 机制整体失效，系统临时目录里已经积了 79 个文件 / 16 MB）。
    # 只删 24 小时前的自己生成的中间产物，不会碰正在运行的另一个实例。
    def _cleanup():
        try:
            from app.config import cleanup_stale_temp
            rep: dict = {}
            n = cleanup_stale_temp(report=rep)
            if n:
                app.log(f"已清理上次运行残留的临时文件 {n} 个")
            # 删不掉的残留要说出来（2026-10-11 审计 3-E）：早期在不同权限上下文里
            # 创建的目录会因为 ACL 拒绝而删不掉，以前被静默吞掉，用户只看到
            # data\temp 越来越大却不知道为什么、也不知道该做什么。
            if rep.get("failed"):
                # 按大小选单位：小残留报 MB 会变成"0 MB"，看起来像没占用
                _mb = rep.get("failed_mb", 0) or 0
                _sz = (f"{_mb} MB" if _mb >= 1
                       else f"{rep.get('failed_kb', 0)} KB")
                app.log(f"⚠ 还有 {rep['failed']} 项残留没清掉（约 {_sz}），"
                        "多半是权限不够。可关闭本程序后手动删除 data\\temp 里的这些项："
                        + "、".join(rep.get("samples") or []))
        except Exception as exc:                  # 清理失败不该影响使用
            try:
                app.log(f"临时文件清理未能完成（不影响使用）：{exc}")
            except Exception:
                pass

    root.after(1200, _cleanup)                    # 界面先出来，别让用户等磁盘

    # 补还原默认打印机（2026-10-11 审计，三份报告互证）：
    # 「打印机不可用」抢救时程序会临时改**系统默认打印机**，原来还原只挂在
    # begin/end_office_session 上 —— 也就是**只有用户下一次点「开始任务」才会还原**。
    # 被强杀/断电后，用户从 Word、浏览器打印会一直被「Microsoft Print to PDF」接走，
    # 直到他再开一次任务。现在把它放到启动路径上，第一次运行就把这事了结。
    def _restore_printer():
        try:
            from app import converters
            done = converters.restore_default_printer_if_left()
            if done:
                app.log(f"已把上次临时改动的默认打印机还原成「{done}」")
        except Exception as exc:                  # 还原失败不该影响使用
            try:
                app.log(f"默认打印机补还原未能完成（不影响使用）：{exc}")
            except Exception:
                pass
        try:
            # 同一件事的另一半：临时改过的纸盒/自定义纸型（存在打印机自己的默认
            # DEVMODE 里，恢复失败原来只写一行日志）。见 2026-10-11 审计 S5。
            from app import printer as _printer
            who = _printer.restore_printer_settings_if_left()
            if who:
                app.log(f"已把上次临时改动的打印机设置（纸盒/纸型）还原：「{who}」")
        except Exception as exc:
            try:
                app.log(f"打印机设置补还原未能完成（不影响使用）：{exc}")
            except Exception:
                pass

    root.after(300, _restore_printer)             # 比清理临时文件更早：它影响别的软件打印

    # 命令行：python main.py 文件1 文件2 [选项]
    # 选项：--printer=打印机名  --copies=N  --duplex=单面|双面  --color=彩色|黑白
    #       --paper=A4|A3|跟随原文件  --mode=输出方式  --out=输出.pdf  --start（立即开始）
    #       --about（直接弹「关于」对话框，给自动化验货用）
    files, opts = [], {}
    for a in sys.argv[1:]:
        if a.startswith("--") and "=" in a:
            k, _, v = a[2:].partition("=")
            opts[k.strip().lower()] = v.strip()
        elif a.startswith("--"):
            opts[a[2:].strip().lower()] = "1"
        else:
            files.append(a)
    for k, v in opts.items():
        mapping = {
            "printer": "打印机", "copies": "份数", "duplex": "单双面",
            "color": "色彩", "paper": "纸张", "mode": "输出模式", "out": "输出文件",
        }
        key = mapping.get(k)
        if not key:
            continue
        cur = app.settings.get(key)
        if isinstance(cur, int):
            try:
                v = int(v)
            except Exception:
                continue
        elif isinstance(cur, bool):
            v = v in ("1", "true", "是")
        if k == "duplex" and v not in ("", "单面"):
            v = "双面（长边翻转）"
        app.settings.set(key, v)
        if k == "out":
            # --out=完整路径 是本次任务的一次性指定，要比全局默认的
            # 「合并输出到输入目录」优先；否则脚本指定的路径会被悄悄改到输入文件夹。
            app.settings.set("合并输出到输入目录", False)

    if files:
        app._add(files)

    if opts.get("start"):
        def auto_start():
            if not app.items:
                return
            # ⚠ 命令行批处理最容易踩的坑：**没给 --mode 时沿用上次保存的输出方式**，
            # 而那个方式可能是「发送到打印机」—— 于是脚本一批跑下去，默认打印机
            # 哗哗出纸，用户只是想生成 PDF。这条必须提前喊一嗓子（2026-10-11）。
            _mode = str(app.settings.get("输出模式", "") or "")
            if _mode in ("发送到打印机", "合并为一个 PDF 并打印"):
                _pr = str(app.settings.get("打印机", "") or "（系统默认打印机）")
                app.log(f"⚠ 本次会真的往打印机出纸：输出方式「{_mode}」、打印机「{_pr}」"
                        f"（命令行没给 --mode，沿用了上次保存的输出方式）。"
                        f"只想生成 PDF 的话，请加 --mode=合并打印到同一个 PDF 文件")
            app.log("命令行自动开始任务")
            # skip_confirm：无人值守，不能让"本次不会打印"这类模态确认框挡住
            app.start_job(skip_confirm=True)
        root.after(800, auto_start)

    # 自动化验证用：--about 直接把「关于」对话框弹出来（好让打包后的界面能被截图验货）
    if opts.get("about"):
        def show_about():
            from app.config import APP_VERSION
            from app.ui_dialogs import AboutDialog
            AboutDialog(root, APP_VERSION, app.theme)
        root.after(600, show_about)

    # 自动化验证用：--selfcheck 写一份自检报告然后退出。
    # 打包后有些东西"没带全就是静默失效"（比如 tkinterdnd2 缺库 -> 拖放直接不工作，
    # 界面上没有任何报错），只有跑起来自查一遍才敢说它是好的。
    if opts.get("selfcheck"):
        def run_selfcheck():
            import json
            from pathlib import Path

            from app import printer
            from app.config import (APP_NAME, APP_VERSION, DATA_DIR, IMAGES_DIR,
                                    TOOLS_DIR)
            report = {
                "应用": f"{APP_NAME} {APP_VERSION}",
                "打包运行": bool(getattr(sys, "frozen", False)),
                "拖放可用": bool(getattr(app, "dnd_ok", False)),
                "拖放目标数": len(getattr(app, "dnd_targets", [])),
                "列表列宽": {c: int(app.tree.column(c, "width"))
                          for c in app.tree["displaycolumns"]},
                "列宽合计": sum(int(app.tree.column(c, "width"))
                            for c in app.tree["displaycolumns"]),
                # 自适应列宽（2026-10-10）：每列要多少才不截断、以及有没有被挤到出滚动条
                "列宽需要": {c: int(v) for c, v in app._needed_widths().items()},
                "横向滚动条": bool(app._hsb_shown),
                # 临时目录被程序修过没有（第七轮那个"119 份全部 impl_store 失败"的根因）。
                # 空串 = 系统临时目录正常；有内容 = 当时的坏目录与改用的位置。
                "临时目录修正": getattr(__import__("app.config", fromlist=["x"]),
                                    "TEMP_FIX_NOTE", "")
                if not os.environ.get("BP_SKIP_TEMP_NOTE") else "",
                # 布局实测：默认列宽合计不能超过「列表区宽度」，否则最后一列会被切掉
                "列表区宽度": int(app.tree.winfo_width()),
                "左栏宽度": int(app.left.winfo_width()),
                "右栏宽度": int(app.right.winfo_width()),
                "窗口尺寸": f"{root.winfo_width()}x{root.winfo_height()}",
                "收款码": sorted(p.name for p in Path(IMAGES_DIR).glob("*.png"))
                if Path(IMAGES_DIR).exists() else [],
                "SumatraPDF": (Path(TOOLS_DIR) / "SumatraPDF.exe").exists(),
                "数据目录": str(DATA_DIR),
                "打印机数": len(printer.list_printers()),
                "默认打印机": printer.default_printer(),
            }
            try:
                out = Path(DATA_DIR) / "自检报告.json"
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_text(json.dumps(report, ensure_ascii=False, indent=2),
                               encoding="utf-8")
            except Exception:
                pass
            root.destroy()
        root.after(2800, run_selfcheck)   # 等布局定型再量，否则量到的列宽是初始值

    # 自动化验证用：设置环境变量 BP_AUTOCLOSE=秒数，窗口会自动关闭
    auto = os.environ.get("BP_AUTOCLOSE")
    if auto:
        try:
            root.after(int(float(auto) * 1000), root.destroy)
        except Exception:
            pass

    root.mainloop()


if __name__ == "__main__":
    main()
