# -*- coding: utf-8 -*-
"""实测 exe 的「冷启动 → 首屏可用」耗时。

做法：把 exe 拉起来，然后高频轮询「有没有出现标题是『小可批量打印助手』的可见窗口」，
出现的那一刻就是首屏可用时间。跑多次，第一次算冷启动，后面算热启动。
"""
import ctypes
import subprocess
import sys
import time
from ctypes import wintypes
from pathlib import Path

u32 = ctypes.windll.user32
BASE = Path(__file__).resolve().parents[1]

TITLE_KEY = "小可批量打印助手"


def find_window() -> bool:
    hit = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(hwnd, lparam):
        if not u32.IsWindowVisible(hwnd):
            return True
        n = u32.GetWindowTextLengthW(hwnd)
        if n <= 0:
            return True
        buf = ctypes.create_unicode_buffer(n + 1)
        u32.GetWindowTextW(hwnd, buf, n + 1)
        if TITLE_KEY in buf.value:
            hit.append(buf.value)
            return False
        return True

    u32.EnumWindows(cb, 0)
    return bool(hit)


def measure(exe: Path, label: str, rounds: int = 3):
    print(f"\n=== {label} ===")
    print(f"    {exe}")
    if not exe.exists():
        print("    ❌ 不存在")
        return []
    times = []
    for i in range(rounds):
        t0 = time.time()
        p = subprocess.Popen([str(exe)], cwd=str(exe.parent))
        seen = 0.0
        while time.time() - t0 < 120:
            if find_window():
                seen = time.time() - t0
                break
            time.sleep(0.02)
        # 关掉它（只结束我们自己拉起来的进程树）
        try:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)],
                           capture_output=True, timeout=20,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except Exception:
            pass
        time.sleep(1.5)
        tag = "冷启动" if i == 0 else f"第{i + 1}次"
        if seen:
            times.append(seen)
            print(f"    {tag}：{seen:.1f} 秒")
        else:
            print(f"    {tag}：没等到窗口（超时）")
    return times


def main() -> int:
    targets = [
        ("发行版", BASE / "发行版" / "小可批量打印助手.exe"),
    ]
    # 先全部关一遍，避免互相干扰
    subprocess.run(["taskkill", "/F", "/IM", "小可批量打印助手.exe"],
                   capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    time.sleep(1)

    results = {}
    for label, exe in targets:
        results[label] = measure(exe, label, rounds=3)

    print("\n" + "=" * 60)
    for label, times in results.items():
        if times:
            print(f"{label}：冷启动 {times[0]:.1f}s，"
                  f"热启动平均 {sum(times[1:]) / max(1, len(times) - 1):.1f}s"
                  if len(times) > 1 else f"{label}：{times[0]:.1f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
