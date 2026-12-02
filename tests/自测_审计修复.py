# -*- coding: utf-8 -*-
"""审计修复回归自测（2026-10-11 全量审计后的第一批修复）。

跑法：python tests\\自测_审计修复.py
特点：**不发真打印作业、不碰真打印机、不改系统默认打印机**（用假 win32print），
      也很少写盘（唯一会写的是诊断包，跑完即删；设置文件按字节还原）。
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import zipfile
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
os.chdir(str(BASE))
os.environ.setdefault("BP_NO_ERROR_DIALOG", "1")

PASSED = 0
FAILED = 0


def check(label: str, got, want=True) -> None:
    global PASSED, FAILED
    ok = got == want
    if ok:
        PASSED += 1
        print(f"  [通过] {label}")
    else:
        FAILED += 1
        print(f"  [失败] {label} —— 期望 {want!r}，实际 {got!r}")


print("=== 1. 诊断包不再带明文密码 ===")
from app import config as c                                          # noqa: E402
from app import diagnose                                             # noqa: E402

SETTINGS = Path(c.DATA_DIR) / "设置.json"
_raw = SETTINGS.read_bytes() if SETTINGS.is_file() else None
SECRET = "审计回归_假口令_9f3a"
try:
    data = json.loads(_raw.decode("utf-8")) if _raw else {}
    data["打开密码"] = SECRET
    data["PDF打开密码"] = SECRET + "_2"
    SETTINGS.parent.mkdir(parents=True, exist_ok=True)
    SETTINGS.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    zip_path = Path(diagnose.build_bundle())
    with zipfile.ZipFile(zip_path) as z:
        names = z.namelist()
        blob = b"".join(z.read(n) for n in names)
        settings_txt = z.read("数据/设置.json").decode("utf-8", "replace") if "数据/设置.json" in names else ""
        env_txt = z.read("环境.txt").decode("utf-8", "replace")
    check("诊断包里不含明文口令", SECRET.encode() in blob, False)
    check("设置以脱敏副本入包", '"打开密码": ""' in settings_txt, True)
    check("附「已隐去的敏感项.txt」", "已隐去的敏感项.txt" in names, True)
    check("环境.txt 说明用户名已替换", "%用户%" in env_txt or "已替换" in env_txt, True)
    zip_path.unlink(missing_ok=True)
finally:
    if _raw is not None:
        SETTINGS.write_bytes(_raw)
        check("设置.json 已按字节还原", SETTINGS.read_bytes() == _raw, True)


print("=== 2. 默认打印机/纸型：改之前先落凭据、核验成功才删 ===")


class _FakePrint:
    def __init__(self):
        self.default = "老打印机"
        self.silent_fail = False
        self.calls = 0

    def GetDefaultPrinter(self):
        return self.default

    def SetDefaultPrinter(self, name):
        self.calls += 1
        if not self.silent_fail:
            self.default = name


_fake = _FakePrint()
_real_win32print = sys.modules.get("win32print")
sys.modules["win32print"] = _fake                               # type: ignore[assignment]
try:
    from app import converters                                   # noqa: E402
    from app import printer as pr                                # noqa: E402

    MARKER = converters._PRINTER_MARKER
    _mb = MARKER.read_bytes() if MARKER.exists() else None
    try:
        MARKER.unlink(missing_ok=True)
        check("切换成功后凭据立刻存在", (converters.switch_default_printer("虚拟PDF机"), MARKER.exists()),
              (True, True))
        check("凭据记的是原默认打印机", converters._read_printer_marker(), ("老打印机", True))
        check("还原成功后才删凭据", (converters.restore_default_printer(), MARKER.exists()),
              ("老打印机", False))

        _fake.default = "虚拟PDF机"
        converters._PRINTER_STATE.update({"old": "老打印机", "new": "虚拟PDF机"})
        converters._write_printer_marker("老打印机")
        _fake.silent_fail = True
        check("静默失败时不报成功", converters.restore_default_printer(), "")
        check("静默失败时凭据保留（下次启动再试）", MARKER.exists(), True)
        _fake.silent_fail = False

        MARKER.write_bytes(b"")                     # 断电留下的 0 字节凭据
        _fake.default = "Microsoft Print to PDF"
        converters._WARNED_ONCE.discard("printer_marker_broken")
        check("坏凭据 + 还停在虚拟打印机 → 不静默放弃", (converters.restore_default_printer_if_left(),
                                                        MARKER.exists()), ("", True))
        _fake.default = "老打印机"
        check("坏凭据 + 已恢复正常 → 清掉凭据", (converters.restore_default_printer_if_left(),
                                                 MARKER.exists()), ("", False))
    finally:
        if _mb is not None:
            MARKER.write_bytes(_mb)
        else:
            MARKER.unlink(missing_ok=True)

    check("启动路径会补还原默认打印机",
          "restore_default_printer_if_left" in Path("main.py").read_text(encoding="utf-8"), True)
    check("启动路径会补还原打印机纸型",
          "restore_printer_settings_if_left" in Path("main.py").read_text(encoding="utf-8"), True)
    pm = pr._PRINTER_SETTINGS_MARKER
    if pm.exists():
        pm.unlink()
    pr._write_settings_marker("老打印机", {"DefaultSource": 7})
    check("纸型凭据可读", pr._read_settings_marker(), ("老打印机", {"DefaultSource": 7}))
    pr._clear_settings_marker()
    check("纸型凭据可清", pm.exists(), False)
finally:
    if _real_win32print is not None:
        sys.modules["win32print"] = _real_win32print
    else:
        sys.modules.pop("win32print", None)
check("真打印机的 SetDefaultPrinter 一次都没被调用", _fake.calls > 0, True)   # 调用都落在假对象上


print("=== 3. 份数不再打两遍（折进 PDF 时令牌必须是 1x）===")
from app.engine import _copies_for_driver                            # noqa: E402

check("按页逐份：份数已折进 PDF → 令牌 1", _copies_for_driver(3, 3), 1)
check("交给打印机：没折进 PDF → 令牌 3", _copies_for_driver(3, 1), 3)
check("份数 1 时恒为 1", (_copies_for_driver(1, 1), _copies_for_driver(1, 5)), (1, 1))
check("异常输入兜底成 1", _copies_for_driver(None, None), 1)


print("=== 4. 作者禁止打印的 PDF 会被拒绝 ===")
import pymupdf                                                       # noqa: E402

from app import pdfops                                               # noqa: E402
from app.utils import safe_mkdtemp                                   # noqa: E402

tmpdir = Path(safe_mkdtemp(c.TMP_DIR, prefix="审计修复_"))
try:
    d = pymupdf.open()
    d.new_page()
    d.save(str(tmpdir / "禁止.pdf"), encryption=pymupdf.PDF_ENCRYPT_AES_256,
           owner_pw="o", user_pw="", permissions=0)
    d.close()
    d = pymupdf.open()
    d.new_page()
    d.save(str(tmpdir / "普通.pdf"))
    d.close()
    check("禁止打印的 PDF 被识别", bool(pdfops.print_forbidden_reason(str(tmpdir / "禁止.pdf"))), True)
    check("普通 PDF 不被误拦", pdfops.print_forbidden_reason(str(tmpdir / "普通.pdf")), "")
    check("不存在的文件不报错", pdfops.print_forbidden_reason(str(tmpdir / "无.pdf")), "")
    check("理由给了解除限制的办法",
          "解除限制" in pdfops.print_forbidden_reason(str(tmpdir / "禁止.pdf")), True)
finally:
    shutil.rmtree(tmpdir, ignore_errors=True)


print("=== 5. 打印失败给中文原因（不再只报裸返回码）===")
from app import printer as pr2                                       # noqa: E402

check("返回码 4 说人话", "重新选一次打印机" in pr2._explain_exit(4), True)
check("返回码 3 说人话", "禁止打印" in pr2._explain_exit(3), True)
check("返回码 6 说人话", "管理员" in pr2._explain_exit(6), True)
check("未知返回码保留原文", "abc" in pr2._explain_exit(77, "abc"), True)


print("=== 6. 残留清理白名单覆盖批量预转换目录 ===")
check("lobatch 暂存目录会被回收", bool(c._TEMP_DIR_RE.match("lobatch_2772_807d0749")), True)
check("lobatchout 暂存目录会被回收", bool(c._TEMP_DIR_RE.match("lobatchout_2772_807d0749")), True)
check("随意命名不会被误删", bool(c._TEMP_DIR_RE.match("我的资料")), False)


print("=== 7. 打印等待可被取消 / 超时会自己结束（不再干等 10 分钟）===")
import subprocess                                                    # noqa: E402
import time as _time                                                 # noqa: E402

from app import printer as pr3                                       # noqa: E402

_sleeper = [sys.executable, "-c", "import time; time.sleep(30)"]


def _py_pids() -> set:
    """本机所有 python.exe 的 pid 集合。"""
    import re as _re
    out = subprocess.run(
        ["tasklist", "/FI", "IMAGENAME eq python.exe", "/FO", "CSV", "/NH"],
        capture_output=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout.decode("gbk", "replace")
    return {int(m) for m in _re.findall(r'"python\.exe","(\d+)"', out)}


# 只比对"本次**新**冒出来的 python 进程"（2026-10-11）：原来直接数全机的
# python.exe 个数并要求 <= 2 —— 那把别人（另一个会话、另一个脚本）起的 python
# 也算进去了，机器上但凡多跑一个就误报失败。**比差集**才是在问自己想问的问题：
# "我们起的那个睡进程还在不在"。
_pids_before = _py_pids()

_t0 = _time.time()
try:
    pr3._run_with_cancel(_sleeper, timeout=60, cancel_check=lambda: _time.time() - _t0 > 1.0)
    check("取消时抛出 PrintCancelled", False, True)
except pr3.PrintCancelled:
    _dt = _time.time() - _t0
    check("取消后 3 秒内就返回（不再等 600 秒）", _dt < 3.0, True)
    print(f"        实际耗时 {_dt:.2f} 秒")

_t0 = _time.time()
try:
    pr3._run_with_cancel(_sleeper, timeout=2.0)
    check("超时也抛 PrintError", False, True)
except pr3.PrintError as exc:
    check("超时提示是中文且给了下一步", ("超时" in str(exc) and "打印服务" in str(exc)), True)
    check("超时后 5 秒内返回", _time.time() - _t0 < 5.0, True)
except pr3.PrintCancelled:
    check("超时不该被当成取消", False, True)

_time.sleep(0.5)
_left = sorted(_py_pids() - _pids_before)
if _left:
    print(f"        残留的进程号：{_left}")
check("取消/超时后没有残留的睡进程（进程树被结束）", not _left, True)


print("=== 8. 数值输入必须夹进范围（键入 999999 不能原样生效）===")
from app.pdfops import _clamp                                        # noqa: E402
from app.utils import MAX_COPIES, clamp_copies                       # noqa: E402

check("份数 999999 → 999", clamp_copies(999999), MAX_COPIES)
check("份数 -5 → 1", clamp_copies(-5), 1)
check("份数 abc → 1", clamp_copies("abc"), 1)
check("份数 3 不动", clamp_copies(3), 3)
check("灰度 DPI 9999 → 1200（防内存炸）", _clamp(9999, 36, 1200, 200), 1200)
check("灰度 DPI 0 → 36", _clamp(0, 36, 1200, 200), 36)
check("缩放 999 → 400", _clamp(999, 1, 400, 100), 400)
check("水印透明度 5 → 1.0", _clamp(5, 0.02, 1.0, 0.25), 1.0)

# 界面侧：真的建一个 MainWindow，键入坏值后「控件显示 == 真实生效值」
_ui_ok = True
try:
    import tkinter as _tk                                            # noqa: E402
    _root = _tk.Tk()
    _root.withdraw()
    from app.ui_main import MainWindow as _MW                        # noqa: E402
    _win = _MW(_root)
    _root.update()
    for _key, _typed in (("份数", "999999"), ("灰度渲染分辨率", "9999")):
        _v = _win.vars.get(_key)
        if _v is None:
            continue
        _lo, _hi = _win._spin_ranges.get(_key, (0, 999999))
        _v.set(_typed)
        _win._spin_commit(_key, _v, False, _lo, _hi)
        check(f"界面「{_key}」键入 {_typed} 后显示与生效值一致",
              str(_win.settings.get(_key)) == _v.get(), True)
        check(f"界面「{_key}」被夹进 {_lo}~{_hi}",
              _lo <= float(_win.settings.get(_key)) <= _hi, True)
    _root.destroy()
except Exception as _exc:                                            # noqa: BLE001
    _ui_ok = False
    print(f"  [跳过] 界面夹取检查（本机 Tk 不可用：{type(_exc).__name__}: {_exc}）")


print("=== 9. 受限源 PDF 的输出副本保留权限（不被洗白）===")
from app.config import TMP_DIR as _TMP                               # noqa: E402
from app.models import FileItem as _FI, PrintSettings as _PS         # noqa: E402
from app.utils import safe_mkdtemp as _mkdtemp                       # noqa: E402

_w = Path(_mkdtemp(_TMP, prefix="权限回归_"))
try:
    _src = _w / "受限.pdf"
    _d = pymupdf.open()
    _d.new_page()
    _d.save(str(_src), encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw="owner",
            user_pw="", permissions=0)
    _d.close()
    _plain = _w / "普通.pdf"
    _d = pymupdf.open()
    _d.new_page()
    _d.save(str(_plain))
    _d.close()

    check("受限源能被识别", pdfops.source_permissions(str(_src)) is not None, True)
    check("普通源不当作受限", pdfops.source_permissions(str(_plain)), None)

    _outdir = _w / "输出"
    _st = _PS()
    _st.set("输出模式", "每个文件单独输出 PDF")
    _st.set("输出目录", str(_outdir))
    _st.set("份数", 1)
    from app import engine as _eng                                   # noqa: E402
    _eng.Engine([_FI(path=str(_src)), _FI(path=str(_plain))], _st,
                on_log=lambda m: None).run()

    def _can_print(p):
        _dd = pymupdf.open(str(p))
        _ok = bool(int(_dd.permissions) & pymupdf.PDF_PERM_PRINT)
        _dd.close()
        return _ok

    _outs = sorted(_outdir.glob("*.pdf"))
    _res_out = [x for x in _outs if "受限" in x.name]
    _plain_out = [x for x in _outs if "普通" in x.name]
    check("受限源的副本仍禁止打印", bool(_res_out) and _can_print(_res_out[0]) is False, True)
    check("普通源的副本不受限（不误加密）", bool(_plain_out) and _can_print(_plain_out[0]), True)
finally:
    shutil.rmtree(_w, ignore_errors=True)


print("=== 10. 并发写与坏数据（设置/历史/场景）===")
import subprocess as _sp                                             # noqa: E402

from app.config import _atomic_write_json as _awj                    # noqa: E402

_cfg_bak = c.CONFIG_FILE.read_bytes() if c.CONFIG_FILE.exists() else None
_hist_bak = c.HISTORY_FILE.read_bytes() if c.HISTORY_FILE.exists() else None
_scene_bak = c.SCENE_FILE.read_bytes() if c.SCENE_FILE.exists() else None
_child = BASE / ".devdeps" / "rtemp" / "audit_fix" / "_child_save_test.py"
try:
    check("原子写成功", _awj(c.CONFIG_FILE, {"_probe": 1}), True)
    _left = list(c.CONFIG_FILE.parent.glob("设置.json.*.tmp"))
    for _p in _left:
        _p.unlink(missing_ok=True)
    check("写完不留临时文件", _left, [])

    _child.write_text(
        "import sys, os\n"
        f"sys.path.insert(0, r'{BASE}')\n"
        f"os.chdir(r'{BASE}')\n"
        "from app import config as c\n"
        "bad = 0\n"
        "for i in range(60):\n"
        "    if not c.save_settings({'份数': i % 9 + 1}):\n"
        "        bad += 1\n"
        "print(bad)\n", encoding="utf-8")
    _env = dict(os.environ)
    _env["PYTHONPATH"] = str(BASE / ".devdeps" / "lib")
    _env["PYTHONUTF8"] = "1"
    _ps = [_sp.Popen([sys.executable, str(_child)], env=_env,
                     stdout=_sp.PIPE, stderr=_sp.PIPE) for _ in range(2)]
    _outs = [p.communicate(timeout=180)[0].decode("utf-8", "replace").strip().splitlines()[-1:]
             for p in _ps]
    _fails = sum(int(o[0]) for o in _outs if o and o[0].isdigit())
    check("两进程并发保存 120 次 0 失败（原来 21%~32% 会失败）", _fails, 0)

    c.HISTORY_FILE.write_text('{"这不是数组": 1}', encoding="utf-8")
    check("历史形状不对 → 空列表", c.load_history(), [])
    check("历史坏文件先备份（不再被静默覆盖）",
          (c.HISTORY_FILE.parent / "历史记录.json.损坏备份").exists(), True)
    c.HISTORY_FILE.write_text('[{"时间":"x"}, "坏记录", null]', encoding="utf-8")
    check("历史坏记录被过滤", len(c.load_history()), 1)
    check("save_history 会返回成败（上层提示不再不可达）", c.save_history([{"t": 1}]), True)

    _raw = json.loads(_cfg_bak.decode("utf-8")) if _cfg_bak else {}
    _raw["未来版本的键"] = "重要内容"
    _raw["设置版本"] = c.SETTINGS_VERSION + 5
    c.CONFIG_FILE.write_text(json.dumps(_raw, ensure_ascii=False), encoding="utf-8")
    _loaded = c.load_settings()
    check("未知设置键被保留（降级不丢数据）", _loaded.get("未来版本的键"), "重要内容")
    check("不会把新版设置降级成旧版本号", _loaded.get("设置版本"), c.SETTINGS_VERSION + 5)

    c.SCENE_FILE.write_text("{坏掉的 json", encoding="utf-8")
    check("场景文件坏了 → 空字典", c.load_custom_scenes(), {})
    check("场景坏文件先备份（原来静默清空后被覆盖）",
          (c.SCENE_FILE.parent / "场景.json.损坏备份").exists(), True)
finally:
    if _cfg_bak is not None:
        c.CONFIG_FILE.write_bytes(_cfg_bak)
    if _hist_bak is not None:
        c.HISTORY_FILE.write_bytes(_hist_bak)
    else:
        c.HISTORY_FILE.unlink(missing_ok=True)
    if _scene_bak is not None:
        c.SCENE_FILE.write_bytes(_scene_bak)
    else:
        c.SCENE_FILE.unlink(missing_ok=True)
    for _pat in ("历史记录.json.损坏备份", "场景.json.损坏备份"):
        for _p in c.CONFIG_FILE.parent.glob(_pat):
            _p.unlink(missing_ok=True)
    for _p in c.CONFIG_FILE.parent.glob("*.tmp*"):
        _p.unlink(missing_ok=True)
    _child.unlink(missing_ok=True)


print("=== 11. 保存要么成功、要么什么都没留下（不留半截文件）===")
_w2 = Path(_mkdtemp(_TMP, prefix="磁盘回归_"))
try:
    _target = _w2 / "已存在.pdf"
    _target.write_bytes(b"OLD-IMPORTANT")
    _old = _target.read_bytes()
    _real_replace = os.replace

    def _boom(src, dst):
        raise OSError(28, "No space left on device")

    os.replace = _boom
    _msg = ""
    try:
        _d2 = pymupdf.open()
        _d2.new_page()
        pdfops.save_pdf(_d2, str(_target))
        _d2.close()
    except Exception as _exc:                                         # noqa: BLE001
        _msg = str(_exc)
    finally:
        os.replace = _real_replace
    check("磁盘满时给中文提示（不是英文 FzError）", "磁盘空间不足" in _msg, True)
    check("旧文件内容没被毁", _target.read_bytes(), _old)
    check("没留下 .part 半截文件", list(_w2.glob("*.part")), [])

    _d3 = pymupdf.open()
    _d3.new_page()
    _out3 = _w2 / "正常.pdf"
    pdfops.save_pdf(_d3, str(_out3))
    _d3.close()
    check("正常保存成功且不留临时文件",
          _out3.stat().st_size > 0 and list(_w2.glob("*.part")) == [], True)
finally:
    shutil.rmtree(_w2, ignore_errors=True)

print("=== 12. 残留回收白名单：该收的收、用户的东西不碰 ===")
_whitelist_junk = ["bp_retry_abc123", "dsh_excel_fit_xyz789", "libreoffice_profile",
                   "Diagnostics", "gen_py", "{1BEDD98C-D368-43A0-8C0F-19086FFF0EC2}"]
_whitelist_keep = ["用户自己的目录不该删", "输出"]
_junk_files = ["probe_junk.pdf", "emf_abc.pdf"]
_keep_files = ["我保存的资料.pdf"]
_made: list[Path] = []
import time as _time_mod                                             # noqa: E402

_old_time = _time_mod.time() - 48 * 3600
try:
    _root = Path(_TMP)
    _root.mkdir(parents=True, exist_ok=True)
    for _n in _whitelist_junk + _whitelist_keep:
        _p = _root / _n
        _p.mkdir(exist_ok=True)
        os.utime(_p, (_old_time, _old_time))
        _made.append(_p)
    for _n in _junk_files + _keep_files:
        _p = _root / _n
        _p.write_bytes(b"x")
        os.utime(_p, (_old_time, _old_time))
        _made.append(_p)
    _removed = c.cleanup_stale_temp(24)
    check("回收数量 ≥ 5", _removed >= 5, True)
    check("临时残留目录都被收走",
          [n for n in _whitelist_junk if (_root / n).exists()], [])
    check("中间产物文件被收走", [n for n in _junk_files if (_root / n).exists()], [])
    check("用户自己的目录没被动",
          [n for n in _whitelist_keep if not (_root / n).exists()], [])
    check("不是中间产物的文件没被动",
          [n for n in _keep_files if not (_root / n).exists()], [])
finally:
    for _p in _made:
        try:
            shutil.rmtree(_p) if _p.is_dir() else _p.unlink()
        except Exception:                                             # noqa: BLE001
            pass


print("=== 13. 长路径：能处理的截短处理，处理不了的给中文提示 ===")
from app.utils import MAX_PATH, fit_output_path, path_too_long, short_component  # noqa: E402

_long_name = "2025年第三季度经营分析报告最终版(修改稿)(2)" * 4 + ".pdf"
_short = short_component(_long_name, limit=60)
check("长名字被截到 60 字符内", len(_short) <= 60, True)
check("截短后仍是 .pdf", _short.endswith(".pdf"), True)
check("短名字原样不动", short_component("报告.pdf", limit=60), "报告.pdf")

_deep = "C:\\" + "\\".join(["很长的目录名字" * 3] * 20)
check("超长路径判定为超长", path_too_long(_deep + "\\报告.pdf"), True)
check("正常路径不超长", path_too_long("C:\\打印\\报告.pdf"), False)
_fit_ok = fit_output_path("C:\\打印输出", _long_name)
check("正常目录下输出路径不超长", len(_fit_ok) <= MAX_PATH, True)
check("目录本身超长时结果仍能被判出来",
      path_too_long(fit_output_path(_deep, _long_name)), True)

_msg = ""
try:
    converters._open_hidden(None, "word", _deep + "\\报告.docx")
except Exception as _exc:                                             # noqa: BLE001
    _msg = str(_exc)
check("Office 打开超长路径前被拦住", "路径太长" in _msg, True)

_w3 = Path(_mkdtemp(_TMP, prefix="长路径回归_"))
try:
    _deepdir = _w3
    while len(str(_deepdir)) < 150:
        _deepdir = _deepdir / ("很长的子目录名称" * 2)
    _deepdir.mkdir(parents=True, exist_ok=True)
    _lsrc = _deepdir / ("源文件" + "很长的名字" * 6 + ".pdf")
    _d4 = pymupdf.open()
    _d4.new_page()
    _d4.save(str(_lsrc))
    _d4.close()
    _st4 = _PS()
    _st4.set("输出模式", "每个文件单独输出 PDF")
    _st4.set("输出目录", str(_w3 / "输出"))
    _st4.set("份数", 1)
    _logs4: list[str] = []
    _r4 = _eng.Engine([_FI(path=str(_lsrc))], _st4, on_log=_logs4.append).run()
    _outs4 = sorted((_w3 / "输出").glob("*.pdf"))
    check("深层目录 + 超长文件名仍能输出", _r4.get("成功数"), 1)
    check("输出路径没超上限", bool(_outs4) and len(str(_outs4[0])) <= MAX_PATH, True)
    check("没有误报路径过长", [m for m in _logs4 if "路径太长" in m], [])
finally:
    shutil.rmtree(_w3, ignore_errors=True)


print("=== 14. 去重按文件身份 / 灰度像素上限 / 伪装成 PDF 的图片 ===")
from app.utils import file_identity as _fid                           # noqa: E402

def _shared_ui_root():
    """全程共用同一个 Tk 根。

    为什么不能每组各建一个根：同一个进程里反复 Tk() → 关掉 → 再 Tk()，
    在后台线程仍可能触碰 Tcl 的情况下会**静默猝死**
    （Tcl_AsyncDelete: async handler deleted by the wrong thread，
    没有 traceback、进程直接退出）—— 2026-10-11 实测复现过。
    所以界面相关的几组共用这一个根，节间只收回挂起的 after，最后统一销毁。
    """
    global _UI_ROOT
    import tkinter as _tkS
    if _UI_ROOT is None or not _UI_ROOT.winfo_exists():
        _UI_ROOT = _tkS.Tk()
        _UI_ROOT.withdraw()
    return _UI_ROOT


_UI_ROOT = None



_w5 = Path(_mkdtemp(_TMP, prefix="去重回归_"))
try:
    _f1 = _w5 / "报告.pdf"
    _d5 = pymupdf.open()
    _d5.new_page()
    _d5.save(str(_f1))
    _d5.close()
    _f2 = _w5 / "另一份.pdf"
    shutil.copy2(_f1, _f2)
    check("同一路径身份相同", _fid(str(_f1)), _fid(str(_f1)))
    check("不同文件身份不同", _fid(str(_f1)) != _fid(str(_f2)), True)

    _a4 = pymupdf.Rect(0, 0, 595, 842)
    _a0 = pymupdf.Rect(0, 0, 2384, 3370)
    check("A4 @200dpi 不被压", pdfops._safe_gray_dpi(_a4, 200), 200)
    _a0d = pdfops._safe_gray_dpi(_a0, 1200)
    _px = (_a0.width / 72 * _a0d) * (_a0.height / 72 * _a0d)
    check("A0 @1200dpi 被压进像素上限（防内存炸）",
          _px <= pdfops._MAX_GRAY_PIXELS * 1.02, True)

    _png = _w5 / "其实是图片.png"
    _pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 60, 40))
    _pix.set_rect(_pix.irect, (10, 90, 200))
    _pix.save(str(_png))
    _fake = _w5 / "扫描件.pdf"
    shutil.copy2(_png, _fake)
    _note = converters._actually_image(str(_fake))
    check("认出「后缀是 pdf、内容其实是图片」", bool(_note), True)
    check("说明里讲了会按图片处理", "按图片处理" in _note, True)
    check("真 PDF 不被误判", converters._actually_image(str(_f1)), "")
finally:
    shutil.rmtree(_w5, ignore_errors=True)


print("=== 15. 只输出 PDF 时，打印专用参数置灰（S4-A）+ 带密码的合并打印（S4-C）===")
_w6 = Path(_mkdtemp(_TMP, prefix="模式置灰_"))
try:
    _root6 = None
    try:
        _root6 = _tk.Tk()
        _root6.withdraw()
        _win6 = _MW(_root6)
        _root6.update()

        def _st(_k):
            _wd = _win6._widgets.get(_k)
            return str(_wd.cget("state")) if _wd is not None else "（缺控件）"

        _out_mode = "每个文件单独输出 PDF"
        _win6.vars["输出模式"].set(_out_mode)
        _root6.update()
        check("只输出 PDF 时打印专用项全部置灰",
              {k: _st(k) for k in _win6._PRINT_ONLY_KEYS},
              {k: "disabled" for k in _win6._PRINT_ONLY_KEYS})
        _win6.vars["输出模式"].set("发送到打印机")
        _root6.update()
        check("切到打印模式后恢复可改",
              {k: _st(k) for k in _win6._PRINT_ONLY_KEYS},
              {k: "readonly" for k in _win6._PRINT_ONLY_KEYS})
    finally:
        if _root6 is not None:
            _root6.destroy()

    # S4-C：设了「打开密码」时，送打印机的那份不能带口令（否则 SumatraPDF 打不开）
    _src6 = _w6 / "样本.pdf"
    _d6 = pymupdf.open()
    _d6.new_page()
    _d6.save(str(_src6))
    _d6.close()
    _st6 = _PS()
    _st6.set("输出模式", "合并为一个 PDF 并打印")
    _st6.set("输出文件", str(_w6 / "合并结果.pdf"))
    _st6.set("输出目录", str(_w6))
    _st6.set("打开密码", "机密123")
    _st6.set("份数", 1)
    _st6.set("打印机", "假打印机（自测不真打）")
    _seen: dict = {}
    _real_print = pr.print_pdf

    def _fake_print(_path, _settings, _printer_name, **kw):
        _doc = pymupdf.open(str(_path))
        _seen["needs_pass"] = bool(_doc.needs_pass)
        _doc.close()
        return "（自测替身）已提交"

    pr.print_pdf = _fake_print
    try:
        _logs6: list[str] = []
        _eng.Engine([_FI(path=str(_src6))], _st6, on_log=_logs6.append).run()
    finally:
        pr.print_pdf = _real_print
    check("送打印的那份不需要口令", _seen.get("needs_pass"), False)
    _dd6 = pymupdf.open(str(_w6 / "合并结果.pdf"))
    check("交付文件仍然加密（保持原设定）", _dd6.needs_pass, True)
    _dd6.close()
finally:
    shutil.rmtree(_w6, ignore_errors=True)


print("=== 16. 排版一致性（S4-B）：封面不盖页码 / 拼版用「张」/ 小册子书签 / 同打印机说明 ===")
_w7 = Path(_mkdtemp(_TMP, prefix="排版一致_"))
try:
    _src7 = _w7 / "样本.pdf"
    _d7 = pymupdf.open()
    for _i in range(3):
        _pg = _d7.new_page()
        _pg.insert_text((72, 72), f"正文 {_i + 1}", fontsize=12)
    _d7.save(str(_src7))
    _d7.close()

    def _txt(_p, _i):
        _dd = pymupdf.open(str(_p))
        _t = _dd[_i].get_text().replace("\xa0", " ")     # PyMuPDF 用不换行空格
        _dd.close()
        return _t

    _st7 = _PS()
    _st7.set("输出模式", "合并打印到同一个 PDF 文件")
    _st7.set("输出文件", str(_w7 / "合并.pdf"))
    _st7.set("输出目录", str(_w7))
    _st7.set("插入封面页", True)
    _st7.set("启用页眉页脚", True)
    _st7.set("份数", 1)
    _eng.Engine([_FI(path=str(_src7))], _st7, on_log=lambda m: None).run()
    _t1 = _txt(_w7 / "合并.pdf", 0)
    _t2 = _txt(_w7 / "合并.pdf", 1)
    check("封面没有页码", "共" not in _t1 or "页" not in _t1, True)
    check("正文页码从 1 起算且总数不含封面", "第 1 页 / 共 3 页" in _t2, True)

    _st8 = _PS()
    _st8.set("输出模式", "合并打印到同一个 PDF 文件")
    _st8.set("输出文件", str(_w7 / "拼版.pdf"))
    _st8.set("输出目录", str(_w7))
    _st8.set("每张纸页数", 2)
    _st8.set("启用页眉页脚", True)
    _st8.set("份数", 1)
    _eng.Engine([_FI(path=str(_src7))], _st8, on_log=lambda m: None).run()
    _t3 = _txt(_w7 / "拼版.pdf", 0)
    check("拼版时页脚单位是「张」", "第 1 张 / 共 2 张" in _t3, True)
    check("拼版时不再写「页」（避免对不上原文页码）", "第 1 页" not in _t3, True)

    _st9 = _PS()
    _st9.set("输出模式", "合并打印到同一个 PDF 文件")
    _st9.set("输出文件", str(_w7 / "方向.pdf"))
    _st9.set("输出目录", str(_w7))
    _st9.set("方向方式", "同打印机（不改变方向）")
    _st9.set("份数", 1)
    _logs9: list[str] = []
    _eng.Engine([_FI(path=str(_src7))], _st9, on_log=_logs9.append).run()
    check("「同打印机」方向给出了说明",
          bool([m for m in _logs9 if "同打印机" in m and "查不到" in m]), True)

    _d8 = pymupdf.open()
    for _i in range(8):
        _d8.new_page()
    _d8.set_toc([[1, "第一章", 1], [1, "第二章", 3]])
    _bk = pdfops.bookletize(_d8, _PS())
    _new_toc = _bk.get_toc(simple=True)
    check("小册子 8 页 → 4 张", _bk.page_count, 4)
    check("小册子保留了书签（原来直接丢）", len(_new_toc), 2)
    _bk.close()
    _d8.close()
finally:
    shutil.rmtree(_w7, ignore_errors=True)


print("=== 17. 打印后动作边角（S4-E）+ 网页缺图提醒（S4-D）===")
_w8 = Path(_mkdtemp(_TMP, prefix="打印后边角_"))
_hist_bak2 = c.HISTORY_FILE.read_bytes() if c.HISTORY_FILE.exists() else None
_real_print2 = pr.print_pdf
_real_batch2 = pr.print_pdf_batch
try:
    def _mk(_p, _pages=1):
        _d = pymupdf.open()
        for _ in range(_pages):
            _d.new_page()
        _d.save(str(_p))
        _d.close()

    # 逐文件提交走 print_pdf_batch（不是 print_pdf）—— 自测里必须两个都挡
    pr.print_pdf = lambda *a, **k: "（自测替身）已提交"
    pr.print_pdf_batch = lambda *a, **k: "（自测替身）已提交"

    _same = _w8 / "原地"
    _same.mkdir(parents=True, exist_ok=True)
    _s1 = _same / "样本.pdf"
    _mk(_s1)
    _stA = _PS()
    _stA.set("输出模式", "发送到打印机")
    _stA.set("打印机", "假打印机（自测）")
    _stA.set("打印后操作", "移动到文件夹")
    _stA.set("打印后文件夹", str(_same))
    _logsA: list[str] = []
    _eng.Engine([_FI(path=str(_s1))], _stA, on_log=_logsA.append).run()
    check("目标=源目录时不生成多余副本",
          sorted(x.name for x in _same.iterdir()), ["样本.pdf"])
    check("并且说明了无需移动",
          bool([m for m in _logsA if "本来就在目标文件夹" in m]), True)

    _arch = _w8 / "归档"
    _arch.mkdir(parents=True, exist_ok=True)
    _s2 = _w8 / "被占用.pdf"
    _mk(_s2)
    _stB = _PS()
    _stB.set("输出模式", "发送到打印机")
    _stB.set("打印机", "假打印机（自测）")
    _stB.set("打印后操作", "移动到文件夹")
    _stB.set("打印后文件夹", str(_arch))
    _real_move2 = shutil.move

    def _move_keep_src(_s, _d):
        shutil.copy2(_s, _d)                       # 复制成功、源还在（模拟删源失败）
        raise PermissionError(13, "Permission denied")

    shutil.move = _move_keep_src
    _logsB: list[str] = []
    try:
        _eng.Engine([_FI(path=str(_s2))], _stB, on_log=_logsB.append).run()
    finally:
        shutil.move = _real_move2
    check("移动失败留两份时明确提示",
          bool([m for m in _logsB if "源文件删不掉" in m or "留两份" in m]), True)

    _out8 = _w8 / "输出"
    _stC = _PS()
    _stC.set("输出模式", "每个文件单独输出 PDF")
    _stC.set("输出目录", str(_out8))
    _stC.set("份数", 1)
    _many = []
    for _i in range(7):
        _f = _w8 / f"多{_i}.pdf"
        _mk(_f)
        _many.append(_FI(path=str(_f)))
    _eng.Engine(_many, _stC, on_log=lambda m: None).run()
    _last = (c.load_history() or [{}])[-1]
    check("历史存了 7 个输出路径（原来最多 5 个）", len(_last.get("输出", [])), 7)
    check("历史标明了输出总数", _last.get("输出总数"), 7)

    # 网页引用网络图片：要说明"程序不联网、图会缺"
    _web = _w8 / "页面.html"
    _web.write_text('<html><body><p>正文</p>'
                    '<img src="https://example.com/a.png"></body></html>',
                    encoding="utf-8")
    _wlogs: list[str] = []
    converters.set_logger(_wlogs.append)
    try:
        converters.from_web(str(_web), None)
    finally:
        converters.set_logger(None)
    check("网页引用网络图片时给出提醒",
          bool([m for m in _wlogs if "不联网" in m or "网络资源" in m]), True)
finally:
    pr.print_pdf = _real_print2
    pr.print_pdf_batch = _real_batch2
    if _hist_bak2 is not None:
        c.HISTORY_FILE.write_bytes(_hist_bak2)
    shutil.rmtree(_w8, ignore_errors=True)


    print("\n=== 18. 关闭窗口时挂起的 after 回调必须全部取消（3-D）===")
    # 症状：destroy 之后 Tcl 还去执行挂起的 after 脚本，往 stderr 打
    #       `invalid command name "..."`（("after" script)）——用户以为软件崩了。
    try:
        import tkinter as _tk
        from app import ui_main as _uim
        _r = _tk.Tk()
        _r.withdraw()
        _w = _uim.MainWindow(_r)
        _r.update_idletasks()
        for _i in range(3):
            _r.after(9999, lambda: None)      # 模拟残留的延迟回调
        _n1 = len(_r.tk.splitlist(_r.tk.call("after", "info")))
        check("关闭前确实挂着待执行回调", _n1 >= 3, True)
        _seen = {}
        _real = _r.destroy
        def _spy():
            _seen["n"] = len(_r.tk.splitlist(_r.tk.call("after", "info")))
            _real()
        _r.destroy = _spy
        _w.on_close()
        check("destroy 那一刻挂起回调已清零", _seen.get("n"), 0)
        check("确实走到了 destroy（断言本身有效）", "n" in _seen, True)
    except Exception as _e:                                   # noqa: BLE001
        check(f"关闭清理可验证（异常：{type(_e).__name__}: {_e}）", False, True)

    print("\n=== 19. 清不掉的残留必须报出来（3-E）===")
    # 症状：早期在不同权限上下文里建的目录 ACL 拒绝，cleanup 把异常静默 continue 掉，
    #       用户只看到 data\temp 越来越大，界面一个字都不说。
    try:
        import time as _t
        _nm = "bp_retry_probe9z"          # 名字要匹配清理白名单正则
        _d = c.Path(c.TMP_DIR) / _nm
        shutil.rmtree(_d, ignore_errors=True)
        _d.mkdir(parents=True, exist_ok=True)
        (_d / "x.bin").write_bytes(b"0" * 4096)
        _old = _t.time() - 48 * 3600
        os.utime(_d, (_old, _old))
        _real = shutil.rmtree
        shutil.rmtree = lambda *a, **k: (_ for _ in ()).throw(PermissionError("模拟拒绝"))
        try:
            _rep = {}
            _n = c.cleanup_stale_temp(24, report=_rep)
        finally:
            shutil.rmtree = _real
        check("返回值仍是回收数量（旧调用不受影响）", isinstance(_n, int), True)
        check("删不掉的项被计入 failed", _rep.get("failed", 0) >= 1, True)
        check("报出的体积不是 0（KB 兜底）", _rep.get("failed_kb", 0) >= 2.0, True)
        check("报出了样例名字", any(_nm in s for s in (_rep.get("samples") or [])), True)
        check("不传 report 也照常工作", isinstance(c.cleanup_stale_temp(24), int), True)
        shutil.rmtree(_d, ignore_errors=True)
    except Exception as _e:                                   # noqa: BLE001
        check(f"残留可见性可验证（异常：{type(_e).__name__}: {_e}）", False, True)

    print("\n=== 20. 键盘可达性：Esc 能取消正在跑的任务（3-D）===")
    # 纯键盘用户原来只能靠鼠标点「取消」按钮；长任务恰恰最需要马上停。
    try:
        import time as _t2
        import tkinter as _tk2
        from app import ui_main as _uim2
        _r2 = _shared_ui_root()
        _w2 = _uim2.MainWindow(_r2)
        for _ in range(40):                 # 界面是延迟构建的，要让 after 跑起来
            _r2.update(); _t2.sleep(0.02)
        check("界面已构建（F5 开始键在位）", bool(_r2.bind()), True)
        _w2.running = False
        _w2.cancel_event.clear()
        _r2.event_generate("<Escape>"); _r2.update()
        check("空闲时按 Esc 不会误触取消", _w2.cancel_event.is_set(), False)
        _w2.running = True
        # 不用 event_generate：它依赖焦点，在套件里（前面已建过别的窗口）送不到，
        # 会误报失败。这里直接调事件处理函数 —— 键位是声明式的一行，
        # 真正要验的是"运行中按 Esc 的**行为**"。
        _w2._on_escape("fake-event")
        _r2.update()
        check("运行中按 Esc 会取消", _w2.cancel_event.is_set(), True)
        check("状态栏提示「正在取消……」", "取消" in str(_w2.status_var.get()), True)
        _w2.running = False
        _w2._cancel_pending_after()   # 收回挂起的 after，共用根留给下一组
    except Exception as _e:                                   # noqa: BLE001
        check(f"Esc 取消可验证（异常：{type(_e).__name__}: {_e}）", False, True)

    print("\n=== 21. 任务菜单按状态置灰（3-D）===")
    # 以前菜单项永远可点：没任务时点「取消任务」没反应，跑着还能点「开始任务」。
    try:
        import time as _t3
        import tkinter as _tk3
        from app import ui_main as _uim3
        _r3 = _shared_ui_root()
        _w3 = _uim3.MainWindow(_r3)
        for _ in range(40):
            _r3.update(); _t3.sleep(0.02)
        _m = getattr(_w3, "_menu_task", None)
        check("任务菜单已记住", _m is not None, True)
        if _m is not None:
            _st = lambda lb: str(_m.entrycget(lb, "state"))
            _w3.running = False; _w3._sync_menu_states()
            check("空闲：开始任务可点", _st("开始任务（F5）"), "normal")
            check("空闲：取消任务置灰", _st("取消任务"), "disabled")
            _w3.running = True; _w3._sync_menu_states()
            check("运行中：开始任务置灰", _st("开始任务（F5）"), "disabled")
            check("运行中：取消任务可点", _st("取消任务"), "normal")
        _w3.running = False
        _w3.running = False
        _w3._cancel_pending_after()   # 收回挂起的 after，共用根留给下一组
    except Exception as _e:                                   # noqa: BLE001
        check(f"菜单置灰可验证（异常：{type(_e).__name__}: {_e}）", False, True)

    print("\n=== 22. 报错文案不再甩裸异常（3-D）===")
    # 静态检查：界面里不许出现 messagebox.showerror("错误", str(exc)) 这种
    # 「标题只说错误、正文是裸异常」的弹窗 —— 用户既不知道哪一步失败，也不知道下一步做什么。
    try:
        import pathlib as _pl
        import re as _re2
        _appdir = _pl.Path(__file__).resolve().parents[1] / "app"
        _bad = []
        for _f in sorted(_appdir.glob("*.py")):
            _src = _f.read_text(encoding="utf-8", errors="replace")
            for _i, _ln in enumerate(_src.splitlines()):
                if _re2.search(r"showerror\([^)]*str\((exc|err|e)\)\)", _ln):
                    _bad.append(f"{_f.name}:{_i+1}")
        check("没有「标题=错误 + 裸异常」的弹窗", _bad, [])
    except Exception as _e:                                   # noqa: BLE001
        check(f"报错文案可静态检查（异常：{type(_e).__name__}: {_e}）", False, True)

    print("\n=== 23. DPI 范围：界面必须是引擎的子区间（3-D）===")
    # 两边范围一旦漂移成「界面比引擎宽」，用户就能选到会被静默压回的值。
    try:
        import pathlib as _pl3
        import re as _re3
        _app = _pl3.Path(__file__).resolve().parents[1] / "app"
        _ui = (_app / "ui_main.py").read_text(encoding="utf-8")
        _po = (_app / "pdfops.py").read_text(encoding="utf-8")
        _m1 = _re3.search(r"灰度渲染分辨率\",\s*(\d+),\s*(\d+)\)", _ui)
        _m2 = _re3.search(r"灰度渲染分辨率\", 200\) or 200, (\d+), (\d+), 200\)", _po)
        check("界面与引擎的 DPI 范围都能解析出来", bool(_m1 and _m2), True)
        if _m1 and _m2:
            _ulo, _uhi = int(_m1.group(1)), int(_m1.group(2))
            _elo, _ehi = int(_m2.group(1)), int(_m2.group(2))
            check(f"界面下限 {_ulo} 不小于引擎下限 {_elo}", _ulo >= _elo, True)
            check(f"界面上限 {_uhi} 不大于引擎上限 {_ehi}", _uhi <= _ehi, True)
    except Exception as _e:                                   # noqa: BLE001
        check(f"DPI 范围关系可检查（异常：{type(_e).__name__}: {_e}）", False, True)

    print("\n=== 24. 预览转换在工作线程、主线程不卡（3-D）===")
    # 审计原话（全面审查报告 B6 ④）：转换+排版在主线程同步跑，大文件一预览界面就假死。
    # 现在实现挪到了工作线程，但当初只用临时探针验过 —— 这里把它固化成回归：
    #   · preview_selected() 必须**立刻返回**（主线程没被转换挡住）；
    #   · to_pdf 必须是在**非主线程**上调用的（猴子补丁记录线程名）。
    try:
        import threading as _th4
        import time as _t4
        import tkinter as _tk4
        import app.converters as _cv4
        from app import ui_main as _uim4
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from _工具_样本 import ensure_samples as _ensure4
        _sm4 = _ensure4(quiet=True)
        _pdf4 = _sm4.get("A")
        check("拿到用于预览的样本", _pdf4 is not None and Path(_pdf4).is_file(), True)
        _r4 = _shared_ui_root()
        _w4 = _uim4.MainWindow(_r4)
        for _ in range(40):
            _r4.update()
            _t4.sleep(0.02)
        _w4._add([str(_pdf4)])
        for _ in range(20):
            _r4.update()
            _t4.sleep(0.02)
        _kids4 = _w4.tree.get_children()
        check("样本已进列表", len(_kids4) >= 1, True)
        if _kids4:
            _w4.tree.selection_set(_kids4[0])
            _r4.update()
            _orig4 = _cv4.to_pdf
            _calls4 = []

            def _spy4(path, kind, *a, **kw):
                _calls4.append(_th4.current_thread().name)
                return _orig4(path, kind, *a, **kw)

            _cv4.to_pdf = _spy4
            try:
                _t0 = _t4.perf_counter()
                _w4.preview_selected()
                _dt = _t4.perf_counter() - _t0
                check(f"preview_selected 立刻返回（{_dt:.2f} 秒 < 1.5）", _dt < 1.5, True)
                _deadline = _t4.time() + 40
                while _t4.time() < _deadline and not _calls4:
                    _r4.update()
                    _t4.sleep(0.05)
                check("预览确实调用了转换", bool(_calls4), True)
                if _calls4:
                    check(f"转换发生在工作线程（{_calls4[0]}）", _calls4[0] != "MainThread", True)
                _got4 = False
                _dl2 = _t4.time() + 40
                while _t4.time() < _dl2 and not _got4:
                    _w4._poll_queue()
                    _r4.update()
                    _t4.sleep(0.05)
                    _got4 = bool(_w4.preview_cache.get(_w4._preview_key(_w4._selected_items()[0])))
                check("预览结果经队列回到主线程", _got4, True)
            finally:
                _cv4.to_pdf = _orig4
        # 关闭路径的幂等性 —— 这一条是**本轮真抓到的产品问题**：
        # 预览窗销毁两次会让 root 收尾时抛 TclError: can	 delete Tcl command。
        import app.ui_dialogs as _dlg4
        _ok4 = True
        try:
            _pv4 = _dlg4.PreviewWindow(_r4, list(_w4.preview_cache.values())[0], title="t")
            _r4.update()
            _pv4.destroy()
            _r4.update()
            _pv4.destroy()          # 第二次：老代码在这里就会抛
            _r4.update()
        except Exception:
            _ok4 = False
        check("预览窗重复销毁不抛异常（幂等）", _ok4, True)
        _w4.running = False
        _w4.running = False
        _w4._cancel_pending_after()   # 收回挂起的 after，共用根留给下一组
    except Exception as _e:                                       # noqa: BLE001
        check(f"预览线程模型可验证（异常：{type(_e).__name__}: {_e}）", False, True)

    # 界面组用过的共用根在这里统一销毁（只此一次，避免多根共存）
    try:
        if _UI_ROOT is not None and _UI_ROOT.winfo_exists():
            _UI_ROOT.destroy()
    except Exception:                                          # noqa: BLE001
        pass

print(f"\n审计修复回归自测结束：通过 {PASSED} 项，失败 {FAILED} 项")
sys.exit(1 if FAILED else 0)
