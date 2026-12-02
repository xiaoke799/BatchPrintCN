# -*- coding: utf-8 -*-
"""把各种文件转成 PDF。转换失败时抛出带中文说明的异常。"""

from __future__ import annotations

import contextlib
import csv
import math
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path

import pymupdf

from .config import (DATA_DIR, KIND_CAD, KIND_EBOOK, KIND_EXCEL, KIND_IMAGE, KIND_PDF, KIND_PPT,
                     KIND_TEXT, KIND_WEB, KIND_WORD, LOG_DIR, SCRATCH_DIR, TMP_DIR)
from .utils import (detect_text_encoding, find_cjk_font, path_too_long,
                     safe_filename)

CJK_FONT = find_cjk_font()

_FONT_CACHE: dict = {}
_CACHE_LOCK = threading.Lock()

# 本次转换有没有走「后备引擎」。用 thread-local：转换跑在 engine 的 worker 线程里，
# 每个文件互不串味。to_pdf() 拿它决定要不要把产物写进转换缓存 ——
# LibreOffice 兜底出来的排版和 Office 不等价（Excel 列宽不足时中文会被截成 ####），
# 这种结果一旦缓存，之后每次都命中这份次品，用户会以为是转换功能坏了（2026-11-17）。
_CONV_STATE = threading.local()


def _mark_fallback() -> None:
    """标记本次转换用的是后备引擎；产物不进缓存。"""
    _CONV_STATE.fallback = True

# 转换过程中的告警去处（界面启动时接上日志；不接就只是少一行提示）。
_log_sink = None


def set_logger(fn) -> None:
    """把本模块的告警接到界面日志上。"""
    global _log_sink
    _log_sink = fn


def _warn(msg: str) -> None:
    if not _log_sink:
        return
    try:
        _log_sink(f"转换：{msg}")
    except Exception as exc:                                       # noqa: BLE001
        # 日志通道自己坏了：以前连一行证据都没有，界面日志和文件日志全空白
        from . import errlog
        errlog.note_once("转换：日志回调出错", exc)


_SCRATCH_ROOTS: list = []             # 中间目录的两种写法，只算一次（见下）


def _scratch_roots() -> set:
    """中间目录的"可接受写法"集合：原样的 abspath + resolve() 后的真身。

    两种都收：万一本机 TEMP 是个 junction/软链接，`abspath` 与 `resolve()` 会不一样，
    而我们自己造临时文件时用的就是 `SCRATCH_DIR` 那串原样路径，必须能对上。
    `Path.resolve()` 在 Windows 上要调 `nt._getfinalpathname` —— 本地盘上很便宜，
    但**用户在网络盘/OneDrive 上**工作时每一次都是一次远程往返。2026-10-11 剖面实测：
    打印 40 个文件时 `in_scratch()` 触发了 240 次 resolve（每文件 6 次）。这里缓存掉。
    """
    if not _SCRATCH_ROOTS:
        roots = {os.path.normcase(os.path.abspath(str(SCRATCH_DIR)))}
        try:
            roots.add(os.path.normcase(str(Path(SCRATCH_DIR).resolve())))
        except Exception:
            pass
        _SCRATCH_ROOTS.append(roots)
    return _SCRATCH_ROOTS[0]


def in_scratch(path) -> bool:
    """判断一个路径是不是本次转换产生的中间文件（可安全删除）。

    先做一次**不用碰盘**的 abspath 前缀判断（大小写不敏感）：
      · 不在中间目录里 → 直接 False（省掉一次 resolve 的远程往返）；
      · 看着在 → 再用 resolve() 复核一次（软链接/8.3 短名等特殊情况仍按老规矩办）。
    这个方向是**安全的**：前缀判断失败只会"少认出一个中间文件"（最多少删一个临时文件），
    绝不会把用户的文件当成中间文件删掉。
    """
    try:
        p = Path(path)
        parent = os.path.normcase(os.path.abspath(str(p.parent)))
        if parent not in _scratch_roots():
            return False
        return p.resolve().parent == Path(SCRATCH_DIR).resolve()
    except Exception:
        return False


def _font_obj(font_path: str | None):
    """缓存的 pymupdf.Font 对象（量宽度和写文字共用，只构造一次）。

    按**线程**缓存：pymupdf 的对象不是线程安全的，而界面线程（预览）和任务线程
    会同时调到这里；共用一个 Font 并发量宽/写文字可能崩或者串字。
    """
    key = (font_path or "", threading.get_ident())
    with _CACHE_LOCK:
        if key in _FONT_CACHE:
            return _FONT_CACHE[key]
    obj = None
    try:
        obj = pymupdf.Font(fontfile=font_path) if font_path else pymupdf.Font("china-s")
    except Exception:
        obj = None
    with _CACHE_LOCK:
        _FONT_CACHE[key] = obj
    return obj


def _line_width(text: str, fontsize: float, font_path: str | None) -> float:
    """测量一行文字宽度（磅），用于自动换行。"""
    f = _font_obj(font_path)
    if f is None:
        return len(text) * fontsize * 0.6
    try:
        return f.text_length(text, fontsize)
    except Exception:
        return len(text) * fontsize * 0.6


class _PageTextBuffer:
    """把「一页里的所有文字」攒齐后用 TextWriter 一次性写入。

    旧写法是每个字符串调一次 page.insert_text(..., fontfile=...)：字体每行都要
    重新解析、每次调用都要新开一个内容流，2000 行文本要 5 秒多。
    TextWriter 把整页文字合并成一次写入、字体只嵌入一次，实测快约 10 倍，
    且生成的文本层与旧写法逐字节一致。

    找不到可用字体对象时，退回旧的「逐条 insert_text + 内置简中字体」写法。
    """

    def __init__(self, doc, font_obj, fallback_fontname: str = "china-s"):
        self.doc = doc
        self.font = font_obj
        self.fallback = fallback_fontname
        self.page = None
        self.items: list[tuple] = []

    def new_page(self, width: float, height: float):
        self.flush()                      # 先把上一页的文字写出去
        self.page = self.doc.new_page(width=width, height=height)
        return self.page

    def add(self, x: float, y: float, text: str, fontsize: float):
        self.items.append((x, y, text, fontsize))

    def flush(self):
        """把当前页攒下的文字写进 PDF（必须在页面被替换/文档保存前调用）。"""
        items, self.items = self.items, []
        if self.page is None or not items:
            return
        if self.font is not None:
            try:
                tw = pymupdf.TextWriter(self.page.rect)
                for x, y, s, fs in items:
                    try:
                        tw.append((x, y), s, font=self.font, fontsize=fs)
                    except Exception:
                        pass
                tw.write_text(self.page)
                return
            except Exception:
                pass
        # 兜底：逐条写（用 PyMuPDF 内置简中字体）
        for x, y, s, fs in items:
            try:
                self.page.insert_text((x, y), s, fontname=self.fallback, fontsize=fs)
            except Exception:
                pass


class ConvertError(Exception):
    pass


def _tmp_pdf(src: str) -> str:
    """给转换器算一个**还不存在**的中间 PDF 路径。

    以前是 mkstemp 建好文件再立刻删掉（留了个无意义的 TOCTOU 窗口，还多了
    两次磁盘操作），而且 `tag` 参数从来没人用。改用随机名，文件由转换器自己创建；
    转换失败时这个路径根本不存在，也就不需要额外清理。
    """
    stem = safe_filename(Path(src).stem)[:60]
    SCRATCH_DIR.mkdir(parents=True, exist_ok=True)
    return str(SCRATCH_DIR / f"{stem}_{uuid.uuid4().hex[:10]}.pdf")


def _save_temp_pdf(doc, out: str) -> None:
    """保存转换出来的中间 PDF。

    这里也做字体子集化：不然会把整个中文字体塞进去——2000 行文本转出来的
    PDF 有 11.8 MB、压缩要 0.6 秒；子集化后只有 0.07 MB、压缩 9 毫秒。
    这一步只影响中间文件，后续排版加的水印/页码用的是另一套字体资源。
    """
    try:
        doc.subset_fonts()
    except Exception:
        pass
    doc.save(out, deflate=True)


def _quiet_remove(path: str) -> None:
    """删中间文件，删不掉也别抛（Windows 上文件被占用是常事）。"""
    with contextlib.suppress(Exception):
        if path and os.path.exists(path):
            os.remove(path)


# ------------------------------------------------------------------ PDF
def from_pdf(src: str, settings=None) -> str:
    """PDF：能用就直接用；有打开密码且用户填了，就解密另存一份再用。

    「源 PDF 密码」这个参数以前只在 pdfops 的排版阶段被读，而加密文件在
    **这里**就被拒了（`authenticate("")` 失败即抛）——用户照提示把密码填上，
    仍然报"请先解密后重试"，参数形同虚设。
    """
    pwd = ""
    if settings is not None:
        with contextlib.suppress(Exception):
            pwd = str(settings.get("PDF打开密码", "") or "")
    try:
        doc = pymupdf.open(src)
    except Exception as exc:
        raise ConvertError(f"PDF 打开失败（可能已损坏或加密）：{exc}")
    if doc.needs_pass:
        if not pwd:
            doc.close()
            raise ConvertError("这个 PDF 有打开密码，请在右侧「源 PDF 密码」里填上密码后重试")
        if not doc.authenticate(pwd):
            doc.close()
            raise ConvertError("PDF 打开密码不正确（请检查右侧「源 PDF 密码」）")
        # 解密后另存一份：后续排版、预览、打印（SumatraPDF）都要用能直接打开的
        # 文件，否则会在打印那一步再撞一次密码。
        out = _tmp_pdf(src)
        try:
            doc.save(out)
        except Exception as exc:
            doc.close()
            _quiet_remove(out)
            raise ConvertError(f"解密 PDF 失败：{exc}")
        finally:
            with contextlib.suppress(Exception):
                doc.close()
        return out
    # 损坏/截断的 PDF 要**说一声**：MuPDF 遇到坏文件会"尽力修复"，缺的部分就
    # 成了空白页，于是 from_pdf 照常返回、照常打印 —— 用户拿到的是缺内容的成品
    # 却毫不知情（二轮审查 A3：50% 截断的 5 页 PDF 里 3 页文本为空）。
    # 这里不改流程，只把事实写进界面日志，提醒打印前先看预览。
    try:
        repaired = bool(getattr(doc, "is_repaired", False))
        warns = ""
        with contextlib.suppress(Exception):
            warns = (doc.mupdf_warnings() or "").strip()
        if repaired or warns:
            detail = f"：{warns.splitlines()[0][:80]}" if warns else ""
            _warn(f"「{Path(src).name}」可能是损坏或被截断的 PDF（已尽力修复{detail}），"
                  f"部分页面可能缺失或空白，打印前建议先预览核对")
    except Exception:
        pass
    try:
        n = doc.page_count
    except Exception as exc:
        # 残缺的 PDF 片段（实测 200 字节）连页数都读不出来，PyMuPDF 抛的是
        # 裸 RuntimeError（`code=7: Invalid number of pages`，英文）——
        # 既不是 ConvertError（界面拿不到中文说明），文档句柄也没关。
        with contextlib.suppress(Exception):
            doc.close()
        raise ConvertError(
            f"这个 PDF 读不出页数，可能已损坏或只是个残缺的文件片段：{exc}")
    doc.close()
    if n <= 0:
        raise ConvertError("PDF 没有任何页面")
    return src


# ------------------------------------------------------------------ SVG / EPUB / XPS 等（MuPDF 原生）
# 这些格式 MuPDF 自己就能读，转 PDF **一行就够**，而且完全不依赖本机装没装 Office。
# 尤其 SVG：转出来还是矢量的，放大不糊，比先光栅化再拼强得多。
MUPDF_NATIVE_EXTS = frozenset({".svg", ".svgz", ".epub", ".mobi", ".azw", ".azw3",
                               ".fb2", ".cbz", ".xps", ".oxps"})


def from_mupdf_native(src: str, settings=None) -> str:
    """SVG / EPUB / MOBI / FB2 / CBZ / XPS 统一走这里转成真正的 PDF。

    踩过的坑：MuPDF 转出来的 PDF 会把整个 Droid Sans Fallback（1.7 MB）塞进去，
    一个 200×120 的小 SVG 都能变成 1.75 MB。所以必须经 _save_temp_pdf 做字体
    子集化——实测同样的文件子集化后只有 19 KB，差 90 倍，合并几十个文件时就是
    几十 MB 和几 MB 的区别。
    """
    ext = os.path.splitext(src)[1].lower() or "该文件"
    try:
        doc = pymupdf.open(src)
    except Exception as exc:
        raise ConvertError(f"{ext} 打开失败（可能已损坏、加密或不是标准格式）：{exc}")
    try:
        if getattr(doc, "needs_pass", False):
            raise ConvertError(f"{ext} 已加密，需要先去掉密码再打印")
        if doc.page_count <= 0:
            raise ConvertError(f"{ext} 里没有任何页面")
        try:
            pdf_bytes = doc.convert_to_pdf()
        except Exception as exc:
            raise ConvertError(f"{ext} 转 PDF 失败：{exc}")
        out = _tmp_pdf(src)
        pdf = None
        try:
            pdf = pymupdf.open("pdf", pdf_bytes)
            _save_temp_pdf(pdf, out)
        except Exception as exc:
            _quiet_remove(out)
            raise ConvertError(f"{ext} 转 PDF 失败：{exc}")
        finally:
            if pdf is not None:
                with contextlib.suppress(Exception):
                    pdf.close()
        return out
    finally:
        with contextlib.suppress(Exception):
            doc.close()


# ------------------------------------------------------------------ 图片
def from_image(src: str, settings=None) -> str:
    try:
        from PIL import Image, ImageSequence
    except Exception as exc:
        raise ConvertError(f"缺少 Pillow 库，无法处理图片：{exc}")

    out = _tmp_pdf(src)
    try:
        im = Image.open(src)
        # 手机拍的照片把"哪边是上"写在 EXIF 的 Orientation 里（常见值 6/8）。
        # 不看这个标记就会**横着打出来**（二轮审查 B1：Orientation=6 的
        # 200×100 图仍按横向出）。多帧图（多页 TIFF/动图）不在这里转：
        # exif_transpose 会把帧序列拆掉，那种图按帧自身的方向出即可。
        try:
            # n_frames <= 1 都按"单帧"处理：有些单帧格式（手搓的最小 PSD、部分
            # ICO/PSD）会报告 n_frames=0，用 == 1 判断会把它们漏掉。
            if getattr(im, "n_frames", 1) <= 1:
                from PIL import ImageOps
                im = ImageOps.exif_transpose(im) or im
        except Exception:
            pass
        try:
            # 逐帧处理：多页 TIFF / 动图的每一帧都必须是**独立**对象。
            # 以前为了让内存省一点，RGB 帧直接 append 了迭代器给的那个对象 ——
            # 但 `ImageSequence.Iterator` 每轮 yield 的是**同一个**被 seek 过的对象
            # （实测三帧的 id 一模一样），save_all 拿到的三份"帧"其实是同一帧，
            # 页数会膨胀：3 帧 TIFF 出 9 页、3 帧 GIF 出 7 页（白白多打一堆纸）。
            # 所以 RGB 帧必须 copy()；其余分支本来就在造新对象。
            # 内存方面：save_all 终究要拿到全部帧，这一点没有变差。
            frames = []
            for frame in ImageSequence.Iterator(im):
                if frame.mode in ("RGBA", "LA", "P"):
                    bg = Image.new("RGB", frame.size, (255, 255, 255))
                    try:
                        rgba = frame.convert("RGBA")     # 只转一次（以前转两次）
                        bg.paste(rgba, mask=rgba.split()[-1])
                    except Exception:
                        bg.paste(frame.convert("RGB"))
                    frames.append(bg)
                elif frame.mode != "RGB":
                    frames.append(frame.convert("RGB"))
                else:
                    frames.append(frame.copy())
            if not frames:
                # 迭代器一帧都没给：有些格式会把 n_frames 报成 0（手搓的最小 PSD
                # 就是这样），但图像本身是好的。以前这里直接判"图片无法读取"，
                # 等于把能打的图拒之门外 —— 用当前这一帧兜底即可。
                try:
                    frames = [im.convert("RGB") if im.mode != "RGB" else im.copy()]
                except Exception:
                    pass
            if not frames:
                raise ConvertError("图片无法读取")
            first = frames[0]
            if len(frames) == 1:
                first.save(out, "PDF", resolution=150.0)
            else:
                first.save(out, "PDF", resolution=150.0, save_all=True,
                           append_images=frames[1:])
            return out
        finally:
            with contextlib.suppress(Exception):
                im.close()
    except ConvertError:
        _quiet_remove(out)
        raise
    except Exception as exc:
        _quiet_remove(out)
        raise ConvertError(f"图片转 PDF 失败：{exc}")


