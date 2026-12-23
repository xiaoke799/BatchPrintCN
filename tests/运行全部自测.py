# -*- coding: utf-8 -*-
"""统一入口：按依赖顺序跑 tests\\ 下的全部自测脚本，汇总通过/失败/跳过。

为什么要有它（B31）
    以前没有统一入口，脚本之间还藏着**隐式依赖**：
      · tests/自测_新增功能.py 直接吃 tests/自测.py 生成的「样本A_纵向3页.pdf」；
      · tests/自测_界面.py / tests/验证_工具栏.py 吃 8 类「样本*」；
    单独跑其中任何一个都会失败，或者更糟 —— 静默少测几项（界面测试加载 0 个
    文件照样"通过"）。现在这个入口：
      · 先用 tests/_工具_样本.py 把全部固定素材备齐（ensure_samples()）；
      · 再按依赖顺序逐个跑（一个脚本一个子进程，互不污染）；
      · 汇总每个脚本的退出码，并打印失败脚本的输出尾巴。

退出码约定（全库统一）
    0  = 通过
    1  = 断言失败
    77 = 跳过（环境不满足：没装管理员权限 / 没装 LibreOffice / 没开真机打印锁……）
    本脚本：只要有任何一个脚本返回 1 → 返回 1；全是 0/77 → 返回 0。
    超时也按 1 算（超时不是"环境不满足"，是跑不完）。

用法
    python tests\\运行全部自测.py                 # 常规（默认，约几分钟）
    python tests\\运行全部自测.py --慢速           # 追加需要打包产物的慢脚本
    python tests\\运行全部自测.py --破坏性         # 追加真装真卸/真打印（要人盯着！）
    python tests\\运行全部自测.py --全部
    python tests\\运行全部自测.py 格式             # 只跑文件名含「格式」的
    python tests\\运行全部自测.py --排除=自测_Office.py --排除=自测_格式保持.py
                                                  # 排除已知跑不了的那几个（写完整文件名更准）

每个脚本的完整输出会存到 .devdeps\\测试输出\\<脚本名>.log，失败时方便回看。
"""

from __future__ import annotations

import contextlib
import os
import re
import subprocess
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
ISOLATED_DATA = Path(__file__).resolve().parents[1] / ".devdeps" / "测试数据"
TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))
sys.path.insert(0, str(TESTS))
os.chdir(str(BASE))

LOG_DIR = BASE / ".devdeps" / "测试输出"
LOGS = LOG_DIR                       # run_one 里写每个脚本的完整输出

