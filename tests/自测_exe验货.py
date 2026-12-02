# -*- coding: utf-8 -*-
"""打包验货：启动发行版里的 exe，截取真实窗口，确认新界面确实随包发出。

只看打包日志不算数——必须把 exe 跑起来看它长什么样。
用法：
    python tests/自测_exe验货.py            # 验单文件版（默认）
    python tests/自测_exe验货.py --folder   # 验文件夹版（若已恢复）
"""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
OUT = BASE / "数据" / "输出"
TITLE_KEY = "小可批量打印助手"

u32 = ctypes.windll.user32
u32.SetProcessDPIAware()


class RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


def find_window_by_title(key: str, timeout: float = 60.0):
    """枚举顶层窗口，找到标题含 key 的那个。"""
    found = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def cb(hwnd, _):
        if not u32.IsWindowVisible(hwnd):
            return True
        n = u32.GetWindowTextLengthW(hwnd)
        if n:
            buf = ctypes.create_unicode_buffer(n + 1)
            u32.GetWindowTextW(hwnd, buf, n + 1)
            if key in buf.value:
                found.append((hwnd, buf.value))
                return False
        return True

    deadline = time.time() + timeout
    while time.time() < deadline:
        found.clear()
        u32.EnumWindows(cb, None)
        if found:
            return found[0]
        time.sleep(0.4)
    return None, ""


def find_window(timeout: float = 60.0):
    return find_window_by_title(TITLE_KEY, timeout)


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", ctypes.c_uint32), ("biWidth", ctypes.c_int32),
                ("biHeight", ctypes.c_int32), ("biPlanes", ctypes.c_uint16),
                ("biBitCount", ctypes.c_uint16), ("biCompression", ctypes.c_uint32),
                ("biSizeImage", ctypes.c_uint32), ("biXPelsPerMeter", ctypes.c_int32),
                ("biYPelsPerMeter", ctypes.c_int32), ("biClrUsed", ctypes.c_uint32),
                ("biClrImportant", ctypes.c_uint32)]


def capture_window(hwnd):
    """直接抓窗口自己画的像素（PrintWindow + PW_RENDERFULLCONTENT）。

    踩坑记录：以前用 ImageGrab 抓「窗口所在的屏幕区域」，一旦窗口被别的窗口
    （比如资源管理器）盖住，截到的就是别人，检查还是"通过"的 —— 假绿。
    PrintWindow 走窗口自己的绘制通道，被挡住也能拿到真实内容。
    """
    gdi = ctypes.windll.gdi32
    rc = RECT()
    u32.GetWindowRect(hwnd, ctypes.byref(rc))
    w = max(1, rc.right - rc.left)
    h = max(1, rc.bottom - rc.top)

    hdc = u32.GetWindowDC(hwnd)
    mfc = gdi.CreateCompatibleDC(hdc)
    bmp = gdi.CreateCompatibleBitmap(hdc, w, h)
    old = gdi.SelectObject(mfc, bmp)
    ok = u32.PrintWindow(hwnd, mfc, 2)      # 2 = PW_RENDERFULLCONTENT
    if not ok:
        u32.PrintWindow(hwnd, mfc, 0)       # 老系统退回默认

    bi = BITMAPINFOHEADER()
    bi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    bi.biWidth = w
    bi.biHeight = -h                        # 负数 = 从上往下的行序
    bi.biPlanes = 1
    bi.biBitCount = 32
    bi.biCompression = 0                    # BI_RGB
    buf = ctypes.create_string_buffer(w * h * 4)
    gdi.GetDIBits(mfc, bmp, 0, h, buf, ctypes.byref(bi), 0)

    gdi.SelectObject(mfc, old)
    gdi.DeleteObject(bmp)
    gdi.DeleteDC(mfc)
    u32.ReleaseDC(hwnd, hdc)

    from PIL import Image
    img = Image.frombuffer("RGBA", (w, h), buf.raw, "raw", "BGRA", 0, 1)
    return img.convert("RGB")


def window_pid(hwnd) -> int:
    pid = ctypes.c_ulong()
    u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value)