# ------------------------------------------------------------------ 图元文件 EMF / WMF
def _render_metafile_to_png(src: str) -> str:
    """用系统自带的 GDI+ 把 EMF / WMF 光栅化成 PNG（无需第三方库）。

    Pillow 解不了 Windows 图元文件，以前把它们登记为图片但实际会失败（假支持）。
    这里改为用 GDI+ 渲染为位图再走图片管线，把它们变成真支持。
    任何异常都转成 ConvertError，不影响其它格式。
    """
    import ctypes
    from ctypes import (c_int, c_uint, c_ubyte, c_ulong, c_ushort, c_void_p,
                        c_wchar_p, POINTER, Structure, byref)

    class _STARTUP(Structure):
        _fields_ = [("GdiplusVersion", c_uint),
                    ("DebugEventCallback", c_void_p),
                    ("SuppressBackgroundThread", c_int),
                    ("SuppressExternalCodecs", c_int)]

    class _GUID(Structure):
        _fields_ = [("Data1", c_ulong), ("Data2", c_ushort),
                    ("Data3", c_ushort), ("Data4", c_ubyte * 8)]

    g = ctypes.WinDLL("gdiplus")

    def _set(name, restype, argtypes):
        fn = getattr(g, name)
        fn.restype = restype
        fn.argtypes = argtypes

    _set("GdiplusStartup", c_int, [POINTER(c_ulong), c_void_p, c_void_p])
    _set("GdiplusShutdown", c_int, [c_ulong])
    _set("GdipLoadImageFromFile", c_int, [c_wchar_p, POINTER(c_void_p)])
    _set("GdipGetImageWidth", c_int, [c_void_p, POINTER(c_uint)])
    _set("GdipGetImageHeight", c_int, [c_void_p, POINTER(c_uint)])
    _set("GdipCreateBitmapFromScan0", c_int,
         [c_int, c_int, c_int, c_int, c_void_p, POINTER(c_void_p)])
    _set("GdipGetImageGraphicsContext", c_int, [c_void_p, POINTER(c_void_p)])
    _set("GdipSetSmoothingMode", c_int, [c_void_p, c_int])
    _set("GdipSetInterpolationMode", c_int, [c_void_p, c_int])
    _set("GdipDrawImageRectI", c_int, [c_void_p, c_void_p, c_int, c_int, c_int, c_int])
    _set("GdipSaveImageToFile", c_int, [c_void_p, c_wchar_p, POINTER(_GUID), c_void_p])
    _set("GdipDisposeImage", c_int, [c_void_p])
    _set("GdipDeleteGraphics", c_int, [c_void_p])

    token = c_ulong()
    startup = _STARTUP(1, None, 0, 0)
    if g.GdiplusStartup(byref(token), byref(startup), None) != 0:
        raise ConvertError("GDI+ 初始化失败，无法渲染图元文件")
    try:
        image = c_void_p()
        if g.GdipLoadImageFromFile(os.path.abspath(src), byref(image)) != 0 or not image:
            raise ConvertError("GDI+ 无法加载该图元文件（可能已损坏或不受支持）")
        try:
            w = c_uint(); h = c_uint()
            if g.GdipGetImageWidth(image, byref(w)) != 0 or g.GdipGetImageHeight(image, byref(h)) != 0:
                raise ConvertError("读取图元文件尺寸失败")
            bw = max(1, int(w.value)); bh = max(1, int(h.value))
            # 位图尺寸**必须设上限**：图元文件的"声明尺寸"完全由文件自己说了算，
            # 一个 264 字节的 .emf 只要写上 10 万 × 10 万的画布，照声明建位图就是
            # 好几十 GB —— 实测进程峰值内存 1.7 GB，机器差的直接卡死/被杀。
            # 规则：
            #   · 小图放大到长边 2000（看得清，保持原有行为）；
            #   · 大图按长边 4000、总像素 1600 万双重封顶缩回来（A3@300dpi ≈ 4960，
            #     4000 已经够清楚，再大也只是白吃内存）。
            MAX_SIDE = 4000
            MAX_PIXELS = 16_000_000
            scale = max(1.0, 2000.0 / max(bw, bh))
            nw, nh = bw * scale, bh * scale
            shrink = 1.0
            if max(nw, nh) > MAX_SIDE:
                shrink = min(shrink, MAX_SIDE / max(nw, nh))
            if nw * nh > MAX_PIXELS:
                shrink = min(shrink, (MAX_PIXELS / (nw * nh)) ** 0.5)
            if shrink < 1.0:
                _warn(f"图元文件声明的画布过大（{bw}×{bh}），已按 {MAX_SIDE} 像素长边"
                      f"缩到 {int(nw * shrink)}×{int(nh * shrink)} 渲染，避免内存爆掉")
            bw = max(1, int(nw * shrink)); bh = max(1, int(nh * shrink))
            bitmap = c_void_p()
            if g.GdipCreateBitmapFromScan0(bw, bh, 0, 0x0026200A, None, byref(bitmap)) != 0 or not bitmap:
                raise ConvertError("创建位图失败")
            try:
                graphics = c_void_p()
                if g.GdipGetImageGraphicsContext(bitmap, byref(graphics)) != 0 or not graphics:
                    raise ConvertError("创建绘图上下文失败")
                try:
                    g.GdipSetSmoothingMode(graphics, 4)       # AntiAlias
                    g.GdipSetInterpolationMode(graphics, 7)   # HighQualityBicubic
                    g.GdipDrawImageRectI(graphics, image, 0, 0, bw, bh)
                finally:
                    g.GdipDeleteGraphics(graphics)
                TMP_DIR.mkdir(parents=True, exist_ok=True)
                # 用限次的 safe_mkstemp，不用 tempfile.mkstemp：后者失败会
                # 无上限重试（2026-10-10 启动空转的真凶，见 utils.safe_mkstemp）
                from .utils import safe_mkstemp
                fd, png = safe_mkstemp(TMP_DIR, prefix="emf_", suffix=".png")
                os.close(fd)
                clsid = _GUID(0x557CF406, 0x1A04, 0x11D3,
                              (c_ubyte * 8)(0x9A, 0x73, 0x00, 0x00, 0xF8, 0x1E, 0xF3, 0x2E))
                if g.GdipSaveImageToFile(bitmap, png, byref(clsid), None) != 0:
                    raise ConvertError("保存 PNG 失败")
                return png
            finally:
                g.GdipDisposeImage(bitmap)
        finally:
            g.GdipDisposeImage(image)
    finally:
        g.GdiplusShutdown(token)


def from_metafile(src: str, settings=None) -> str:
    """EMF / WMF 图元文件 → 先 GDI+ 光栅化为 PNG，再走图片管线转 PDF。

    中间那个 PNG 落在 `data\\temp` 里，**必须用完就删**：以前直接 return，
    每转一个图元文件就在临时目录里留一张位图，长期用下来一直涨。
    """
    png = _render_metafile_to_png(src)
    try:
        return from_image(png, settings)
    finally:
        _quiet_remove(png)


# ------------------------------------------------------------------ 文本 / CSV
def _wrap_line(line: str, fontsize: float, font_path: str | None, max_w: float) -> list[str]:
    """按宽度把一行折成若干段（按比例二分切分）。

    注意：**不能**在 `font_path is None` 时直接返回整行 —— 那样在没有候选中文
    字体的机器上，长行会一路画到纸外面去（内容直接丢失）。`_line_width()`
    对"没有字体对象"这种情况本来就有估算兜底（按 0.6×字号），让它生效即可。
    """
    chunks = [line]
    while True:
        last = chunks[-1]
        w = _line_width(last, fontsize, font_path)
        if w <= max_w or not last:
            break
        # 二分切分
        cut = int(len(last) * max_w / max(w, 1))
        cut = max(1, min(len(last) - 1, cut))
        chunks[-1] = last[:cut]
        chunks.append(last[cut:])
        if len(chunks) > 40:
            break
    return chunks


def _draw_text(doc, text: str, title: str, font_path: str | None, margin: float):
    """把纯文本画成 A4 多页 PDF。"""
    fontsize = 10.5
    line_height = fontsize * 1.55
    pw, ph = 595.0, 842.0
    x0 = margin
    max_w = pw - margin * 2

    buf = _PageTextBuffer(doc, _font_obj(font_path))
    buf.new_page(pw, ph)
    y = margin + 24
    buf.add(x0, y - 18, title, 12)          # 标题

    lines = text.splitlines() or [""]
    for raw in lines:
        for c in _wrap_line(raw.rstrip("\n"), fontsize, font_path, max_w):
            if y + line_height > ph - margin:
                buf.new_page(pw, ph)
                y = margin
            buf.add(x0, y, c, fontsize)
            y += line_height
    buf.flush()


def _draw_text_pages(text: str, title: str, is_csv: bool = False,
                     delimiter: str = ",") -> str:
    """用 PyMuPDF 把文本画成多页 PDF（支持中文）。"""
    out = _tmp_pdf(title + ".txt")
    doc = pymupdf.open()
    font = CJK_FONT
    margin = 48  # 磅

    try:
        if is_csv:
            _draw_csv(doc, text, font, margin, delimiter)
        else:
            _draw_text(doc, text, title, font, margin)
        if doc.page_count == 0:
            doc.new_page()
        _save_temp_pdf(doc, out)
        doc.close()
        return out
    except Exception as exc:
        try:
            doc.close()
        except Exception:
            pass
        raise ConvertError(f"文本转 PDF 失败：{exc}")


def _draw_csv(doc, text: str, font_path: str | None, margin: float,
              delimiter: str = ","):
    """简单表格渲染（自动列宽，超出换页）。"""
    import io
    rows = list(csv.reader(io.StringIO(text), delimiter=delimiter))
    if not rows:
        doc.new_page()
        return
    fontsize = 9
    line_height = fontsize * 1.7
    pw, ph = 595.0, 842.0
    ncol = max(len(r) for r in rows)
    # 粗略列宽：按字符数（中文算 2）
    def width_of(s: str) -> float:
        w = 0
        for ch in s:
            w += 2 if ord(ch) > 127 else 1
        return w
    colw = []
    # 列宽测量与读表同一趟完成（以前写成「每个列 × 每一行」的双重循环）
    maxw = [6] * ncol
    for r in rows:
        for ci, val in enumerate(r):
            if ci < ncol:
                w = width_of(val)
                if w > maxw[ci]:
                    maxw[ci] = min(w, 40)
    for m in maxw:
        colw.append(m * fontsize * 0.55 + 8)
    scale = min(1.0, (pw - margin * 2) / max(sum(colw), 1))
    colw = [w * scale for w in colw]
    row_w = margin + sum(colw)

    buf = _PageTextBuffer(doc, _font_obj(font_path))
    buf.new_page(pw, ph)
    y = margin
    for ri, r in enumerate(rows):
        if y + line_height > ph - margin:
            buf.new_page(pw, ph)            # 换页（先把上一页文字写出去）
            y = margin
        x = margin
        for ci in range(ncol):
            val = r[ci] if ci < len(r) else ""
            # 截断
            maxchars = max(1, int(colw[ci] / (fontsize * 0.55)))
            if width_of(val) > maxchars:
                acc = 0
                cut = ""
                for ch in val:
                    acc += 2 if ord(ch) > 127 else 1
                    if acc > maxchars - 1:
                        break
                    cut += ch
                val = cut + "…"
            buf.add(x + 2, y + fontsize, val, fontsize)
            x += colw[ci]
        if ri % 2 == 0:
            # 灰底必须画在文字之前：PDF 是「后画的盖前画的」，
            # 旧写法在文字之后填灰底，会把刚写上去的字盖住。
            try:
                buf.page.draw_rect(pymupdf.Rect(margin, y + 2, row_w, y + line_height - 2),
                                   color=None, fill=(0.96, 0.96, 0.96))
            except Exception:
                pass
        y += line_height
    buf.flush()


def from_dxf(src: str, settings=None) -> str:
    """DXF 图纸 → PDF（矢量输出，中文用雅黑/黑体）。

    按图纸实际范围自动确定纸张比例，默认落在 A4~A0 之间。
    DWG 需要先在 AutoCAD / CASS 里另存为 DXF（本机未检测到 CAD 软件时给出提示）。
    """
    out = _tmp_pdf(src)
    try:
        import ezdxf
        from ezdxf.addons.drawing import Frontend, RenderContext
        from ezdxf.addons.drawing.matplotlib import MatplotlibBackend
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from matplotlib import font_manager
    except Exception as exc:
        raise ConvertError(f"CAD 图纸转换需要 ezdxf 与 matplotlib：{exc}")

    try:
        # 中文字体：优先用 ttf（matplotlib 对 ttc 支持不稳），注册后再设为默认
        for fname in ("simhei.ttf", "simfang.ttf", "simkai.ttf", "msyh.ttc", "simsun.ttc"):
            fp = os.path.join(r"C:\Windows\Fonts", fname)
            if not os.path.exists(fp):
                continue
            try:
                font_manager.fontManager.addfont(fp)
                plt.rcParams["font.family"] = font_manager.FontProperties(fname=fp).get_name()
                break
            except Exception:
                continue
        plt.rcParams["axes.unicode_minus"] = False

        doc = ezdxf.readfile(src)
        msp = doc.modelspace()

        # 按图纸范围定纸张：**保持图形比例**，长边固定 420 毫米（A3 长边），
        # 短边不小于 148 毫米（A5）。注意：钳位会在极端长宽比下把短边抬高，
        # 所以下面画图时要按最终纸面重新等比缩放并居中（以前直接
        # add_axes([0,0,1,1]) 铺满，图会被非等比拉伸——注释与行为不一致）。
        w_mm, h_mm = 420.0, 297.0
        ext = None
        try:
            from ezdxf import bbox as ez_bbox
            ext = ez_bbox.extents(msp)
            if ext is not None and ext.has_data:
                ew = max(float(ext.extmax.x - ext.extmin.x), 1e-6)
                eh = max(float(ext.extmax.y - ext.extmin.y), 1e-6)
                ratio = ew / eh
                long_mm = 420.0
                if ratio >= 1:
                    w_mm, h_mm = long_mm, max(148.0, long_mm / ratio)
                else:
                    h_mm, w_mm = long_mm, max(148.0, long_mm * ratio)
        except Exception:
            pass
        w_in, h_in = w_mm / 25.4, h_mm / 25.4

        fig = plt.figure(figsize=(w_in, h_in))
        ax = fig.add_axes([0.0, 0.0, 1.0, 1.0])
        ax.set_axis_off()
        ax.set_facecolor("white")
        # 按最终纸面的真实长宽比设置坐标轴范围，多出来的那一维居中留白，
        # 而不是把图形拉伸铺满（钳位抬高短边后尤其明显）。
        if ext is not None and ext.has_data:
            try:
                x0, x1 = float(ext.extmin.x), float(ext.extmax.x)
                y0, y1 = float(ext.extmin.y), float(ext.extmax.y)
                dw, dh = max(x1 - x0, 1e-6), max(y1 - y0, 1e-6)
                paper_ratio = w_mm / h_mm
                dw2, dh2 = max(dw, dh * paper_ratio), max(dh, dw / paper_ratio)
                cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
                ax.set_xlim(cx - dw2 / 2, cx + dw2 / 2)
                ax.set_ylim(cy - dh2 / 2, cy + dh2 / 2)
            except Exception:
                pass
        try:
            Frontend(RenderContext(doc), MatplotlibBackend(ax)).draw_layout(msp, finalize=True)
        except Exception as exc:
            raise ConvertError(f"DXF 渲染失败：{exc}")
        fig.savefig(out, format="pdf", dpi=200, facecolor="white")
        return out
    except ConvertError:
        _quiet_remove(out)
        raise
    except Exception as exc:
        _quiet_remove(out)
        raise ConvertError(f"CAD 图纸转 PDF 失败：{exc}")
    finally:
        # fig 必须在 finally 里关：异常路径以前不关，批量转图纸时
        # matplotlib 的 figure 会一直累积
        with contextlib.suppress(Exception):
            plt.close("all")


def _find_oda_converter() -> str | None:
    """查找 ODA File Converter（免费、官网可下，能把 DWG 转 DXF）。"""
    import glob
    candidates = [
        r"C:\Program Files\ODA\ODAFileConverter*\ODAFileConverter.exe",
        r"C:\Program Files (x86)\ODA\ODAFileConverter*\ODAFileConverter.exe",
        r"C:\ODA\ODAFileConverter*\ODAFileConverter.exe",
    ]
    for pat in candidates:
        hits = glob.glob(pat)
        if hits:
            return hits[0]
    return shutil.which("ODAFileConverter")


def from_dwg(src: str, settings=None) -> str:
    """DWG 图纸 → 尽量自动转 DXF 再渲染。

    检测到 ODA File Converter 时，自动调用它把 DWG 转成 DXF 再走 ezdxf 矢量渲染；
    没装则给出可操作的提示（让用户在 AutoCAD / CASS 里另存为 DXF）。
    """
    exe = _find_oda_converter()
    if not exe:
        raise ConvertError(
            "DWG 无法直接转换：本机未检测到 AutoCAD / ODA File Converter 等 CAD 软件。\n"
            "请在 AutoCAD（或 CASS）里把图纸【另存为 DXF（R12/R2000）】后再加入列表；\n"
            "或者安装免费的 ODA File Converter 后重试。"
        )
    # 用限次的 safe_mkdtemp，不用 tempfile.mkdtemp：后者和 mkstemp 一样是
    # "PermissionError 就换个名字接着试"的无上限循环（3.11 的 TMP_MAX = 21 亿），
    # 临时目录一坏，转一张 DWG 就能把整个任务挂死。目录建在程序自己的 TMP_DIR 下，
    # 那里是启动时探测过、确认可写的。
    from .utils import safe_mkdtemp
    in_dir = safe_mkdtemp(TMP_DIR, prefix="dwgin_")
    out_dir = safe_mkdtemp(TMP_DIR, prefix="dwgout_")
    try:
        try:
            shutil.copy(src, os.path.join(in_dir, os.path.basename(src)))
        except Exception as exc:
            raise ConvertError(f"复制 DWG 失败：{exc}")
        try:
            # ODA File Converter 命令行：输入目录 输出目录 源版本 目标版本 是否递归
            cmd = [exe, in_dir, out_dir, "ACAD2018", "DXF", "0"]
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            # 同样连整棵进程树一起收（ODA 也是"启动器 + 真正的转换器"两层）
            rc, out_s, err_s = _run_killable(cmd, timeout=180, what="ODA 转换",
                                             text=True, creationflags=creationflags)
            dxfs = list(Path(out_dir).rglob("*.dxf"))
            if not dxfs:
                diag = (err_s or out_s or "").strip()[:200]
                raise ConvertError(f"ODA File Converter 未产出 DXF（{diag}）；请检查该 DWG 是否损坏")
            return from_dxf(str(dxfs[0]), settings)
        except ConvertError:
            raise
        except Exception as exc:
            raise ConvertError(f"DWG 经 ODA 转换失败：{exc}")
    finally:
        # 两个临时目录必须清掉：以前没人删，每转一个 DWG 就在系统临时目录里
        # 留一对目录（图纸文件还不小）。DXF 在 from_dxf 返回后已经不再需要。
        shutil.rmtree(in_dir, ignore_errors=True)
        shutil.rmtree(out_dir, ignore_errors=True)


# ------------------------------------------------------------------ 绘图仪文件 HPGL / PLT
# HP-GL/2 是工程绘图仪（AutoCAD / CASS 等出图）常用的矢量指令语言。
# 这里把它解析成矢量图元（线 / 多边形 / 圆 / 矩形 / 文字），用 PyMuPDF 直接画矢量 PDF，
# 线条清晰、可无限缩放，而不是先栅格化成位图（位图放大就糊，工程图受不了）。

