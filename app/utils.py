# -*- coding: utf-8 -*-
"""通用工具：自然排序、页码范围解析、文件信息、中文字体查找。"""

from __future__ import annotations

import contextlib
import os
import re
from pathlib import Path

from .config import EXT_KIND_MAP, KIND_OTHER

_NUM_RE = re.compile(r"(\d+)")


def natural_key(text: str):
    """自然排序键：K0+020 排在 K0+100 前面。"""
    parts = _NUM_RE.split(str(text))
    key = []
    for i, p in enumerate(parts):
        if i % 2 == 1:
            key.append((1, int(p)))
        else:
            key.append((0, p.lower()))
    return key


def file_kind(path: str) -> str:
    ext = os.path.splitext(str(path))[1].lower()
    return EXT_KIND_MAP.get(ext, KIND_OTHER)


def format_size(num_bytes: float) -> str:
    try:
        size = float(num_bytes)
    except Exception:
        return "-"
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            if unit == "B":
                return f"{int(size)} B"
            return f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} GB"


def parse_page_ranges(expr: str, total: int) -> list[int]:
    """解析页码范围表达式，返回 0 基页索引列表（去重、升序、越界忽略）。

    支持：""（全部）、"1-3"、"1,4,7"、"3-"（到末页）、"-5"（第1到5页）。
    连字符两侧的空格无所谓（"1 - 2" 与 "1-2" 等价），全角连字符/波浪号也认。

    **写了表达式却一页都对不上时抛 ValueError**，不再返回空列表：
    上层 `layout_pdf` 拿到空列表会退回"全部页"，那等于"用户想打 2 页、结果打了整本"。
    实测这条会真实触发：
      · "1 - 2"  —— 按空白切分会切成 ["1","-","2"]，那个孤立的 "-" 被当成
        "从第 1 页到末页"，于是"只打 1-2 页"变成了打整本；
      · "1-2-3"、"abc"、"9"（文档只有 5 页）—— 解析结果为空，同样退化成整本。
    现在这些情况都会带着原文报错，宁可让这个文件失败，也不要默默打一整本。
    """
    expr = str(expr or "").strip()
    if not expr:
        return list(range(total))
    if total <= 0:
        return []
    expr = re.sub(r"\s*([-－~～])\s*", r"\1", expr)
    pages: set[int] = set()
    bad: list[str] = []
    for chunk in re.split(r"[,，;；\s]+", expr):
        if not chunk:
            continue
        chunk = chunk.replace("－", "-").replace("~", "-").replace("～", "-")
        if "-" in chunk:
            a, _, b = chunk.partition("-")
            a = a.strip()
            b = b.strip()
            try:
                start = int(a) if a else 1
                end = int(b) if b else total
            except ValueError:
                bad.append(chunk)
                continue
            if b and "-" in b:
                bad.append(chunk)
                continue
            start = max(1, start)
            end = min(total, end)
            for p in range(start, end + 1):
                pages.add(p - 1)
        else:
            try:
                p = int(chunk)
            except ValueError:
                continue
            if 1 <= p <= total:
                pages.add(p - 1)
    if bad:
        raise ValueError(
            f"页码范围「{expr}」看不懂：{'、'.join(bad)}。写法示例：1-3,5,8-（留空表示全部页）")
    if not pages:
        raise ValueError(
            f"页码范围「{expr}」没有选中任何页 —— 这个文档共 {total} 页。"
            "请检查页码是否写错（留空表示全部页）")
    return sorted(pages)


def safe_filename(name: str) -> str:
    # 逗号/分号/等号也换掉：SumatraPDF 的 -print-settings 与 output= 都是
    # 逗号分隔的令牌，路径里带半角逗号会把参数截断（2026-10-11 审计 A1）。
    return re.sub(r'[\\/:*?"<>|,;=\r\n\t]', "_", str(name)).strip() or "未命名"


def unique_path(path: str) -> str:
    """若文件已存在，追加 (1)、(2)……"""
    p = Path(path)
    if not p.exists():
        return str(p)
    stem, suffix, parent = p.stem, p.suffix, p.parent
    i = 1
    while True:
        cand = parent / f"{stem} ({i}){suffix}"
        if not cand.exists():
            return str(cand)
        i += 1


ARCHIVE_MAX_ENTRIES = 5000
ARCHIVE_MAX_FILE_BYTES = 512 * 1024 * 1024
ARCHIVE_MAX_TOTAL_BYTES = 2 * 1024 * 1024 * 1024
_ARCHIVE_CHUNK = 1024 * 1024
LAST_ARCHIVE_NOTE = ""