def build_process_tree() -> dict:
    """{pid: 父pid}，用来确认窗口属于我们刚启动的那棵树。"""
    import ctypes.wintypes as wt
    k32 = ctypes.windll.kernel32
    TH32CS_SNAPPROCESS = 0x00000002
    INVALID = ctypes.c_void_p(-1).value

    class PE32(ctypes.Structure):
        _fields_ = [("dwSize", wt.DWORD), ("cntUsage", wt.DWORD),
                    ("th32ProcessID", wt.DWORD),
                    ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
                    ("th32ModuleID", wt.DWORD), ("cntThreads", wt.DWORD),
                    ("th32ParentProcessID", wt.DWORD),
                    ("pcPriClassBase", ctypes.c_long), ("dwFlags", wt.DWORD),
                    ("szExeFile", wt.WCHAR * 260)]

    snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    out = {}
    pe = PE32()
    pe.dwSize = ctypes.sizeof(PE32)
    ok = k32.Process32FirstW(snap, ctypes.byref(pe))
    while ok:
        out[int(pe.th32ProcessID)] = int(pe.th32ParentProcessID)
        ok = k32.Process32NextW(snap, ctypes.byref(pe))
    k32.CloseHandle(snap)
    return out


def is_descendant(pid: int, root: int, tree: dict) -> bool:
    seen = set()
    cur = pid
    while cur and cur not in seen:
        if cur == root:
            return True
        seen.add(cur)
        cur = tree.get(cur, 0)
    return False


def main():
    onefile = "--folder" not in sys.argv      # 现在只维护单文件版，它是默认
    exe = (BASE / "发行版" / "小可批量打印助手.exe" if onefile
           else BASE / "发行版" / "小可批量打印助手" / "小可批量打印助手.exe")
    if not exe.exists():
        print("找不到 exe：", exe)
        return 1
    size_mb = exe.stat().st_size / 1024 / 1024
    print(f"待验货：{exe.name}（{size_mb:.1f} MB，更新于 "
          f"{time.strftime('%H:%M:%S', time.localtime(exe.stat().st_mtime))}）")

    OUT.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, BP_AUTOCLOSE="35")
    t0 = time.time()
    proc = subprocess.Popen([str(exe)], env=env, cwd=str(exe.parent))
    hwnd, title = find_window(60)
    if not hwnd:
        proc.kill()
        print("❌ 60 秒内没等到窗口，exe 可能根本没起来")
        return 1
    print(f"✅ 窗口已出现（启动耗时 {time.time() - t0:.1f} 秒）")
    print("   窗口标题：", title)

    # 确认这个窗口真的属于我们刚拉起来的进程树（否则可能抓到别人的窗口）
    tree = build_process_tree()
    wpid = window_pid(hwnd)
    if not is_descendant(wpid, proc.pid, tree):
        print(f"❌ 找到的窗口属于进程 {wpid}，不在刚启动的进程树（{proc.pid}）里，"
              f"不能当作本程序的窗口")
        try:
            proc.kill()
        except Exception:
            pass
        return 1
    print(f"   ✅ 窗口属于本程序进程（pid={wpid}，启动用的 pid={proc.pid}）")

    u32.SetForegroundWindow(hwnd)
    u32.BringWindowToTop(hwnd)
    time.sleep(1.0)

    rc = RECT()
    u32.GetWindowRect(hwnd, ctypes.byref(rc))
    bbox = (rc.left, rc.top, rc.right, rc.bottom)
    print(f"   窗口尺寸：{bbox[2] - bbox[0]}x{bbox[3] - bbox[1]}")

    # 等画面"画完"：连续两帧完全一致才算稳定。
    # 直接 sleep 固定秒数会截到"窗口出来了但控件还没画"的空窗（踩过一次）。
    prev, stable, shot = None, 0, None
    deadline = time.time() + 40
    while time.time() < deadline:
        shot = capture_window(hwnd)
        raw = shot.tobytes()
        if prev is not None and raw == prev:
            stable += 1
            if stable >= 2:
                break
        else:
            stable = 0
        prev = raw
        time.sleep(0.6)

    tag = "发行版" if onefile else "文件夹版"
    out = OUT / f"exe验货_{tag}.png"
    shot.save(out)
    print(f"   截图已保存：{out}（等画面稳定用了 {time.time() - t0:.1f} 秒）")

    # 空窗检查：把标题栏切掉，剩下的区域必须有足够的"字"（深色像素），
    # 否则说明窗口出来了但界面没画出来。
    body = shot.crop((0, 30, shot.width, shot.height)).convert("RGB")
    data = body.tobytes()          # RGB 三字节一组，避开 Pillow 的 getdata 弃用告警
    dark = sum(1 for i in range(0, len(data), 3)
               if data[i] + data[i + 1] + data[i + 2] < 300)
    total = len(data) // 3
    ratio = dark / max(1, total)
    print(f"   界面内容检查：深色像素占比 {ratio * 100:.2f}%")
    if ratio < 0.002:
        print("❌ 界面是空的（窗口出来了但控件没画出来）—— 这次验货不算通过")
        try:
            proc.kill()
        except Exception:
            pass
        return 1
    print("✅ 界面已画出内容（不是空窗）")

    try:
        # 单文件版的父进程（引导器）要先把 _MEI 临时目录删干净才退出，
        # 那里面几万个文件 + 杀软实时扫描，实测要 30~40 秒，别当成残留进程。
        proc.wait(timeout=90)
        print(f"✅ exe 已正常退出（返回码 {proc.returncode}）")
    except subprocess.TimeoutExpired:
        proc.kill()
        print("⚠️ exe 90 秒内没有退出，已强制结束（可能是引导器清理超时）")
    print("验货结束：exe 能启动、能出窗口、界面已截图，请人工看一眼截图。")
    return 0