# (脚本, 超时秒数, 说明)
常规 = [
    ("自测.py", 600, "端到端：样本 → 合并 → 校验"),
    ("自测_Office.py", 900, "Office 转 PDF"),
    ("自测_格式保持.py", 900, "Excel 原排版 / 方向模式"),
    ("自测_Excel缩放.py", 900, "Excel 缩放到一页 / 一页宽 / 末页提示"),
    ("自测_竖排居中.py", 900, "竖排合并单元格居中 / 降级通道保真 / 默认打印机临时切换"),
    ("自测_转换环境自愈.py", 300, "临时目录不可用自愈 / LibreOffice 失败留全量日志 / 换环境重试"),
    ("自测_新增功能.py", 600, "小册子 / 封面页 / 压缩包 / 命令行"),
    ("自测_转换效率.py", 600, "Office 通道不可用时整批只付一次 LibreOffice 冷启动（批量预转换）"),
    ("自测_静默转换.py", 600, "静默转换：COM 编组 / app 级开关 / 加密文件秒级失败 / 全程无可见窗口"),
    ("自测_审计修复.py", 300, "审计修复回归：诊断包脱敏 / 打印机还原凭据链 / 份数不重复 / 禁止打印权限 / 退出码中文"),
    ("自测_进程清理与会话收尾.py", 300, "进程树清理兜底（P2）/ Office 会话失败不泄漏全局状态（P3）"),
    ("自测_纸张识别.py", 900, "各类型文件的纸张识别"),
    ("自测_格式扩展.py", 600, "TGA/PCX/EMF/WMF/ODF/DWG/HPGL"),
    ("自测_格式支持.py", 900, "SVG/网页/电子书/表格/图片解码器"),
    ("自测_Office变体格式.py", 900, "docm/dotx/xltx/pptm…（需要 LibreOffice）"),
    ("自测_暂停继续.py", 600, "暂停 / 继续 / 取消"),
    ("自测_重跑未成功.py", 300, "失败重跑：成功判定 / 过滤 / 弹窗接线（不启动真任务）"),
    ("自测_打印队列.py", 300, "打印队列枚举 / 状态翻译 / 对话框（只读，不发作业）"),
    ("自测_批量打印.py", 600, "批量打印命令行与切段（假打印机）"),
    ("自测_打印提速与合并.py", 600,
     "打印提速（免重排/快保存/首批早提交）与「合并成一个文件输出」（假打印机）"),
    ("自测_合并输出到输入目录.py", 300,
     "默认开启 / 合并产物落到输入文件夹 / 多目录与同名保护 / 界面置灰"),
    ("自测_按文件夹合并.py", 300,
     "每个文件夹一个 PDF / 文件夹名命名 / 页数与书签 / 同名加序号"),
    ("自测_目录与书签.py", 300,
     "自动目录页 / 两级书签 / 页码偏移 / 小册子跳过"),
    ("自测_页眉页脚变量.py", 300,
     "页眉页脚变量展开 / 页码不重复追加 / 无上下文留空"),
    ("自测_右键菜单.py", 300,
     "命令模板 / 安装与读回 / 移除与重复移除（HKCU）"),
    ("自测_界面.py", 600, "界面冒烟 + 截图"),
    ("自测_多语言.py", 300, "中英文切换 / 词条回退 / 设置持久化 / 重建界面"),
    ("验证_关于对话框.py", 300, "「关于」版权与赞赏码"),
    ("验证_列宽与拖放.py", 300, "列宽可拖 / 整窗拖放"),
    ("自测_列宽自适应.py", 300, "列宽按内容自适应 / 手工宽度不受干扰"),
    ("自测_主题统一.py", 300, "两套主题颜色审计（含 8 个对话框）/ 勾选框是自画的 ✓"),
    ("自测_启动不卡.py", 300, "打印机/纸盒查询不许卡住开窗（离线打印机的场景）"),
    ("自测_临时目录探测.py", 300, "临时目录探测不许空转（mkstemp 无限重试的教训）"),
    ("验证_工具栏.py", 300, "工具栏分组 / 图标 / 主题"),
    ("验证_标题栏与图标.py", 300, "DWM 标题栏重着色 / 图标"),
    ("自测_环境自检.py", 300, "打印环境自检：只读体检 / 可复制报告 / 窗口冒烟（绝不真打印）"),
    ("自测_日常体验.py", 300, "单实例文件转交 / 打印历史重打与清空 / 任务完成弹窗按钮"),
    ("自测_场景导入导出.py", 300, "场景导出脱敏 / 导入校验与重名策略 / 坏文件不污染"),
    ("自测_转换缓存.py", 300, "转换结果缓存：内容哈希 / 参数指纹不误命中 / 原子落盘 / 清理"),
    ("自测_异常留痕.py", 300, "静默异常收敛 / 诊断包脱敏 / errlog.log 死代码修复"),
    ("验证_包内修复.py", 300, "产物里是否真的带着修复（读 exe 归档）"),
    ("自测_安装位置.py", 300, "MSI 记住安装目录 / 快捷方式找回历史安装位置（只读）"),
    ("自测_页签滚动.py", 300, "设置页签不许滑出空白 / 滚动条按需显示 / 滚轮不误伤别的区域"),
]
慢速 = [
    ("自测_exe验货.py", 900, "启动发行版 exe 并截图（需要已打包）"),
    ("验证_启动耗时.py", 600, "量冷启动耗时（需要已打包）"),
    ("基准_速度.py", 1800, "全链路耗时基准"),
]
# ★ 这三个会真的动系统：装/卸载软件、真发打印作业。默认不跑，要人盯着才跑。
破坏性 = [
    ("自测_MSI安装包.py", 1800, "msiexec 真装真卸（需要管理员，会动 %LOCALAPPDATA%）"),
    ("验证_批量打印真机.py", 1200, "真的往打印驱动发作业（需要人工盯「另存为」）"),
    ("验证_队列真机.py", 600, "真的进队一个作业再取消它（离线网络打印机靶子）"),
]


