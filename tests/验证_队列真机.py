# -*- coding: utf-8 -*-
"""打印队列监控的真机验证：验证「能看到真实作业、能把它从队列里取消掉」。

方法（不依赖 SumatraPDF、不消费任何纸张、不需要任何权限）：
  1. 挑靶子：只在「验证过网络不可达」的网络打印机上做（TCP 9100/515/631 全连不上）。
     作业只会停在队列里等打印机回来 —— 不可能出纸；网络打印机也不会弹任何对话框。
     找不到这样的靶子就跳过（77）。可用环境变量 BATCHPRINT_QUEUE_TARGET 指定靶子。
  2. 建作业：用 win32print（StartDocPrinter/WritePrinter —— 任何应用的打印作业
     进入 spooler 的标准通道）提交一个小作业，监控窗口看到的就是它。
  3. 验证：queue_jobs() 必须能看到它（作业号 / 文档名 / 状态字段可读）；
     control_job 取消它；它必须从队列里消失；收尾队列恢复为空。
  4. 顺带诊断（软检查，不作通过条件）：先让 SumatraPDF（生产路径）试一次。
     2026-10-10 实测：本机 SumatraPDF 在沙箱/网络受限环境下会出现「秒退 rc=1 /
     启动耗时几十秒 / 正常」三种不稳定行为（与我们的代码无关，既有的
     验证_批量打印真机.py 同样受影响），所以它只作诊断输出。

⚠️ 必须显式设置 BATCHPRINT_ALLOW_REAL_PRINT_TEST=1 才会运行，默认拒绝。

退出码：0 = 全部通过；1 = 有断言失败；77 = 跳过。
"""

from __future__ import annotations

import os
import re
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.chdir(str(BASE))

from app import printer  # noqa: E402

FAILURES = 0
SKIPPED = 0


def check(name: str, cond: bool, extra: str = "") -> bool:
    global FAILURES
    print(("  [通过] " if cond else "  [失败] ") + name + ((" —— " + extra) if extra else ""))
    if not cond:
        FAILURES += 1
    return bool(cond)


def skip(name: str, why: str) -> None:
    global SKIPPED
    SKIPPED += 1
    print(f"  [跳过] {name} —— {why}")


def _tcp_unreachable(host: str, timeout: float = 1.2) -> bool:
    """TCP 9100/515/631 全部连不上才算「不可达」。"""
    for port in (9100, 515, 631):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(timeout)
        try:
            s.connect((host, port))
            return False                      # 能连上 → 打印机可能在线，不用它
        except Exception:
            pass
        finally:
            s.close()
    return True


def pick_target() -> str | None:
    """找一个安全靶子：网络不可达的 IP 端口打印机。

    安全性完全由「TCP 连不上」把关 —— 连得上的一律不用（说明打印机可能在线，
    会真的出纸）。不排除默认打印机：离线打印机当默认也无害，而排除反而会导致
    找不到靶子（2026-10-10 踩过：KONICA 成了默认后测试直接跳过）。
    """
    names = printer.list_printers()
    forced = os.environ.get("BATCHPRINT_QUEUE_TARGET", "").strip()
    if forced:
        return forced if forced in names else None
    for name in names:
        port = str(printer._printer_info(name).get("port", ""))
        m = re.match(r"IP_(\d+\.\d+\.\d+\.\d+)", port)
        if not m:
            continue
        if _tcp_unreachable(m.group(1)):
            return name
    return None


def _wait_for_job(target: str, seconds: float, doc_hint: str = ""):
    """等一个作业出现；doc_hint 非空时只认文档名里含它的作业。"""
    deadline = time.time() + seconds
    while time.time() < deadline:
        for j in printer.queue_jobs(target):
            if doc_hint and doc_hint not in (j["document"] or ""):
                continue
            return j
        time.sleep(0.2)
    return None


