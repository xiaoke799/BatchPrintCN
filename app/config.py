# -*- coding: utf-8 -*-
"""全局常量与默认配置。界面文案一律中文。"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path

APP_NAME = "小可批量打印助手"
APP_VERSION = "1.0.1"
# 一句话卖点：窗口标题栏 / 关于对话框 / 快捷方式说明都用它
APP_TAGLINE = "轻松批量打印 PDF、Word、Excel、图片等文件"
APP_SLOGAN = ("小可批量打印助手，轻松批量打印 PDF、Word、Excel、图片等文件，"
              "拖拽添加、一键打印，告别重复操作，办公打印更省心。")

# 作者与版权（与作者另一个开源项目「孕程记」保持一致）
APP_AUTHOR = "xiaoke799"
APP_LICENSE = "Apache License 2.0"
# 自有代码按 Apache-2.0；但内置的 PyMuPDF/MuPDF 是 AGPL-3.0（进程内 import 属链接），
# 所以**对外分发的整包**依据 AGPL-3.0 授权给收件人。这个常量给「关于」对话框用。
APP_LICENSE_AGGREGATE = "GNU AGPL-3.0"
APP_COPYRIGHT = "© 2026 xiaoke799 · Apache License 2.0"
APP_EMAIL = "celiang-xiang@foxmail.com"
APP_GITHUB = "https://github.com/xiaoke799"
APP_QQ_GROUP = "689881692"

# ---------------------------------------------------------------- 数据目录
# 环境变量要先设好（必须在 import matplotlib 之前）：
#   MPLCONFIGDIR —— matplotlib 默认把字体缓存写进 **用户目录**（%USERPROFILE%\.matplotlib）。
#   2026-10-11 审计（打包 A5）：受限账户/只读漫游配置下这一步会失败，
#   日志里就是一行 matplotlib 的警告，用户完全看不懂；重装/换机器还会重建缓存。
#   指到程序自己的临时目录里最稳。
#   MPLBACKEND=Agg —— 只用它生成位图，不需要任何 GUI 后端（避免在某些环境里找不到后端）。
try:
    import os as _os
    _mpl_dir = Path(tempfile.gettempdir()) / "XiaoKeBatchPrint_mpl"
    _mpl_dir.mkdir(parents=True, exist_ok=True)
    _os.environ.setdefault("MPLCONFIGDIR", str(_mpl_dir))
    _os.environ.setdefault("MPLBACKEND", "Agg")
except Exception:                                                 # noqa: BLE001
    pass

DATA_DIR_NAME = "data"
# 目录名一律用**英文**。这些路径最终会出现在命令行上交给 SumatraPDF、
# LibreOffice、ODA File Converter 这些外部组件，非 ASCII 路径在部分组件的
# 代码页下会变成乱码、甚至直接打不开文件（踩过）。安装目录本身也是英文的，
# 见 installer.wxs 的安装目录设置（MSI 是我们唯一的安装包形态）。
_LEGACY_DATA_NAME = "数据"       # 1.0.0 之前用的中文目录名，启动时自动改名
_SUBDIR_RENAMES = {"输出": "output", "临时": "temp", "日志": "logs"}

# 打包成 exe 后：代码在临时目录 _MEIPASS 里，数据写到 exe 旁边，避免每次启动丢失
if getattr(sys, "frozen", False):
    _MEI = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    BASE_DIR = _MEI
    TOOLS_DIR = _MEI / "tools"
    _EXE_DIR = Path(sys.executable).resolve().parent
else:
    BASE_DIR = Path(__file__).resolve().parent.parent
    TOOLS_DIR = BASE_DIR / "tools"
    _EXE_DIR = BASE_DIR

_BESIDE_DATA = _EXE_DIR / DATA_DIR_NAME
_LEGACY_BESIDE = _EXE_DIR / _LEGACY_DATA_NAME


def _writable_dir(path: Path) -> bool:
    """这个目录能不能真的写进去。

    只看 mkdir 不够：目录已经存在时 mkdir(exist_ok=True) 会直接成功，
    哪怕它根本没有写权限。所以真写一个探测文件再删掉。
    """
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".写入探测"
        probe.write_text("", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False


def _rename(src: Path, dst: Path) -> bool:
    """同卷就地改名：只是改目录项，不搬文件，旧数据的设置和输出立刻就跟过来了。"""
    try:
        src.rename(dst)
        return True
    except OSError:
        return False                    # 被占用/跨卷就放弃，不至于让程序起不来


def _migrate_legacy_data() -> None:
    """把老版本的中文目录名平滑升级成英文的。

    1.0.0 之前数据放在 exe 旁边的「数据\\输出」这类中文路径下，现在改成
    data\\output。老用户升级后必须还能看到自己的设置和历史记录，所以先改名
    再决定用哪个目录；改不动就算了，后面 _pick_data_dir 会另选可写位置。
    """
    if _LEGACY_BESIDE.is_dir() and not _BESIDE_DATA.exists():
        _rename(_LEGACY_BESIDE, _BESIDE_DATA)
    if not _BESIDE_DATA.is_dir():
        return
    for old, new in _SUBDIR_RENAMES.items():
        src, dst = _BESIDE_DATA / old, _BESIDE_DATA / new
        if src.is_dir() and not dst.exists():
            _rename(src, dst)


def _pick_data_dir() -> Path:
    """设置/日志/输出放哪儿。

    优先放 exe 旁边的 data\\ —— 免安装版把整个文件夹拷走时，设置能跟着一起走。
    安装版同理：安装程序会给这个目录授写权限（installer.wxs 里对 data\\ 的处理），
    所以就算装到 C:\\Program Files 也写得进去，用户的数据和程序在一起。
    只有那儿真的写不进去时才退到用户目录 —— 保证程序在任何位置都打得开，
    而不是在下面建目录那一步抛异常、连窗口都出不来。

    ⚠️ 2026-10-11 第二轮：`BP_DATA_DIR` 必须在**探测/建目录/迁移旧目录之前**就认。
    以前它是在 `DATA_DIR = _pick_data_dir()` **之后**才覆盖的，于是"exe 旁边的
    data\\ 能不能写"这一步会先把目录建出来（`_writable_dir` 里 mkdir + 写探测文件）
    —— 自动化每跑一次 exe，交付物文件夹里就多一个空的 `data\\`；
    `_migrate_legacy_data()` 还可能顺手把人家真实的「数据」目录改名。隔离就得真隔离。
    """
    _override = _os.environ.get("BP_DATA_DIR")
    if _override:
        return Path(_override)
    _migrate_legacy_data()
    if _writable_dir(_BESIDE_DATA):
        return _BESIDE_DATA
    fallback = (Path(os.environ.get("LOCALAPPDATA") or Path.home())
                / "XiaoKeBatchPrint" / DATA_DIR_NAME)
    if _writable_dir(fallback):
        return fallback
    return _BESIDE_DATA          # 两处都不行就还是用它，让后续报错更直白


DATA_DIR = _pick_data_dir()
# 数据目录覆盖（2026-10-11）：自测/探针会把界面跑起来并正常关闭，而关窗会
# save_settings() —— 没有隔离时它们会**直接改写用户的真实 data\设置.json**
# （真实事故：用户的「输出方式」被改成默认的只出 PDF，于是打印机/纸张全被置灰、
#  点开始也只生成 PDF，用户以为软件坏了）。测试一律把 BP_DATA_DIR 指到临时目录。
# 覆盖现在在 _pick_data_dir() 里就生效（必须早于"建目录/迁移旧目录"，见那里的注释）。

# 随程序一起打包的图片（赞赏码等）。打包后落在 _MEIPASS/app/images。
IMAGES_DIR = BASE_DIR / "app" / "images"
OUT_DIR = DATA_DIR / "output"
TMP_DIR = DATA_DIR / "temp"
LOG_DIR = DATA_DIR / "logs"
# 转换结果缓存（app/convcache.py）：必须独立成目录，不能放 TMP_DIR / SCRATCH_DIR ——
# 前者的 >24h 残留会被启动清理无条件删掉，后者会被 engine 判为中间文件「用完即删」。
CACHE_DIR = DATA_DIR / "cache" / "conv"
CONFIG_FILE = DATA_DIR / "设置.json"
HISTORY_FILE = DATA_DIR / "历史记录.json"

for _d in (DATA_DIR, OUT_DIR, TMP_DIR, LOG_DIR, CACHE_DIR):
    _d.mkdir(parents=True, exist_ok=True)


def _temp_writable(raw: str) -> bool:
    """这个临时目录真的能写吗（建一个探测文件再删掉）。

    ⚠️ 千万别改回 `tempfile.mkstemp`（2026-10-10 的教训，见 `_probe_file`）：
    它在 Windows 上是**无上限重试循环**，一旦目标目录里建文件总是失败，
    就会一直转下去、烧 CPU、永不返回 —— 现场抓到 5 个无窗口进程各烧 500~600 秒，
    进程活着占住 exe，整个文件夹都删不掉。看门狗抓到的栈就是 _mkstemp_inner。
    """
    global _LAST_PROBE_ERROR, _LAST_PROBE_STUCK
    _LAST_PROBE_ERROR = ""
    _LAST_PROBE_STUCK = False
    try:
        d = Path(raw)
        d.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        _LAST_PROBE_ERROR = "建目录失败：%s" % exc
        return False
    ok, err, stuck = _probe_with_timeout(lambda: _probe_file(d))
    if not ok:
        _LAST_PROBE_ERROR = err
        _LAST_PROBE_STUCK = stuck
    return ok


# 探测文件创建用的函数。做成模块级变量是为了让自测能把它换成
# "永远失败 / 永远卡住"，从而复现 2026-10-10 那次「启动空转」。
_PROBE_OPEN = os.open

# 单次探测的时间上限（秒）。探测是在**导入 config 时同步跑的**（为了尽早把 TMP/TEMP
# 修好给 Office/LibreOffice 用），所以它绝不允许把启动拖住：超时就算"不可用"。
PROBE_TIMEOUT = 1.5
_LAST_PROBE_ERROR = ""
_LAST_PROBE_STUCK = False


def _probe_file(d: Path) -> None:
    """往目录 d 里建一个唯一的探测文件、关掉、删掉；失败就抛异常，**绝不重试**。

    为什么不用 tempfile.mkstemp（2026-10-10 用户报「运行不了，解压的也运行不了，
    还删除不了」的真凶）：它内部是 `for seq in range(TMP_MAX)` 的**重试循环**，
    在 Windows 上把 PermissionError 当成"名字撞了"处理，于是无限往下试。
    用户机器上 %TEMP% 创建文件一直失败 → mkstemp 一直循环 → 启动过程空转，
    窗口永远画不出来，进程却活着占住 exe（文件夹因此删不掉）。
    程序自己的启动看门狗抓到的调用栈就是 `tempfile.py … _mkstemp_inner`。

    所以这里只试一次：名字用 pid+随机，撞名就换个名字（最多 3 次），
    其它任何 OSError 立刻抛出，由调用方判定"不可写"。
    """
    import uuid
    last = None
    for _ in range(3):
        p = d / (".probe_%d_%s" % (os.getpid(), uuid.uuid4().hex[:8]))
        try:
            fd = _PROBE_OPEN(str(p), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError as exc:        # 名字撞了：换一个再来
            last = exc
            continue
        try:
            os.close(fd)
        finally:
            try:
                os.remove(str(p))
            except OSError:
                pass
        return
    raise last if last is not None else OSError("探测文件建不出来")


def _probe_with_timeout(fn, timeout: float = PROBE_TIMEOUT):
    """把一次探测丢进后台线程跑，返回 (能否写, 失败原因, 是否超时)。

    文件系统卡住（网络盘、被安全软件拦住）时，同步探测会把启动一起拖死。
    超时后那个线程就不管了（daemon），主线程照常往下走 —— 探测结果只用于
    "要不要把 TMP/TEMP 指到自己的 data\temp"，宁可判断得保守一点。
    """
    import threading
    box = {}

    def run():
        try:
            fn()
            box["ok"] = True
        except BaseException as exc:          # noqa: BLE001 —— 任何异常都算不可写
            box["ok"] = False
            box["err"] = "%s: %s" % (type(exc).__name__, exc)

    t = threading.Thread(target=run, daemon=True, name="temp-probe")
    t.start()
    t.join(timeout)
    if t.is_alive():
        return False, "探测超时（%.1f 秒没返回）" % timeout, True
    return bool(box.get("ok")), box.get("err", ""), False


def _is_network_path(raw: str) -> bool:
    """纯字符串判断是不是 UNC 网络路径（绝不碰文件系统）。

    Windows 解析一个不可达的 UNC 共享要 40 秒以上（本机实测 42.18 秒），而这段
    代码在**导入 config 时同步跑**。所以只能用字符串识别，不能靠 is_dir/resolve。
    """
    s = str(raw or "").strip()
    return s.startswith("\\\\") or s.startswith("//")


def _ensure_usable_temp_dir() -> str:
    """系统临时目录不可用时，把 TMP/TEMP 指到我们自己的 data\\temp。

    为什么必须连环境变量一起修：程序自己可以把中间文件放 data\\temp（见
    _scratch_dir），但 **Office 和 LibreOffice 内部还要用 %TEMP% 写它们自己的
    临时文件**。2026-10-10 用户实测：跑程序的那个进程里 %TEMP% 不可写，程序退回
    data\\temp 之后，119 份施工日志每一份都报「LibreOffice 转换失败（退出码 1）：
    Please verify input parameters... (SfxBaseModel::impl_store …)」—— 转得出来
    内容，却存不下 PDF。把 TMP/TEMP 指到能写的地方，这类"只剩最后一步失败"就没了。

    三种情况都算"坏"，都要修：
      1. 解析出来的临时目录写不进去；
      2. `tempfile` 退化成"当前目录 / 程序目录"（系统临时目录全不可用时的最后一招，
         此时子进程读到的环境变量通常还是坏的）；
      3. **环境变量 TMP/TEMP 本身指向不可写的位置** —— 即使 Python 自己绕过去了，
         Office / LibreOffice 这些子进程还是照读不误。

    返回提示语（空串 = 一切正常）。
    """
    env_raw = os.environ.get("TMP") or os.environ.get("TEMP") or ""
    # ★ 启动路径绝不碰网络共享（2026-11-17 回归：TMP 指向不可达 UNC 时启动卡 42 秒）。
    # tempfile.gettempdir() 会**真的往候选目录建测试文件**，所以先把坏的环境变量
    # 临时换成自己的目录，再问它；后面把原始 UNC 直接记为「不可用」，一次都不探测。
    unc_env = env_raw if _is_network_path(env_raw) else ""
    if unc_env:
        for _k in ("TMP", "TEMP", "TMPDIR"):
            os.environ[_k] = str(TMP_DIR)
        tempfile.tempdir = None
    try:
        raw = tempfile.gettempdir()          # 用模块级导入，别再局部 import 一层
    except Exception:
        raw = ""
    bad = not raw
    reasons = []
    # 探测一次就够：TMP/TEMP 与 tempfile.gettempdir() 通常是同一个目录；而且一旦
    # 发现"文件系统卡住"（超时）就立刻停手，免得 1.5 秒 × N 次把启动拖慢。
    checked = []
    # unc_env 已经被判坏，绝不能再进这个循环：_temp_writable 里的 mkdir 一样会卡网络。
    for cand in (raw, "" if unc_env else env_raw):
        if not cand:
            continue
        # 只做字符串归一化，**绝不 resolve()**：这里 key 仅仅是给 raw / env_raw
        # 两个候选去重，用不到文件系统真身。Path.resolve() 在 Windows 上会去解析
        # UNC 网络路径，本机实测「TMP 指向不可达共享」时要 42.18 秒才返回 ——
        # 而这个函数是导入 config 时同步跑的，等于把启动拖死（2026-11-17 回归抓到）。
        try:
            key = os.path.normcase(os.path.normpath(str(cand)))
        except Exception:                                          # noqa: BLE001
            key = str(cand).lower()
        if key in checked:
            continue
        checked.append(key)
        if not _temp_writable(cand):
            bad = True
            reasons.append("%s（%s）" % (cand, _LAST_PROBE_ERROR or "写不进去"))
            if _LAST_PROBE_STUCK:
                break
    if unc_env:
        bad = True
        reasons.append(
            "%s（网络路径：连接不可达时解析一次要 40 秒以上，会拖住启动；"
            "已直接改用程序自己的临时目录）" % unc_env)
    if not bad:
        try:
            r = Path(raw).resolve()
            for bad_dir in (Path.cwd().resolve(), Path(BASE_DIR).resolve()):
                if r == bad_dir or bad_dir in r.parents:
                    bad = True
        except Exception:
            bad = True
    if not bad:
        return ""
    if not _temp_writable(str(TMP_DIR)):
        return ""            # 连自己的 data\temp 都写不了，那就没什么可改的了
    try:
        for key in ("TMP", "TEMP", "TMPDIR"):
            os.environ[key] = str(TMP_DIR)
        # tempfile 会把第一次解析的结果缓存起来，改完环境变量必须让它重新解析，
        # 否则 gettempdir() 还是返回那个不可写的目录。
        # （自测里也用 `config.tempfile.tempdir = None` 复位，所以这个模块级导入要留着。）
        tempfile.tempdir = None
    except Exception:
        return ""
    why = ("；原因：" + "；".join(reasons)) if reasons else ""
    return (f"系统临时目录「{raw or env_raw or '（取不到）'}」不可用{why}，已临时把 TMP/TEMP "
            f"指向 {TMP_DIR} —— Office / LibreOffice 的中间文件也改到这里")


TEMP_FIX_NOTE = _ensure_usable_temp_dir()

# tempfile 的命名习惯：mkdtemp() 默认 "tmp"+8 个随机字符；本程序的 DWG 处理用的是
# dwgin_/dwgout_ 前缀。回收残留目录时只认这几种，别误删用户自己的目录。
_TEMP_DIR_RE = re.compile(
    r"^(tmp[0-9a-z_]{8}|dwgin_[0-9a-z_]+|dwgout_[0-9a-z_]+"
    # 2026-10-11 遗漏角度排查发现：批量预转换的暂存目录漏在白名单外，
    # 程序被强杀/断电后它们会一直留在 data\temp 里（里面是用户文档的副本：
    # 既占空间，也把用户的文件留在了临时目录里）。
    r"|lobatch_[0-9a-z_]+|lobatchout_[0-9a-z_]+"
    # 2026-10-11 第三轮审计（A3 第 9 条）实测 data\temp 攒了 387.77 MB / 275 项，
    # 其中 384 MB 是下面这些没人回收的目录。全部是程序/自测自己建的临时目录。
    r"|bp_retry_[0-9a-z_]+|dsh_excel_fit_[0-9a-z_]+|probe_[0-9a-z_]+"
    r"|stillbad_[0-9a-z_]+|_probe_[0-9a-z_]*|libreoffice_profile[0-9a-z_.]*"
    r"|Diagnostics|gen_py|A[0-9]校验|demo_[0-9a-z_]+)$")

# Office（Excel/Word）在临时目录里留下的会话目录：纯 GUID，或 GUID + " - OProcSessId.dat"
_GUID_DIR_RE = re.compile(
    r"^\{[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}\}"
    r"( - OProcSessId\.dat)?$")

# data\temp 里属于"程序中间产物"的文件名前缀（只在程序自己的临时目录里用这条规则，
# 绝不拿到程序目录/用户目录里去按名字删文件）
_JUNK_FILE_PREFIXES = ("emf_", "预览_", "待打印_", "demo_", "r_", "gbk_", "probe", "_probe")


def _force_remove(func, path, _exc):
    """rmtree 删不掉时（只读属性/权限位）先改成可写再删一次。

    2026-10-11 审计：data\temp 里有 15 个目录连当前用户都读不了，
    直接 rmtree 会静静跳过、永远留在盘上。
    """
    try:
        os.chmod(path, 0o700)
        func(path)
    except Exception:
        pass


def _scratch_dir() -> Path:
    """转换过程中的中间 PDF 放哪儿。

    实测（本机装了实时防护类软件）：在项目目录里新建一个文件要 1 秒左右，
    因为每个新文件都要被完整扫一遍；而在系统临时目录里只要 30 毫秒。
    转换一个文件要建好几个中间文件，这个差别会直接变成用户等待的秒数，
    所以中间文件优先放系统临时目录，拿不到才退回程序自己的 data\temp。
    中间文件用完即删，不占空间。
    """
    try:
        raw = tempfile.gettempdir()
        # tempfile 挑临时目录时会按候选表一路往下退：TMP/TEMP/TMPDIR →
        # %LOCALAPPDATA%\Temp → %SYSTEMROOT%\Temp → c:\temp … → **当前目录**。
        # 前面几个都写不进去时，它就返回当前目录，于是中间文件落到程序自己
        # 所在的文件夹里 —— 打包发出去以后，用户会看到安装目录里凭空多出一个
        # 「XiaoKeBatchPrint_tmp」。所以这里要挡住「落在程序目录里」这种情况，
        # 宁可慢一点用程序自己的 data\temp，也别在人家的目录里乱建东西。
        cand = Path(raw).resolve()
        for bad in (Path.cwd().resolve(), Path(BASE_DIR).resolve()):
            if cand == bad or bad in cand.parents:
                return TMP_DIR
        # 目录名用英文：中间 PDF 的路径会传给 SumatraPDF 打印，非 ASCII 路径
        # 在外部组件的命令行上有踩雷风险（和 DATA_DIR_NAME 同一个理由）。
        d = cand / "XiaoKeBatchPrint_tmp"
        d.mkdir(parents=True, exist_ok=True)
        # 同样不能用 mkstemp（见 _probe_file 的注释）：只试一次 + 限时。
        if not _temp_writable(str(d)):
            return TMP_DIR
        return d
    except Exception:
        return TMP_DIR


SCRATCH_DIR = _scratch_dir()


def cleanup_stale_temp(max_age_hours: float = 24.0,
                       report: dict | None = None) -> int:
    """回收上次运行残留下来的中间文件。

    中间文件正常路径上用完就删（engine 的 scratch 清理、from_metafile 的
    finally），但程序被强杀/断电时就留在那儿了；以前没有任何回收机制，
    系统临时目录和 data\\temp 会一直涨。这里只删**超过 24 小时**的，
    不会碰另一个正在运行的实例正在用的文件。

    只认这几类自己生成的中间产物，绝不动 data\\temp 里别的目录
    （比如测试脚本自己的工作目录、输出的 PDF）。

    2026-10-11 审计（3-E 残留可见性）：原来所有异常都被 `continue` 吞掉，
    **删不掉的残留完全不可见**。实测本机 `data\\temp` 堆了 45 个目录 / 4.4 MB，
    其中若干因为 ACL 拒绝（早期在不同权限上下文里创建的）连列目录都失败，
    而界面上一个字都不说，用户只会看到这个目录越来越大。
    现在把失败情况填进 `report`（传 dict 才填，返回值仍是回收数量，兼容旧调用）。
    """
    removed = 0
    failed = 0
    failed_bytes = 0
    samples: list[str] = []
    try:
        import time as _time
        cutoff = _time.time() - max_age_hours * 3600
        targets = [Path(SCRATCH_DIR)]
        if Path(TMP_DIR) != Path(SCRATCH_DIR):
            targets.append(Path(TMP_DIR))
        # 程序目录也要看一眼：临时目录不可用时 `tempfile` 会退化成"当前目录"，
        # 于是 `mkdtemp()` 直接在 exe 旁边建 `tmpXXXXXXXX`（实测 2026-10-10 就有一个
        # 这样的目录卡在发行版里，把重新打包都挡住了）。现在 _ensure_usable_temp_dir
        # 已经会先把临时目录修好，这里只是把历史上遗留的、以及强杀留下的清掉。
        targets.append(Path(BASE_DIR))
        for root in targets:
            if not root.is_dir():
                continue
            for p in root.iterdir():
                try:
                    if p.stat().st_mtime >= cutoff:
                        continue
                    name = p.name
                    if p.is_dir():
                        # 只认自己那几种命名，别的目录一律不碰；GUID 会话目录
                        # （Office 留下的）只在程序自己的临时目录里回收。
                        if _TEMP_DIR_RE.match(name) or (
                                root == Path(TMP_DIR) and _GUID_DIR_RE.match(name)):
                            shutil.rmtree(str(p), ignore_errors=False,
                                          onerror=_force_remove)
                            removed += 1
                        continue
                    if not p.is_file():
                        continue
                    if (root == Path(SCRATCH_DIR) or name.startswith(("emf_", "预览_"))
                            or (root == Path(TMP_DIR)
                                and name.startswith(_JUNK_FILE_PREFIXES))):
                        p.unlink()
                        removed += 1
                except Exception:
                    # 记下来（而不是静默跳过）：名字 + 体积，界面上要能提醒用户
                    failed += 1
                    try:
                        failed_bytes += _tree_size(p)
                    except Exception:                             # noqa: BLE001
                        pass
                    if len(samples) < 5:
                        samples.append(p.name)
                    continue
    except Exception:
        pass
    if report is not None:
        report.update(removed=removed, failed=failed,
                      failed_bytes=failed_bytes,
                      # 只给 MB 会把小残留四舍五入成 0.0（实测 2 KB → 0.0 MB，
                      # 等于没报），所以同时给 KB 让调用方按大小选单位。
                      failed_kb=round(failed_bytes / 1024, 1),
                      failed_mb=round(failed_bytes / 1048576, 2),
                      samples=samples)
    return removed


def _tree_size(p: Path) -> int:
    """目录/文件的字节数（用于把"没清掉的残留"报成可理解的体积）。"""
    try:
        if p.is_file():
            return p.stat().st_size
    except Exception:                                             # noqa: BLE001
        return 0
    total = 0
    for sub in p.rglob("*"):
        try:
            if sub.is_file():
                total += sub.stat().st_size
        except Exception:                                         # noqa: BLE001
            continue
    return total

# ---------------------------------------------------------------- 纸张尺寸
# 单位：毫米（宽 x 高，纵向）
PAPER_SIZES_MM = {
    "跟随原文件": (210.0, 297.0),   # 特殊值：保持源文档自己的纸张、方向、页边距
    "A3": (297.0, 420.0),
    "A4": (210.0, 297.0),
    "A5": (148.0, 210.0),
    "A6": (105.0, 148.0),
    "B4": (257.0, 364.0),
    "B5": (182.0, 257.0),
    "16开": (195.0, 270.0),
    "32开": (135.0, 195.0),
    "8开": (270.0, 390.0),
    "Letter": (215.9, 279.4),
    "Legal": (215.9, 355.6),
    "Tabloid(11x17)": (279.4, 431.8),
    "信封DL": (110.0, 220.0),
    "信封C5": (162.0, 229.0),
    "自定义": (210.0, 297.0),
}

MM_TO_PT = 72.0 / 25.4


def paper_size_pt(name: str, landscape: bool = False,
                  custom_w_mm: float = 210.0, custom_h_mm: float = 297.0) -> tuple[float, float]:
    """返回纸张尺寸（磅）。"""
    if name == "自定义":
        w_mm, h_mm = float(custom_w_mm), float(custom_h_mm)
    else:
        w_mm, h_mm = PAPER_SIZES_MM.get(name, PAPER_SIZES_MM["A4"])
    if landscape:
        w_mm, h_mm = h_mm, w_mm
    return w_mm * MM_TO_PT, h_mm * MM_TO_PT


# ---------------------------------------------------------------- 枚举选项（中文）
DUPLEX_OPTIONS = ["单面", "双面（长边翻转）", "双面（短边翻转）"]
COLOR_OPTIONS = ["彩色", "黑白（灰度）"]
ORIENT_OPTIONS = ["自动", "纵向", "横向"]
# 方向方式：同文档=每页沿用原文档方向；同打印机=不干预，交给打印机驱动；
# 后两项=强制纵向 / 强制横向
ORIENT_MODE_OPTIONS = ["同文档（按每页方向）", "同打印机（沿用打印机设置）",
                       "纵向（强制）", "横向（强制）"]
# Excel 转 PDF 时如何处理页面缩放。默认「原样」= 完全沿用工作簿里设好的
# 打印区域、页边距、纸张、方向、缩放比例，不做任何改动。
EXCEL_FIT_OPTIONS = ["原样（保留原设置）", "缩放到一页宽", "缩放到一页"]
EXCEL_SCOPE_OPTIONS = ["全部工作表", "仅第一张工作表"]
COLLATE_OPTIONS = ["按文档（一份一份出）", "按页（第一份全部第1页…）", "交给打印机"]
AFTER_PRINT_OPTIONS = ["不处理", "移动到文件夹", "复制到文件夹", "删除源文件"]
SCALE_OPTIONS = ["适应纸张", "实际大小", "自定义缩放"]
NUP_OPTIONS = [1, 2, 4, 6, 8, 9, 16]
NUP_LAYOUTS = {  # 每张纸页数 -> (列, 行)
    1: (1, 1), 2: (1, 2), 4: (2, 2), 6: (2, 3), 8: (2, 4), 9: (3, 3), 16: (4, 4),
}
NUP_ORDER_OPTIONS = ["横向先行", "纵向先行"]
OUTPUT_MODES = [
    "合并打印到同一个 PDF 文件",
    # 2026-12-01：竣工资料按桩号分目录，每个目录要出一个 PDF —— 全合并和
    # 每个文件单独输出之间缺的这一档。
    "每个文件夹合并成一个 PDF",
    "每个文件单独输出 PDF",
    "发送到打印机",
    "合并为一个 PDF 并打印",
]

# 文件类型
KIND_PDF = "PDF"
KIND_WORD = "Word"
KIND_EXCEL = "Excel"
KIND_PPT = "演示文稿"
KIND_IMAGE = "图片"
KIND_TEXT = "文本"
KIND_WEB = "网页"           # HTML：能排版就按浏览器那样排，不用装 Office
KIND_EBOOK = "电子文档"      # EPUB/MOBI/FB2/CBZ/XPS，MuPDF 原生读，不用装 Office
KIND_CAD = "CAD图纸"
KIND_ARCHIVE = "压缩包"
KIND_OTHER = "其他"

# ------------------------------------------------------------------ 扩展名 -> 类型
# 分三类：
#   ① 必须要 Office/WPS/LibreOffice 的（doc/xls/ppt/odf/dps…）
#   ② 程序自己就能转的（PDF、图片、文本、CSV/TSV、DXF、HPGL、SVG、EPUB、网页…）
#   ③ 压缩包，导入时自动展开
EXT_KIND_MAP = {
    ".pdf": KIND_PDF,

    # —— Word 系：含 Office/WPS 的模板与「启用宏」变体，都走同一套转换 ——
    ".doc": KIND_WORD, ".docx": KIND_WORD, ".docm": KIND_WORD,
    ".dot": KIND_WORD, ".dotx": KIND_WORD, ".dotm": KIND_WORD,
    ".rtf": KIND_WORD, ".wps": KIND_WORD, ".wpt": KIND_WORD,

    # —— Excel 系 ——
    ".xls": KIND_EXCEL, ".xlsx": KIND_EXCEL, ".xlsm": KIND_EXCEL, ".xlsb": KIND_EXCEL,
    ".xlt": KIND_EXCEL, ".xltx": KIND_EXCEL, ".xltm": KIND_EXCEL,
    ".et": KIND_EXCEL, ".ett": KIND_EXCEL,
    # csv/tsv 走程序内置的表格渲染，不需要装 Office
    ".csv": KIND_EXCEL, ".tsv": KIND_EXCEL,

    # —— 演示文稿系 ——
    ".ppt": KIND_PPT, ".pptx": KIND_PPT, ".pptm": KIND_PPT,
    ".pps": KIND_PPT, ".ppsx": KIND_PPT,
    ".pot": KIND_PPT, ".potx": KIND_PPT, ".potm": KIND_PPT,
    ".dps": KIND_PPT, ".dpt": KIND_PPT,

    # —— 图片：Pillow 自带解码器的都挂上（avif/ico/jp2/psd 都不用另装库）——
    ".jpg": KIND_IMAGE, ".jpeg": KIND_IMAGE, ".jpe": KIND_IMAGE, ".jfif": KIND_IMAGE,
    ".png": KIND_IMAGE, ".bmp": KIND_IMAGE, ".dib": KIND_IMAGE, ".gif": KIND_IMAGE,
    ".tif": KIND_IMAGE, ".tiff": KIND_IMAGE, ".webp": KIND_IMAGE,
    ".tga": KIND_IMAGE, ".pcx": KIND_IMAGE,            # Pillow 原生支持
    ".avif": KIND_IMAGE, ".ico": KIND_IMAGE, ".jp2": KIND_IMAGE, ".j2k": KIND_IMAGE,
    ".psd": KIND_IMAGE, ".ppm": KIND_IMAGE, ".pgm": KIND_IMAGE,
    ".pbm": KIND_IMAGE, ".pnm": KIND_IMAGE,
    ".emf": KIND_IMAGE, ".wmf": KIND_IMAGE,            # Windows 图元文件，走 GDI+ 光栅化
    ".svg": KIND_IMAGE, ".svgz": KIND_IMAGE,           # 矢量图，走 MuPDF，转出来还是矢量

    # —— 文本：程序内置排版，中文不依赖 Office ——
    ".txt": KIND_TEXT, ".text": KIND_TEXT, ".md": KIND_TEXT, ".markdown": KIND_TEXT,
    ".log": KIND_TEXT, ".ini": KIND_TEXT, ".json": KIND_TEXT, ".xml": KIND_TEXT,
    ".yaml": KIND_TEXT, ".yml": KIND_TEXT, ".sql": KIND_TEXT, ".tex": KIND_TEXT,
    ".srt": KIND_TEXT, ".ass": KIND_TEXT, ".vtt": KIND_TEXT,
    ".conf": KIND_TEXT, ".cfg": KIND_TEXT, ".properties": KIND_TEXT,
    ".css": KIND_TEXT, ".js": KIND_TEXT, ".py": KIND_TEXT,
    ".bat": KIND_TEXT, ".cmd": KIND_TEXT, ".sh": KIND_TEXT,
    ".reg": KIND_TEXT, ".inf": KIND_TEXT,

    # —— 网页 ——
    ".html": KIND_WEB, ".htm": KIND_WEB, ".xhtml": KIND_WEB,

    # —— 电子文档：MuPDF 原生支持，**完全不需要装 Office** ——
    ".epub": KIND_EBOOK, ".mobi": KIND_EBOOK, ".azw": KIND_EBOOK, ".azw3": KIND_EBOOK,
    ".fb2": KIND_EBOOK, ".cbz": KIND_EBOOK, ".xps": KIND_EBOOK, ".oxps": KIND_EBOOK,

    ".dxf": KIND_CAD, ".dwg": KIND_CAD,
    # —— 绘图仪文件（HP-GL/2）：AutoCAD / CASS 出图常见，走 HPGL 矢量渲染 ——
    ".plt": KIND_CAD, ".hpgl": KIND_CAD, ".hgl": KIND_CAD, ".hg": KIND_CAD,

    ".zip": KIND_ARCHIVE, ".rar": KIND_ARCHIVE, ".7z": KIND_ARCHIVE,

    # —— 开放文档格式（OpenDocument）：经本机 Office/WPS/LibreOffice 转 PDF ——
    ".odt": KIND_WORD, ".ods": KIND_EXCEL, ".odp": KIND_PPT, ".odg": KIND_PPT,
}


def _wildcards(kinds: tuple) -> str:
    """按类型反查扩展名，拼成 Tk 文件选择框用的通配符。

    以前映射表一份、文件选择框一份，手写两遍迟早对不上。
    这里直接从 EXT_KIND_MAP 生成，加了新格式两处一起变。
    """
    exts = sorted(e for e, k in EXT_KIND_MAP.items() if k in kinds)
    return ";".join("*" + e for e in exts)


_ALL_SUPPORTED = _wildcards(tuple(set(EXT_KIND_MAP.values()) - {KIND_ARCHIVE}))

FILE_OPEN_WILDCARD = (
    f"所有支持的文件|{_ALL_SUPPORTED};*.zip;*.rar;*.7z|"
    f"PDF 文件|{_wildcards((KIND_PDF,))}|"
    f"Word 文档|{_wildcards((KIND_WORD,))}|"
    f"Excel 表格|{_wildcards((KIND_EXCEL,))}|"
    f"演示文稿|{_wildcards((KIND_PPT,))}|"
    f"图片文件|{_wildcards((KIND_IMAGE,))}|"
    f"网页与电子文档|{_wildcards((KIND_WEB, KIND_EBOOK))}|"
    f"文本文件|{_wildcards((KIND_TEXT,))}|"
    f"CAD 图纸|{_wildcards((KIND_CAD,))}|"
    "全部文件|*.*"
)

# ---------------------------------------------------------------- 默认打印参数
DEFAULT_SETTINGS = {
    "输出模式": OUTPUT_MODES[0],
    "输出文件": str(OUT_DIR / "合并输出.pdf"),
    "输出目录": str(OUT_DIR),
    "打印机": "",            # 空 = 默认打印机
    "份数": 1,
    "页码范围": "",          # 空 = 全部，例如 1-3,5,8-
    "单双面": DUPLEX_OPTIONS[0],
    "色彩": COLOR_OPTIONS[0],
    "纸张": "跟随原文件",
    "自定义纸宽毫米": 210.0,
    "自定义纸高毫米": 297.0,
    "方向": ORIENT_OPTIONS[0],
    "方向方式": ORIENT_MODE_OPTIONS[0],
    "Excel缩放方式": EXCEL_FIT_OPTIONS[0],
    "Excel导出范围": EXCEL_SCOPE_OPTIONS[0],
    "缩放方式": SCALE_OPTIONS[0],
    "自定义缩放百分比": 100,
    "每张纸页数": 1,
    "拼版顺序": NUP_ORDER_OPTIONS[0],
    "页边距毫米": 5.0,
    "拼版间距毫米": 3.0,
    "旋转角度": 0,
    "逐份打印": True,
    "纸张来源": "打印机默认",
    "逐份方式": COLLATE_OPTIONS[0],
    "打印后操作": AFTER_PRINT_OPTIONS[0],
    "打印后文件夹": "",
    "PDF打开密码": "",           # 用于打开受密码保护的源 PDF
    "反向顺序": False,
    "允许重复文件": True,
    "自动居中": True,
    "跳过空白页": False,
    "灰度渲染分辨率": 200,
    # 水印
    "启用水印": False,
    "水印文字": "内部资料",
    "水印字号": 36,
    "水印颜色": "#808080",
    "水印透明度": 0.25,
    "水印角度": 30,
    "水印平铺": True,
    # 页眉页脚
    "启用页眉页脚": False,
    "页眉文字": "",
    "页脚文字": "",
    "页脚显示页码": True,
    "页眉显示文件名": False,
    "页眉页脚字号": 9,
    # 合并选项
    # 默认开启：合并产物放到第一个输入文件所在的文件夹，文件名仍取「输出文件」的名字。
    # 只有会合成一个文件的输出方式才用得上；每个文件单独输出时不受影响。
    "合并输出到输入目录": True,
    "合并时插入书签": True,
    # 2026-12-01：文件来自多个文件夹时，书签做成「文件夹 → 文件」两级
    "书签按文件夹分组": False,
    # 2026-12-01：按书签内容在最前面生成目录页（文件名 + 页码）
    "合并时生成目录页": False,
    "合并时插入分隔页": False,
    "插入封面页": False,
    "封面页文字": "",
    "装订成册（小册子）": False,
    "合并后统一页码": True,
    "每文件后空一页": False,
    "完成后打开文件夹": False,
    "完成后打开 PDF": False,
    # 输出 PDF 属性
    "PDF标题": "批量打印合并输出",
    "PDF作者": "小可批量打印助手",
    "打开密码": "",
    # 打印相关
    "打印后不等待": False,
    # 「发送到打印机」时把全部文件先合成**一个** PDF 再处理（2026-10-11 新增）：
    # 不管选的是真实打印机还是虚拟打印机，都会先落到「合并输出文件」这一个文件里。
    "合并成一个文件输出": False,
    # 界面
    "主题": "浅色",
    "显示预览": True,
    "最近文件数量": 10,
    # 用户拖出来的文件列表列宽（列名 -> 像素）。必须在这里列出来，
    # 因为 load_settings 只保留默认设置里已有的键，没登记的键存了也读不回来。
    "列表列宽": {},
}

# ---------------------------------------------------------------- 办公场景一键套用
# 面向不懂参数的办公室同事：选一个场景，参数自动配好，直接点开始即可。
SCENE_PRESETS = {
    "普通文档（黑白双面 A4）": {
        "输出模式": "合并打印到同一个 PDF 文件", "纸张": "A4", "方向方式": "同文档（按每页方向）",
        "色彩": "黑白（灰度）", "单双面": "双面（长边翻转）", "每张纸页数": 1,
        "缩放方式": "适应纸张", "份数": 1, "合并时插入书签": True,
        "启用页眉页脚": True, "页脚显示页码": True,
    },
    "合同 / 正式文件（彩色单面）": {
        "输出模式": "每个文件单独输出 PDF", "纸张": "A4", "方向方式": "同文档（按每页方向）",
        "色彩": "彩色", "单双面": "单面", "每张纸页数": 1, "缩放方式": "适应纸张", "份数": 1,
    },
    "会议资料（双面 + 目录 + 页码）": {
        "输出模式": "合并打印到同一个 PDF 文件", "纸张": "A4", "方向方式": "同文档（按每页方向）",
        "色彩": "黑白（灰度）", "单双面": "双面（长边翻转）", "合并时插入书签": True,
        "合并时插入分隔页": False, "启用页眉页脚": True, "页脚显示页码": True,
        "页眉显示文件名": True, "份数": 1,
    },
    "试卷 / 讲义（2 合 1 双面）": {
        "输出模式": "合并打印到同一个 PDF 文件", "纸张": "A4", "方向方式": "同文档（按每页方向）",
        "色彩": "黑白（灰度）", "单双面": "双面（长边翻转）", "每张纸页数": 2,
        "缩放方式": "适应纸张", "启用页眉页脚": True, "页脚显示页码": True, "份数": 1,
    },
    "图片 / 照片（一页一张彩色）": {
        "输出模式": "合并打印到同一个 PDF 文件", "纸张": "A4", "方向方式": "同文档（按每页方向）",
        "色彩": "彩色", "单双面": "单面", "每张纸页数": 1, "缩放方式": "适应纸张",
        "页边距毫米": 8.0, "份数": 1,
    },
    "Excel 表格（完全按原排版）": {
        "输出模式": "合并打印到同一个 PDF 文件", "纸张": "跟随原文件",
        "方向方式": "同文档（按每页方向）", "Excel缩放方式": "原样（保留原设置）",
        "缩放方式": "适应纸张", "每张纸页数": 1, "色彩": "彩色", "单双面": "单面", "份数": 1,
    },
    "CAD 图纸（原尺寸不缩放）": {
        "输出模式": "每个文件单独输出 PDF", "纸张": "跟随原文件",
        "方向方式": "同文档（按每页方向）", "缩放方式": "实际大小", "每张纸页数": 1,
        "色彩": "彩色", "单双面": "单面", "份数": 1,
    },
    "资料汇编（封面 + 小册子装订）": {
        "输出模式": "合并打印到同一个 PDF 文件", "纸张": "A4", "方向方式": "同文档（按每页方向）",
        "色彩": "黑白（灰度）", "单双面": "双面（长边翻转）", "插入封面页": True,
        "封面页文字": "资料汇编", "装订成册（小册子）": True, "合并时插入书签": True,
        "启用页眉页脚": True, "页脚显示页码": True, "份数": 1,
    },
    "内部资料（加水印 + 页码）": {
        "输出模式": "合并打印到同一个 PDF 文件", "纸张": "A4", "方向方式": "同文档（按每页方向）",
        "色彩": "黑白（灰度）", "单双面": "双面（长边翻转）", "启用水印": True,
        "水印文字": "内部资料", "水印透明度": 0.22, "水印角度": 30, "水印平铺": True,
        "启用页眉页脚": True, "页脚显示页码": True, "份数": 1,
    },
}

SCENE_FILE = DATA_DIR / "场景.json"

# ---------------------------------------------------------------- 场景导出 / 导入
# 给同事共享场景时**不能带出去**的设置：路径只对导出这台机器有意义，
# 打印机名、纸盒名、密码更是换台机器就错（密码还会泄露）。
SCENE_EXPORT_SKIP = frozenset({
    "输出文件", "输出目录", "打印机", "打印后文件夹", "纸张来源",
    "PDF打开密码", "打开密码",
    "主题", "显示预览", "最近文件数量", "列表列宽", "设置版本",
})
SCENE_FILE_FORMAT = "小可批量打印助手-场景"
SCENE_FILE_VERSION = 1


def exportable_scenes(scenes: dict) -> dict:
    """挑出能带走的场景参数：去掉路径/打印机/密码/个人偏好，并校验键与类型。

    只保留 `DEFAULT_SETTINGS` 里认识的键、且值类型与默认值一致 —— 手改过的
    场景文件或旧版本导出的文件都不会把界面写坏。认不出的键直接丢掉，
    不报错（旧版导出给新版时，新键本来就不该被旧版理解）。
    """
    out: dict[str, dict] = {}
    for name, params in (scenes or {}).items():
        name = str(name).strip()
        if not name or not isinstance(params, dict):
            continue
        clean: dict = {}
        for key, value in params.items():
            if key in SCENE_EXPORT_SKIP or key not in DEFAULT_SETTINGS:
                continue
            default = DEFAULT_SETTINGS[key]
            # bool 要排在 int 前面：Python 里 bool 是 int 的子类
            if isinstance(default, bool):
                if isinstance(value, bool):
                    clean[key] = value
                elif isinstance(value, (int, float)):
                    clean[key] = bool(value)
                elif isinstance(value, str):
                    low = value.strip().lower()
                    if low in ("1", "true", "是", "开"):
                        clean[key] = True
                    elif low in ("0", "false", "否", "关"):
                        clean[key] = False
            elif isinstance(default, int):
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    clean[key] = int(value)
                elif isinstance(value, str) and value.strip().lstrip("+-").isdigit():
                    clean[key] = int(value.strip())      # 手写场景里的 "3" 也认
            elif isinstance(default, float):
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    clean[key] = float(value)
                elif isinstance(value, str):
                    try:
                        clean[key] = float(value.strip())   # 手写场景里的 "0.5" 也认
                    except ValueError:
                        pass
            elif isinstance(default, str):
                if isinstance(value, str):
                    clean[key] = value
                elif isinstance(value, (int, float)) and not isinstance(value, bool):
                    clean[key] = str(value)
            elif isinstance(default, dict) and isinstance(value, dict):
                clean[key] = dict(value)
        if clean:
            out[name] = clean
    return out


def parse_scene_file(raw) -> dict:
    """把导入文件的内容规整成 `{场景名: 参数}`；不合法就抛 `ValueError`（中文原因）。

    两种格式都认：
      · 本程序导出的：`{"类型": …, "版本": 1, "场景": {...}}`
      · 手写的裸字典：`{"我的场景": {"纸张": "A4", ...}}`
    """
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8-sig", "replace")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception as exc:                                  # noqa: BLE001
            raise ValueError(f"文件内容不是有效的 JSON：{exc}") from None
    if not isinstance(raw, dict):
        raise ValueError("文件内容不是场景字典")
    if "场景" in raw:
        raw = raw.get("场景")
        if not isinstance(raw, dict):
            raise ValueError("「场景」这一项不是字典")
    elif raw.get("类型") == SCENE_FILE_FORMAT:
        raise ValueError("文件里没有「场景」这一项")
    scenes = exportable_scenes(raw)
    if not scenes:
        raise ValueError(
            "文件里没有可导入的场景。\n"
            "（可能全是「输出路径 / 打印机 / 密码」这类不随场景共享的项）")
    return scenes


def merge_scenes(current: dict, incoming: dict, overwrite: bool):
    """把导入的场景并进现有场景。

    返回 `(合并结果, 新增数, 覆盖数, 跳过的重名列表)`。
    `overwrite=False` 时同名保留本地版本；界面据此把「跳过」如实告诉用户，
    而不是悄悄覆盖掉别人辛苦调的参数。
    """
    merged = dict(current or {})
    added = replaced = 0
    skipped: list[str] = []
    for name, params in (incoming or {}).items():
        if name in merged:
            if overwrite:
                merged[name] = params
                replaced += 1
            else:
                skipped.append(name)
        else:
            merged[name] = params
            added += 1
    return merged, added, replaced, skipped


def load_custom_scenes() -> dict:
    """读自定义场景。坏文件**先备份再返回空**，不静默清空后被人覆盖掉。

    2026-10-11 审计（A3 第 5 条）：原来解析失败静默返回 {}，接着一次保存
    就把用户攒的自定义场景全删了（实测确实全丢）。
    """
    global LAST_LOAD_ERROR
    try:
        if not SCENE_FILE.exists():
            return {}
        d = json.loads(SCENE_FILE.read_text(encoding="utf-8", errors="replace"))
    except Exception as exc:
        try:
            if SCENE_FILE.exists():
                SCENE_FILE.replace(SCENE_FILE.with_suffix(".json.损坏备份"))
                note = "（原文件已备份为 场景.json.损坏备份）"
            else:
                note = ""
        except Exception:
            note = ""
        LAST_LOAD_ERROR = f"自定义场景读取失败，已改为空：{exc}{note}"
        return {}
    if not isinstance(d, dict):
        try:
            SCENE_FILE.replace(SCENE_FILE.with_suffix(".json.损坏备份"))
            note = "（原文件已备份为 场景.json.损坏备份）"
        except Exception:
            note = ""
        LAST_LOAD_ERROR = f"自定义场景文件的内容不是场景字典，已改为空{note}"
        return {}
    return d


def save_custom_scenes(scenes: dict) -> bool:
    """写自定义场景，返回是否成功（原子写 + 临时名带 pid，见 `_atomic_write_json`）。"""
    global LAST_LOAD_ERROR
    ok = _atomic_write_json(SCENE_FILE, scenes)
    if not ok:
        LAST_LOAD_ERROR = "自定义场景保存失败（可能是磁盘满或目录只读）"
    return ok


SETTING_LABELS = {  # 用于界面与说明
    "输出模式": "输出方式",
    "输出文件": "合并输出文件",
    "输出目录": "单独输出目录",
    "打印机": "打印机",
}


SETTINGS_VERSION = 2

# 载入设置/历史时出过的错（界面启动后可以读出来提示用户，而不是静默用默认值）
LAST_LOAD_ERROR = ""

# 1.0.0 之前目录叫「数据\输出」，后来改成了 data\output。原来只把**目录**改名，
# 设置文件里存的路径没人管 —— 于是升级后 data\设置.json 里仍然是
# "...\数据\输出"，而程序一旦按这个路径输出，就会把这个中文目录**重新建出来**，
# 白白绕开了「路径一律英文」的初衷（非 ASCII 路径喂给 SumatraPDF/LibreOffice
# 的命令行有踩雷风险）。这里把存量设置里的旧路径一并改写。
_DATA_SUBDIR_MAP = {"输出": "output", "临时": "temp", "日志": "logs"}


def _fix_legacy_path(value):
    """把路径里的旧数据目录段（`\\数据\\输出`）改写为新的英文段（`\\data\\output`）。

    两种历史形态都要认：
      ① 目录名还是旧的：`...\\数据\\输出`；
      ② 目录名已经被改成 data、但下一级还是旧的：`...\\data\\输出`
         （`_migrate_legacy_data` 只改目录名，设置在存的时候会留下这种半新半旧的路径）。
    只动「数据/data」这一级及其下第一层（输出/临时/日志），其余原样保留；
    `数据备份`、`报表数据`、`data\\输出记录` 这类同前缀的别的名字不会被误改。
    """
    if not isinstance(value, str) or not value:
        return value
    for sep in ("\\", "/"):
        for marker_name in ("数据", "data"):
            marker = sep + marker_name
            idx = value.find(marker)
            if idx < 0:
                continue
            rest = value[idx + len(marker):]
            if rest and rest[0] not in ("\\", "/"):
                continue                       # 「数据备份」这类同前缀的别的目录，不动
            parts = [p for p in rest.replace("\\", "/").split("/") if p]
            if not parts:
                if marker_name == "数据":
                    return value[:idx] + sep + "data"
                continue                       # 已经是 .../data，无子目录，没得改
            mapped = _DATA_SUBDIR_MAP.get(parts[0], parts[0])
            if marker_name == "data" and mapped == parts[0]:
                continue                       # .../data/xxx 且 xxx 不是旧子目录名
            trailing = rest.endswith(sep)
            new_rest = sep.join([""] + [mapped] + parts[1:]) + (sep if trailing else "")
            return value[:idx] + sep + "data" + new_rest
    return value


def _migrate_setting_paths(data: dict) -> list[str]:
    """就地把设置里所有字符串/字符串列表的旧路径改写，返回被改动的键名。"""
    changed = []
    for k, v in list(data.items()):
        if isinstance(v, str):
            nv = _fix_legacy_path(v)
            if nv != v:
                data[k] = nv
                changed.append(k)
        elif isinstance(v, list):
            nv = [_fix_legacy_path(x) if isinstance(x, str) else x for x in v]
            if nv != v:
                data[k] = nv
                changed.append(k)
    return changed


def _sanitize_settings(data: dict) -> list[str]:
    """把类型明显不对的设置改回默认值，返回被修正的键名。

    为什么要做这一步：设置文件是纯文本，用户（或者别的程序）可能把它改坏。
    一个 `{"份数": "abc"}` 会让**每个文件**都失败在
    `invalid literal for int() with base 10: 'abc'` —— 用户完全看不出问题出在
    设置文件上。这里在载入时就把转不过去的值改回默认值，并在界面上说明改了哪些。
    只动"真的转不过去"的值，正常设置一律原样保留。
    """
    fixed: list[str] = []
    for key, default in DEFAULT_SETTINGS.items():
        if key not in data:
            continue
        val = data[key]
        try:
            if isinstance(default, bool):
                if not isinstance(val, bool):
                    # "true"/"是"/1 这类常见的写法也认，其它一律回默认
                    if isinstance(val, str) and val.strip().lower() in ("true", "是", "1", "yes"):
                        data[key] = True
                    elif isinstance(val, str) and val.strip().lower() in ("false", "否", "0", "no"):
                        data[key] = False
                    elif isinstance(val, (int, float)):
                        data[key] = bool(val)
                    else:
                        raise ValueError
            elif isinstance(default, int):
                if isinstance(val, bool) or not isinstance(val, (int, float, str)):
                    raise ValueError
                data[key] = int(float(str(val).strip()))
            elif isinstance(default, float):
                if isinstance(val, bool) or not isinstance(val, (int, float, str)):
                    raise ValueError
                data[key] = float(str(val).strip())
            elif isinstance(default, str):
                if not isinstance(val, str):
                    data[key] = "" if val is None else str(val)
            elif isinstance(default, dict):
                if not isinstance(val, dict):
                    raise ValueError
        except Exception:
            data[key] = default
            fixed.append(key)
    return fixed


def load_settings() -> dict:
    global LAST_LOAD_ERROR
    LAST_LOAD_ERROR = ""
    data = dict(DEFAULT_SETTINGS)
    seen_version = SETTINGS_VERSION          # 文件里写的版本（比本版新时不要往回降）
    try:
        if CONFIG_FILE.exists():
            with CONFIG_FILE.open("r", encoding="utf-8") as f:
                saved = json.load(f)
            if isinstance(saved, dict):
                unknown: list[str] = []
                for k, v in saved.items():
                    if k in data:
                        data[k] = v
                    elif not str(k).startswith("_"):
                        # 认不出来的键**原样保留**（2026-10-11 审计 A3/A9）：
                        # 原来只留 `k in data` 的键，于是"新版写过设置 → 旧版读一遍再存"
                        # 会把这些键彻底丢掉，降级必丢数据。
                        data[k] = v
                        unknown.append(str(k))
                if unknown:
                    LAST_LOAD_ERROR = ("这些设置项本版认不出来，已原样保留、不会被丢弃：" +
                                       "、".join(unknown[:6]) +
                                       ("…" if len(unknown) > 6 else ""))
                try:
                    seen_version = int(saved.get("设置版本", 1))
                except Exception:
                    # 版本号本身被改坏了，不该让**整份设置**被当成损坏而回默认值
                    # （审计 A3 第 5 条：原来 int() 一抛，其余合法字段全被隔离）。
                    seen_version = 1
                    LAST_LOAD_ERROR = "设置里的版本号读不懂，已按旧版处理（其余设置照常使用）"
                if seen_version > SETTINGS_VERSION:
                    LAST_LOAD_ERROR = (f"设置文件是更新版本（v{seen_version}）写的，"
                                       f"本版可能认不全；已尽量沿用，认不出的项原样保留")
                # 版本迁移：旧版默认纸张 A4 会覆盖原文档的纸张/方向/页边距，
                # 升级后一律改为「跟随原文件」，并尊重 Excel 原设置。
                if seen_version < SETTINGS_VERSION:
                    if data.get("纸张") == "A4":
                        data["纸张"] = DEFAULT_SETTINGS["纸张"]
                    data["Excel缩放方式"] = DEFAULT_SETTINGS["Excel缩放方式"]
                    data["设置版本"] = SETTINGS_VERSION
            else:
                # 是合法 JSON 但不是"设置字典"（数组/字符串/数字）：形状不对要跟
                # 解析失败一样提示 + 备份，不能静默换成默认设置 —— 否则用户只会
                # 发现"我调好的参数全没了"，却不知道是设置文件被谁写坏了。
                raise ValueError(f"设置文件内容不是设置字典（读到的是 {type(saved).__name__}）")
            # 类型清洗：手改坏的值改回默认值，并在界面上说明改了哪些
            fixed_keys = _sanitize_settings(data)
            # 路径迁移与版本无关：老路径可能出现在任何一个版本存下来的设置里
            changed = _migrate_setting_paths(data)
            if changed:
                data["_路径已迁移"] = changed
            if fixed_keys:
                LAST_LOAD_ERROR = ("这些设置的值读不懂，已改回默认值：" +
                                   "、".join(fixed_keys[:8]) +
                                   ("…" if len(fixed_keys) > 8 else ""))
    except Exception as exc:
        # 设置文件坏了不能静默吞掉：先把坏文件留个备份，再让界面告诉用户，
        # 否则用户会以为"我调好的参数怎么全没了"。
        LAST_LOAD_ERROR = f"设置文件读取失败，已改用默认设置：{exc}"
        try:
            if CONFIG_FILE.exists():
                CONFIG_FILE.replace(CONFIG_FILE.with_suffix(".json.损坏备份"))
                LAST_LOAD_ERROR += "（原文件已备份为 设置.json.损坏备份）"
        except Exception:
            pass
    # 版本号取"本版"与"文件里写的"较大者：旧版读了一份新版设置后不该把版本号降回去，
    # 否则同一份文件会被反复触发迁移（2026-10-11 审计：降级场景）。
    data["设置版本"] = max(SETTINGS_VERSION, seen_version)
    return data


def _atomic_write_json(path, payload, indent: int = 2) -> bool:
    """原子写 JSON：临时文件名**带 pid**，再 `os.replace` 换过去。

    2026-10-11 审计（A3 第 4 条）：原来设置与历史都用固定名 `xxx.json.tmp`，
    两个实例同时保存时互相踩：实测两进程各 300 次 save_settings 有 21%~32% 返回失败，
    两进程各追加 60 条历史最后只剩 35 条（丢 85 条）。临时名带 pid 就不会互踩；
    另外 `os.replace` 在 Windows 上偶尔会被"另一进程正打开目标文件"顶掉，
    所以给几次重试，而不是一次失败就放弃（设置静默没存上正是这么来的）。
    """
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        with tmp.open("w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=indent)
    except Exception:
        try:
            tmp.unlink()
        except Exception:
            pass
        return False
    for attempt in range(4):
        try:
            os.replace(tmp, path)
            return True
        except Exception:
            time.sleep(0.15 * (attempt + 1))
    try:
        tmp.unlink()
    except Exception:
        pass
    return False


def save_settings(settings: dict) -> bool:
    """写设置文件。返回是否成功 —— 失败时界面要提示，不能假装存好了。"""
    payload = {k: v for k, v in settings.items() if not str(k).startswith("_")}
    ok = _atomic_write_json(CONFIG_FILE, payload)
    if not ok:
        global LAST_LOAD_ERROR
        LAST_LOAD_ERROR = "设置保存失败（可能是磁盘满、目录只读，或文件被占用）"
    return ok


def load_history() -> list:
    """读历史记录。坏文件**先备份再返回空**，不静默清空（否则下次保存就把它覆盖了）。

    2026-10-11 审计（A3 第 5 条）：原来截断的历史文件会静默返回 []，
    下一次保存直接覆盖 —— 实测 12 条历史只剩新写的 1 条。
    另外这里顺手过滤掉"不是字典"的坏记录（列表里混进字符串会让历史窗口崩）。
    """
    global LAST_LOAD_ERROR
    raw = None
    try:
        if not HISTORY_FILE.exists():
            return []
        raw = HISTORY_FILE.read_text(encoding="utf-8", errors="replace")
        data = json.loads(raw)
    except Exception as exc:
        try:
            if HISTORY_FILE.exists():
                HISTORY_FILE.replace(HISTORY_FILE.with_suffix(".json.损坏备份"))
                note = "（原文件已备份为 历史记录.json.损坏备份）"
            else:
                note = ""
        except Exception:
            note = ""
        LAST_LOAD_ERROR = f"历史记录读取失败，已改为空历史：{exc}{note}"
        return []
    if not isinstance(data, list):
        # 合法 JSON 但形状不对（比如整个文件是个字典）：也要**先备份再返回空**，
        # 否则下一次保存就把这份历史彻底覆盖掉了（审计 A3 第 5 条）。
        try:
            HISTORY_FILE.replace(HISTORY_FILE.with_suffix(".json.损坏备份"))
            note = "（原文件已备份为 历史记录.json.损坏备份）"
        except Exception:
            note = ""
        LAST_LOAD_ERROR = (f"历史记录文件的内容不是记录列表（读到的是 {type(data).__name__}），"
                           f"已改为空历史{note}")
        return []
    good = [x for x in data if isinstance(x, dict)]
    if len(good) != len(data):
        LAST_LOAD_ERROR = (f"历史记录里有 {len(data) - len(good)} 条内容不完整，"
                           f"已跳过（其余 {len(good)} 条正常）")
    return good


def save_history(items: list) -> bool:
    """写历史记录。返回是否成功 —— 调用方要能知道自己丢了记录。

    2026-10-11 审计（A3 第 5/8 条）：原来内部 `except: pass` 且不返回成败，
    于是引擎里那句「历史记录保存失败」的日志**永远不可能触发**。
    """
    global LAST_LOAD_ERROR
    ok = _atomic_write_json(HISTORY_FILE, [x for x in items[-200:] if isinstance(x, dict)])
    if not ok:
        LAST_LOAD_ERROR = "历史记录保存失败（可能是磁盘满或目录只读）"
    return ok