def _decode(blob: bytes) -> str:
    for enc in ("utf-8", "gbk"):
        try:
            return blob.decode(enc)
        except UnicodeDecodeError:
            continue
    return blob.decode("utf-8", "replace")


def _kill_tree(pid: int) -> None:
    """把这个进程连同它拉起来的子孙一起杀掉（Office/WPS 会留下子进程）。"""
    if not pid:
        return
    try:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=30,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception:
        pass


def run_one(script: str, timeout: int) -> tuple[int, float, str]:
    """跑一个脚本，返回 (退出码, 耗时秒, 输出文本)。超时按 1 算。

    **输出重定向到文件，不用管道**：脚本里会拉起 Office/WPS/LibreOffice，
    它们继承 stdout 管道后即便自己退了，管道也不会关闭 ——
    `subprocess.run(capture_output=True, timeout=…)` 的 communicate() 就会
    **卡死到天荒地老**（实测整个自测套件卡在 自测.py 上 707 秒）。
    写文件就没有这个问题：超时直接杀进程树，再读文件里已经写下的部分。
    """
    # BP_NO_ERROR_DIALOG / BP_NO_START_NOTE：自动化下不要弹模态框（错误弹窗、
    # 「上次启动没有正常完成」提醒）—— 弹了就会把脚本挂在那儿等点击，
    # 超时后按失败处理，看起来像产品缺陷。落盘日志照样写，断言照样能查。
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1",
               BP_NO_ERROR_DIALOG="1", BP_NO_START_NOTE="1")
    # 给所有子脚本一个**隔离的数据目录**（2026-10-11）：脚本里会把界面跑起来，
    # 关窗会保存设置 —— 不隔离就会改写用户真实的 data\设置.json（真实事故：
    # 用户的「输出方式」被改成默认的只出 PDF，打印机/纸张全被置灰）。
    ISOLATED_DATA.mkdir(parents=True, exist_ok=True)
    env["BP_DATA_DIR"] = str(ISOLATED_DATA)
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    LOGS.mkdir(parents=True, exist_ok=True)
    log_path = LOGS / (Path(script).stem + ".log")
    t0 = time.time()
    timed_out = False
    rc = 1
    with open(log_path, "wb") as fh:
        proc = subprocess.Popen([sys.executable, str(TESTS / script)],
                                stdout=fh, stderr=subprocess.STDOUT,
                                env=env, creationflags=flags)
        try:
            rc = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill_tree(proc.pid)
            with contextlib.suppress(Exception):
                proc.wait(timeout=20)
            rc = 1
    out = _decode(log_path.read_bytes()) if log_path.exists() else ""
    if timed_out:
        out += f"\n[超时] {timeout} 秒还没跑完，已结束该进程树，按失败处理。\n"
    return rc, time.time() - t0, out


# 自测会在产品的 data\temp 里建工作目录（safe_mkdtemp）。以前它们跑完就留在那儿，
# 现场实测堆了 45 个目录 / 4.4 MB —— 用户跑一次自测，data\temp 就多一堆垃圾
# （2026-10-11 审计 3-E「测试临时目录收口」）。这里只清扫**已知的测试前缀**，
# 而且只动 1 小时前的（避免删掉此刻还在跑的那个测试的目录）。
_TEST_SCRATCH_PREFIXES = (
    "效率自测_", "自测dir_", "自测_探测", "暂停自测", "压缩包__拖入自测", "测试压缩包",
    "probe_", "_probe_", "stillbad_", "合并失败_", "probe_matrix_",
)