def _try_sumatra(target: str, wait: float = 8.0) -> None:
    """生产路径软检查：SumatraPDF 提交一个作业。只打诊断信息，不作通过条件。"""
    exe = printer.sumatra_path()
    if not exe:
        print("    [诊断] 未找到 SumatraPDF，跳过生产路径检查")
        return
    tmp = Path(tempfile.mkdtemp(prefix="bp_qsum_"))
    pdf = tmp / "queue_sumatra_probe.pdf"
    proc = None
    try:
        import pymupdf
        doc = pymupdf.open()
        doc.new_page().insert_text((72, 72), "queue sumatra probe", fontsize=12)
        doc.save(str(pdf))
        doc.close()
        t0 = time.perf_counter()
        proc = subprocess.Popen(
            [exe, "-silent", "-print-to", target, "-print-settings", "1x", str(pdf)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        job = None
        deadline = time.time() + wait
        while time.time() < deadline:
            job = _wait_for_job(target, 0.4, doc_hint="queue_sumatra_probe")
            if job:
                break
            if proc.poll() is not None:
                break
        dt = time.perf_counter() - t0
        if job:
            print(f"    [诊断] SumatraPDF 生产路径正常：作业 {job['job_id']} 已进队列"
                  f"（{dt:.1f} 秒）—— 与 win32print 通道共用同一套验证")
        else:
            rc = proc.poll()
            state = (f"进程已退出 rc={rc}（秒退，疑似环境拦截）" if rc is not None
                     else f"进程 {dt:.0f} 秒仍未提交（启动异常慢）")
            print(f"    [诊断] SumatraPDF 生产路径当前不可用：{state}。"
                  f"这是本机环境问题（与队列监控代码无关，既有真机测试同样受影响），"
                  f"继续用 spooler 直建作业验证。")
    except Exception as exc:
        print(f"    [诊断] Sumatra 尝试出错（忽略）：{exc}")
    finally:
        try:
            if proc is not None and proc.poll() is None:   # 慢启动的进程收掉，别留垃圾
                subprocess.run(["taskkill", "/F", "/PID", str(proc.pid)],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               timeout=20)
        except Exception:
            pass
        try:
            pdf.unlink(missing_ok=True)
            tmp.rmdir()
        except Exception:
            pass


def _submit_via_win32print(target: str):
    """spooler 标准通道建一个真实作业，并等它出现在队列里。"""
    import win32print
    doc_name = f"小可队列自测-{time.strftime('%H%M%S')}"
    h = win32print.OpenPrinter(target)
    jid = None
    try:
        jid = win32print.StartDocPrinter(h, 1, (doc_name, None, "RAW"))
        win32print.StartPagePrinter(h)
        win32print.WritePrinter(h, b"XiaoKe queue monitor self-test\r\n" * 16)
        win32print.EndPagePrinter(h)
        win32print.EndDocPrinter(h)
    finally:
        win32print.ClosePrinter(h)
    deadline = time.time() + 20
    while time.time() < deadline:
        for j in printer.queue_jobs(target):
            if j["job_id"] == jid:
                return j, doc_name
        time.sleep(0.2)
    return None, doc_name


def main() -> int:
    if os.environ.get("BATCHPRINT_ALLOW_REAL_PRINT_TEST") != "1":
        print("跳过：未设置 BATCHPRINT_ALLOW_REAL_PRINT_TEST=1（真机测试默认关闭）")
        return 77
    target = pick_target()
    if not target:
        print("跳过：没有找到「已验证网络不可达」的网络打印机作安全靶子"
              "（可用 BATCHPRINT_QUEUE_TARGET 指定）")
        return 77
    print(f"靶子打印机：{target}（网络不可达——作业只会排队，不可能出纸）")
    if printer.queue_jobs(target):
        print("跳过：靶子队列里已经有不属于本次测试的作业，不掺和")
        return 77

    import win32print
    default_before = win32print.GetDefaultPrinter()

    try:
        # ① 生产路径软检查（SumatraPDF；本机当前不稳定，仅诊断）
        _try_sumatra(target)

        # ② 确保队列里有一个可验证的真实作业
        job = _wait_for_job(target, 2.0)
        source = "SumatraPDF"
        before_ids = None
        if job is None:
            before_ids = printer.queue_job_ids(target)   # 提交前快照（提交后校验用）
            try:
                job, doc_name = _submit_via_win32print(target)
            except Exception as exc:
                check("spooler 直建作业", False, f"提交时出错：{exc}")
                job = None
            source = "win32print 直建"
        if job is None:
            check("能让一个真实作业出现在队列里", False, "两条通道都没成功")
        else:
            print(f"    作业详情（{source}）：" + " | ".join(
                f"{k}={job[k]}" for k in ("job_id", "document", "status_text",
                                          "pages", "size_text", "owner")))
            check("队列监控能看到真实作业", True)
            check("作业号 > 0", job["job_id"] > 0)
            check("文档名非空", bool(job["document"]))
            check("状态文字非空（位掩码翻译生效）", bool(job["status_text"]))
            check("页数字段可读", isinstance(job["pages"], int))

            # 提交后校验函数（④ 打印链路用的就是它）：新作业必须被"看见"
            if before_ids is not None:
                seen = printer.wait_for_new_job(target, before_ids, timeout=6)
                check("wait_for_new_job 确认新作业已被看见", seen is True, repr(seen))

            # ③ 取消它（control_job 真刀真枪），等它消失
            try:
                msg = printer.control_job(target, job["job_id"], "cancel")
                print("    取消结果：" + msg)
                check("取消命令被接受", True)
            except printer.PrintError as exc:
                check("取消命令被接受", False, str(exc))
            gone = False
            deadline = time.time() + 25
            while time.time() < deadline:
                if not any(j["job_id"] == job["job_id"] for j in printer.queue_jobs(target)):
                    gone = True
                    break
                time.sleep(0.25)
            check("取消后作业从队列消失", gone,
                  "作业还赖在队列里（可再试一次取消）" if not gone else "")
    finally:
        # 收尾：把队列里剩下的作业清干净（本次测试自己建的，队列开头是空的）
        try:
            left = printer.queue_jobs(target)
            for j in left:
                try:
                    printer.control_job(target, j["job_id"], "cancel")
                except Exception:
                    pass
            time.sleep(1)
            left2 = printer.queue_jobs(target)
            if left2:
                print(f"    ⚠️ 收尾时队列里还有 {len(left2)} 个作业："
                      f"{[j['document'] for j in left2]}（都是本次测试提交的）")
        except Exception as exc:
            print(f"    ⚠️ 收尾清理失败：{exc}")
        # 还原默认打印机（Windows「管理默认打印机」可能被作业带偏，2026-10-08 踩过）
        try:
            now = win32print.GetDefaultPrinter()
            if now != default_before:
                win32print.SetDefaultPrinter(default_before)
                print(f"    已还原默认打印机：{default_before}")
        except Exception as exc:
            print(f"    ⚠️ 还原默认打印机失败：{exc}")

    # ④ 终检：队列恢复为空
    left = printer.queue_jobs(target)
    check("收尾后队列恢复为空", not left,
          f"还剩 {[j['document'] for j in left]}" if left else "")

    print(f"\n结果：{'全部通过' if FAILURES == 0 else str(FAILURES) + ' 项失败'}"
          f"（跳过 {SKIPPED}）")
    return 0 if FAILURES == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