def _human_size(n: int) -> str:
    """把字节数写成人看的单位（提示语里别出现"超过 0 GB"这种）。"""
    if n >= 1024 ** 3:
        return f"{n / 1024 ** 3:.1f} GB"
    if n >= 1024 ** 2:
        return f"{n / 1024 ** 2:.0f} MB"
    return f"{n / 1024:.0f} KB"


def _reset_dir(dest: Path) -> None:
    """解压前把目标目录清空。

    目录名是按压缩包名起的（`压缩包_报告`），同一个包重新解压一次，
    上次留下的文件会跟这次混在一起 —— 实测第二次导入同一个包，
    列表里出现了上一次才有、这次压缩包里根本没有的文件。
    """
    try:
        if dest.is_dir():
            for p in dest.iterdir():
                try:
                    if p.is_file():
                        p.unlink()
                except Exception:
                    pass
            return
        dest.mkdir(parents=True, exist_ok=True)
    except Exception:
        dest.mkdir(parents=True, exist_ok=True)


def extract_archive(path: str, dest_dir: str) -> list[str]:
    """解压压缩包并把里面的可打印文件列出来（对标 Print Conductor 的压缩包打印）。

    · zip 内置支持；
    · **7z / rar 需要额外的第三方组件，本程序没有内置**（实测打包产物里没有
      py7zr / rarfile，装了也只在源码版有效），所以直接给出"请先解压"的提示，
      而不是抛一个 ModuleNotFoundError 让用户猜；
    · 有明确的大小/条目上限，超限报错（防 zip bomb 与界面卡死）；
    · 加密条目会被跳过并说明（以前是静默 0 个文件）；
    · 同名条目不会互相覆盖（以前后者覆盖前者，文件名还都一样）。
    """
    global LAST_ARCHIVE_NOTE
    LAST_ARCHIVE_NOTE = ""
    dest = Path(dest_dir)
    ext = Path(path).suffix.lower()
    if ext in (".7z", ".rar"):
        need = "py7zr" if ext == ".7z" else "rarfile"
        raise RuntimeError(
            f"{ext} 需要额外的第三方组件（当前发行版未内置 {need}）。"
            "请先用 7-Zip / WinRAR 把它解开，再批量添加里面的文件；"
            "zip 压缩包可以直接拖进来。")
    _reset_dir(dest)
    if ext != ".zip":
        raise RuntimeError(f"暂不支持的压缩包格式：{ext}")
    import zipfile
    skipped_big: list[str] = []
    same_name = 0
    encrypted = 0
    total = 0
    with zipfile.ZipFile(path) as zf:
        infos = [i for i in zf.infolist() if not i.is_dir()]
        if len(infos) > ARCHIVE_MAX_ENTRIES:
            raise RuntimeError(
                f"压缩包里有 {len(infos)} 个条目，超过上限 {ARCHIVE_MAX_ENTRIES} 个，"
                "已停止解压（避免界面卡死）。请先自己解压后挑选需要的文件。")
        for info in infos:
            try:
                if info.flag_bits & 1:
                    encrypted += 1
                    continue
                try:
                    info.filename.encode("cp437")
                    real = info.filename.encode("cp437").decode("gbk", errors="replace")
                except Exception:
                    real = info.filename
                name = safe_filename(Path(real).name)
                if info.file_size > ARCHIVE_MAX_FILE_BYTES:
                    skipped_big.append(name)
                    continue
                target = Path(unique_path(str(dest / name)))
                if target.name != name:
                    same_name += 1
                written = 0
                with zf.open(info) as src, open(target, "wb") as dst:
                    while True:
                        chunk = src.read(_ARCHIVE_CHUNK)
                        if not chunk:
                            break
                        written += len(chunk)
                        total += len(chunk)
                        if total > ARCHIVE_MAX_TOTAL_BYTES:
                            raise RuntimeError(
                                f"解压出来的内容超过 {_human_size(ARCHIVE_MAX_TOTAL_BYTES)} 上限，"
                                "已停止（压缩包可能异常大或是个压缩炸弹）")
                        dst.write(chunk)
                if written == 0:
                    with contextlib.suppress(Exception):
                        target.unlink()
            except RuntimeError:
                raise
            except Exception:
                continue
    notes = []
    if encrypted:
        notes.append(f"跳过 {encrypted} 个加密条目（需要密码）")
    if skipped_big:
        notes.append(f"跳过 {len(skipped_big)} 个超过 {_human_size(ARCHIVE_MAX_FILE_BYTES)} 的文件")
    if same_name:
        notes.append(f"{same_name} 个同名文件已改名保存（没有互相覆盖）")
    LAST_ARCHIVE_NOTE = "；".join(notes)
    files = scan_folder(str(dest), True)
    if not files and (encrypted or skipped_big):
        why = LAST_ARCHIVE_NOTE or "里面的文件都不可用"
        raise RuntimeError(f"这个压缩包里没有可打印的文件：{why}")
    return files


