# -*- coding: utf-8 -*-
"""临时目录探测不许把启动拖死 —— 回归自测（紧凑版）。

真凶（2026-10-10 用户报「运行不了，解压的也运行不了，还删除不了」）：
启动时探测"系统临时目录能不能写"用的是 `tempfile.mkstemp()`，而它在 Windows 上是
**无上限重试循环**（PermissionError 被当成"名字撞了"接着试）。用户机器上 %TEMP%
建文件一直被拒 → 探测一直转 → 进程活着、窗口永远画不出来、每个实例烧掉 500~600 秒
CPU，exe 被占住所以文件夹也删不掉。看门狗抓到的栈就是 `tempfile.py … _mkstemp_inner`。

实测对照（TMP/TEMP 指向拒绝写入的目录启动打包好的 exe）：
    修复前 20 秒无窗口、CPU 满载；修复后第 2 秒出窗口、20 秒只花 2.0 秒 CPU。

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

from app import config                                             # noqa: E402

PASS = 0
FAIL = 0


def ok(cond: bool, name: str, extra: str = "") -> bool:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ✅ {name}")
    else:
        FAIL += 1
        print(f"  ❌ {name}" + (f"  ← {extra}" if extra else ""))
    return bool(cond)


class Fail:
    """假的 os.open：永远 Access denied（复现用户机器上的情况）。"""

    def __init__(self):
        self.calls = 0

    def __call__(self, *a, **kw):
        self.calls += 1
        raise PermissionError(13, "Access is denied")


class Stuck:
    """假的 os.open：永远不返回（复现文件系统卡住）。"""

    def __call__(self, *a, **kw):
        time.sleep(30)
        raise OSError("永不返回")


class FailExcept:
    """除了允许的前缀都拒绝：系统 %TEMP% 坏、程序自己的 data\\temp 能写。"""

    def __init__(self, allow: str, real):
        self.allow = str(allow).lower()
        self.real = real

    def __call__(self, path, *a, **kw):
        if str(path).lower().startswith(self.allow):
            return self.real(path, *a, **kw)
        raise PermissionError(13, "Access is denied")


def main() -> int:
    print("=" * 72)
    print("临时目录探测自测（不许重试到死、不许拖住启动）")
    print("=" * 72)
    real_open = config._PROBE_OPEN
    real_env = {k: os.environ.get(k) for k in ("TMP", "TEMP", "TMPDIR")}
    try:
        print("\n【1】正常目录")
        d = config.DATA_DIR / "temp" / "自测_探测"
        d.mkdir(parents=True, exist_ok=True)
        # 上一轮如果被宿主的批量删除保护拦下，会留下 0 字节的 .probe_* 残留。
        # 「探测文件用完就删了」断言必须只看本次行为，先把历史垃圾收干净。
        for _p in d.glob(".probe*"):
            try:
                _p.unlink()
            except OSError:
                pass
        t0 = time.time()
        got = config._temp_writable(str(d))
        dt = time.time() - t0
        ok(got is True, "能写的目录 → True", f"got={got!r}")
        ok(dt < 1.0, f"而且很快（{dt:.3f} 秒）", f"{dt:.3f}s")
        ok(list(d.glob(".probe*")) == [], "探测文件用完就删了")

        print("\n【2】建文件一直 Access denied")
        fake = Fail()
        config._PROBE_OPEN = fake
        t0 = time.time()
        got = config._temp_writable(str(d))
        dt = time.time() - t0
        ok(got is False, "→ False（判定不可写）", f"got={got!r}")
        ok(dt < 2.0, f"立刻返回，没有空转（{dt:.3f} 秒）", f"{dt:.3f}s")
        ok(fake.calls <= 4, f"最多试 3~4 次就收手（实际 {fake.calls} 次）", str(fake.calls))
        ok("PermissionError" in (config._LAST_PROBE_ERROR or ""), "失败原因记下来了",
           config._LAST_PROBE_ERROR)
        ok(config._LAST_PROBE_STUCK is False, "算「明确拒绝」，不算卡住")

        print("\n【3】建文件一直卡住")
        config._PROBE_OPEN = Stuck()
        t0 = time.time()
        got = config._temp_writable(str(d))
        dt = time.time() - t0
        ok(got is False, "→ False（保守判定不可写）", f"got={got!r}")
        ok(dt <= config.PROBE_TIMEOUT + 0.7,
           f"限时内返回（{dt:.2f} 秒 ≤ {config.PROBE_TIMEOUT + 0.7:.2f} 秒）", f"{dt:.2f}s")
        ok(config._LAST_PROBE_STUCK is True, "标记为「卡住」")
        ok("超时" in (config._LAST_PROBE_ERROR or ""), "原因写明是超时",
           config._LAST_PROBE_ERROR)

        print("\n【4】_ensure_usable_temp_dir 不许拖住启动")
        config._PROBE_OPEN = FailExcept(str(config.TMP_DIR), real_open)
        os.environ["TMP"] = r"\\10.255.255.1\不存在的共享\temp"
        os.environ["TEMP"] = os.environ["TMP"]
        config.tempfile.tempdir = None
        t0 = time.time()
        note = config._ensure_usable_temp_dir()
        dt = time.time() - t0
        ok(dt < 6.0, f"几秒内得出结论（{dt:.2f} 秒）", f"{dt:.2f}s")
        ok(bool(note), "给出提示语（而不是静默）", repr(note))
        ok("原因" in note, "提示语里带上失败原因", note[:110])
        ok(str(config.TMP_DIR) in note, "说明了改到 data\\temp", note[:110])
        ok(os.environ.get("TMP") == str(config.TMP_DIR) and
           os.environ.get("TEMP") == str(config.TMP_DIR),
           "TMP/TEMP 已指向 data\\temp", f"TMP={os.environ.get('TMP')}")

        print("\n  —— 连 data\\temp 都写不进去时（应当安静放弃）——")
        config._PROBE_OPEN = Fail()
        os.environ["TMP"] = r"\\10.255.255.1\不存在的共享\temp"
        os.environ["TEMP"] = os.environ["TMP"]
        config.tempfile.tempdir = None
        t0 = time.time()
        try:
            note2, crashed = config._ensure_usable_temp_dir(), False
        except Exception as exc:                                   # noqa: BLE001
            note2, crashed = f"{type(exc).__name__}: {exc}", True
        dt = time.time() - t0
        ok(not crashed, "不抛异常", note2 if crashed else "")
        ok(dt < 6.0, f"也不拖时间（{dt:.2f} 秒）", f"{dt:.2f}s")
        ok(note2 == "", "安静返回空串", repr(note2))

        print("\n【5】_scratch_dir 也不许用会重试的探测")
        config._PROBE_OPEN = Fail()
        t0 = time.time()
        got_dir, dt = config._scratch_dir(), time.time() - t0
        ok(dt < 3.0, f"很快返回（{dt:.3f} 秒）", f"{dt:.3f}s")
        # 2026-10-11 修正：这里原来写死 `endswith("data\\temp")`，而自测跑在
        # BP_DATA_DIR 隔离目录下（.devdeps\测试数据\temp），于是**断言必然失败**、
        # 看着像产品坏了。改成跟 【4】 一样用 config.TMP_DIR 这个"实际该用的目录"比。
        want = Path(config.TMP_DIR)
        ok(Path(got_dir) == want or str(got_dir).endswith("XiaoKeBatchPrint_tmp"),
           f"拿到可用的中间目录：{got_dir}（应为 {want}）")

        print("\n【6】源码里不许再用 tempfile 那些「重试到死」的创建函数")
        import ast as _ast
        # 这四个内部都是 `for seq in range(TMP_MAX)` 的重试循环：
        # mkstemp / mkdtemp 把 PermissionError 当"名字撞了"接着试（3.11 的
        # TMP_MAX = 2147483647），NamedTemporaryFile / TemporaryDirectory 又建在它们之上。
        # 只有 gettempdir() 是安全的（它不创建任何东西）。
        bad_names = {"mkstemp", "mkdtemp", "NamedTemporaryFile", "TemporaryDirectory"}
        offenders = []
        for f in sorted((BASE / "app").glob("*.py")):
            try:
                tree = _ast.parse(f.read_text(encoding="utf-8"))
            except SyntaxError as exc:
                offenders.append(f"{f.name}(语法错误: {exc})")
                continue
            for node in _ast.walk(tree):
                if isinstance(node, _ast.Attribute) and node.attr in bad_names:
                    offenders.append(f"{f.name}:{node.lineno} .{node.attr}")
                elif isinstance(node, _ast.Name) and node.id in bad_names:
                    offenders.append(f"{f.name}:{node.lineno} {node.id}")
        ok(not offenders, "app\\ 里没有 mkstemp/mkdtemp 之类调用"
                          "（一律走 utils.safe_mkstemp / safe_mkdtemp）",
           "；".join(offenders)[:200])
        src = (BASE / "app" / "utils.py").read_text(encoding="utf-8")
        ok("def safe_mkstemp" in src, "utils.safe_mkstemp 在")
        ok("def safe_mkdtemp" in src, "utils.safe_mkdtemp 在（DWG 分支要用）")

        print("\n【7】safe_mkstemp / safe_mkdtemp：能用，而且失败要立刻抛")
        from app.utils import safe_mkdtemp, safe_mkstemp
        base_dir = config.TMP_DIR
        fd, tmp_file = safe_mkstemp(base_dir, prefix="自测_", suffix=".tmp")
        os.close(fd)
        ok(os.path.isfile(tmp_file), f"safe_mkstemp 建出文件：{os.path.basename(tmp_file)}")
        tmp_dir = safe_mkdtemp(base_dir, prefix="自测dir_")
        ok(os.path.isdir(tmp_dir), f"safe_mkdtemp 建出目录：{os.path.basename(tmp_dir)}")
        # 拿一个"已经是文件"的路径当目标：mkdir 会立刻失败 —— 必须马上抛出来，
        # 绝不能像 tempfile 那样换个名字继续试到天荒地老。
        t0 = time.time()
        raised = ""
        try:
            safe_mkdtemp(tmp_file, prefix="x_")
        except OSError as exc:
            raised = type(exc).__name__
        dt = time.time() - t0
        ok(bool(raised), f"目标不可用时抛 OSError（{raised or '没抛'}）")
        ok(dt < 2.0, f"而且是立刻抛（{dt:.3f} 秒）", f"{dt:.3f}s")
        for p in (tmp_file, tmp_dir):
            try:
                (os.remove if os.path.isfile(p) else os.rmdir)(p)
            except OSError:
                pass
    finally:
        config._PROBE_OPEN = real_open
        for k, val in real_env.items():
            if val is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = val
        config.tempfile.tempdir = None

    print(f"\n临时目录探测自测结束：通过 {PASS} 项，失败 {FAIL} 项")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