_PEN_COLORS = {
    1: (0, 0, 0), 2: (1, 0, 0), 3: (0, 0.45, 0), 4: (0, 0, 1),
    5: (1, 0.55, 0), 6: (1, 0, 1), 7: (0, 0.6, 0.6), 8: (0.5, 0.5, 0.5),
    9: (0.6, 0.3, 0),
}
# 线型 -> 虚线模式（字符串，供 PyMuPDF dashes 使用，单位为点）
_LT_DASH = {
    1: "4 3", 2: "9 4", 3: "1 3", 4: "9 3 2 3", 5: "6 3", 6: "12 3", 7: "2 2",
}
_MM_PER_UNIT = 0.025                 # HPGL 1 绘图单位 = 0.025 mm
_PT_PER_MM = 72.0 / 25.4
_DEV_X, _DEV_Y = 10365, 7722         # 设备默认 P2（大致 A 幅面）


def _read_text_guess(path: str) -> str:
    """读取文本（HPGL 多为 ASCII，但标签可能含中文），逐编码回退，保证不报错。"""
    with open(path, "rb") as f:
        data = f.read()
    for enc in ("utf-8", "gbk", "latin-1"):
        try:
            return data.decode(enc)
        except Exception:
            continue
    return data.decode("latin-1", errors="replace")


