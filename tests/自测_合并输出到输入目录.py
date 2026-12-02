# -*- coding: utf-8 -*-
"""「合并输出到输入目录」自测：默认开 / 路径决策 / 真跑一次合并 / 界面置灰。

退出码：0 = 全部通过，1 = 有断言失败。

安全约定：
  · 设置写到临时目录（BP_DATA_DIR），不碰用户真实 data\\设置.json；
  · 只跑「合并打印到同一个 PDF 文件」，不发任何打印作业；
  · 不删用户文件，临时目录用 pid+随机名，跑完留在系统临时目录里。
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import uuid
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.chdir(str(BASE))

# 必须早于 import app.config：init 时就会按 BP_DATA_DIR 建目录/迁移旧目录
_ROOT = Path(tempfile.gettempdir()) / f"bp_samedir_{os.getpid()}_{uuid.uuid4().hex[:6]}"
os.environ["BP_DATA_DIR"] = str(_ROOT / "data")

import pymupdf  # noqa: E402

from app import config, engine  # noqa: E402
from app.models import FileItem, PrintSettings  # noqa: E402

PASSED = 0
FAILED = 0


def check(label: str, got, want=True) -> None:
    global PASSED, FAILED
    if got == want:
        PASSED += 1
        print(f"  [通过] {label}")
    else:
        FAILED += 1
        print(f"  [失败] {label} —— 期望 {want!r}，实际 {got!r}")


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


def main() -> int:
    print("== 「合并输出到输入目录」自测 ==")

    # ---- 1. 默认开启（新装用户什么都不用勾）----
    check("DEFAULT_SETTINGS 里默认开启",
          config.DEFAULT_SETTINGS.get("合并输出到输入目录"), True)
    check("load_settings() 没写过设置时也开启",
          config.load_settings().get("合并输出到输入目录"), True)

    # ---- 2. 路径决策（不碰磁盘的纯逻辑）----
    a = _ROOT / "甲" / "一.pdf"
    b = _ROOT / "乙" / "二.pdf"
    configured = str(_ROOT / "指定输出" / "汇总.pdf")
    ia, ib = FileItem(path=str(a)), FileItem(path=str(b))

    s_off = settings(**{"输出文件": configured, "合并输出到输入目录": False})
    check("选项关闭 → 仍用设置里的完整路径",
          engine.merged_output_path(s_off, [ia, ib]), configured)

    s_on = settings(**{"输出文件": configured, "合并输出到输入目录": True})
    p = engine.merged_output_path(s_on, [ia, ib])
    check("选项开启 → 目录换成第一个输入文件的目录",
          os.path.normcase(p),
          os.path.normcase(str(_ROOT / "甲" / "汇总.pdf")))
    check("选项开启 → 只取文件名，不沿用设置里的目录",
          Path(p).name, "汇总.pdf")
    check("反向顺序后以新的第一个文件为准",
          os.path.normcase(engine.merged_output_path(s_on, [ib, ia])),
          os.path.normcase(str(_ROOT / "乙" / "汇总.pdf")))

    # 压缩包展开出来的文件在程序临时目录里，不能把成品丢进去（会被清理）
    zsrc = FileItem(path=str(config.TMP_DIR / "压缩包_测试" / "里面.pdf"))
    check("输入在临时目录 → 退回原输出位置，不丢进临时目录",
          engine.merged_output_path(s_on, [zsrc]), configured)

    # 输出名和某个源文件同名 → 自动加 (1)，绝不覆盖源文件
    same = _ROOT / "丙" / "汇总.pdf"
    make_pdf(same)
    ic = FileItem(path=str(same))
    p2 = engine.merged_output_path(s_on, [ic])
    check("同名源文件不会被覆盖（自动加 (1)）",
          os.path.normcase(p2),
          os.path.normcase(str(_ROOT / "丙" / "汇总 (1).pdf")))

    # ---- 3. 真跑一次合并：产物落在输入文件夹，而不是设置里的输出文件夹 ----
    in_dir = _ROOT / "实测输入"
    src1 = make_pdf(in_dir / "甲的图.pdf", pages=2, tag="甲")
    src2 = make_pdf(in_dir / "乙的图.pdf", pages=3, tag="乙")
    want_file = in_dir / "合并输出.pdf"
    fallback_file = _ROOT / "指定输出" / "合并输出.pdf"

    s_run = settings(**{
        "输出模式": "合并打印到同一个 PDF 文件",
        "输出文件": str(fallback_file),
        "合并输出到输入目录": True,
    })
    r = engine.Engine([FileItem(path=src1), FileItem(path=src2)], s_run).run()
    outs = [str(x) for x in (r.get("输出") or [])]
    check("引擎回报的输出就在输入文件夹",
          [os.path.normcase(x) for x in outs], [os.path.normcase(str(want_file))])
    check("合并文件确实生成了", want_file.exists(), True)
    check("设置里指定的输出文件夹没有多余产物", fallback_file.exists(), False)
    if want_file.exists():
        d = pymupdf.open(str(want_file))
        n = d.page_count
        d.close()
        check("2 页 + 3 页 = 5 页", n, 5)

    # 关掉之后必须回到老行为
    off_dir = _ROOT / "关闭后的输出"
    off_file = off_dir / "合并输出.pdf"
    s_run2 = settings(**{
        "输出模式": "合并打印到同一个 PDF 文件",
        "输出文件": str(off_file),
        "合并输出到输入目录": False,
    })
    r2 = engine.Engine([FileItem(path=src1)], s_run2).run()
    check("关闭后产物回到设置指定的文件夹", off_file.exists(), True)
    check("关闭后输入文件夹里没有被写入（同名文件除外）",
          (in_dir / "合并输出 (1).pdf").exists(), False)

    # ---- 4. 界面：默认勾上，非合并方式置灰，切到合并方式恢复 ----
    try:
        import tkinter as tk
        from app.ui_main import MainWindow

        root = tk.Tk()
        root.withdraw()
        ui = MainWindow(root)
        root.update_idletasks()
        v = ui.vars.get("合并输出到输入目录")
        w = ui._widgets.get("合并输出到输入目录")
        check("界面上有这个勾，且默认是勾上的",
              bool(v.get()) if v is not None else False, True)
        check("控件已登记（能按输出方式置灰）", w is not None, True)

        def state():
            return str(w.cget("state"))

        mode_var = ui.vars["输出模式"]
        mode_var.set("每个文件单独输出 PDF")
        root.update_idletasks()
        check("单独输出 PDF 时置灰", state(), "disabled")
        mode_var.set("合并打印到同一个 PDF 文件")
        root.update_idletasks()
        check("合并输出时可用", state(), "normal")

        mode_var.set("发送到打印机")
        ui.vars["合并成一个文件输出"].set(True)
        root.update_idletasks()
        check("发送到打印机 + 合并成一个文件输出 → 可用", state(), "normal")
        ui.vars["合并成一个文件输出"].set(False)
        root.update_idletasks()
        check("发送到打印机但不合并 → 置灰", state(), "disabled")
        root.destroy()
    except Exception as exc:                                      # noqa: BLE001
        check("界面测试能跑完", False, True)
        print(f"        （界面测试异常：{type(exc).__name__}: {exc}）")

    print(f"\n结果：通过 {PASSED}，失败 {FAILED}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