def detect_text_encoding(path: str) -> str:
    raw = b""
    try:
        with open(path, "rb") as f:
            raw = f.read(200000)
    except Exception:
        return "utf-8"
    for bom, enc in ((b"\xef\xbb\xbf", "utf-8-sig"), (b"\xff\xfe", "utf-16"), (b"\xfe\xff", "utf-16")):
        if raw.startswith(bom):
            return enc
    for enc in ("utf-8", "gb18030", "big5", "utf-16"):
        try:
            raw.decode(enc)
            return enc
        except Exception:
            continue
    return "gb18030"


_CJK_FONT_CANDIDATES = [
    r"C:\Windows\Fonts\msyh.ttc",     # 微软雅黑
    r"C:\Windows\Fonts\msyhl.ttc",
    r"C:\Windows\Fonts\simhei.ttf",   # 黑体
    r"C:\Windows\Fonts\simsun.ttc",   # 宋体
    r"C:\Windows\Fonts\simkai.ttf",   # 楷体
    r"C:\Windows\Fonts\simfang.ttf",  # 仿宋
]


def find_cjk_font() -> str | None:
    """查找系统中文字体文件，找不到返回 None（此时用 PyMuPDF 内置简中字体）。"""
    for p in _CJK_FONT_CANDIDATES:
        if os.path.exists(p):
            return p
    return None


def hex_to_rgb01(color_hex: str) -> tuple[float, float, float]:
    """#RRGGBB -> (0..1, 0..1, 0..1)"""
    s = (color_hex or "#808080").lstrip("#")
    if len(s) != 6:
        s = "808080"
    try:
        r = int(s[0:2], 16) / 255.0
        g = int(s[2:4], 16) / 255.0
        b = int(s[4:6], 16) / 255.0
    except ValueError:
        return (0.5, 0.5, 0.5)
    return (r, g, b)


def short_component(name: str, keep_ext: bool = True, limit: int = 120) -> str:
    """把单个"文件名分量"截短到 `limit` 个字符（保留扩展名）。

    2026-10-11 审计（A8）：源文件名动辄上百字（"……2025年第三季度经营分析报告
    最终版(修改稿)(2).pdf"），再叠加用户的深层输出目录就会越过 MAX_PATH，
    表现是 `OSError: [Errno 2]` 或 Office 的 "文件名或路径太长" —— 而用户
    完全想不到是"名字太长"。截短比整条任务失败友好得多。
    """
    name = str(name)
    if len(name) <= limit:
        return name
    if keep_ext:
        p = Path(name)
        ext = p.suffix[:16]
        return p.stem[:max(1, limit - len(ext))] + ext
    return name[:limit]


MAX_PATH = 259
MAX_COPIES = 999


def path_too_long(path: str, limit: int = MAX_PATH) -> bool:
    """这条路径是否超过 Windows 传统上限（不做任何创建动作的纯判断）。"""
    try:
        return len(os.path.abspath(str(path))) > limit
    except Exception:
        return False


def fit_output_path(dir_path: str, filename: str, reserve: int = 12) -> str:
    """把「输出目录 + 文件名」凑成一条不超长的路径（必要时截短文件名）。

    `reserve` 给后续的" (1) (2) 去重后缀"和临时后缀留位置。
    """
    safe = safe_filename(filename)
    dir_str = os.path.abspath(str(dir_path))
    room = max(8, MAX_PATH - len(dir_str) - 1 - reserve)
    return os.path.join(dir_str, short_component(safe, limit=room))


def file_identity(path: str):
    """同一个文件的"身份"：优先用 (卷号, 文件号)，取不到就退化成规范化真实路径。

    2026-10-11 审计（A9 第 3 条）：原来只按**路径字符串**去重，于是
    `C:\\a\\报告.pdf` 与 `c:\\A\\报告.pdf`、8.3 短名、软/硬链接都会被当成不同文件 ——
    同一份文件被打两遍（纸和碳粉是实打实地翻倍）。
    """
    try:
        st = os.stat(path)
        ino = int(getattr(st, "st_ino", 0))
        dev = int(getattr(st, "st_dev", 0))
        if ino:
            return ("inode", dev, ino)
    except Exception:
        pass
    try:
        return ("path", os.path.normcase(os.path.realpath(path)))
    except Exception:
        return ("raw", str(path))