def _hpgl_numbers(rest: str) -> list:
    return [float(v) for v in
            re.findall(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?", rest)]


def _apply_coords(nums: list, mode_abs: bool, cur, to_plotter) -> tuple:
    """处理一串坐标对：返回 (点列表[绘图单位], 新的当前笔位[输入坐标])。"""
    pts = []
    cx, cy = cur[0], cur[1]
    n = len(nums)
    if n % 2 != 0:
        n -= 1
    i = 0
    while i < n:
        x, y = nums[i], nums[i + 1]
        if not mode_abs:
            x += cx
            y += cy
        pts.append(to_plotter(x, y))
        cx, cy = x, y
        i += 2
    return pts, (cx, cy)


def _arc_points(start, center, r: float, chord: float) -> list:
    """把圆弧采样成折线点（绘图单位）。HPGL 正弦角 = 逆时针。"""
    a0 = math.atan2(start[1] - center[1], start[0] - center[0])
    steps = max(2, int(abs(chord) / 5))
    pts = []
    for k in range(steps + 1):
        ang = a0 + math.radians(chord) * (k / steps)
        pts.append((center[0] + r * math.cos(ang), center[1] + r * math.sin(ang)))
    return pts


def _parse_hpgl(raw: str) -> list:
    """把 HPGL/PLT 文本解析成图元列表。每个图元含最终【绘图单位】坐标与样式。"""
    cur = [0.0, 0.0]                  # 当前笔位（输入坐标：有 SC 时是用户单位）
    mode_abs = True                   # True=绝对(PA)，False=相对(PR)
    pen = 1
    pen_w_mm = 0.35
    linetype = 0
    pen_visible = True
    char_h_mm = 3.0
    p1 = [0.0, 0.0]
    p2 = [float(_DEV_X), float(_DEV_Y)]
    sc = None                         # (xmin,xmax,ymin,ymax,typ) 或 None
    polygon = []                      # 当前多边形顶点（绘图单位）
    last_op = [None]                  # 便于 EP 给上一个圆填色

    def to_plotter(x, y):
        if sc is None:
            return (float(x), float(y))
        xmin, xmax, ymin, ymax, typ = sc
        sx = (p2[0] - p1[0]) / (xmax - xmin) if (xmax - xmin) else 0.0
        sy = (p2[1] - p1[1]) / (ymax - ymin) if (ymax - ymin) else 0.0
        if typ == 1:                  # 各向同性：两轴同比例（取较小者）
            s = min(sx, sy) if (sx and sy) else 0.0
            return (p1[0] + (x - xmin) * s, p1[1] + (y - ymin) * s)
        return (p1[0] + (x - xmin) * sx, p1[1] + (y - ymin) * sy)

    def to_user(px, py):
        if sc is None:
            return (px, py)
        xmin, xmax, ymin, ymax, typ = sc
        sx = (p2[0] - p1[0]) / (xmax - xmin) if (xmax - xmin) else 1.0
        sy = (p2[1] - p1[1]) / (ymax - ymin) if (ymax - ymin) else 1.0
        if typ == 1:
            s = min(sx, sy) if (sx and sy) else 1.0
            return (xmin + (px - p1[0]) / s, ymin + (py - p1[1]) / s)
        return (xmin + (px - p1[0]) / sx, ymin + (py - p1[1]) / sy)

    def style():
        col = _PEN_COLORS.get(pen, (0, 0, 0)) if pen else (0, 0, 0)
        w = max(0.1, min(10.0, pen_w_mm)) * _PT_PER_MM
        dash = _LT_DASH.get(linetype) if linetype else None
        return {"color": col, "width": w, "dash": dash}

    def _r_sx():
        """半径用的比例。

        SC 的 typ==1 是**各向同性**（圆必须还是圆）：圆心走 to_plotter()，
        那里各向同性时用的是 min(sx, sy)。半径如果只乘 sx，在 sx≠sy 的图上
        圆就会偏大 —— 两边必须用同一个比例。
        """
        if sc is None:
            return 1.0
        sx = (p2[0] - p1[0]) / (sc[1] - sc[0]) if (sc[1] - sc[0]) else 1.0
        if sc[4] == 1:
            sy = (p2[1] - p1[1]) / (sc[3] - sc[2]) if (sc[3] - sc[2]) else 1.0
            return min(sx, sy) if (sx and sy) else 1.0
        return sx

    ops = []
    # 按 ';' 切段；LB 标签文本里的 ';' 会被截断，但绝大多数标签不含 ';'，可接受。
    for tok in raw.replace("\n", " ").replace("\r", " ").split(";"):
        tok = tok.strip()
        if not tok:
            continue
        mne = tok[:2].upper()
        rest = tok[2:].strip()
        nums = [] if mne == "LB" else _hpgl_numbers(rest)

        if mne == "IN":
            cur = [0.0, 0.0]; pen = 1; pen_w_mm = 0.35; linetype = 0
            pen_visible = True; p1 = [0.0, 0.0]; p2 = [float(_DEV_X), float(_DEV_Y)]
            sc = None; polygon = []
        elif mne == "IP":
            if len(nums) >= 4:
                p1 = [nums[0], nums[1]]; p2 = [nums[2], nums[3]]
        elif mne == "IR":
            if len(nums) >= 4:
                p1 = [nums[0] * _DEV_X, nums[1] * _DEV_Y]
                p2 = [nums[2] * _DEV_X, nums[3] * _DEV_Y]
        elif mne == "SC":
            if len(nums) >= 4:
                typ = int(nums[4]) if len(nums) >= 5 else 0
                sc = (nums[0], nums[1], nums[2], nums[3], typ)
        elif mne in ("PA", "PR", "PU"):
            if mne == "PA":
                mode_abs = True
            elif mne == "PR":
                mode_abs = False
            if nums:
                pts, newcur = _apply_coords(nums, mode_abs, cur, to_plotter)
                cur = list(newcur)
                if pts:
                    polygon = [pts[0]]
        elif mne == "PD":
            if not nums:
                continue
            prev = to_plotter(cur[0], cur[1])
            pts, newcur = _apply_coords(nums, mode_abs, cur, to_plotter)
            cur = list(newcur)
            if pts:
                for p in pts:
                    if pen_visible:
                        ops.append({"kind": "line", "a": prev, "b": p, "style": style()})
                    polygon.append(p)
                    prev = p
        elif mne == "SP":
            if nums:
                pen = int(nums[0])
        elif mne == "PW":
            if nums:
                pen_w_mm = 0.35 if nums[0] == 0 else nums[0]
        elif mne == "LT":
            if nums:
                linetype = int(nums[0])
                pen_visible = linetype >= 0
        elif mne == "SI":
            if len(nums) >= 2:
                char_h_mm = nums[1]
        elif mne == "SR":
            if len(nums) >= 2:
                char_h_mm = nums[1] * 3.0
        elif mne == "CI":
            if nums:
                c = to_plotter(cur[0], cur[1])
                r = abs(nums[0]) if sc is None else abs(nums[0]) * _r_sx()
                op = {"kind": "circle", "c": c, "r": r, "style": style(), "fill": False}
                ops.append(op); last_op[0] = op
        elif mne in ("AA", "AR"):
            if len(nums) >= 3:
                r = abs(nums[2]) if sc is None else abs(nums[2]) * _r_sx()
                if mne == "AA":
                    center = to_plotter(nums[0], nums[1])
                else:
                    center = to_plotter(cur[0] + nums[0], cur[1] + nums[1])
                chord = nums[3] if len(nums) >= 4 else 90.0
                start = to_plotter(cur[0], cur[1])
                arc_pts = _arc_points(start, center, r, chord)
                if arc_pts and pen_visible:
                    ops.append({"kind": "arc", "pts": arc_pts, "style": style()})
                if arc_pts:
                    cur = list(to_user(*arc_pts[-1]))
        elif mne in ("RA", "RR"):
            if len(nums) >= 2:
                b = (to_plotter(nums[0], nums[1]) if mne == "RA"
                     else to_plotter(cur[0] + nums[0], cur[1] + nums[1]))
                a = to_plotter(cur[0], cur[1])
                ops.append({"kind": "rect", "a": a, "b": b, "style": style(), "fill": True})
        elif mne in ("EA", "ER"):
            if len(nums) >= 2:
                b = (to_plotter(nums[0], nums[1]) if mne == "EA"
                     else to_plotter(cur[0] + nums[0], cur[1] + nums[1]))
                a = to_plotter(cur[0], cur[1])
                ops.append({"kind": "rect", "a": a, "b": b, "style": style(), "fill": False})
        elif mne in ("EP", "FP"):
            if last_op[0] is not None and last_op[0].get("kind") == "circle":
                last_op[0]["fill"] = True
            elif len(polygon) >= 3:
                ops.append({"kind": "poly", "pts": list(polygon), "style": style()})
            polygon = []
        elif mne == "LB":
            text = rest.rstrip()
            if text:
                pos = to_plotter(cur[0], cur[1])
                ops.append({"kind": "text", "pos": pos, "text": text,
                            "fontsize": max(1.0, char_h_mm * _PT_PER_MM),
                            "style": style()})
        # RO / VS / LA / LO / EC / ET / PG 等命令忽略
    return ops


def from_hpgl(src: str, settings=None) -> str:
    """HPGL / PLT 绘图仪文件 → 矢量 PDF（用 PyMuPDF 直接画矢量，非位图）。"""
    out = _tmp_pdf(src)
    try:
        raw = _read_text_guess(src)
        ops = _parse_hpgl(raw)
        if not ops:
            raise ConvertError("未解析到任何绘图指令（可能不是有效的 HPGL/PLT 文件）")

        # 计算绘图单位包围盒
        xs, ys = [], []
        for op in ops:
            k = op["kind"]
            if k == "line":
                for p in (op["a"], op["b"]):
                    xs.append(p[0]); ys.append(p[1])
            elif k in ("poly", "arc"):
                for p in op["pts"]:
                    xs.append(p[0]); ys.append(p[1])
            elif k == "circle":
                xs += [op["c"][0] - op["r"], op["c"][0] + op["r"]]
                ys += [op["c"][1] - op["r"], op["c"][1] + op["r"]]
            elif k == "rect":
                xs += [op["a"][0], op["b"][0]]; ys += [op["a"][1], op["b"][1]]
            elif k == "text":
                xs.append(op["pos"][0]); ys.append(op["pos"][1])
        if not xs:
            raise ConvertError("未解析到坐标点")
        min_x, max_x = min(xs), max(xs)
        min_y, max_y = min(ys), max(ys)

        # 纸张：小图 1:1，超过 A0 则等比缩放到 A0 以内（保证内容不丢）
        margin = 5.0 * _PT_PER_MM
        w_mm0 = (max_x - min_x) * _MM_PER_UNIT + 10.0
        h_mm0 = (max_y - min_y) * _MM_PER_UNIT + 10.0
        MAX_W, MAX_H = 1189.0, 841.0
        scale = 1.0
        if w_mm0 > MAX_W or h_mm0 > MAX_H:
            scale = min(MAX_W / w_mm0, MAX_H / h_mm0)
        W = w_mm0 * scale * _PT_PER_MM
        H = h_mm0 * scale * _PT_PER_MM

        doc = pymupdf.open()
        try:
            page = doc.new_page(width=W, height=H)

            def to_pt(xu, yu):
                px = margin + (xu - min_x) * _MM_PER_UNIT * _PT_PER_MM * scale
                py = margin + (max_y - yu) * _MM_PER_UNIT * _PT_PER_MM * scale  # Y 翻转
                return (px, py)

            for op in ops:
                st = op["style"]
                col = st["color"]; w = st["width"]; dash = st.get("dash")
                k = op["kind"]
                if k == "line":
                    page.draw_line(to_pt(*op["a"]), to_pt(*op["b"]),
                                   color=col, width=w, dashes=dash)
                elif k == "poly":
                    page.draw_polyline([to_pt(*p) for p in op["pts"]],
                                       color=col, width=w, dashes=dash,
                                       fill=col if op["fill"] else None, closePath=True)
                elif k == "arc":
                    page.draw_polyline([to_pt(*p) for p in op["pts"]],
                                       color=col, width=w, dashes=dash)
                elif k == "circle":
                    page.draw_circle(to_pt(*op["c"]),
                                     op["r"] * _MM_PER_UNIT * _PT_PER_MM * scale,
                                     color=col, width=w,
                                     fill=col if op["fill"] else None)
                elif k == "rect":
                    x0, y0 = to_pt(*op["a"]); x1, y1 = to_pt(*op["b"])
                    rect = pymupdf.Rect(min(x0, x1), min(y0, y1),
                                        max(x0, x1), max(y0, y1))
                    page.draw_rect(rect, color=col, width=w,
                                   fill=col if op["fill"] else None)
                elif k == "text":
                    x, y = to_pt(*op["pos"])
                    page.insert_text((x, y), op["text"], fontname="china-s",
                                     fontsize=op["fontsize"], color=col)
            doc.save(out)
            return out
        finally:
            # 异常路径也必须关掉文档：以前只有 save 成功之后才 close，
            # draw_* 中途抛错时这个 doc 就永远不关了（内存 + 句柄泄漏）。
            with contextlib.suppress(Exception):
                doc.close()
    except ConvertError:
        _quiet_remove(out)
        raise
    except Exception as exc:
        _quiet_remove(out)
        raise ConvertError(f"绘图仪文件（HPGL/PLT）转 PDF 失败：{exc}")


_TABLE_EXTS = (".csv", ".tsv")


def table_delimiter(text: str, ext: str) -> str:
    """猜表格用什么分隔。.tsv 一定是 Tab；.csv 嗅探一下，猜不出就按逗号。

    国内办公场景里三种都常见：逗号 csv、Tab 的 tsv、还有从欧洲软件导出的
    分号 csv。嗅探失败（只有一列、中文逗号）会抛异常，这时退回逗号。
    """
    if ext == ".tsv":
        return "\t"
    try:
        return csv.Sniffer().sniff(text[:8192], delimiters=",;\t|").delimiter
    except Exception:
        return ","


def from_text(src: str) -> str:
    enc = detect_text_encoding(src)
    try:
        with open(src, "r", encoding=enc, errors="replace") as f:
            text = f.read()
    except Exception as exc:
        raise ConvertError(f"文本文件读取失败：{exc}")
    ext = os.path.splitext(src)[1].lower()
    is_table = ext in _TABLE_EXTS
    return _draw_text_pages(text, Path(src).name, is_csv=is_table,
                            delimiter=table_delimiter(text, ext) if is_table else ",")


# ------------------------------------------------------------------ 网页 HTML
# 给网页补一套「打印友好」的默认样式：字号、行距、中文字体、表格边框。
# 只做兜底——网页自己写了 CSS 的地方（更具体的选择器）会盖过这里。
_WEB_USER_CSS = """
body { font-family: "Microsoft YaHei", "微软雅黑", "SimSun", sans-serif;
       font-size: 11pt; line-height: 1.65; color: #1f2937; margin: 0; }
h1 { font-size: 19pt; } h2 { font-size: 16pt; } h3 { font-size: 13pt; }
h1, h2, h3, h4 { color: #111827; margin: 0.6em 0 0.35em; }
p { margin: 0.35em 0; }
img { max-width: 100%; height: auto; }
table { border-collapse: collapse; margin: 0.5em 0; }
td, th { border: 1px solid #9ca3af; padding: 3px 7px; }
th { background: #f3f4f6; }
pre, code { font-family: Consolas, "Courier New", monospace; font-size: 9.5pt; }
pre { background: #f8fafc; border: 1px solid #e5e7eb; padding: 6px; white-space: pre-wrap; }
a { color: #1d4ed8; text-decoration: none; }
"""


_WEB_MAX_PAGES = 2000


def from_web(src: str, settings=None) -> str:
    """HTML 按浏览器那样排版成 PDF。

    用 PyMuPDF 自带的排版引擎（Story），**不需要装 Office，也不弹浏览器**。
    排版引擎搞不定（老式 HTML、只有半截标签之类）就退回「按纯文本打印」，
    总比直接报错强——用户要的是把纸打出来，不是看报错。
    """
    enc = detect_text_encoding(src)
    try:
        html = Path(src).read_text(encoding=enc, errors="replace")
    except Exception as exc:
        raise ConvertError(f"网页文件读取失败：{exc}")
    if not html.strip():
        raise ConvertError("网页文件是空的，没有内容可打印")

    # 外部图片/样式一律不会去下载（本程序**不联网**，详见隐私说明）：
    # 2026-10-11 审计（S4-D）—— 网页里的 <img src="https://…"> 会被排版引擎
    # 静默丢成空白，用户拿到"缺图的成品"却不知道原因。这里提前说明。
    try:
        _ext = re.findall(r'(?:src|href)\s*=\s*["\'](https?://[^"\']+)', html, re.I)
    except Exception:                                                 # noqa: BLE001
        _ext = []
    if _ext:
        _warn(f"这个网页引用了 {len(_ext)} 个网络资源（例如 {_ext[0][:60]}）—— "
              "程序不联网、也不会去下载它们，所以这些图片/样式在成品里会是空白。"
              "需要它们请先把网页连同图片一起另存到本地文件夹，再打印本地那份。")

    if not hasattr(pymupdf, "Story"):
        # 老版本 PyMuPDF 没有排版引擎，退回纯文本
        return from_text(src)

    out = _tmp_pdf(src)
    raw = out + ".web.pdf"          # Story 先写这里，子集化后再落到 out
    try:
        try:
            story = pymupdf.Story(html=html, user_css=_WEB_USER_CSS,
                                  archive=str(Path(src).resolve().parent))
            writer = pymupdf.DocumentWriter(raw)
            mediabox = pymupdf.paper_rect("a4")
            where = mediabox + (36, 36, -36, -36)      # 上下左右各 1.27 cm 页边距
            more, pages = 1, 0
            truncated = False
            while more:
                dev = writer.begin_page(mediabox)
                more, _ = story.place(where)
                story.draw(dev)
                writer.end_page()
                pages += 1
                if pages >= _WEB_MAX_PAGES:            # 防止畸形网页排到天荒地老
                    # 到这里 more 可能还是 1（内容没排完）。以前直接 break 就当成功
                    # 返回了，用户拿到的是**缺内容的**成品且毫不知情。
                    truncated = True
                    break
            writer.close()                             # 不 close 的话文件是空的
            # close() 之后 DocumentWriter **仍然占着 raw 的文件句柄**，不把引用
            # 放掉，后面 `_quiet_remove(raw)` 在 Windows 上必然失败（安静地失败）：
            # 实测每转换一个网页就留下一个 3.5 MB 的 `*.pdf.web.pdf`（二轮审查 A4，
            # 10 个网页留下 10 个）。story 也一起放，它握着 archive。
            writer = story = None
        except Exception as exc:
            writer = story = None                      # 先释放句柄，否则删不掉
            _quiet_remove(raw)
            _warn(f"网页排版失败（{exc}），已改按纯文本打印：{Path(src).name}")
            return from_text(src)                      # 排不了就按文本打

        if truncated:
            _warn(f"网页太长，只排了前 {_WEB_MAX_PAGES} 页（后文未包含）：{Path(src).name}")

        doc = None
        try:
            doc = pymupdf.open(raw)
            if doc.page_count <= 0:
                raise ConvertError("网页没有排出任何内容")
            _save_temp_pdf(doc, out)
        finally:
            if doc is not None:
                with contextlib.suppress(Exception):
                    doc.close()
            _quiet_remove(raw)
        return out
    except ConvertError:
        _quiet_remove(raw)
        raise
    except Exception as exc:
        _quiet_remove(raw)
        raise ConvertError(f"网页转 PDF 失败：{exc}")


# ------------------------------------------------------------------ Office / WPS / LibreOffice
def _com_available() -> bool:
    try:
        import win32com.client  # noqa
        return True
    except Exception:
        return False


# 被复用的 Office 进程：(ProgID, 线程号) -> {app, files, idle}
# 所有读写都走 _CACHE_LOCK：界面线程（关窗时 release）和任务线程会同时碰它，
# 以前是无锁裸 dict，边遍历边改会报 RuntimeError。
_COM_CACHE: dict = {}
_COM_IDLE_SECONDS = 180      # 闲置这么久就换新进程，避免进程越用越肿
_COM_MAX_FILES = 80          # 一个进程最多连做多少个文件
# 单次 COM 导出最多等多久。实测本机 TOSHIBA GDI 驱动会让 Excel 弹一个隐藏的
# 模态「打印机设置」框，`ExportAsFixedFormat`（甚至 `Workbooks.Open`）就一直
# 不返回 —— 没有这个上限的话用户点「开始任务」会永久卡死（日志里一个字都没有）。
# 正常转换是秒级；Office **冷启动**可能要几十秒，但那是 DispatchEx 阶段，不计在内。
# 批量任务里进程是复用的（office_session），所以这个上限只对"文件级别的卡死"生效。
_COM_EXPORT_TIMEOUT = 120
# 本进程中已经卡死过的 ProgID：拉黑，后面直接走退化路径，别每个文件都白等 180 秒
_COM_BLACKLIST: set = set()
_COM_BLACKLIST_LOCK = threading.Lock()
# 明确「只写文件、不会去问硬件驱动」的虚拟打印机：卡死时改指它们再试一次
_COM_SAFE_PRINTERS = ("Microsoft Print to PDF", "导出为WPS PDF", "Microsoft XPS Document Writer")
_SESSION = threading.local()

# 各类型的转换链路。顺序 = 优先顺序（先本机 Office，再 WPS，最后 LibreOffice）。
WORD_PROGIDS = ["Word.Application", "KWPS.Application"]
EXCEL_PROGIDS = ["Excel.Application", "KET.Application"]
PPT_PROGIDS = ["PowerPoint.Application", "KWPP.Application"]


def _session_on() -> bool:
    return bool(getattr(_SESSION, "on", False))


def begin_office_session() -> None:
    _SESSION.depth = getattr(_SESSION, "depth", 0) + 1
    _SESSION.on = True
    # 上次运行崩在「临时改默认打印机」中间的话，这里补还原（幂等，没标记就跳过）
    restore_default_printer_if_left()


def end_office_session() -> None:
    depth = getattr(_SESSION, "depth", 0) - 1
    _SESSION.depth = max(0, depth)
    if depth <= 0:
        _SESSION.on = False
        release_com_apps(thread_id=threading.get_ident())
        # 「本次运行不再走它」的拉黑名单到任务结束就作废：它多半是打印机离线、
        # 驱动弹框这类**临时**状况，下一次任务该重新给 Office 一次机会
        # （以前只加不清，"这次不行"会变成"这个程序从此不用 Office 了"）。
        with _COM_BLACKLIST_LOCK:
            _COM_BLACKLIST.clear()
        # 为救 Office 通道而临时改掉的默认打印机，用完必须还给用户
        restore_default_printer()


@contextlib.contextmanager
def office_session():
    """在这个区间里复用 Office 进程（批量转换时用）。

    单转一个文件不值得复用（起一次、用完就退最干净）。但一次转几十个 Excel
    时，Office 的启动开销（实测约 5.7 秒）会被每个文件重复付一遍；实测复用后
    每个文件只要 0.4 秒。所以批量任务开一个「会话」，把启动开销只付一次。

    退出时会自动把复用的 Office 进程关掉——不能留着，否则会在后台堆一串
    隐藏的 Word/Excel 进程把内存吃光。
    """
    begin_office_session()
    try:
        yield
    finally:
        end_office_session()


def _quit_app(key) -> None:
    with _CACHE_LOCK:
        rec = _COM_CACHE.pop(key, None)
    if not rec:
        return
    # 退出也走看门狗：卡在模态对话框里时 Quit() 不会返回，
    # 超时就按 PID 结束（见 _quit_app_safely）
    _quit_app_safely(rec.get("app"))


def release_com_apps(thread_id: int | None = None) -> None:
    """退出被复用的 Office 进程。不传 thread_id 则退掉全部。

    任务结束时一定要调——不然会在后台留下隐藏的 Word/Excel 进程占内存。

    **注意**：从别的线程调（例如界面线程在关窗时的不带参调用）会把工作线程
    正在用的 Office 进程也 Quit 掉，正在转换的那个文件必然失败。所以关窗路径
    要等任务线程收尾（见 ui_main.on_close），这里只做退进程这件事本身。
    只有在自己线程上退掉自己的进程时，才顺便配对 CoUninitialize。
    """
    same_thread = thread_id is None or thread_id == threading.get_ident()
    for key in list(_COM_CACHE):
        if thread_id is None or key[1] == thread_id:
            _quit_app(key)
    if same_thread:
        # CoInitialize 与 CoUninitialize 要配对：以前只初始化、从不反初始化，
        # 线程结束时公寓没释放。只能在本线程上做（跨线程反初始化是错的）。
        try:
            import pythoncom
            pythoncom.CoUninitialize()
        except Exception:
            pass


def _cached_app(prog: str):
    """取该线程可复用的 Office 进程；没有/太旧/做太多则返回 None。"""
    tid = threading.get_ident()
    with _CACHE_LOCK:
        rec = _COM_CACHE.get((prog, tid))
    if not rec:
        return None, None
    if rec["files"] >= _COM_MAX_FILES or (time.time() - rec["idle"]) > _COM_IDLE_SECONDS:
        _quit_app((prog, tid))
        return None, None
    return rec["app"], rec


def _usable_progids(prog_ids: list[str]) -> list[str]:
    """过滤掉注册表里明显没有服务端的 ProgID。

    本机实测：WPS 的 KWPS/KET/KWPP 这几个 ProgID 在注册表里指向的 CLSID 根本没有
    LocalServer32 键，可 DispatchEx 却「不报错」——它拉起的是个半吊子进程，接口调
    不通，退出后进程还赖在后台（后台堆的几十个 wps.exe 就是这么来的）。
    真的装了 WPS 的机器上这些键是齐的，不会被误过滤。
    万一全被过滤掉了（怕判断有误），就不过滤，照旧逐个试。
    """
    if not _com_available():
        return prog_ids
    keep = [p for p in prog_ids if _progid_registered(p)]
    return keep or prog_ids


# ---------------------------------------------------------------- 静默转换
# 「让 Office/WPS 全程不弹任何东西」的开关，按组件分别设（各家属性名不一样，
# 设不上的直接跳过 —— 这些都是"最好有"，缺了不影响转换本身）。
_QUIET_COMMON = (
    ("AutomationSecurity", 3),        # 3 = msoAutomationSecurityForceDisable：禁用宏
    ("DisplayAlerts", False),         # 所有弹窗：覆盖、只读推荐、更新链接…
    ("PrintCommunication", False),    # 不问打印机驱动要纸张/纸盒（会弹隐藏模态框）
    ("EnableEvents", False),          # 不触发用户宏/事件
    ("ShowWindowsInTaskbar", False),  # 别在任务栏露脸
)
_QUIET_PER_FAMILY = {
    "word": (("Options.UpdateLinksAtOpen", False),      # 外部链接的"是否更新"询问
             ("Options.WarnBeforeSavingPrintingSendingMarkup", False),
             ("Options.SaveInterval", 0)),               # 别中途自动保存打断导出
    "excel": (("AskToUpdateLinks", False),               # Excel 的链接询问开关
              ("AlertBeforeOverwriting", False),
              ("AutoRecover.Enabled", False)),           # 不弹"文档恢复"窗格（它会抢焦点）
    "ppt": (("DisplayAlerts", 1),),                      # ppAlertsNone=1；False 在 PPT 上会抛
}


def _com_family(prog: str) -> str:
    """ProgID → 组件族（WPS 的 KWPS/KET/KWPP 与 MS 的 Word/Excel/PowerPoint 同族）。"""
    p = (prog or "").lower()
    if p.startswith("word") or p.startswith("kwps"):
        return "word"
    if p.startswith("excel") or p.startswith("ket"):
        return "excel"
    if p.startswith("powerpoint") or p.startswith("kwpp"):
        return "ppt"
    return ""


def _set_com_prop(app, path: str, value) -> bool:
    """设一个可能带点的属性（如 `Options.UpdateLinksAtOpen`），设不上就算了。"""
    try:
        obj = app
        parts = path.split(".")
        for p in parts[:-1]:
            obj = getattr(obj, p)
        setattr(obj, parts[-1], value)
        return True
    except Exception:
        return False


def _harden_com_app(app, prog: str) -> list[str]:
    """把 Office/WPS 调成"哑巴 + 瞎子"：不显窗口、不弹框、不问链接、不跑宏。

    为什么要逐条设（2026-10-10 静默转换专项）：
      · 隐藏窗口 ≠ 不弹框。`Visible=False` 只是把主窗口藏起来，**模态对话框照弹**，
        而且是藏在后台等你去点 —— 用户看到的是"程序卡住了"，我们这边是 120 秒
        超时后杀掉进程并把整条 Office 通道拉黑（后面每个文件都跟着退化）。
      · 带宏的文档会弹"宏已被禁用"横幅；带外部链接的会问"是否更新"；
        上次崩过会弹"文档恢复"窗格（这个还会**抢焦点**，把用户正在打的字打断）。
    返回真正设上的名称，便于日志/自测核对。
    """
    done: list[str] = []
    for path, value in list(_QUIET_COMMON) + list(_QUIET_PER_FAMILY.get(_com_family(prog), ())):
        if _set_com_prop(app, path, value):
            done.append(path)
    return done


def _com_app_pid(app) -> int:
    """取 Office 进程的 PID（拿不到就返回 0）。"""
    try:
        import ctypes
        hwnd = int(app.Hwnd)
        pid = ctypes.c_ulong(0)
        ctypes.windll.user32.GetWindowThreadProcessId(
            ctypes.c_void_p(hwnd), ctypes.byref(pid))
        return int(pid.value)
    except Exception:
        return 0


def _terminate_pid(pid: int) -> None:
    """结束单个进程（Windows）。

    2026-12-01 审查 P2：这里原来兜底用 `os.kill(pid, 9)`，但 Windows 的
    `os.kill` 只认 SIGTERM / CTRL_* 事件，传 9 会抛 OSError(22) 被 except 吞掉 ——
    taskkill 失败时等于没有任何兜底，soffice.bin 继续占着私有 profile。
    改用 OpenProcess + TerminateProcess（和 `Popen.kill()` 在 Windows 上走同一条路）。
    """
    import ctypes
    PROCESS_TERMINATE = 0x0001
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(PROCESS_TERMINATE, False, int(pid))
    if not handle:
        raise OSError(ctypes.get_last_error(), "OpenProcess 失败（进程可能已退出）")
    try:
        if not kernel32.TerminateProcess(handle, 1):
            raise OSError(ctypes.get_last_error(), "TerminateProcess 失败")
    finally:
        kernel32.CloseHandle(handle)


def _kill_process_tree(pid: int, what: str = "") -> None:
    """把一棵外部组件的进程树整个收掉（先 taskkill /T /F，不行再退到 TerminateProcess）。

    为什么必须杀**树**：Windows 上 `soffice.exe` 只是个启动器，真正干活的是它派生的
    `soffice.bin`；`subprocess.run(timeout=...)` 超时只 kill 直接子进程，孙进程会继续
    活着、继续占着 `-env:UserInstallation` 那个私有配置目录，于是后面每一次转换都失败
    （用户看到的是"重开程序还是不行"）。ODA File Converter 也是同样的启动器结构。

    2026-12-01 审查 P2 修的两处：
      · taskkill 走 `%SystemRoot%\\System32` 绝对路径（裸名会被 cwd 里的同名 exe 顶替，
        和 printer.py 的加固保持一致）；
      · **检查返回码** —— 以前 `subprocess.run` 不抛异常就当成功，taskkill 返回 128
        （进程不存在/拒绝访问）也打印"已结束"，兜底根本走不到。
    """
    if not pid:
        return
    taskkill = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"),
                            "System32", "taskkill.exe")
    if not os.path.isfile(taskkill):
        taskkill = "taskkill"
    killed = False
    try:
        r = subprocess.run([taskkill, "/F", "/T", "/PID", str(pid)],
                           capture_output=True, timeout=15,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        killed = (r.returncode == 0)
        if not killed:
            _warn(f"taskkill 没能结束进程树（PID {pid}，返回码 {r.returncode}），"
                  f"改用兜底方式")
    except Exception as exc:                                       # noqa: BLE001
        # 「为什么没杀干净」要留下（Office/LO 残留难查）
        from . import errlog
        errlog.note_once("转换：结束外部组件进程树失败", exc)
    if killed:
        _warn(f"已连整棵进程树一起结束外部组件（PID {pid}）{what}")
        return
    try:
        if os.name == "nt":
            _terminate_pid(pid)
        else:
            os.kill(pid, 9)
        _warn(f"已结束外部组件进程（PID {pid}）{what}")
    except Exception as exc:
        _warn(f"结束外部组件进程失败（PID {pid}）：{exc}")


def _run_killable(cmd, timeout: float, what: str, text: bool = False,
                  creationflags: int = 0, stdin_devnull: bool = True):
    """跑一个外部命令；**超时就连整棵进程树一起收掉**，然后抛 TimeoutExpired。

    返回 (returncode, stdout, stderr)，和 `subprocess.run(capture_output=True)` 一致，
    调用方原本的 `proc.stdout / proc.stderr / proc.returncode` 都能照用。
    """
    kw = {"stdin": subprocess.DEVNULL} if stdin_devnull else {}
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=text, creationflags=creationflags, **kw)
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_process_tree(proc.pid, what=f"（{what} 超时 {timeout:.0f} 秒）")
        try:
            proc.communicate(timeout=10)          # 收尸，免得留僵尸句柄
        except Exception:
            pass
        raise
    return proc.returncode, out, err


def _kill_pid(pid: int, what: str = "") -> bool:
    """强杀卡死的 Office 进程（只杀我们自己拉起来的那些）。"""
    if not pid:
        return False
    try:
        import win32api
        import win32con
        import win32process
        h = win32api.OpenProcess(win32con.PROCESS_TERMINATE, False, pid)
        win32process.TerminateProcess(h, 1)
        win32api.CloseHandle(h)
        _warn(f"已强制结束卡死的 Office 进程（PID {pid}）{what}")
        return True
    except Exception as exc:
        _warn(f"结束卡死进程失败（PID {pid}）：{exc}")
        return False


def _close_stuck_dialogs(pid: int) -> int:
    """关掉属于这个 Office 进程的「打印机设置」模态对话框，返回关掉几个。

    实测（本机 TOSHIBA GDI 打印机）：Excel 导出 PDF 时会去问打印机驱动的纸张，
    驱动不响应就弹一个**模态**的「打印机设置」窗口（窗口类 `bosa_sdm_XL9`）。
    而我们把 `app.Visible = False`，主窗口连同这个对话框一起被藏起来 ——
    对话框永远没人点，`ExportAsFixedFormat` 就**永远不返回**，用户点「开始」
    直接卡死，日志里一个字都没有。
    这里主动给这些窗口发 WM_CLOSE，把它请走，Excel 就能继续干活。

    **只认打印机相关的对话框**：早先版本顺手把所有 `#32770` 都关了，结果把 Excel
    启动过程中的某个对话框也关掉，Excel 直接死掉、导出报「远程过程调用失败」。
    现在类名必须是 Office 的 `bosa_sdm*`，或者标题里带「打印机 / 纸张 / Printer」。
    """
    if not pid:
        return 0
    closed = 0
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        WM_CLOSE = 0x0010
        KEYWORDS = ("打印机", "纸张", "打印设置", "Printer", "Paper")

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def _cb(hwnd, _l):
            nonlocal closed
            try:
                wpid = wintypes.DWORD(0)
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(wpid))
                if int(wpid.value) != pid:
                    return True
                cls_buf = ctypes.create_unicode_buffer(256)
                user32.GetClassNameW(hwnd, cls_buf, 256)
                cls = cls_buf.value
                title_buf = ctypes.create_unicode_buffer(256)
                user32.GetWindowTextW(hwnd, title_buf, 256)
                title = title_buf.value
                is_office_dialog = cls.startswith("bosa_sdm")
                is_printer_dialog = any(k in title for k in KEYWORDS)
                if is_office_dialog or (cls == "#32770" and is_printer_dialog):
                    user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
                    closed += 1
                    _warn(f"关掉卡住的对话框：cls={cls} title={title!r}")
            except Exception:
                pass
            return True

        user32.EnumWindows(_cb, 0)
    except Exception:
        return closed
    return closed