def verify_about_dialog(exe: Path) -> int:
    """第二阶段：启动 exe 并带上 --about，抓「关于」对话框。

    这里要确认的是：**打包后赞赏码二维码真的在**（图片是 --add-data 带进去的，
    漏了就只会在「关于」里看不到，别的地方完全不报错）。
    """
    print("\n" + "=" * 70)
    print("第二阶段：验「关于」对话框（版权 + 赞赏码）")
    env = dict(os.environ, BP_AUTOCLOSE="40")
    proc = subprocess.Popen([str(exe), "--about"], env=env, cwd=str(exe.parent))
    hwnd, title = find_window_by_title("关于", timeout=60)
    if not hwnd:
        proc.kill()
        print("❌ 没等到「关于」窗口")
        return 1
    if not is_descendant(window_pid(hwnd), proc.pid, build_process_tree()):
        proc.kill()
        print("❌ 找到的「关于」窗口不属于本次启动的进程")
        return 1
    print("  窗口标题：", title)
    time.sleep(3)

    prev, stable, shot = None, 0, None
    deadline = time.time() + 30
    while time.time() < deadline:
        shot = capture_window(hwnd)
        raw = shot.tobytes()
        if prev is not None and raw == prev:
            stable += 1
            if stable >= 2:
                break
        else:
            stable = 0
        prev = raw
        time.sleep(0.6)

    out = OUT / "exe验货_关于对话框.png"
    shot.save(out)
    px = list(shot.convert("L").getdata())
    dark = sum(1 for v in px if v < 100) / max(1, len(px))
    print(f"  截图已保存：{out}")
    print(f"  深色像素占比 {dark*100:.1f}%（二维码是大块深色，占比过低说明图没随包发出）")
    ok = dark > 0.02
    print("  " + ("✅ 「关于」里有二维码（赞赏码已随包发出）" if ok
                  else "❌ 「关于」里没有二维码 —— 赞赏码没打进包里"))
    try:
        proc.kill()
    except Exception:
        pass
    return 0 if ok else 1


if __name__ == "__main__":
    rc = main()
    # 第二阶段：顺带验「关于」里的版权与赞赏码确实随包发出
    try:
        exe_path = (BASE / "发行版" / "小可批量打印助手.exe" if "--folder" not in sys.argv
                    else BASE / "发行版" / "小可批量打印助手" / "小可批量打印助手.exe")
        if exe_path.exists():
            rc2 = verify_about_dialog(exe_path)
            rc = rc or rc2
    except Exception as exc:
        print("「关于」验货出错：", exc)
        rc = rc or 1
    sys.exit(rc)
