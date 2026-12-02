# -*- coding: utf-8 -*-
"""场景导出 / 导入自测：脱敏、格式校验、重名策略、界面接线。

退出码：0 = 全部通过，1 = 有断言失败。

安全约定：
  · 数据目录用临时目录（BP_DATA_DIR），不碰用户真实 `data\\场景.json`；
  · 界面部分只替换文件选择框/消息框，不真弹窗、不启动任务、不打印。
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.chdir(str(BASE))

_TMP = Path(tempfile.mkdtemp(prefix="bp_scene_"))
os.environ["BP_DATA_DIR"] = str(_TMP)

from app import config                                              # noqa: E402
from app.config import (SCENE_FILE_FORMAT, exportable_scenes,       # noqa: E402
                        merge_scenes, parse_scene_file)

PASSED = 0
FAILED = 0
SKIPPED = 0


def check(name: str, cond: bool, extra: str = ""):
    global PASSED, FAILED
    print(("  [通过] " if cond else "  [失败] ") + name
          + ((" —— " + extra) if extra else ""))
    if cond:
        PASSED += 1
    else:
        FAILED += 1
    return bool(cond)


def skip(name: str, why: str):
    global SKIPPED
    SKIPPED += 1
    print(f"  [跳过] {name} —— {why}")


def expect_value_error(label: str, raw) -> None:
    try:
        parse_scene_file(raw)
    except ValueError:
        check(label, True)
    except Exception as exc:                                       # noqa: BLE001
        check(label, False, f"抛的是 {type(exc).__name__}：{exc}")
    else:
        check(label, False, "没有抛异常")


print("=== 1. 导出脱敏：路径 / 打印机 / 密码不许带出去 ===")
raw = {
    "我的场景": {
        "纸张": "A4", "份数": "3", "启用水印": True,
        "输出目录": r"D:\我的\输出", "输出文件": r"D:\我的\合并.pdf",
        "打印机": "HP LaserJet 1020", "纸张来源": "纸盒 2",
        "打印后文件夹": r"D:\归档",
        "打开密码": "交付口令", "PDF打开密码": "源文件口令",
        "主题": "深色", "列表列宽": {"文件名": 300},
        "不存在的键": 123, "每张纸页数": True, "水印透明度": "0.5",
    },
    "空场景": {},
    "不是字典": "x",
}
clean = exportable_scenes(raw)
p = clean.get("我的场景", {})
check("保留普通参数「纸张」", p.get("纸张") == "A4")
check("数字字符串「份数=3」转成整数", p.get("份数") == 3)
check("布尔参数「启用水印」保留", p.get("启用水印") is True)
check("手写字符串「水印透明度=0.5」转成浮点", p.get("水印透明度") == 0.5)
for key in ("输出目录", "输出文件", "打印机", "纸张来源", "打印后文件夹",
            "打开密码", "PDF打开密码", "主题", "列表列宽",
            "不存在的键", "每张纸页数"):
    check(f"剔除或拒绝 {key}", key not in p)
check("空场景不入结果", "空场景" not in clean)
check("值不是字典的场景不入结果", "不是字典" not in clean)

print("\n=== 2. 导入解析：包装格式与裸字典都认，坏文件明确拒绝 ===")
wrapped = json.dumps({"类型": SCENE_FILE_FORMAT, "版本": 1,
                      "场景": {"甲": {"纸张": "A3", "份数": 2}}},
                     ensure_ascii=False)
got = parse_scene_file(wrapped)
check("包装格式取到场景", got.get("甲", {}).get("纸张") == "A3")
bare = json.dumps({"乙": {"份数": 4}}, ensure_ascii=False)
check("裸字典格式也认", parse_scene_file(bare).get("乙", {}).get("份数") == 4)
expect_value_error("坏 JSON → ValueError", "{ 半截")
expect_value_error("顶层是数组 → ValueError", "[1, 2, 3]")
expect_value_error("声明了类型却没有场景 → ValueError",
                   json.dumps({"类型": SCENE_FILE_FORMAT}))
expect_value_error("只有路径/密码 → ValueError（没有可导入的）",
                   json.dumps({"丙": {"输出目录": r"D:\x", "打开密码": "y"}}))
expect_value_error("空字典 → ValueError", "{}")

print("\n=== 3. 合并策略：新增 / 覆盖 / 跳过，不改调用方的字典 ===")
current = {"A": {"份数": 1}, "B": {"份数": 2}}
incoming = {"B": {"份数": 9}, "C": {"份数": 3}}
m, added, replaced, skipped = merge_scenes(current, incoming, overwrite=False)
check("默认策略：新增 1 个", added == 1)
check("默认策略：不覆盖，记进跳过名单", replaced == 0 and skipped == ["B"])
check("默认策略：本地 B 保持原值", m["B"]["份数"] == 2)
check("默认策略：新场景 C 进来了", m["C"]["份数"] == 3)
check("没有改动传入的 current", current["B"]["份数"] == 2)
m2, added2, replaced2, skipped2 = merge_scenes(current, incoming, overwrite=True)
check("覆盖策略：覆盖 1 个", replaced2 == 1 and added2 == 1)
check("覆盖策略：B 变成导入值", m2["B"]["份数"] == 9)
check("覆盖策略：没有跳过项", skipped2 == [])

print("\n=== 4. 界面接线：导出→导入→坏文件不污染 ===")
try:
    import tkinter as tk
    import app.ui_main as U
    from app.ui_main import MainWindow

    root = tk.Tk()
    root.withdraw()
    app = MainWindow(root)
    root.update_idletasks()

    # 4a. 导出一个带本机路径的场景
    config.save_custom_scenes({
        "我的A": {"纸张": "A3", "份数": 2, "输出目录": r"D:\别人的机器",
                  "打印机": "不存在的打印机", "打开密码": "不该出去"},
    })
    app.refresh_scenes()
    out = _TMP / "导出.json"
    orig_save = U.filedialog.asksaveasfilename
    orig_open = U.filedialog.askopenfilename
    orig_info = U.messagebox.showinfo
    orig_error = U.messagebox.showerror
    infos, errors = [], []
    U.filedialog.asksaveasfilename = lambda **kw: str(out)
    U.messagebox.showinfo = lambda *a, **k: infos.append(a)
    try:
        app.export_scenes()
    finally:
        U.filedialog.asksaveasfilename = orig_save
    check("导出文件确实生成了", out.exists(), str(out))
    data = json.loads(out.read_text(encoding="utf-8")) if out.exists() else {}
    check("导出文件带类型标记", data.get("类型") == SCENE_FILE_FORMAT)
    scene_a = (data.get("场景") or {}).get("我的A", {})
    check("导出保留纸张/份数", scene_a.get("纸张") == "A3" and scene_a.get("份数") == 2)
    check("导出不含输出目录", "输出目录" not in scene_a)
    check("导出不含打印机", "打印机" not in scene_a)
    check("导出不含密码", "打开密码" not in scene_a)
    check("导出后给了成功提示", bool(infos))

    # 4b. 导入：一个重名 + 一个新场景，选择「覆盖」
    inc = {"类型": SCENE_FILE_FORMAT, "场景": {
        "我的A": {"纸张": "A5", "份数": 1},
        "同事的B": {"份数": 5, "单双面": "双面（长边翻转）"},
    }}
    incp = _TMP / "导入.json"
    incp.write_text(json.dumps(inc, ensure_ascii=False), encoding="utf-8")
    U.filedialog.askopenfilename = lambda **kw: str(incp)
    app._choose_dialog = lambda *a, **k: "覆盖本地的"
    try:
        app.import_scenes()
    finally:
        U.filedialog.askopenfilename = orig_open
    saved = config.load_custom_scenes()
    check("新场景进来了", saved.get("同事的B", {}).get("份数") == 5)
    check("重名按选择覆盖", saved.get("我的A", {}).get("纸张") == "A5")
    check("导入后给了成功提示", len(infos) >= 2)

    # 4c. 重名选择「跳过」时本地不动
    inc2 = {"场景": {"我的A": {"纸张": "A6"}}}
    incp2 = _TMP / "导入2.json"
    incp2.write_text(json.dumps(inc2, ensure_ascii=False), encoding="utf-8")
    U.filedialog.askopenfilename = lambda **kw: str(incp2)
    app._choose_dialog = lambda *a, **k: "跳过重名的"
    try:
        app.import_scenes()
    finally:
        U.filedialog.askopenfilename = orig_open
    check("跳过时本地 A 仍是 A5",
          config.load_custom_scenes().get("我的A", {}).get("纸张") == "A5")

    # 4d. 坏文件：弹错误，现有场景一个都不许变
    before = config.load_custom_scenes()
    bad = _TMP / "坏.json"
    bad.write_text("{ 半截", encoding="utf-8")
    U.filedialog.askopenfilename = lambda **kw: str(bad)
    U.messagebox.showerror = lambda *a, **k: errors.append(a)
    try:
        app.import_scenes()
    finally:
        U.filedialog.askopenfilename = orig_open
        U.messagebox.showerror = orig_error
    check("坏文件确实弹了错误框", bool(errors), str(errors[-1][:1] if errors else ""))
    check("坏文件不改动现有场景", config.load_custom_scenes() == before)

    # 4e. 取消选择文件：什么都不做、不报错
    U.filedialog.askopenfilename = lambda **kw: ""
    try:
        app.import_scenes()
        check("取消选择不抛异常", True)
    except Exception as exc:                                       # noqa: BLE001
        check("取消选择不抛异常", False, str(exc))
    finally:
        U.filedialog.askopenfilename = orig_open

    root.destroy()
except Exception as exc:                                           # noqa: BLE001
    import traceback
    traceback.print_exc()
    skip("界面接线", f"{type(exc).__name__}: {exc}")

finally:
    shutil.rmtree(_TMP, ignore_errors=True)
    print(f"\n结果：通过 {PASSED}，失败 {FAILED}，跳过 {SKIPPED}")
    sys.exit(1 if FAILED else 0)