def _pick_safe_printer() -> str:
    """挑一台「只写文件、不会去问硬件驱动」的虚拟打印机（挑不到返回空串）。"""
    try:
        import win32print
        names = [p[2] for p in win32print.EnumPrinters(
            win32print.PRINTER_ENUM_LOCAL | win32print.PRINTER_ENUM_CONNECTIONS)]
    except Exception:
        return ""
    for want in _COM_SAFE_PRINTERS:
        for n in names:
            if n.strip() == want:
                return n
    for n in names:
        low = n.lower()
        if ("pdf" in low or "xps" in low) and "virtual" in low:
            return n
    return ""


# ------------------------------------------------ 「打印机不可用」时的抢救（保 Excel 通道）
# 实测（TOSHIBA 网络打印机离线时）：
#   · Excel 的 ExportAsFixedFormat 直接失败：「当前打印机不可用，请选择其他打印机」；
#   · 想让 Excel 换一台打印机也不行：ActivePrinter 赋值被拒绝
#     （「不能设置类 Application 的 ActivePrinter 属性」——带不带 " on <端口>" 都一样）；
#   · 唯一管用的办法是临时把**系统默认打印机**换成只写文件的虚拟打印机，
#     之后 Excel 就肯导出了。
# 为什么值得这么做：Office 通道的排版比 LibreOffice 忠实（真机实测竖排合并单元格
# 的居中，Lo 偏 20.8pt 而 WPS/Excel 正常）。打印机离线只是**临时**状态，不该因此
# 把整批文件的排版降级。所以：换成虚拟打印机 → 重试导出 → 成功就本次任务一直用它，
# 任务结束（end_office_session）自动还原；失败则立刻还原。改动同时落一份标记文件，
# 万一进程崩了，下次启动也能补还原（restore_default_printer_if_left）。
_PRINTER_MARKER = DATA_DIR / "临时改动_默认打印机.json"
_PRINTER_LOCK = threading.Lock()
_PRINTER_STATE = {"old": "", "new": ""}
_WARNED_ONCE: set = set()


def _warn_once(key: str, msg: str) -> None:
    """同一件事在一个进程里只提示一次（批量 119 个文件别刷 119 行）。"""
    with _PRINTER_LOCK:
        if key in _WARNED_ONCE:
            return
        _WARNED_ONCE.add(key)
    _warn(msg)


def _write_printer_marker(old: str) -> None:
    """落一份「我临时改过默认打印机」的凭据（原子写）。

    2026-10-11 审计加固两点：
      · 原子写：原实现 `write_text` 直写，断电/强杀会留下 0 字节或半截文件，
        而读取一失败原实现就把凭据删掉、彻底放弃还原；
      · 调用时机：调用点已提到 `SetDefaultPrinter` **之前** —— 原来"改成功才写"，
        进程死在两者之间时完全没有凭据，默认打印机就永远留在虚拟打印机上了。
    """
    try:
        import json
        import os
        _PRINTER_MARKER.parent.mkdir(parents=True, exist_ok=True)
        tmp = _PRINTER_MARKER.parent / f"{_PRINTER_MARKER.name}.{os.getpid()}.tmp"
        tmp.write_text(json.dumps({"原默认打印机": old}, ensure_ascii=False),
                       encoding="utf-8")
        os.replace(str(tmp), str(_PRINTER_MARKER))
    except Exception:
        pass


def _read_printer_marker() -> tuple[str, bool]:
    """返回 (原默认打印机名, 凭据是否可读)。不可读时**不要**删凭据。"""
    try:
        import json
        data = json.loads(_PRINTER_MARKER.read_text(encoding="utf-8")) or {}
        return str(data.get("原默认打印机", "") or ""), True
    except Exception:
        return "", False


def _looks_virtual(name: str) -> bool:
    """猜这台是不是「只写文件」的虚拟打印机（凭据损坏时用来给用户提示）。"""
    low = (name or "").lower()
    return any(k in low for k in ("pdf", "xps", "onenote", "fax", "print to"))


def _clear_printer_marker() -> None:
    try:
        if _PRINTER_MARKER.exists():
            _PRINTER_MARKER.unlink()
    except Exception:
        pass


def switch_default_printer(safe: str) -> bool:
    """临时把系统默认打印机切成 safe；返回 True 表示**确认已生效**。"""
    if not safe:
        return False
    try:
        import win32print
    except Exception:
        return False
    with _PRINTER_LOCK:
        if _PRINTER_STATE["new"] == safe:
            return True
        try:
            old = win32print.GetDefaultPrinter()
        except Exception as exc:
            _warn(f"读不到默认打印机，没法临时切换：{exc}")
            return False
        if old.strip() == safe:
            _PRINTER_STATE.update({"old": old, "new": ""})     # 已经是它，不用还原
            return True
        # 先落凭据、再改（2026-10-11 审计）：万一进程死在这两步之间，
        # 下次启动靠这份凭据还能还原；反过来则毫无痕迹。
        _write_printer_marker(old)
        try:
            win32print.SetDefaultPrinter(safe)
        except Exception as exc:
            _warn(f"没能把默认打印机临时改成「{safe}」：{exc}")
            return False
        # SetDefaultPrinter 会「静默失败」：不抛异常、也没生效（本机沙箱实测）。
        # 不复查的话，我们会以为切换成功、其实 Excel 还是导不出来。
        try:
            now = win32print.GetDefaultPrinter()
        except Exception:
            now = ""
        if now.strip() != safe:
            _warn(f"临时改默认打印机没生效（现在仍是「{now}」）")
            _clear_printer_marker()        # 没改成就别留凭据，免得下次启动白折腾
            return False
        _PRINTER_STATE.update({"old": old, "new": safe})
        return True


def restore_default_printer() -> str:
    """把 switch_default_printer 改过的默认打印机还原（没改过就什么都不做）。"""
    with _PRINTER_LOCK:
        old, new = _PRINTER_STATE["old"], _PRINTER_STATE["new"]
        if not new:
            return ""
        _PRINTER_STATE.update({"old": "", "new": ""})
    try:
        import win32print
        # 顺序要紧（2026-10-11 审计）：SetDefaultPrinter 会**静默失败**
        # （不抛异常、也不生效，本机实测），所以必须"先核验、再删凭据"。
        # 原实现一调用就删凭据，还原失败后连"下次启动补还原"的机会都没了。
        win32print.SetDefaultPrinter(old)
        now = win32print.GetDefaultPrinter()
        if now.strip() != old.strip():
            _warn(f"默认打印机没能还原成「{old}」（现在「{now}」），"
                  f"请在「设置 → 蓝牙和其他设备 → 打印机」里改回来；"
                  f"下次启动程序会自动再试一次")
            return ""
        _clear_printer_marker()
        return old
    except Exception as exc:
        _warn(f"还原默认打印机失败：{exc}（下次启动程序会自动再试一次）")
        return ""


def restore_default_printer_if_left() -> str:
    """上次运行崩在「临时改默认打印机」中间的话，这里补还原。

    2026-10-11 审计改掉三个坑：
      · 凭据读不出来（断电留下的 0 字节/半截文件）时，原实现**删掉凭据并放弃**，
        默认打印机就永久留在虚拟打印机上、连一句提示都没有。现在改成：先看当前
        默认打印机像不像"只写文件"的虚拟打印机 —— 像就**保留凭据**并明确提示用户
        手动改回（下次启动还会再提醒），不像就当作没事、清掉凭据；
      · 还原失败原来也把凭据删了 → 现在只在**核验成功**后才删；
      · 本函数原先只在 `begin_office_session` 里被调用（要用户点「开始任务」才走到），
        现在 `main.py` 启动早期也会调（见其中「补还原默认打印机」一段）。
    """
    try:
        if not _PRINTER_MARKER.exists():
            return ""
    except Exception:
        return ""
    old, readable = _read_printer_marker()
    if not readable:
        try:
            import win32print
            now = win32print.GetDefaultPrinter()
        except Exception:
            return ""
        if _looks_virtual(now):
            _warn_once("printer_marker_broken",
                       f"上次任务中途结束，默认打印机可能还停在「{now}」上。"
                       f"请在「设置 → 蓝牙和其他设备 → 打印机」里改成你常用的那台。")
            return ""                      # 保留凭据：下次启动再提醒一次
        _clear_printer_marker()            # 看着不像虚拟打印机，当作没事
        return ""
    if not old:
        _clear_printer_marker()
        return ""
    try:
        import win32print
        if win32print.GetDefaultPrinter().strip() == old.strip():
            _clear_printer_marker()
            return ""
        win32print.SetDefaultPrinter(old)
        if win32print.GetDefaultPrinter().strip() != old.strip():
            _warn_once("printer_restore_left_failed",
                       f"想还原默认打印机成「{old}」但没生效，下次启动会再试一次")
            return ""                      # 凭据保留
        _clear_printer_marker()
        _warn(f"上次任务中途结束，已把默认打印机还原成「{old}」")
        return old
    except Exception as exc:
        _warn(f"补还原默认打印机失败：{exc}（凭据保留，下次启动会再试）")
        return ""


def _retry_with_safe_printer(prog: str, export_fn):
    """换一台「只写文件」的虚拟打印机，把这次导出重试一遍。

    成功返回结果；失败返回 None（系统默认打印机已还原）。
    两条路都试：① 临时改**系统默认打印机**（实测唯一管用的）；② 顺手设一下
    Application.ActivePrinter（有些 Office 版本吃这一套，不生效也不报错）。
    """
    import win32com.client as win32
    safe = _pick_safe_printer()
    if not safe:
        return None
    switched = switch_default_printer(safe)
    _warn(f"改指虚拟打印机「{safe}」重试一次（排版按它的纸张计算）"
          + ("，并已临时把默认打印机切成它（任务结束自动还原）" if switched else ""))
    app2 = None
    pid2 = 0
    try:
        app2 = win32.DispatchEx(prog)
        try:
            app2.Visible = False
            _harden_com_app(app2, prog)          # 静默转换，同 _try_com 里的说明
            try:
                app2.PrintCommunication = False
            except Exception:
                pass
            app2.ActivePrinter = safe
        except Exception:
            pass
        pid2 = _com_app_pid(app2)
        try:
            ok2, result2 = _run_with_watchdog(lambda a: export_fn(a),
                                              _COM_EXPORT_TIMEOUT, prog, pid2,
                                              app=app2,
                                              stream=_marshal_app(app2, prog))
        except Exception as exc:
            _warn(f"改指虚拟打印机后仍然失败：{exc}")
            ok2, result2 = False, None
        if ok2:
            _warn(f"{prog} 改指虚拟打印机后转换成功"
                  + ("（本次任务剩下的文件继续走 Office，排版更忠实）" if switched else ""))
            _quit_app_safely(app2, pid2)
            return result2
    except Exception as exc:
        _warn(f"改指虚拟打印机重试没起来：{exc}")
    _kill_pid(pid2, "（改指虚拟打印机后仍卡死）")
    if switched:
        restore_default_printer()
    return None


def _com_blacklisted(prog: str) -> bool:
    with _COM_BLACKLIST_LOCK:
        return prog in _COM_BLACKLIST


# 「当前打印机不可用」这类错误属于**整机状态**，跟具体哪个文件没关系。
# 本机实测（TOSHIBA 网络打印机离线时）：Excel 每次导出都失败，而失败后进程会被
# 丢掉，于是**每个文件**都要重付一次 Excel 冷启动（实测 63 秒）再退回 LibreOffice
# ——150 份文件就是两个多小时白等。撞上第一次就记下，本次运行剩下的文件直接用
# 后备引擎（LibreOffice 一样按工作表 XML 里的 fitToPage 排版，成品不受影响）。
_PRINTER_LEVEL_HINTS = ("当前打印机不可用", "打印机不可用", "找不到打印机",
                        "printer is not available", "no printers are installed",
                        "there is no printer", "打印机设置")


def _printer_level_failure(exc: BaseException) -> bool:
    """这个失败是不是"整机没打印机/打印机不可用"，而不是这个文件的问题？"""
    text = str(exc).lower()
    return any(h.lower() in text for h in _PRINTER_LEVEL_HINTS)


# pywin32 拿不到接口成员时会抛 AttributeError，**消息本身就是 COM 成员路径**，
# 形如 "Excel.Application.Workbooks"（实测：Excel 进程起来就废时就是这个）。
# 这里刻意只认这种"纯点号路径"的形态：我们自己代码里的 AttributeError
# （例如 "'NoneType' object has no attribute 'x'"）不该被算成 Office 通道死掉，
# 否则一个代码 bug 会静默把所有文件降级到后备引擎。
_COM_MEMBER_PATH = re.compile(r"^[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+$")


def _com_channel_failure(exc: BaseException) -> bool:
    """这次失败是"整条 Office 通道不可用"，而不是"这个文件有问题"吗？

    实测的两种形态：
      · 整机没有可用打印机（"当前打印机不可用，请选择其他打印机"）；
      · Office 进程起来就废（`AttributeError: Excel.Application.Workbooks`、
        `远程过程调用失败`、类没注册）。
    这两种情况下**每个文件**重试一遍只会白等一次 Office 冷启动（本机实测
    63 秒/文件，150 份就是两个多小时），所以记下来让本次运行剩下的文件直接
    走后备引擎。

    但有**一种错绝不能算进来**：RPC_E_WRONG_THREAD（-2147417842，"应用程序调用
    一个已为另一线程整理的接口"）。那是我们自己的线程用法错了，跟用户机器无关；
    要是按"通道死"处理，就会把一个代码缺陷放大成"整批文件全部退化"（2026-10-10
    就是这样：每个文件都在这一步失败 → 通道被拉黑 → 全批走 LibreOffice）。
    现在这条错误只让**当前这个文件**失败，其余文件照旧。
    """
    if _printer_level_failure(exc):
        return True
    if _com_wrong_thread(exc):
        return False
    text = str(exc).strip()
    if isinstance(exc, AttributeError) and _COM_MEMBER_PATH.match(text):
        return True
    low = text.lower()
    return ("远程过程调用失败" in text or "class not registered" in low
            or "无效的类字符串" in text or "rpc" in low and "failed" in low)


def _com_wrong_thread(exc: BaseException) -> bool:
    """是不是"跨线程用了别的公寓的接口"（RPC_E_WRONG_THREAD）？"""
    if getattr(exc, "args", None) and exc.args and exc.args[0] == -2147417842:
        return True
    t = str(exc)
    return "已为另一线程整理" in t or "marshalled for a different thread" in t.lower()


def _blacklist_com(prog: str, why: str) -> None:
    with _COM_BLACKLIST_LOCK:
        first = prog not in _COM_BLACKLIST
        _COM_BLACKLIST.add(prog)
    if first:
        _warn(f"{prog} 这次没成（{why}），本次运行后续文件不再走它，"
              f"直接用 LibreOffice 等后备引擎")


def _marshal_app(app, what: str = ""):
    """把接口编组进一个流，好让**别的线程**合法地使用它（COM 的规定）。

    为什么必须这么做（2026-10-10 实测，本机 pywin32 + Excel）：
        在本线程里创建的对象，直接拿到新线程去调，**立刻**报
        `com_error(-2147417842, '应用程序调用一个已为另一线程整理的接口。')`
        —— 也就是 RPC_E_WRONG_THREAD。而本产品的 `_run_with_watchdog()` 正是
        把 `export_fn(app)` 放到新线程里跑的（为了能超时），于是**每一个** Office
        文件都在这一步失败，失败又被判成"整机级/通道级"故障 → 整条 Office 通道
        被拉黑 → 本次任务剩下的文件全部退到 LibreOffice（慢好几倍，而且本项目
        自己就注明过 LibreOffice 排版有差异）。
    正确做法就是编组：创建线程编组 → 执行线程换成属于自己公寓的接口。
    实测这样以后新线程里 `Name`/`DisplayAlerts` 都能正常读写，也没有残留进程。
    流是一次性的（换过一次就作废），所以每次调用都新建一个；返回 None 表示
    这环境不支持编组，调用方就按老样子直接用原对象（有些环境能侥幸跑通）。
    """
    if app is None:
        return None
    try:
        import pythoncom
    except Exception:
        return None
    try:
        return pythoncom.CoMarshalInterThreadInterfaceInStream(
            pythoncom.IID_IDispatch, app)
    except Exception as exc:
        _warn(f"COM 接口编组失败（{what or 'Office'} 这回按老办法直接调）：{exc}")
        return None