def sweep_test_scratch(min_age_seconds: float = 3600.0) -> tuple[int, float, int]:
    """清掉自测留在 data\\temp 里的工作目录，返回 (删掉几个, 释放 MB, 没删掉几个)。"""
    import shutil as _sh
    import time as _time
    base = Path(__file__).resolve().parent.parent / "data" / "temp"
    if not base.is_dir():
        return 0, 0.0, 0
    cutoff = _time.time() - min_age_seconds
    gone = denied = 0
    freed = 0.0
    for p in list(base.iterdir()):
        if not p.is_dir() or not p.name.startswith(_TEST_SCRATCH_PREFIXES):
            continue
        try:
            if p.stat().st_mtime >= cutoff:
                continue
            size = sum(f.stat().st_size for f in p.rglob("*") if f.is_file())
            _sh.rmtree(str(p))
            gone += 1
            freed += size / 1048576
        except Exception:                                         # noqa: BLE001
            denied += 1          # ACL 拒绝等情况：算出来，别静默
    return gone, round(freed, 2), denied


def keep_failure_artifacts(script: str, text: str) -> Path | None:
    """把失败脚本的现场单独留一份（2026-10-11 审计 3-E「失败保现场」）。

    原来每个脚本的日志都写进 `LOG_DIR/<脚本>.log` —— 下一次运行**直接覆盖**。
    于是"昨天那次失败到底是什么样"永远拿不回来，只能靠人当场复制。
    这里给失败的脚本另存一份到 `LOG_DIR/失败现场/<月日_时分秒>/`，
    带时间戳、不会被覆盖；成功的不留（免得堆垃圾）。返回落盘路径，失败返回 None。
    """
    try:
        stamp = time.strftime("%m%d_%H%M%S")
        keep = LOG_DIR / "失败现场" / stamp
        keep.mkdir(parents=True, exist_ok=True)
        dst = keep / f"{Path(script).stem}.log"
        dst.write_text(text, encoding="utf-8", errors="replace")
        return dst
    except Exception:                                             # noqa: BLE001
        return None


def parse_counts(text: str) -> tuple[int, int, int]:
    """从脚本输出里抠出（通过数, 失败数, 跳过数），拿不到就返回 (-1, -1, -1)。

    2026-10-11 审计（3-E）：**脚本内部的"跳过"以前完全不可见** —— 一个脚本断开
    可选组件后把所有断言都跳过了，照样退出 0、照样在汇总里显示"通过"，等于
    静默少测一大片。这里把每行形如「通过 26/26，跳过 0」「通过 15，失败 0，跳过 0」
    「结果：通过 37，失败 0，跳过 0」的数字都抠出来，按**最大值**归并（一个脚本
    可能分几段打印）。抠不到就返回 -1，表示"这个脚本不按这个格式汇报"。
    """
    pas = fai = ski = -1
    for line in text.splitlines():
        # 通过 26/26  或  通过 15  或  通过 37
        # 以**最后一处**为准，不是取最大值：脚本中间常有叙述句（真实例子：
        # 「坏的那个单独判失败（失败 1），其余 5 个照常成功」），取最大值会把它
        # 当成统计数字，给一个通过的脚本报出吓人的「失败 1」。汇总都在末尾。
        m = re.search(r"通过\s*[:：]?\s*(\d+)", line)
        if m:
            pas = int(m.group(1))
        m = re.search(r"失败\s*[:：]?\s*(\d+)", line)
        if m:
            fai = int(m.group(1))
        m = re.search(r"跳过\s*[:：]?\s*(\d+)", line)
        if m:
            ski = int(m.group(1))
    return pas, fai, ski


def verdict(rc: int) -> str:
    if rc == 0:
        return "通过"
    if rc == 77:
        return "跳过"
    return "失败"