def clamp_copies(value, default: int = 1) -> int:
    """把「份数」夹进 1~999。

    2026-10-11 审计（A7 第 2 条）：界面上的份数 Spinbox `to=999` 只管箭头点击，
    直接键入 `999999` 会原样写进设置、再原样落到引擎 → 一次手滑打出几十万页。
    引擎与打印两条路都走这个夹子。
    """
    try:
        n = int(float(value))
    except Exception:
        return default
    return max(1, min(MAX_COPIES, n))


def low_disk_note(path: str, need_mb: int = 200) -> str:
    """磁盘可用空间不够时返回一句提醒，够用就返回空串。

    2026-10-11 审计（A3 第 3 条）：写满以前没有任何预检 —— 表现是"保存失败"，
    用户以为是文件被占用。提前说一句能省很多排查时间。
    """
    import shutil as _sh
    target = Path(path)
    for _ in range(40):
        if target.exists() or target.parent == target:
            break
        target = target.parent
    try:
        free = _sh.disk_usage(str(target)).free / 1048576
    except Exception:
        return ""
    if free < need_mb:
        return (f"⚠ 输出目录所在磁盘只剩 {free:.0f} MB 可用空间，"
                f"大批量输出可能中途写满；建议先清理磁盘或换一个输出目录")
    return ""


def safe_mkstemp(dir: str, prefix: str = "", suffix: str = "") -> tuple[int, str]:
    """建一个唯一的临时文件，返回 (fd, 路径)；**最多试 3 次，绝不重试到死**。

    为什么不直接用 `tempfile.mkstemp`（2026-10-10 的教训）：它在 Windows 上是
    `for seq in range(TMP_MAX)` 的**无上限重试循环**，把 PermissionError 当成
    "名字撞了"接着试。用户机器上 %TEMP% 一直拒绝创建文件，于是启动时那段
    "临时目录可写探测"就一直转：进程活着、没有窗口、每个实例烧掉 500~600 秒 CPU，
    exe 被占住（文件夹都删不掉）。所以凡是要建临时文件的地方都用这个包装：
    名字自带 pid+随机，撞名换一个，其它错误立刻抛出（由调用方决定怎么办）。
    """
    import uuid
    d = Path(dir)
    d.mkdir(parents=True, exist_ok=True)
    last = None
    for _ in range(3):
        p = d / ("%s%d_%s%s" % (prefix, os.getpid(), uuid.uuid4().hex[:8], suffix))
        try:
            return os.open(str(p), os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600), str(p)
        except FileExistsError as exc:
            last = exc
    raise last if last else OSError("建不出临时文件")


def safe_mkdtemp(dir: str, prefix: str = "") -> str:
    """建一个唯一的临时**目录**，返回路径；最多试 3 次，绝不重试到死。

    和 `safe_mkstemp` 同一个理由：`tempfile.mkdtemp()` 在 Windows 上也是
    `for seq in range(TMP_MAX)` 的重试循环（Python 3.11 的 TMP_MAX = 2147483647），
    同样把 PermissionError 当成"名字撞了"继续试 —— 目录一旦写不进去就是死循环。
    这里名字自带 pid+随机，撞名换一个，其它 OSError 立刻抛给调用方。

    **别在 mkdir 上带 mode=0o700**（2026-10-10 实测踩到）：`tempfile.mkdtemp`
    内部就是 `os.mkdir(file, 0o700)`，而在受限环境下这种目录建出来**连创建它的
    那个进程都写不进去**（子进程更不行），于是"建目录成功、往里拷文件失败"，
    报的还是 `PermissionError: Permission denied`。默认 mode 建出来的目录一切正常，
    Windows 上的私有性本来就靠父目录的 ACL 继承，不靠这几个位。
    —— 教训：这类"自认为更安全"的写法必须有断言兜着（见 自测_临时目录探测.py 【7】）。
    """
    import uuid
    d = Path(dir)
    d.mkdir(parents=True, exist_ok=True)
    last = None
    for _ in range(3):
        p = d / ("%s%d_%s" % (prefix, os.getpid(), uuid.uuid4().hex[:8]))
        try:
            os.mkdir(str(p))
            return str(p)
        except FileExistsError as exc:
            last = exc
    raise last if last else OSError("建不出临时目录")


def scan_folder(folder: str, recursive: bool = True, kinds: set | None = None) -> list[str]:
    """扫描文件夹内受支持的文件，可按类型（如 {"PDF","Excel"}）筛选。"""
    from .config import EXT_KIND_MAP
    out = []
    root = Path(folder)
    it = root.rglob("*") if recursive else root.glob("*")
    for p in it:
        try:
            if p.is_file() and p.suffix.lower() in EXT_KIND_MAP:
                if kinds and file_kind(str(p)) not in kinds:
                    continue
                out.append(str(p))
        except Exception:
            continue
    out.sort(key=natural_key)
    return out