def _unmarshal_app(stream):
    """在**执行线程**里把编组流换成一个属于本线程公寓的接口（没有就返回 None）。"""
    if stream is None:
        return None
    try:
        import pythoncom
        import win32com.client as win32
    except Exception:
        return None
    try:
        pythoncom.CoInitialize()
    except Exception:
        pass
    try:
        raw = pythoncom.CoGetInterfaceAndReleaseStream(stream, pythoncom.IID_IDispatch)
        # 必须再用 win32com 包一层才是可取属性的 Dispatch；
        # 直接拿 PyIDispatch 读属性会报 AttributeError（实测踩过）。
        return win32.Dispatch(raw)
    except Exception:
        return None


def _run_with_watchdog(fn, timeout: float, what: str, pid: int = 0,
                       app=None, stream=None):
    """执行 fn(接口)，最长等 timeout 秒；返回 (ok, result)，超时返回 (False, None)。

    期间开一个看门狗：每 2 秒扫一遍这个 Office 进程的窗口，把弹出来的模态对话框
    关掉（见 `_close_stuck_dialogs` 的说明），能救回来的就救回来。

    为什么必须放到**独立线程**里：COM 调用被模态框挡住时，同线程 wait 会永远
    不返回 —— 那样连"超时"都判断不了，用户的「开始任务」就成了永久卡死。
    独立线程带来一个新问题：跨公寓不能直接用外面的对象，所以 fn 拿到的接口是
    **本线程编组出来的**那个（见 `_marshal_app`）；`stream=None` 时才退回原对象。
    """
    box: dict = {}

    def runner():
        target = app
        if stream is not None:
            target = _unmarshal_app(stream) or app
        try:
            box["r"] = fn(target)
        except BaseException as exc:        # noqa: BLE001 —— 原样抛回主线程
            box["e"] = exc

    th = threading.Thread(target=runner, daemon=True, name="com-export")
    th.start()
    deadline = time.time() + timeout
    warned = False
    while th.is_alive() and time.time() < deadline:
        if pid:
            n = _close_stuck_dialogs(pid)
            if n and not warned:
                warned = True
                _warn(f"{what} 转换时弹出「打印机设置」对话框，已自动关掉"
                      f"（{n} 个）并继续转换")
        th.join(2.0)
    if th.is_alive():
        return False, None
    if "e" in box:
        raise box["e"]
    return True, box.get("r")


def _quit_app_safely(app, pid: int = 0, timeout: float = 15.0) -> bool:
    """退掉一个 Office 进程；被模态框挡住就按 PID 直接杀。

    实测：Excel 卡在隐藏的「打印机设置」框里时，`Quit()` 同样不会返回 ——
    光把它留在那儿，批量转换就会一个文件攒一个隐藏 Excel（内存白涨）。
    这里给退出也套一层看门狗，超时就结束进程（反正是我们自己拉起来的）。
    返回 True 表示进程已确认退出（或已被结束）。
    """
    if app is None:
        return True
    if not pid:
        pid = _com_app_pid(app)
    ok = False
    try:
        # Quit 同样要在**能合法使用这个接口**的线程里调：先编组，再交给看门狗线程。
        ok, _ = _run_with_watchdog(lambda a: a.Quit(), timeout, "退出 Office", pid,
                                   app=app, stream=_marshal_app(app, "退出 Office"))
    except Exception:
        ok = False
    if not ok:
        _kill_pid(pid, "（退出被对话框挡住，直接结束）")
        return True
    return True


def _try_com(prog_ids: list[str], export_fn) -> str:
    """依次尝试 COM ProgID，调用 export_fn(app) 导出 PDF。

    在 office_session() 会话里会复用同一个 Office 进程（见 office_session 说明）。
    """
    import pythoncom
    import win32com.client as win32

    reuse = _session_on()
    last_err = None
    for prog in _usable_progids(prog_ids):
        if _com_blacklisted(prog):
            last_err = ConvertError(f"{prog} 本次运行已因卡死被跳过")
            continue
        app = rec = None
        created_here = False
        tried_safe_printer = False
        if reuse:
            app, rec = _cached_app(prog)
        if app is None:
            try:
                pythoncom.CoInitialize()
            except Exception:
                pass
            try:
                app = win32.DispatchEx(prog)
            except Exception as exc:
                last_err = exc
                continue
            try:
                app.Visible = False
                # 静默转换：把"会弹框/会抢焦点"的开关一次性关掉（见 _harden_com_app）。
                # 以前这里只设四五个属性，宏提示、链接询问、文档恢复窗格都还开着。
                _harden_com_app(app, prog)
                created_here = True
            except Exception as exc:
                # 进程已经拉起来了，属性设置失败也必须先 Quit 再换下一个 ProgID：
                # 以前这里直接 continue，created_here 还是 False，于是这个进程
                # 永远不会被关掉 —— 批量任务会攒下一堆隐藏的 Word/Excel。
                last_err = exc
                _quit_app_safely(app)
                continue
        pid = _com_app_pid(app)
        timed_out = False
        err = None
        channel_dead = False
        try:
            # 关键：编组以后再交给看门狗线程（跨公寓直接用同一个指针会立刻报
            # RPC_E_WRONG_THREAD，见 _marshal_app 里那段实测说明）。
            ok, result = _run_with_watchdog(lambda a: export_fn(a),
                                            _COM_EXPORT_TIMEOUT, prog, pid,
                                            app=app,
                                            stream=_marshal_app(app, prog))
        except Exception as exc:
            # 这一轮自己的错误要单独记：`last_err` 是给最后那句报错用的，
            # 跨轮残留会让「超时」被误判成普通失败 —— 那样就会去对一个已经
            # 卡死的进程调 Quit()，同样会永久阻塞。
            ok, result, err = False, None, exc
            channel_dead = _com_channel_failure(exc)
        if not ok and err is None:
            # 超时：Office 卡在模态框里出不来了（实测常见于 Excel 的
            # Workbooks.Open / ExportAsFixedFormat 去问打印机驱动）。
            timed_out = True
            err = ConvertError(
                f"{prog} 转换超时（超过 {int(_COM_EXPORT_TIMEOUT)} 秒没有返回）："
                f"多半是它弹了个隐藏的打印机设置对话框。")
        if timed_out:
            # 先把这个卡死的进程结束掉（留着也没用，还会一直涨内存）
            _kill_pid(pid, f"（{prog}）")
        # 「物理打印机不可用 / 卡死」都值得换一台虚拟打印机抢救一次：救回来就留在
        # Office 通道里（排版比 LibreOffice 忠实：真机实测竖排合并单元格的居中，
        # LibreOffice 偏 20.8pt），而不是直接拉黑退到后备引擎。只有这类失败才值得
        # 多花一次冷启动；「Office 进程起来就废」那种直接跳过。
        if not ok and (timed_out or (err is not None and _printer_level_failure(err))):
            if not tried_safe_printer:
                tried_safe_printer = True
                result2 = _retry_with_safe_printer(prog, export_fn)
                if result2 is not None:
                    return result2
        if not ok:
            if timed_out:
                err = ConvertError(
                    f"{prog} 卡死（转换超时 {int(_COM_EXPORT_TIMEOUT)} 秒）："
                    f"Office 弹出了隐藏的「打印机设置」对话框，已结束卡死的进程。")
                _blacklist_com(prog, "转换超时")
            elif channel_dead:
                # 整机没打印机 / Office 进程起来就废：都不是这个文件的问题，
                # 后面每个文件都重来一遍只会白等一次 Office 冷启动（63 秒/文件）。
                _blacklist_com(prog, "当前打印机不可用" if _printer_level_failure(err)
                               else "Office 通道不可用（进程起来就废）")
            last_err = err
            # 这个进程可能已经卡住了，丢掉重来（下一个 ProgID 会重新起）
            if not created_here:
                _quit_app((prog, threading.get_ident()))
            elif not timed_out:
                _quit_app_safely(app, pid)
            continue
        if reuse:
            if created_here:
                with _CACHE_LOCK:
                    _COM_CACHE[(prog, threading.get_ident())] = {
                        "app": app, "files": 1, "idle": time.time()}
            else:
                with _CACHE_LOCK:
                    rec["files"] += 1
                    rec["idle"] = time.time()
        elif created_here:
            # 单转一个文件的情况：用完就退，退不掉就杀（别留隐藏 Excel）
            _quit_app_safely(app, pid)
        return result
    raise ConvertError(f"未能通过 Office/WPS 转换：{last_err}")


_CFB_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"        # OLE2 复合文档头
_OOXML_OFFICE_EXTS = (".docx", ".docm", ".dotx", ".dotm", ".xlsx", ".xlsm",
                      ".xltx", ".xltm", ".pptx", ".pptm", ".potx", ".potm")
# 加密的 OOXML 不是 zip，而是 CFB 里塞一个 EncryptedPackage 流（名字是 UTF-16LE）
_ENC_HINTS = tuple(h.encode("utf-16-le")
                   for h in ("EncryptedPackage", "EncryptionInfo"))


def office_encrypted(path: str) -> str:
    """这个 Office 文件带不带**打开密码**？返回原因（空串 = 没带）。

    为什么必须提前认出来（2026-10-10 静默转换专项）：带密码的文件交给 Office
    自动化，它会弹一个**隐藏的模态密码框**等输入。我们这边表现为"这个文件卡住"，
    120 秒后才超时、杀掉进程；更糟的是这一刀会把整条 Office 通道**拉黑**
    （本次任务剩下的每个文件都跟着退到 LibreOffice，排版还会变）。
    一个加密文件拖垮一整批，代价太大 —— 花几毫秒认出来，直接给出可操作的话。
    """
    try:
        with open(path, "rb") as f:
            head = f.read(8)
            if head.startswith(b"PK\x03\x04") or head.startswith(b"PK\x05\x06"):
                return ""                      # 正常 OOXML：zip 包，一定没加密
            if head != _CFB_MAGIC:
                return ""                      # 认不出来就别拦（让 Office 自己判断）
            ext = os.path.splitext(path)[1].lower()
            if ext in _OOXML_OFFICE_EXTS:
                # OOXML 本该是 zip，却是 OLE2 复合文档 —— 只有"加密"这一种可能
                return "带打开密码（Office 加密文档）"
            f.seek(0)
            blob = f.read(512 * 1024)
        if any(h in blob for h in _ENC_HINTS):
            return "带打开密码（Office 加密文档）"
    except Exception:
        return ""
    return ""


def _open_hidden(app, kind: str, path: str):
    """尽量"静默地"打开文档：参数不被这家组件支持时，退回原来的最简调用。

    每个参数都对应一个真实的弹窗（见 office_encrypted / _harden_com_app 的说明）：
      · NoEncodingDialog   —— 文件其实是纯文本时 Word 会弹"文件转换/编码"框；
      · ConfirmConversions —— 格式不符时问"是否转换"；
      · UpdateLinks=0      —— 工作簿带外部链接时问"是否更新"；
      · AddToRecentFiles   —— 别把用户最近文档列表刷满（也算一种"静默"）。
    兼容性优先：万一某个参数名让 Dispatch 报错，立刻用老写法重来一次，
    绝不因为"想更安静"而让本来能转的文件转不了。
    """
    if path_too_long(path):
        # 2026-10-11 审计（A8）：Office 的 COM 接口同样吃不下超长路径，
        # 报错是英文的 "The filename or path is too long"，用户想不到是名字问题。
        # 提前拦住，并直接给出"怎么办"。
        raise ConvertError(
            "这个文件的完整路径太长（超过 Windows 的 259 字符上限），Office 打不开它：\n"
            f"  {os.path.abspath(path)}\n"
            f"（路径长度 {len(os.path.abspath(path))}）\n"
            "建议：把文件复制到更靠前的目录（例如 D:\\打印\\）再处理，"
            "或者把最外层文件夹的名字改短一点。")
    if kind == "word":
        try:
            return app.Documents.Open(os.path.abspath(path), ReadOnly=True,
                                      AddToRecentFiles=False,
                                      ConfirmConversions=False,
                                      NoEncodingDialog=True, Visible=False)
        except Exception:
            return app.Documents.Open(os.path.abspath(path), ReadOnly=True)
    if kind == "excel":
        try:
            return app.Workbooks.Open(os.path.abspath(path), ReadOnly=True,
                                      UpdateLinks=0, Notify=False,
                                      AddToRecentFiles=False,
                                      IgnoreReadOnlyRecommended=True)
        except Exception:
            return app.Workbooks.Open(os.path.abspath(path), ReadOnly=True)
    try:
        return app.Presentations.Open(os.path.abspath(path), ReadOnly=True,
                                      Untitled=False, WithWindow=False)
    except Exception:
        return app.Presentations.Open(os.path.abspath(path), WithWindow=False)


def from_word(src: str) -> str:
    out = _tmp_pdf(src)
    why = office_encrypted(src)
    if why:
        raise ConvertError(
            f"「{Path(src).name}」{why}，程序没法自动打印它。\n"
            f"请先用 Office 打开、输入密码，另存为一份**不加密**的副本再添加。")

    def export(app):
        doc = _open_hidden(app, "word", src)
        try:
            # 0 = wdFormatPDF / ppFixedFormatTypePDF
            doc.ExportAsFixedFormat(out, 17)
        except Exception:
            try:
                doc.SaveAs(out, FileFormat=17)
            except Exception as exc:
                raise ConvertError(f"Word 导出 PDF 失败：{exc}")
        finally:
            try:
                doc.Close(False)
            except Exception:
                pass
        return out

    try:
        return _try_com(WORD_PROGIDS, export)
    except ConvertError as com_err:
        return _office_fallback(src, out, com_err)


# ------------------------------------------------------------------ Excel 缩放
# 「缩放到一页 / 一页宽」在 OOXML 里就是两个开关，写在工作表 XML 上：
#   <sheetPr><pageSetUpPr fitToPage="1"/></sheetPr>
#   <pageSetup ... fitToWidth="1" fitToHeight="1"/>     ← 一页宽则 fitToHeight="0"
# 直接改 XML（改的是**中间副本**，不动用户原文件）比让 Excel 去写 PageSetup
# 可靠得多，原因有二（都是实测踩出来的）：
#   1. `ws.PageSetup.Zoom = False` 这类写入会让 Excel 去问物理打印机驱动要纸张
#      参数，本机 TOSHIBA GDI 驱动必弹一个隐藏的模态「打印机设置」框，把转换
#      卡到 _COM_EXPORT_TIMEOUT（120 秒）超时（2026-10-10 复现）；
#   2. 超时后程序会改指虚拟打印机重试、再不行退回 LibreOffice —— 而 LibreOffice
#      读的是**没改过**的原文件，于是用户勾的「缩放到一页」静默失效：
#      119 份施工日志（每份都比 A4 高 5.8%）就这么每份多打一张纸。
# 改 XML 是离线操作，毫秒级、不可能卡死，而且**每一条转换通道都吃得到**
# （Excel、WPS、LibreOffice 都按工作表 XML 里的 fitToPage 排版）。
_OOXML_EXTS = (".xlsx", ".xlsm", ".xltx", ".xltm")
# 缩放方式 -> (fitToWidth, fitToHeight)
_FIT_ATTRS = {"缩放到一页": ("1", "1"), "缩放到一页宽": ("1", "0")}


def _ooxml_sheet_parts(zf, first_only: bool) -> list[str]:
    """按工作簿里的真实顺序，返回要改写的工作表 XML 名（在 zip 里的路径）。"""
    order: list[str] = []
    try:
        wb_xml = zf.read("xl/workbook.xml").decode("utf-8", "ignore")
        rels_xml = zf.read("xl/_rels/workbook.xml.rels").decode("utf-8", "ignore")
        rid2target: dict[str, str] = {}
        for tag in re.findall(r"<Relationship\b[^>]*?/>", rels_xml):
            rid = re.search(r'Id="([^"]+)"', tag)
            tgt = re.search(r'Target="([^"]+)"', tag)
            if rid and tgt:
                rid2target[rid.group(1)] = tgt.group(1)
        names = set(zf.namelist())
        for rid in re.findall(r'<sheet\b[^>]*?r:id="([^"]+)"', wb_xml):
            target = rid2target.get(rid, "")
            if not target:
                continue
            # rels 里的 Target 是相对 xl/ 的路径（如 worksheets/sheet1.xml）。
            # 这里**不能用 Path()**：Windows 上 str(Path("a/b.xml")) 会变成
            # "a\b.xml"，跟 zip 里的名字对不上，顺序映射就整个失效了
            # （只是被下面的兜底掩盖着，看不出错）。
            target = target.replace("\\", "/").lstrip("/")
            if not target.startswith("xl/"):
                target = "xl/" + target
            if target in names and target not in order:
                order.append(target)
    except Exception:
        order = []
    if not order:      # 认不出顺序就退回按文件名排（sheet1.xml 通常就是第一张）
        order = sorted(n for n in zf.namelist()
                       if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n))
    return order[:1] if first_only else order