def main() -> int:
    argv = [a for a in sys.argv[1:]]
    if "-h" in argv or "--help" in argv or "--列出" in argv:
        print(__doc__)
        print("可用脚本（★ = 需要 --慢速，⚠ = 需要 --破坏性）：")
        for tag, group in (("", 常规), ("★", 慢速), ("⚠", 破坏性)):
            for script, timeout, note in group:
                print(f"  {tag} {script:<28} (超时 {timeout}s)  {note}")
        return 0

    flags = {a for a in argv if a.startswith("--")}
    filters = [a for a in argv if not a.startswith("--")]
    # --排除=xxx：跳过文件名含 xxx 的脚本（写完整文件名最准，比如 --排除=自测_Office.py
    # 不会把「自测_Office变体格式.py」也排掉）。用于「某个环节在这台机器上暂时跑不了」
    # 的场景 —— 别用它掩盖真实失败，排除掉的脚本要单独说明原因。
    excludes = [a.split("=", 1)[1] for a in argv if a.startswith("--排除=")]
    excludes += [a.split("=", 1)[1] for a in argv if a.startswith("--exclude=")]
    want_all = "--全部" in flags or "--all" in flags
    want_slow = want_all or "--慢速" in flags or "--slow" in flags
    want_danger = want_all or "--破坏性" in flags or "--danger" in flags

    try:
        import pymupdf  # noqa: F401
    except ImportError:
        print("=" * 74)
        print("[跳过] 当前解释器里没有 pymupdf，这些自测跑不了。")
        print(f"       现在用的是：{sys.executable}")
        print("       请用项目虚拟环境里的解释器跑：")
        print(r"         ..\.venv\Scripts\python.exe tests\运行全部自测.py")
        print("=" * 74)
        return 77

    jobs = list(常规)
    if want_slow:
        jobs += 慢速
    if want_danger:
        jobs += 破坏性
    if filters:
        jobs = [j for j in jobs if any(f in j[0] for f in filters)]
    if excludes:
        dropped = [s for s, _t, _n in jobs if any(e in s for e in excludes)]
        jobs = [j for j in jobs if not any(e in j[0] for e in excludes)]
        if dropped:
            print("[已排除] " + "、".join(dropped) + "（原因请写在报告里）")
    # 恢复项目时丢了 12 个测试脚本（历史备份里也没有）。它们留在清单里是为了
    # 以后补回来时自动生效；但文件不存在**不该算失败** —— 否则全量门禁永远是红的，
    # 真失败反而被淹掉。这里按「缺失（未运行）」单列，不影响退出码。
    missing = [j for j in jobs if not (TESTS / j[0]).is_file()]
    jobs = [j for j in jobs if (TESTS / j[0]).is_file()]
    if missing:
        print(f"[缺失] 以下 {len(missing)} 个脚本在 tests\\ 里不存在，按「跳过」计（不是失败）：")
        for script, _t, _n in missing:
            print(f"        {script}")
    if not jobs and not missing:
        print("没有匹配的脚本。可用：", "、".join(s for s, _t, _n in 常规 + 慢速 + 破坏性))
        return 1

    # 先备齐固定素材（脚本之间以前就是靠这个隐式传递的）
    print("=" * 74)
    print("准备样本（tests/_工具_样本.py）")
    print("=" * 74)
    try:
        from _工具_样本 import ensure_samples
        samples = ensure_samples()
        print(f"样本就绪：{len(samples)} 项")
    except Exception as exc:  # noqa: BLE001
        print(f"⚠ 样本准备失败：{type(exc).__name__}: {exc}（继续跑，缺样本的用例会失败/跳过）")

    if want_danger:
        print()
        print("=" * 74)
        print("⚠ 已包含**破坏性**脚本：会真装真卸软件、真往打印驱动发作业。")
        print("  安装包那两条要管理员权限，并且会动 %LOCALAPPDATA%\\Programs 与桌面；")
        print("  真机打印那条要求 BATCHPRINT_ALLOW_REAL_PRINT_TEST=1 且要人盯着「另存为」框。")
        print("=" * 74)

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    print()
    print(f"解释器：{sys.executable}")
    print(f"共 {len(jobs)} 个脚本，完整输出存到 {LOG_DIR}")
    print()

    summary: list[tuple[str, int, float, str]] = []
    for script, timeout, note in jobs:
        print(f"→ {script}  ({note}) ...", flush=True)
        rc, secs, out = run_one(script, timeout)
        (LOG_DIR / f"{script}.log").write_text(out, encoding="utf-8", errors="replace")
        summary.append((script, rc, secs, note))
        pas, fai, ski = parse_counts(out)
        # "空过"：退出码 0，但一项断言都没通过、却又报了跳过 —— 事实上什么都没验
        empty_pass = (rc == 0 and pas == 0)
        if empty_pass:
            rc = 1                     # 计为失败，别让绿字骗人
        print(f"  [{verdict(rc)}] 退出码 {rc}，耗时 {secs:.1f} 秒"
              + (f"（内部：通过 {pas} / 失败 {fai} / 跳过 {ski}）"
                 if pas >= 0 or ski > 0 else ""))
        if empty_pass:
            print("  ⚠ 这个脚本退出码是 0，但**一项断言都没通过**"
                  "（全被跳过了）—— 按失败计，请查它为什么没验到东西。")
        elif ski > 0:
            print(f"  ⚠ 内部跳过了 {ski} 项（环境/可选组件不满足），这些**没有被验证**。")
        if rc not in (0, 77):
            tail = [ln for ln in out.strip().splitlines() if ln.strip()][-12:]
            print("  ---- 输出尾部（完整看 %s）----" % (LOG_DIR / f"{script}.log"))
            for ln in tail:
                print("  | " + ln)
            # 失败保现场：另存一份带时间戳的，别被下次运行覆盖
            _kept = keep_failure_artifacts(script, out)
            if _kept:
                print(f"  ---- 失败现场已保留：{_kept} ----")
        print()

    print("=" * 74)
    print("汇总")
    print("=" * 74)
    for script, rc, secs, note in summary:
        print(f"  {verdict(rc):<4} {rc:>3}  {secs:7.1f}s  {script}")
    failed = [s for s, rc, _t, _n in summary if rc not in (0, 77)]
    skipped = [s for s, rc, _t, _n in summary if rc == 77]
    inner_skips: list[tuple[str, int]] = []
    for script, _rc, _secs, _n in summary:
        try:
            _txt = (LOG_DIR / f"{script}.log").read_text(encoding="utf-8", errors="replace")
        except Exception:                                         # noqa: BLE001
            continue
        _p, _f, _s = parse_counts(_txt)
        if _s > 0:
            inner_skips.append((script, _s))
    if inner_skips:
        print("⚠ 以下脚本**内部**跳过了断言（汇总的「通过」里包含这些未验证项）：")
        for _s, _n in inner_skips:
            print(f"    {_s}：跳过 {_n} 项")
        print(f"  合计内部跳过 {sum(n for _s, n in inner_skips)} 项")
    print()
    try:
        _g, _mb, _den = sweep_test_scratch()
        if _g or _den:
            print(f"  （收尾清扫：清掉自测工作目录 {_g} 个 / {_mb} MB"
                  + (f"，另有 {_den} 个因权限没清掉" if _den else "") + "）")
    except Exception as _e:                                   # noqa: BLE001
        print(f"  （收尾清扫跳过：{type(_e).__name__}: {_e}）")
    print(f"通过 {len(summary) - len(failed) - len(skipped)} / 失败 {len(failed)} "
          f"/ 跳过 {len(skipped)} / 缺失 {len(missing)}"
          f"（共 {len(summary) + len(missing)}）")
    if failed:
        print("失败：", "、".join(failed))
    if skipped:
        print("跳过：", "、".join(skipped))
    if missing:
        print("缺失（未运行，按跳过计）：", "、".join(s for s, _t, _n in missing))
    print("=" * 74)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