def _patch_sheet_xml(xml: str, fit_w: str, fit_h: str) -> str:
    """给一张工作表的 XML 打开「调整为 N 页」，其余一个字都不动。"""
    # ① <sheetPr><pageSetUpPr fitToPage="1"/></sheetPr>
    m = re.search(r"<sheetPr\b[^>]*?/>", xml)          # 自闭合
    if m:
        xml = (xml[:m.start()] + m.group(0)[:-2]
               + '><pageSetUpPr fitToPage="1"/></sheetPr>' + xml[m.end():])
    else:
        m = re.search(r"<sheetPr\b[^>]*?>", xml)
        if m:
            end = xml.find("</sheetPr>", m.end())
            if end != -1:
                inner = xml[m.end():end]
                if "<pageSetUpPr" in inner:
                    # pageSetUpPr 在 CT_SheetPr 里必须是最后一个子元素，
                    # 所以就地替换属性最安全，不动位置。
                    inner2 = re.sub(r"<pageSetUpPr\b[^>]*?/>",
                                    '<pageSetUpPr fitToPage="1"/>', inner, count=1)
                    if inner2 == inner:      # 不是自闭合形态，逐个属性改
                        inner2 = re.sub(r'(\bfitToPage=")[^"]*"', r'\g<1>1"', inner, count=1)
                        if inner2 == inner:
                            inner2 = inner.replace("<pageSetUpPr",
                                                   '<pageSetUpPr fitToPage="1"', 1)
                    xml = xml[:m.end()] + inner2 + xml[end:]
                else:
                    # 追加到 sheetPr 末尾（tabColor/outlinePr 之后，符合 schema 顺序）
                    xml = xml[:end] + '<pageSetUpPr fitToPage="1"/>' + xml[end:]
        else:
            # sheetPr 必须是 <worksheet> 的第一个子元素
            m = re.search(r"<worksheet\b[^>]*?>", xml)
            if m:
                xml = (xml[:m.end()] + '<sheetPr><pageSetUpPr fitToPage="1"/></sheetPr>'
                       + xml[m.end():])
    # ② <pageSetup> 上写 fitToWidth/fitToHeight，并去掉互斥的 scale
    m = re.search(r"<pageSetup\b[^>]*?/>", xml)
    if m:
        tag = re.sub(r'\s(?:fitToWidth|fitToHeight|scale)="[^"]*"', "", m.group(0))
        tag = f'{tag[:-2]} fitToWidth="{fit_w}" fitToHeight="{fit_h}"/>'
        xml = xml[:m.start()] + tag + xml[m.end():]
    else:
        new = f'<pageSetup fitToWidth="{fit_w}" fitToHeight="{fit_h}"/>'
        # pageSetup 在 schema 里紧跟 pageMargins、位于 headerFooter 之前
        m = re.search(r"<pageMargins\b[^>]*?/>", xml)
        if m:
            xml = xml[:m.end()] + new + xml[m.end():]
        else:
            m = re.search(r"<headerFooter\b", xml) or re.search(r"</worksheet>", xml)
            if m:
                xml = xml[:m.start()] + new + xml[m.start():]
    return xml


def patch_ooxml_fit(src: str, fit: str, first_only: bool = False) -> str:
    """复制一份工作簿，打开「调整为 1 页 / 1 页宽」；返回副本路径（在中间目录）。

    只改页面设置，其它部件（样式、图片、共享字符串…）按字节原样搬过去，
    所以成品的排版和原文件一模一样，只是分页时多缩放了一点点。
    """
    import zipfile
    fit_w, fit_h = _FIT_ATTRS[fit]
    stem = safe_filename(Path(src).stem)[:60]
    SCRATCH_DIR.mkdir(parents=True, exist_ok=True)
    dst = str(SCRATCH_DIR / f"{stem}_fit_{uuid.uuid4().hex[:8]}.xlsx")
    try:
        with zipfile.ZipFile(src) as zin:
            parts = _ooxml_sheet_parts(zin, first_only)
            if not parts:
                raise ConvertError("这个工作簿里找不到工作表，无法应用「缩放到一页」")
            with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
                for item in zin.infolist():
                    data = zin.read(item.filename)
                    if item.filename in parts:
                        data = _patch_sheet_xml(
                            data.decode("utf-8", "ignore"), fit_w, fit_h).encode("utf-8")
                    zout.writestr(item, data)
    except Exception:
        _quiet_remove(dst)
        raise
    return dst


# ------------------------------------------------- LibreOffice 的竖排文字兼容修复
# 真机取证（施工日志 A7:C21「生产情况」、A22:C33「技术质量安全工作记录」，
# 对齐是 horizontal=center + vertical=center + textRotation=255 即竖排）：
#   · LibreOffice 出图：竖排文字中心 x=76.7，合并区 A:C 中心 x=97.5 → **偏左 20.8pt**
#     （文字紧贴左边框，用户看到的就是「本来是居中的，打印出来靠边了」）；
#   · WPS（与 Excel 同类渲染）出图：中心 101.3 vs 100.0 → 居中正确。
# 最小复现（同一版面去掉一个属性后重跑 LibreOffice）定位到原因：
#   wrap_text=True + textRotation=255 + 合并  → 偏差 −20.4pt（只按第一列宽度居中）
#   wrap_text=False                         → 偏差 −1.0pt（正确居中）
# 「自动换行」对竖排文字本来就是空操作（每个字已经各占一行），所以对**给 LibreOffice
# 的那份副本**去掉它：不改用户原文件，也不影响 Excel 通道（Excel 那份根本不经过这里）。
_LO_TEXT_EXTS = (".xlsx", ".xlsm", ".xltx", ".xltm")


def _strip_wrap_on_stacked_text(styles_xml: str) -> tuple[str, int]:
    """把 styles.xml 里 textRotation="255"（竖排）的 alignment 上的 wrapText 去掉。

    返回 (新 XML, 改了几处)。只动这两者同时出现的 alignment 记录；Excel 写出来的
    样式是共享的，所以同一份样式被多个单元格用也没关系（它们的文字都是竖排）。
    """
    changed = 0

    def fix(m: re.Match) -> str:
        nonlocal changed
        tag = m.group(0)
        if 'textRotation="255"' not in tag:
            return tag
        new = re.sub(r'\swrapText="(?:1|true|on)"', "", tag)
        if new != tag:
            changed += 1
        return new

    return re.sub(r"<alignment\b[^>]*?/?>", fix, styles_xml), changed


def fix_stacked_text_for_lo(src: str, dst: str) -> bool:
    """造一份「LibreOffice 友好」的副本，专治竖排合并单元格贴边。

    只改 xl/styles.xml 里的 wrapText，其它部件按字节原样搬。返回 True 表示确实
    改到了东西（没改到就不必用这份副本）。
    """
    import zipfile
    changed = 0
    with zipfile.ZipFile(src) as zin:
        names = set(zin.namelist())
        if "xl/styles.xml" not in names:
            return False
        with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                data = zin.read(item.filename)
                if item.filename == "xl/styles.xml":
                    fixed, changed = _strip_wrap_on_stacked_text(
                        data.decode("utf-8", "ignore"))
                    data = fixed.encode("utf-8")
                zout.writestr(item, data)
    if not changed:
        _quiet_remove(dst)
        return False
    return True


def from_excel(src: str, settings=None) -> str:
    """Excel → PDF。

    默认「原样」：完全沿用工作簿里已经设好的打印区域、页边距、纸张、方向、
    缩放比例、页眉页脚、标题行重复等设置，程序不做任何改动。
    只有用户明确要求「缩放到一页宽 / 一页」时才去改页面设置 —— 而且是**离线改
    XML**（见 patch_ooxml_fit 的说明），不走会卡死的 Excel PageSetup。
    """
    out = _tmp_pdf(src)
    why = office_encrypted(src)
    if why:
        raise ConvertError(
            f"「{Path(src).name}」{why}，程序没法自动打印它。\n"
            f"请先用 Excel 打开、输入密码，另存为一份**不加密**的副本再添加。")
    fit = "原样（保留原设置）"
    scope = "全部工作表"
    if settings is not None:
        fit = str(settings.get("Excel缩放方式", fit) or fit)
        scope = str(settings.get("Excel导出范围", scope) or scope)
    first_only = scope == "仅第一张工作表"

    # 「缩放到一页 / 一页宽」：先离线改 XML 得到一份中间副本，再用它去转换。
    # 改不动（比如 .xls 二进制格式）就退回老办法，由 Excel 自己改 PageSetup。
    work_src, patched = src, ""
    if fit != "原样（保留原设置）" and Path(src).suffix.lower() in _OOXML_EXTS:
        try:
            patched = patch_ooxml_fit(src, fit, first_only)
            work_src = patched
        except Exception as exc:
            _warn(f"「{fit}」的离线页面设置改写没成功（{exc}），改由 Excel 自己改")

    def export(app):
        wb = _open_hidden(app, "excel", work_src)
        try:
            if fit != "原样（保留原设置）" and not patched:
                # 老路径（.xls 这类改不了 XML 的格式）。只有在用户主动指定时才改
                # 缩放；Zoom=False 是 FitToPages 生效的前提。
                for i in range(1, wb.Worksheets.Count + 1):
                    try:
                        ws = wb.Worksheets(i)
                        ws.PageSetup.Zoom = False
                        ws.PageSetup.FitToPagesWide = 1
                        ws.PageSetup.FitToPagesTall = 1 if fit == "缩放到一页" else False
                    except Exception:
                        pass
                # PrintCommunication=False 时这些改动只是进缓存、不一定下发，
                # 导出前恢复通信才会真正生效（不恢复等于白改）。
                with contextlib.suppress(Exception):
                    app.PrintCommunication = True
            only = first_only and wb.Worksheets.Count > 1
            try:
                if only:
                    wb.Worksheets(1).Select()
                    wb.ActiveSheet.ExportAsFixedFormat(0, out)
                else:
                    wb.ExportAsFixedFormat(0, out)  # 0 = xlTypePDF
            except Exception:
                if only:
                    # 退一步也必须守住用户的选择：导出「第一张工作表」失败时
                    # 绝不能悄悄变成"全部工作表"（那样的成品页数完全不对）。
                    wb.Worksheets(1).ExportAsFixedFormat(0, out)
                else:
                    raise
        except Exception as exc:
            raise ConvertError(f"Excel 导出 PDF 失败：{exc}")
        finally:
            try:
                wb.Close(False)
            except Exception:
                pass
        return out

    try:
        return _try_com(EXCEL_PROGIDS, export)
    except ConvertError as com_err:
        # 后备通道必须也用那份改过页面设置的副本：LibreOffice 同样按工作表 XML
        # 里的 fitToPage 排版，换成原始文件就又变回「没缩放过」了。
        return _office_fallback(work_src, out, com_err)
    finally:
        _quiet_remove(patched)


def from_ppt(src: str) -> str:
    out = _tmp_pdf(src)
    why = office_encrypted(src)
    if why:
        raise ConvertError(
            f"「{Path(src).name}」{why}，程序没法自动打印它。\n"
            f"请先用 PowerPoint 打开、输入密码，另存为一份**不加密**的副本再添加。")

    def export(app):
        pres = _open_hidden(app, "ppt", src)
        try:
            pres.ExportAsFixedFormat(out, 2, PrintRange=None)  # 2 = ppFixedFormatTypePDF
        except Exception:
            try:
                pres.SaveAs(out, 32)
            except Exception as exc:
                raise ConvertError(f"演示文稿导出 PDF 失败：{exc}")
        finally:
            try:
                pres.Close()
            except Exception:
                pass
        return out

    try:
        return _try_com(PPT_PROGIDS, export)
    except ConvertError as com_err:
        return _office_fallback(src, out, com_err)


def _find_libreoffice() -> str | None:
    candidates = [
        r"C:\Program Files\LibreOffice\program\soffice.exe",
        r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
    ]
    for c in candidates:
        if os.path.exists(c):
            return c
    which = shutil.which("soffice")
    return which


_LO_PROFILE: str | None = None


def _lo_profile_uri() -> str:
    """给命令行调用的 LibreOffice 一个**私有配置目录**。

    不隔离的后果很隐蔽：LibreOffice 是单实例程序，用户自己开着一个 LibreOffice
    （或者上一次转换的进程还没退干净）时，命令行这次调用会直接把活儿转交给那个
    实例、然后立刻以 0 退出——文件压根没转出来，stderr 还是空的，
    只留下一句莫名其妙的「LibreOffice 转换失败：」。本机的 ODT 转换就是这么挂的。
    固定用同一个目录，第二次以后就不用再初始化配置了，也不会和用户的实例打架。
    """
    global _LO_PROFILE
    if _LO_PROFILE is None:
        d = Path(SCRATCH_DIR) / "libreoffice_profile"
        d.mkdir(parents=True, exist_ok=True)
        _LO_PROFILE = d.as_uri()
    return _LO_PROFILE


def _office_fallback(src: str, out: str, com_err: Exception) -> str:
    """COM 通道失败后改用 LibreOffice；两边都失败时把两边的原因都报出来。

    为什么不能只报 LibreOffice 那一句：COM 被拉黑（卡死超时）之后，如果本机又
    没装 LibreOffice，用户看到的是"未检测到 Microsoft Office / WPS / LibreOffice"，
    可他明明装着 Office —— 真正的原因是"Office 这次卡死、已被本次运行跳过"。
    把原因带上，用户才知道该怎么办（重启程序就能再试）。二轮审查 B8。
    """
    _mark_fallback()        # 这种降级产物不写转换缓存，理由见 _CONV_STATE 注释
    _warn_once(
        "lo-fidelity",
        "这次用的是后备引擎 LibreOffice（Office/WPS 通道没成）。它的排版和 Office "
        "会有差异：竖排/旋转文字、合并单元格对齐、个别字体与图表位置都可能不同。"
        "程序已经自动修掉「竖排合并单元格贴左边」这一类兼容问题；若还发现别的差异，"
        "请让 Office 能用（把一台可用打印机设为默认，或打开那台网络打印机）再重跑。")
    try:
        return _libreoffice(src, out)
    except ConvertError as lo_err:
        raise ConvertError(
            f"{lo_err}\n（另一条通道也没成功：{com_err}）\n"
            f"提示：Office/WPS 通道若是因为「卡死被跳过」，重启程序即可再次尝试。"
        ) from lo_err


def _libreoffice(src: str, out: str) -> str:
    soffice = _find_libreoffice()
    if not soffice:
        raise ConvertError("未检测到 Microsoft Office / WPS / LibreOffice，无法转换该 Office 文件")
    outdir = str(Path(out).parent)
    # 给 LibreOffice 单独造一份副本：去掉竖排文字上的「自动换行」，否则合并单元格里
    # 的竖排文字会贴左边框（取证见 _strip_wrap_on_stacked_text）。改不到就用原文件。
    real_src, lo_copy = src, ""
    if Path(src).suffix.lower() in _LO_TEXT_EXTS:
        cand = ""
        try:
            SCRATCH_DIR.mkdir(parents=True, exist_ok=True)
            cand = str(SCRATCH_DIR
                       / f"lo_{safe_filename(Path(src).stem)[:50]}_{uuid.uuid4().hex[:8]}.xlsx")
            if fix_stacked_text_for_lo(src, cand):
                real_src, lo_copy = cand, cand
            else:
                _quiet_remove(cand)
        except Exception as exc:
            _quiet_remove(cand)
            _warn(f"竖排文字兼容处理没做成（不影响转换）：{exc}")
    try:
        return _lo_convert_with_self_heal(soffice, real_src, out, outdir)
    finally:
        if lo_copy:
            _quiet_remove(lo_copy)


# 「转得出来内容、却存不下 PDF」这类失败（impl_store / input parameters）值得换
# 个环境重来一次；但如果重试也救不回来，就别对后面每个文件都再试一遍
# （每个文件多花一次 20 秒的 LibreOffice 启动，119 份就是 40 分钟）。
_LO_NO_RETRY = False
_STORE_FAIL_HINTS = ("impl_store", "please verify input parameters",
                     "user installation", "userinstallation")


def _lo_store_failure(text: str) -> bool:
    low = text.lower()
    return any(h in low for h in _STORE_FAIL_HINTS)


def _reset_lo_profile() -> bool:
    """把 LibreOffice 的私有配置目录整个换新（profile 坏掉是 LO 的常见故障）。"""
    global _LO_PROFILE
    try:
        d = Path(SCRATCH_DIR) / "libreoffice_profile"
        if d.exists():
            shutil.rmtree(str(d), ignore_errors=True)
        d.mkdir(parents=True, exist_ok=True)
        _LO_PROFILE = None
        return True
    except Exception as exc:
        _warn(f"重建 LibreOffice 配置目录失败：{exc}")
        return False


def _dump_lo_output(title: str, text: str) -> str:
    """把 LibreOffice 的完整输出落盘 —— 界面上那句只留头尾，原因常在中间被截掉。"""
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        p = LOG_DIR / "LibreOffice失败输出.txt"
        try:                                  # 只留最近 1MB，别让它无限长
            if p.exists() and p.stat().st_size > 1024 * 1024:
                p.replace(p.with_name("LibreOffice失败输出.1.txt"))
        except Exception:
            pass
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with open(p, "a", encoding="utf-8") as f:
            f.write(f"\n===== {stamp} {title} =====\n{text}\n")
        return str(p)
    except Exception:
        return ""


def _lo_convert_with_self_heal(soffice: str, src: str, out: str, outdir: str) -> str:
    """跑一次 LibreOffice；「只剩最后一步存不下去」时自动换个环境再试。

    换的两个东西，对应实测最容易出问题的两处：
      · 配置目录（profile）：删掉重建，LO 的 profile 一旦坏掉就总是存不出文件；
      · 输出目录：换到程序自己的 data\\temp（`%TEMP%` 被实时防护/同步软件占着、
        或指向不可写位置时，LO 写它自己的中间文件会失败，报的正是 impl_store）。
    """
    global _LO_NO_RETRY
    try:
        return _libreoffice_run(soffice, src, out, outdir)
    except ConvertError as first:
        if _LO_NO_RETRY or not _lo_store_failure(str(first)):
            raise
        tried: list[str] = []
        if _reset_lo_profile():
            tried.append("换成全新的 LibreOffice 配置目录")
            try:
                return _libreoffice_run(soffice, src, out, outdir)
            except ConvertError as exc:
                second = exc
        else:
            second = first
        if Path(outdir).resolve() != Path(TMP_DIR).resolve():
            tried.append(f"输出目录换到 {TMP_DIR}")
            try:
                return _libreoffice_run(soffice, src, out, str(TMP_DIR))
            except ConvertError as exc:
                third = exc
        else:
            third = second
        _LO_NO_RETRY = True          # 救不回来：本次运行后面别再试了
        raise ConvertError(
            f"{first}\n（已经试过{'、'.join(tried) or '其他办法'}，还是不行：{third}）")


def _libreoffice_run(soffice: str, src: str, out: str, outdir: str) -> str:
    # 产物名由**源文件名**决定：转换前先清掉同名残留。outdir 是所有转换共用的
    # SCRATCH_DIR，上一次失败留下的同名 PDF 会被当成本次结果搬走（内容、页数全错，
    # 还报成功）；同一批里 a\报告.docx 与 b\报告.doc 也会撞同一个名字。
    produced = Path(outdir) / (Path(src).stem + ".pdf")
    _quiet_remove(str(produced))
    started = time.time()
    cmd = [soffice,
           f"-env:UserInstallation={_lo_profile_uri()}",   # 见 _lo_profile_uri 的说明
           "--headless", "--norestore", "--nolockcheck", "--nodefault",
           "--convert-to", "pdf", "--outdir", outdir, os.path.abspath(src)]
    creationflags = 0
    if hasattr(subprocess, "CREATE_NO_WINDOW"):
        creationflags = subprocess.CREATE_NO_WINDOW
    try:
        # 超时不能只杀 soffice.exe：真正干活的是它派生的 soffice.bin（见 _run_killable）
        rc, out_b, err_b = _run_killable(cmd, timeout=180, what="LibreOffice 转换",
                                         creationflags=creationflags)
    except subprocess.TimeoutExpired:
        raise ConvertError("LibreOffice 转换超时（超过 3 分钟），文件可能太大或已损坏")
    except OSError as exc:
        # 以前只捕了超时，soffice 被杀 / 被占用时会把原始异常漏出去，
        # 绕过"所有转换失败都抛中文 ConvertError"的约定。
        raise ConvertError(f"无法启动 LibreOffice（{exc}）；若开着 LibreOffice，请先关掉再试")
    deadline = time.time() + 20
    while time.time() < deadline and not produced.exists():
        time.sleep(0.4)
    # 判定不能只看"文件存在"，还要看它是不是**这一次**新写出来的：
    # 只看存在会被上面那种残留骗过；mtime 给 2 秒容差（文件系统时间戳精度）。
    ok = False
    try:
        if produced.exists():
            st = produced.stat()
            ok = st.st_size > 0 and st.st_mtime >= started - 2
    except OSError:
        ok = False
    if ok:
        if os.path.abspath(str(produced)) != os.path.abspath(out):
            shutil.move(str(produced), out)
        return out
    stdout = out_b.decode("utf-8", "ignore").strip()
    stderr = err_b.decode("utf-8", "ignore").strip()
    detail = stderr or stdout
    where = _dump_lo_output(f"退出码 {rc}｜{os.path.basename(src)}",
                            f"命令行：{' '.join(cmd)}\n"
                            f"标准输出：\n{stdout}\n标准错误：\n{stderr}")
    # 只留前 200 字会把真正的原因截掉（LibreOffice 把原因写在最后），所以头尾都留
    short = detail if len(detail) <= 400 else f"{detail[:160]} … {detail[-240:]}"
    raise ConvertError(
        f"LibreOffice 转换失败（退出码 {rc}）"
        f"{('：' + short) if short else '，且没有任何输出'}"
        f"{('；完整输出见 ' + where) if where else ''}"
        f"；若开着 LibreOffice，请先关掉再试")


def office_batchable(path: str, kind: str) -> bool:
    """这个文件会不会走 Office / LibreOffice 通道（批量预转换用来挑文件）。

    Excel 那一类里 .csv/.tsv 是本地渲染的（from_text），根本不进 Office 通道，
    挑进来只会白转一遍。
    """
    ext = os.path.splitext(path)[1].lower()
    if kind in (KIND_WORD, KIND_PPT):
        return True
    return kind == KIND_EXCEL and ext not in _TABLE_EXTS


def com_dead_for(kind: str) -> bool:
    """这一类的 Office 通道是不是**已经确定没戏**（没装 / 本次运行已被拉黑）。

    用途：判断"后面这些文件注定要走 LibreOffice"。注定要走的时候就不能一个一个
    转 —— 每次调用都要付一遍冷启动（本机实测 2.6 秒），真正的转换只要 0.2 秒。
    """
    if kind == KIND_WORD:
        ids = WORD_PROGIDS
    elif kind == KIND_EXCEL:
        ids = EXCEL_PROGIDS
    elif kind == KIND_PPT:
        ids = PPT_PROGIDS
    else:
        return True
    if not _com_available():
        return True
    usable = _usable_progids(ids)
    if not usable:
        return True
    with _COM_BLACKLIST_LOCK:
        dead = set(_COM_BLACKLIST)
    return all(p in dead for p in usable)


def libreoffice_batch(jobs: list, _retry: bool = True) -> dict:
    """**一次** soffice 调用转多个文件，返回 {key: 中间 PDF 路径}（只含成功的）。

    为什么要有它（2026-10-10 在本机实测，同一台机器、同一批 5 个 xlsx）：
        逐个转（每次一个进程）：13.30 秒，平均 2.66 秒/个
        一条命令批量转：          3.60 秒，平均 0.72 秒/个 —— 快 3.7 倍
    差距全在冷启动上（约 2.6 秒），真正的转换只要 0.2 秒。而"Office 通道不可用"
    恰恰是**整批**都落到 LibreOffice 的场景：119 个文件逐个转就是 5 分钟起步
    （本文件里原来那句注释按老机器算的是 40 分钟）。

    `jobs`：`[(key, 源文件, 缩放方式, 是否仅第一张表)]`，后两项只对 Excel 有意义
    （与单文件路径一样：先离线改 XML，再拿改过的副本去转）。
    失败的 key **不会出现在结果里** —— 调用方按原来的单文件路径重试即可，
    两条路径互不干扰。
    """
    soffice = _find_libreoffice()
    if not soffice:
        raise ConvertError("未检测到 LibreOffice，无法批量预转换")
    from .utils import safe_mkdtemp
    stage = safe_mkdtemp(TMP_DIR, prefix="lobatch_")
    outdir = safe_mkdtemp(TMP_DIR, prefix="lobatchout_")
    staged: list = []
    temps: list = []
    try:
        for i, job in enumerate(jobs):
            key, src = job[0], job[1]
            fit = str(job[2] or "") if len(job) > 2 else ""
            first_only = bool(job[3]) if len(job) > 3 else False
            ext = Path(src).suffix.lower()
            # 每个文件**各自**准备，谁准备不了就跳过谁：一个源文件消失/被占用，
            # 不能把整批（几十个文件）的提速一起赔进去。
            if not os.path.isfile(src):
                _warn(f"批量预转换跳过「{Path(src).name}」：文件不在了")
                continue
            base = src
            if fit and fit != "原样（保留原设置）" and ext in _OOXML_EXTS:
                try:
                    patched = patch_ooxml_fit(src, fit, first_only)
                    if patched:
                        base = patched
                        temps.append(patched)
                except Exception as exc:
                    _warn(f"「{fit}」的离线页面设置改写没成功（{exc}），"
                          f"「{Path(src).name}」按原设置转")
            # 文件名一律唯一化：LibreOffice 的产物名跟着**源文件名**走，
            # 同一批里 a\\报告.xlsx 与 b\\报告.xlsx 会互相覆盖，最后只出一个 PDF。
            dst = Path(stage) / f"{i:04d}_{safe_filename(Path(base).stem)[:40]}{ext}"
            try:
                done = False
                if ext in _LO_TEXT_EXTS:
                    try:
                        done = fix_stacked_text_for_lo(base, str(dst))
                    except Exception as exc:
                        _warn(f"竖排文字兼容处理没做成（不影响转换）：{exc}")
                if not done:
                    shutil.copy(base, str(dst))
            except Exception as exc:
                _quiet_remove(str(dst))
                _warn(f"批量预转换跳过「{Path(src).name}」：{exc}")
                continue
            staged.append((key, dst, src))
        if not staged:
            return {}
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        # 超时按文件数放宽，但仍然有上限：一批里混进一个坏文件时，
        # 到点连整棵进程树一起收掉，已经转出来的那些照样算数（见下面的收集）。
        timeout = min(900.0, 120.0 + 20.0 * len(staged))
        cmd = ([soffice, f"-env:UserInstallation={_lo_profile_uri()}",
                "--headless", "--norestore", "--nolockcheck", "--nodefault",
                "--convert-to", "pdf", "--outdir", str(outdir)]
               + [str(p) for _, p, _ in staged])

        def run_once():
            started = time.time()
            timed_out = False
            try:
                rc_, out_, err_ = _run_killable(
                    cmd, timeout=timeout,
                    what=f"LibreOffice 批量转换（{len(staged)} 个）",
                    creationflags=creationflags)
            except subprocess.TimeoutExpired:
                rc_, out_, err_, timed_out = -1, b"", b"", True
            except OSError as exc:
                raise ConvertError(
                    f"无法启动 LibreOffice（{exc}）；若开着 LibreOffice，请先关掉再试")
            got_: dict = {}
            for key, p, orig in staged:
                cand = Path(outdir) / (p.stem + ".pdf")
                try:
                    st = cand.stat()
                except OSError:
                    continue
                # 不只看"文件在"，还要是**这次**新写出来的（时间戳给 2 秒容差）；
                # outdir 是本次新建的空目录，正常不会有残留，这里只是双保险。
                if st.st_size > 0 and st.st_mtime >= started - 2:
                    final = _tmp_pdf(orig)
                    try:
                        shutil.move(str(cand), final)
                    except OSError:
                        continue
                    got_[key] = final
            return got_, rc_, out_, err_, timed_out

        got, rc, out_b, err_b, timed_out = run_once()
        text = ((err_b or b"").decode("utf-8", "ignore")
                + (out_b or b"").decode("utf-8", "ignore"))
        global _LO_NO_RETRY
        if not got and _retry and not _LO_NO_RETRY and _lo_store_failure(text):
            # 与单文件路径同一套自愈：一个都没出来且是"存不下去"那类失败时，
            # 换个全新的配置目录整批重试一次。
            if _reset_lo_profile():
                _warn("LibreOffice 批量转换一个都没成功，已换用全新的配置目录重试")
                got, rc, out_b, err_b, timed_out = run_once()
                text = ((err_b or b"").decode("utf-8", "ignore")
                        + (out_b or b"").decode("utf-8", "ignore"))
                if not got:
                    _LO_NO_RETRY = True
        if got:
            if timed_out:
                _warn(f"LibreOffice 批量转换超时（超过 {int(timeout)} 秒）已结束该进程："
                      f"这批里成功 {len(got)} 个，其余会逐个重试")
            elif len(got) < len(staged):
                _warn(f"LibreOffice 批量转换：{len(staged)} 个里成功 {len(got)} 个，"
                      f"其余会逐个重试")
            return got
        where = _dump_lo_output(
            f"批量转换（{len(staged)} 个文件，退出码 {rc}）",
            f"命令行：{' '.join(cmd[:12])} …（共 {len(cmd)} 段）\n"
            f"标准输出：\n{(out_b or b'').decode('utf-8', 'ignore').strip()}\n"
            f"标准错误：\n{(err_b or b'').decode('utf-8', 'ignore').strip()}")
        short = text.strip()
        if len(short) > 400:
            short = f"{short[:160]} … {short[-240:]}"
        raise ConvertError(
            f"LibreOffice 批量转换失败（{len(staged)} 个文件一个都没出来）"
            f"{('：' + short) if short else '，且没有任何输出'}"
            f"{('；完整输出见 ' + where) if where else ''}"
            f"；若开着 LibreOffice，请先关掉再试")
    finally:
        shutil.rmtree(stage, ignore_errors=True)
        shutil.rmtree(outdir, ignore_errors=True)
        for t in temps:
            _quiet_remove(t)


OFFICE_PROGIDS = [
    ("Word.Application", "Word"),
    ("KWPS.Application", "WPS 文字"),
    ("Excel.Application", "Excel"),
    ("KET.Application", "WPS 表格"),
    ("PowerPoint.Application", "PowerPoint"),
    ("KWPP.Application", "WPS 演示"),
]


def _progid_registered(prog_id: str) -> bool:
    """查注册表判断 COM 组件是否真的可用。

    只读 ProgID\\CLSID 还不够——WPS 会把 KWPS.Application 之类的 ProgID 注册上，
    但对应的 CLSID 下没有 LocalServer32/InprocServer32，实际 DispatchEx 会失败。
    所以这里连服务端键一起确认，结论与「真的启动一次」一致，
    但耗时从每个约 5 秒降到整个探测不到 1 毫秒。
    """
    try:
        import winreg
    except Exception:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, prog_id + "\\CLSID") as k:
            clsid = winreg.QueryValueEx(k, "")[0]
    except OSError:
        return False
    if not clsid:
        return False
    for sub in ("LocalServer32", "InprocServer32"):
        try:
            with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT,
                                f"CLSID\\{clsid}\\{sub}") as k:
                winreg.QueryValueEx(k, "")
            return True
        except OSError:
            continue
    return False


def available_office(probe: bool = False) -> dict:
    """各 Office 组件的可用情况。probe=True 时才真的启动 COM 核实（几十秒）。

    默认走注册表，毫秒级；结论与真实启动一致（见 _progid_registered）。
    """
    out = {"LibreOffice": bool(_find_libreoffice())}
    if not _com_available():
        for _, label in OFFICE_PROGIDS:
            out[label] = False
        return out
    if not probe:
        for prog, label in OFFICE_PROGIDS:
            out[label] = _progid_registered(prog)
        return out
    import pythoncom
    import win32com.client as win32
    try:
        pythoncom.CoInitialize()
    except Exception:
        pass
    for prog, label in OFFICE_PROGIDS:
        app = None
        try:
            app = win32.DispatchEx(prog)
            out[label] = True
        except Exception:
            out[label] = False
        finally:
            # 探测用的进程也要能退干净（退出同样可能被模态框挡住）
            if app is not None:
                _quit_app_safely(app, timeout=8.0)
    try:
        pythoncom.CoUninitialize()
    except Exception:
        pass
    return out


def office_available() -> str:
    """返回可用的 Office 转换能力说明（用于界面提示）。"""
    caps = available_office()
    notes = [label for label in ("LibreOffice",) if caps.get(label)]
    notes += [label for _, label in OFFICE_PROGIDS if caps.get(label)]
    if not notes:
        return "未检测到 Office / WPS / LibreOffice，Office 文件需先另存为 PDF"
    return "已检测到：" + "、".join(dict.fromkeys(notes))


def _actually_image(path: str) -> str:
    """后缀写着 .pdf、内容其实是图片时返回一句提示，否则返回空串。

    2026-10-11 审计（A7 第 5 条）：把 `.jpg` 改名成 `.pdf` 是办公室里的常见操作。
    PyMuPDF 会**照常打开**（当成图片文档），程序于是按"PDF 排版"处理它，
    用户看到的结果和预期不一样却没有一句解释；送 SumatraPDF 打印时又会失败。
    """
    try:
        doc = pymupdf.open(path)
    except Exception:                                             # noqa: BLE001
        return ""
    try:
        if doc.is_pdf:
            return ""
        kind = getattr(doc, "name", "") or ""
        try:
            doc.close()
        except Exception:                                         # noqa: BLE001
            pass
        return (f"这个文件的后缀是 .pdf，内容其实是图片（{kind or '图片'}）—— "
                "已按图片处理；想按 PDF 处理请用原始的 PDF 文件。")
    except Exception:                                             # noqa: BLE001
        return ""


def _to_pdf_uncached(src: str, kind: str, settings=None) -> str:
    """真正干活的转换分派（不带缓存）。外部一律走下面的 to_pdf()。"""
    ext = os.path.splitext(src)[1].lower()
    if kind == KIND_PDF:
        note = _actually_image(src)
        if note:
            # 内容不是 PDF 就别走 PDF 那条路：转成图片 PDF，结果才是用户想要的，
            # 而且送 SumatraPDF 打印时不会失败。
            _warn(note)
            if ext in (".svg", ".svgz"):
                return from_mupdf_native(src, settings)
            return from_image(src, settings)
        return from_pdf(src, settings)
    if kind == KIND_IMAGE:
        if ext in MUPDF_NATIVE_EXTS:            # svg/svgz：矢量的，别光栅化
            return from_mupdf_native(src, settings)
        if ext in (".emf", ".wmf"):
            return from_metafile(src, settings)
        return from_image(src, settings)
    if kind == KIND_WEB:
        return from_web(src, settings)
    if kind == KIND_EBOOK:
        return from_mupdf_native(src, settings)
    if kind in (KIND_TEXT, KIND_EXCEL):
        if ext in _TABLE_EXTS:                  # csv/tsv 走表格渲染
            return from_text(src)
        if kind == KIND_TEXT:
            return from_text(src)
    if kind == KIND_WORD:
        return from_word(src)
    if kind == KIND_EXCEL:
        return from_excel(src, settings)
    if kind == KIND_PPT:
        return from_ppt(src)
    if kind == KIND_CAD:
        if ext == ".dxf":
            return from_dxf(src, settings)
        if ext in (".plt", ".hpgl", ".hgl", ".hg"):
            return from_hpgl(src, settings)
        return from_dwg(src, settings)
    raise ConvertError(
        f"暂不支持 {ext or '这种'} 文件"
        f"（可打印 PDF、Word、Excel、PPT、图片、文本、网页、电子书等）")


def to_pdf(src: str, kind: str, settings=None) -> str:
    """统一入口（带转换结果缓存）：返回 PDF 路径。

    · 缓存只作用于「确实要转换」的格式。PDF 类不缓存：未加密时 from_pdf 直接
      返回用户原文件（缓存等于复制用户文件），而且总入口的「后缀 .pdf 其实
      是图片」探测也不能被跳过。
    · key = 源文件内容 SHA-256 + 类型/扩展名 + 3 个真正影响转换的参数 + 版本。
      命中时复用第一次成功转出的 PDF，所以同一批文件反复打印版面完全一致。
    · 产物落在 data\\cache\\conv\\，in_scratch() 对它返回 False，engine 不会
      把它登记进清理清单、更不会删。
    · 缓存全流程只做增值：任何一步失败都照常走转换，绝不把异常抛给用户。
    """
    from . import convcache
    key = convcache.make_key(src, kind, settings)
    if key:
        hit = convcache.lookup(key)
        if hit:
            # 一个进程只提示一次，300 个文件别刷 300 行日志
            _warn_once("转换缓存", "有文件命中转换结果缓存，已跳过重复转换")
            return hit
    _CONV_STATE.fallback = False
    out = _to_pdf_uncached(src, kind, settings)
    if getattr(_CONV_STATE, "fallback", False):
        # 后备引擎的产物不固化：Office/WPS 恢复后下一次会重新转出正确排版。
        _warn_once("lo-cache",
                   "本次用的是后备引擎，转换结果不进缓存（避免把降级排版长期固化）")
    elif key and out and out != src and os.path.isfile(out):
        convcache.store(key, out, {"src": Path(src).name, "kind": str(kind)})
    return out
