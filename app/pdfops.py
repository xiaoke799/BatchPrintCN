# -*- coding: utf-8 -*-
"""PDF 排版处理：纸张、方向、缩放、多页合一、旋转、灰度、水印、页眉页脚、合并。"""

from __future__ import annotations

import os
import time
from typing import Iterable

import pymupdf

from .config import MM_TO_PT, NUP_LAYOUTS, paper_size_pt
from .converters import ConvertError
from .utils import find_cjk_font, hex_to_rgb01, parse_page_ranges

CJK_FONT = find_cjk_font()

_FONT_OBJ = None


def _cjk_font_obj():
    """缓存的中文字体对象（用于测量文字宽度）。"""
    global _FONT_OBJ
    if _FONT_OBJ is None:
        try:
            _FONT_OBJ = pymupdf.Font(fontfile=CJK_FONT) if CJK_FONT else pymupdf.Font("china-s")
        except Exception:
            try:
                _FONT_OBJ = pymupdf.Font("china-s")
            except Exception:
                _FONT_OBJ = False
    return _FONT_OBJ if _FONT_OBJ is not False else None


def _text_width(text: str, fontsize: float) -> float:
    """测量文字宽度（磅）。"""
    try:
        f = _cjk_font_obj()
        if f is not None:
            return f.text_length(text, fontsize)
    except Exception:
        pass
    try:
        return pymupdf.get_text_length(text, fontname="china-s", fontsize=fontsize)
    except Exception:
        return len(text) * fontsize * 0.6


# ------------------------------------------------------------------ 基础工具
def _doc_copy_pages(src: pymupdf.Document, page_indexes: list[int]) -> pymupdf.Document:
    tmp = pymupdf.open()
    for i in page_indexes:
        tmp.insert_pdf(src, from_page=i, to_page=i)
    return tmp


def _is_blank(page: pymupdf.Page) -> bool:
    try:
        if page.get_text().strip():
            return False
        if page.get_images(full=False):
            return False
        if page.get_drawings():
            return False
        return True
    except Exception:
        return False


def last_page_almost_empty(doc: pymupdf.Document, ratio: float = 0.2) -> bool:
    """最后一页是不是"只有一点点内容"。

    这种页数最容易被误解成"程序把一页拆成了两页"：原文档本身只超出一丁点
    （例如 119 份施工日志都是比 A4 高 5.8%，签名行掉到第 2 页），用户看着
    明明是一页的东西，打出来却是两张纸。
    判据：最后一页的内容（文字 + 矢量图形）高度不超过整页高度的 `ratio`。
    只看高度不看面积，是因为"少了一行/一个签名栏"正是这种情形的典型样子。
    """
    try:
        if doc.page_count < 2:
            return False
        page = doc[doc.page_count - 1]
        h = page.rect.height
        if h <= 0:
            return False
        top = bottom = None
        for w in page.get_text("words"):
            top = w[1] if top is None else min(top, w[1])
            bottom = w[3] if bottom is None else max(bottom, w[3])
        for d in page.get_drawings():
            r = d["rect"]
            top = r.y0 if top is None else min(top, r.y0)
            bottom = r.y1 if bottom is None else max(bottom, r.y1)
        if top is None:
            return True                     # 整页真的什么都没有
        return (bottom - top) <= h * float(ratio)
    except Exception:
        return False


def _place_rect(content_rect: pymupdf.Rect, src_w: float, src_h: float,
                mode: str, percent: float, center: bool = True) -> pymupdf.Rect:
    """按缩放模式计算源页面在目标区域中的矩形。"""
    if src_w <= 0 or src_h <= 0:
        return content_rect
    if mode == "实际大小":
        w, h = src_w, src_h
    elif mode == "自定义缩放":
        k = float(percent) / 100.0
        w, h = src_w * k, src_h * k
    else:  # 适应纸张
        k = min(content_rect.width / src_w, content_rect.height / src_h)
        w, h = src_w * k, src_h * k
    if not center:
        return pymupdf.Rect(content_rect.x0, content_rect.y0,
                            content_rect.x0 + w, content_rect.y0 + h)
    cx = content_rect.x0 + content_rect.width / 2
    cy = content_rect.y0 + content_rect.height / 2
    return pymupdf.Rect(cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2)


def is_follow_source(settings) -> bool:
    """纸张是否跟随原文件（保持原文档的纸张、方向、页边距）。"""
    return str(settings.get("纸张", "A4")) == "跟随原文件"


def _target_paper(settings, src_w_pt: float, src_h_pt: float) -> tuple[float, float]:
    """计算目标纸张尺寸（磅）。

    纸张选「跟随原文件」时直接用源页尺寸，原文档是 A3 就 A3、是横向就横向、
    页边距也保持原样 —— 不会把一个原本一页的表格拆成两页。
    """
    if is_follow_source(settings):
        return src_w_pt, src_h_pt
    mode = str(settings.get("方向方式", "同文档（按每页方向）"))
    if mode.startswith("横向"):
        landscape = True
    elif mode.startswith("纵向"):
        landscape = False
    elif mode.startswith("同打印机"):
        # 2026-10-11 审计（S4-B）：Windows 没有公开接口能问出"打印机当前装的是
        # 横向还是纵向纸"，所以这里只能按纵向准备纸张。以前界面写的是
        # "同打印机"，用户以为程序会跟着打印机走 —— 至少要说清楚。
        # 提醒统一放在 engine 的任务开始处（这里在「纸张=跟随原文件」时根本走不到）
        landscape = False
    else:                          # 同文档：横向页横放、纵向页竖放
        landscape = src_w_pt > src_h_pt
    return paper_size_pt(settings.get("纸张", "A4"), landscape,
                         settings.get("自定义纸宽毫米", 210.0),
                         settings.get("自定义纸高毫米", 297.0))


def _rotated_page_size(page: pymupdf.Page, rotation: int) -> tuple[float, float]:
    """页面显示尺寸（磅）：`rotation` 是**额外**要转的角度。

    坑：`page.rect` 已经是把 `/Rotate` 算进去之后的显示矩形，所以这里**不能**
    再加一次 `page.rotation` —— 那等于转了两遍，90° 的页会被换回竖版。
    实测：源页 200x300 设 90° 后 `page.rect` 就是 300x200，旧代码返回 (200,300)，
    于是"旋转 90°"的成品仍旧铺在竖纸上（跟随原文件时等于白转）。
    """
    r = page.rect
    w, h = r.width, r.height
    if int(rotation) % 180 == 90:
        return h, w
    return w, h


# ------------------------------------------------------------------ 水印 / 页眉页脚
def _insert_text_safe(page: pymupdf.Page, point, text: str, fontsize: float,
                      color, angle: float = 0, opacity: float = 1.0) -> bool:
    """绘制文字，支持任意角度（PyMuPDF 的 rotate 只认 90 的倍数，其余用 morph 旋转）。"""
    ang = float(angle) % 360
    base = dict(fontsize=fontsize, color=color, overlay=True, fill_opacity=opacity)
    if CJK_FONT:
        base["fontfile"] = CJK_FONT
        base["fontname"] = "cjk"
    else:
        base["fontname"] = "china-s"
    if abs(ang % 90) < 0.01:                      # 0/90/180/270：直接用 rotate
        try:
            page.insert_text(point, text, rotate=int(round(ang)), **base)
            return True
        except Exception:
            pass
    else:                                          # 任意角度：用旋转矩阵
        try:
            morph = (pymupdf.Point(point[0], point[1]), pymupdf.Matrix(ang))
            page.insert_text(point, text, morph=morph, **base)
            return True
        except Exception:
            pass
    try:                                           # 兜底：水平绘制
        page.insert_text(point, text, **base)
        return True
    except Exception:
        try:
            page.insert_text(point, text, fontsize=fontsize, color=color,
                             fontname="china-s", fill_opacity=opacity)
            return True
        except Exception:
            return False


def _draw_watermark(page: pymupdf.Page, settings):
    if not settings.get("启用水印", False):
        return
    text = str(settings.get("水印文字", "")).strip()
    if not text:
        return
    size = float(settings.get("水印字号", 36))
    color = hex_to_rgb01(settings.get("水印颜色", "#808080"))
    opacity = _clamp(settings.get("水印透明度", 0.25), 0.02, 1.0, 0.25)
    angle = float(settings.get("水印角度", 30))
    r = page.rect
    if settings.get("水印平铺", True):
        step_x = max(size * len(text) * 0.85, 150)
        step_y = max(size * 4.2, 150)
        y = size * 1.5
        while y < r.height + step_y:
            x = -step_x * 0.5
            while x < r.width + step_x:
                _insert_text_safe(page, (x, y), text, size, color, angle, opacity)
                x += step_x
            y += step_y
    else:
        tw = _text_width(text, size)
        _insert_text_safe(page, ((r.width - tw) / 2, r.height / 2), text, size, color, angle, opacity)


# 页眉/页脚可用的占位符（文档与界面提示共用这一份清单）
HEADER_FOOTER_VARS = ("{文件名}", "{日期}", "{时间}", "{页码}", "{总页数}")


def _expand_vars(text: str, name: str = "", idx: int | None = None,
                 total: int | None = None) -> str:
    """展开页眉/页脚里的占位符。

    没有上下文的变量（比如合并后的统一页脚拿不到"这一页属于哪个文件"）
    替换成空字符串，而不是把 `{文件名}` 原样印到纸上。
    """
    if not text:
        return ""
    out = str(text)
    out = out.replace("{文件名}", str(name or ""))
    out = out.replace("{日期}", time.strftime("%Y-%m-%d"))
    out = out.replace("{时间}", time.strftime("%H:%M"))
    out = out.replace("{页码}", str(idx) if idx is not None else "")
    out = out.replace("{总页数}", str(total) if total is not None else "")
    return out.strip()


def _draw_header(page: pymupdf.Page, settings, name: str = "",
                 idx: int | None = None, total: int | None = None):
    if not settings.get("启用页眉页脚", False):
        return
    size = float(settings.get("页眉页脚字号", 9))
    margin = 18
    head = []
    if settings.get("页眉显示文件名", False) and name:
        head.append(name)
    custom_head = _expand_vars(str(settings.get("页眉文字", "")).strip(),
                               name=name, idx=idx, total=total)
    if custom_head:
        head.append(custom_head)
    if not head:
        return
    text = "    ".join(head)
    _insert_text_safe(page, (margin, margin + size), text, size, (0.25, 0.25, 0.25))


def _draw_footer(page: pymupdf.Page, settings, idx: int, total: int,
                 unit: str = "页", name: str = ""):
    if not settings.get("启用页眉页脚", False):
        return
    size = float(settings.get("页眉页脚字号", 9))
    r = page.rect
    margin = 18
    foot = []
    raw_foot = str(settings.get("页脚文字", "")).strip()
    # 用户自己在页脚里写了 {页码}/{总页数} 就不再自动追加「第 X 页 / 共 Y 页」，
    # 否则会印成「第 3 页 第 3 页 / 共 9 页」。
    has_page_var = ("{页码}" in raw_foot or "{总页数}" in raw_foot)
    custom_foot = _expand_vars(raw_foot, name=name, idx=idx, total=total)
    if custom_foot:
        foot.append(custom_foot)
    if settings.get("页脚显示页码", True) and total > 0 and not has_page_var:
        # 2026-10-11 审计（S4-B）：拼版/小册子把多页拼到一张纸上，输出 PDF 的
        # "第 X 页"其实是**张号**。写"页"会让用户以为对不上原文页码 ——
        # 这时改写成"第 X 张 / 共 Y 张"。
        foot.append(f"第 {idx} {unit} / 共 {total} {unit}")
    if not foot:
        return
    text = "    ".join(foot)
    try:
        tw = _text_width(text, size)
    except Exception:
        tw = len(text) * size * 0.6
    x = max(margin, (r.width - tw) / 2)
    _insert_text_safe(page, (x, r.height - margin), text, size, (0.25, 0.25, 0.25))


def _draw_separator(doc: pymupdf.Document, settings, title: str):
    pw, ph = paper_size_pt(settings.get("纸张", "A4"), False,
                           settings.get("自定义纸宽毫米", 210.0),
                           settings.get("自定义纸高毫米", 297.0))
    page = doc.new_page(width=pw, height=ph)
    size = 24
    try:
        tw = _text_width(title, size)
    except Exception:
        tw = len(title) * size * 0.6
    x = max(40, (pw - tw) / 2)
    _insert_text_safe(page, (x, ph / 2), title, size, (0.2, 0.2, 0.2))
    return page


# ------------------------------------------------------------------ 单文件排版
def layout_pdf(src_path: str, settings, display_name: str = "",
               copies: int = 1, page_copies: int = 1,
               progress=None) -> pymupdf.Document:
    """把源文件按参数排版成新文档（不含最终页码）。

    copies：整份内容重复几次（按文档逐份）
    page_copies：每一页重复几次（按页逐份）
    """
    src = pymupdf.open(src_path)
    try:
        if src.needs_pass:
            pwd = str(settings.get("PDF打开密码", "") or "")
            if not src.authenticate(pwd):
                raise ConvertError("PDF 已加密，请先在「输出选项」填写 PDF 打开密码")
        total = src.page_count
        if total < 1:
            raise ConvertError("这个 PDF 里没有页面，无法排版打印")
        # 页码解析失败会抛 ValueError（例如写成 "1 - 2-3"、"9" 而文档只有 5 页）：
        # **不能**在这里当成"空 → 全部页"，那等于用户想打 2 页却打了整本。
        # 转成 ConvertError，让这个文件在界面上明确失败、并显示原因。
        try:
            pages = parse_page_ranges(settings.get("页码范围", ""), total)
        except ValueError as exc:
            raise ConvertError(str(exc)) from exc
        if not pages:
            pages = list(range(total))
        if settings.get("跳过空白页", False):
            pages = [i for i in pages if not _is_blank(src[i])]
        if not pages:
            pages = [0]

        # 旋转（复制到一个临时文档里操作，避免影响原文件）
        rotation = int(settings.get("旋转角度", 0) or 0)
        work = src
        if rotation:
            work = pymupdf.open()
            # 必须用**新文档里的下标**设置旋转：`work[i]` 里的 i 是源文档的页码，
            # 而 work 是重新拼起来的（0,1,2…）。只要用户选了页码范围（比如
            # "从第 5 页开始"）或跳过空白页，i 就会越界或转错页 —— 那时旋转
            # 要么抛异常被上层吞掉、要么把旋转加在了另一页上。
            for k, i in enumerate(pages):
                work.insert_pdf(src, from_page=i, to_page=i)
                work[k].set_rotation((src[i].rotation + rotation) % 360)
            page_indexes = list(range(work.page_count))
        else:
            page_indexes = pages

        nup = int(settings.get("每张纸页数", 1) or 1)
        if nup not in NUP_LAYOUTS:
            nup = 1
        cols, rows = NUP_LAYOUTS[nup]
        follow = is_follow_source(settings)
        # 「跟随原文件」时页边距已在源页里，不能再叠加，否则内容被二次压缩
        margin = 0.0 if follow else float(settings.get("页边距毫米", 5.0)) * MM_TO_PT
        gap = float(settings.get("拼版间距毫米", 3.0)) * MM_TO_PT
        mode = settings.get("缩放方式", "适应纸张")
        if follow:
            mode = "实际大小"          # 1:1 保持原尺寸，绝不二次缩放
        percent = _clamp(settings.get("自定义缩放百分比", 100) or 100, 1, 400, 100)
        grayscale = settings.get("色彩", "彩色") == "黑白（灰度）"
        # 上限很重要：审计实测「灰度渲染分辨率」被手改成 9999 时会直接
        # `get_pixmap(dpi=9999)` —— A4 一页就要几百 MB，A0 更大（无上限＝吃光内存）。
        # 界面虽然限了 72~600，但设置文件不做校验，手改/旧配置都能绕过去。
        # 引擎这一层允许 36~1200，比界面宽（界面是 72~600，见 ui_main 里那一处 _spin 调用）：
        # 手改过的设置文件、老版本留下的配置可能超出界面范围，这里兜住而不是报错。
        # 不变量：界面范围必须是这里的子区间（否则用户能选到会被静默压回的值）——
        # 自测_审计修复.py 第 23 组会检查这个关系，改范围时会被拦住。
        dpi = _clamp(settings.get("灰度渲染分辨率", 200) or 200, 36, 1200, 200)
        if int(dpi) != int(settings.get("灰度渲染分辨率", 200) or 200):
            _note_once(f"灰度渲染分辨率超出 36~1200 的可用范围，本次按 {int(dpi)} dpi 处理")
        order = settings.get("拼版顺序", "横向先行")

        out = pymupdf.open()
        idx = 0
        n = len(page_indexes)
        while idx < n:
            batch = page_indexes[idx: idx + nup]
            idx += nup
            # 纸张尺寸逐批计算：「跟随原文件」时每页沿用自己那一页的尺寸，
            # 这样一份文档里纵向页和横向页可以并存，不会被强行统一。
            fw, fh = _rotated_page_size(work[batch[0]], 0)
            pw, ph = _target_paper(settings, fw, fh)
            if follow and nup > 1:      # 拼版时按源页尺寸整倍数放大
                pw = fw * cols + gap * (cols - 1)
                ph = fh * rows + gap * (rows - 1)
            page = out.new_page(width=pw, height=ph)
            cell_w = (pw - margin * 2 - gap * (cols - 1)) / cols
            cell_h = (ph - margin * 2 - gap * (rows - 1)) / rows
            for slot, pno in enumerate(batch):
                if order == "纵向先行":
                    c = slot // rows
                    r = slot % rows
                else:
                    c = slot % cols
                    r = slot // cols
                x0 = margin + c * (cell_w + gap)
                y0 = margin + r * (cell_h + gap)
                cell = pymupdf.Rect(x0, y0, x0 + cell_w, y0 + cell_h)
                s_page = work[pno]
                sw, sh = s_page.rect.width, s_page.rect.height
                rect = _place_rect(cell, sw, sh, mode, percent)
                if grayscale:
                    # 像素总量上限（2026-10-11 审计 A7）：dpi 上限 1200 只挡住了"手改
                    # 成 9999"，挡不住"大纸张 × 高 dpi" —— A0 在 1200 dpi 下是 31 亿像素，
                    # 灰度位图就要 3 GB，直接吃光内存。这里按页的实际尺寸再压一道。
                    _use_dpi = _safe_gray_dpi(s_page.rect, dpi)
                    if int(_use_dpi) != int(dpi):
                        _note_once(f"页面尺寸很大，灰度渲染已从 {int(dpi)} dpi 自动降到 "
                                   f"{int(_use_dpi)} dpi（避免内存不足；需要更高精度可提高"
                                   "「黑白渲染分辨率」，但会更吃内存）")
                    try:
                        pix = s_page.get_pixmap(colorspace=pymupdf.csGRAY, dpi=_use_dpi,
                                                alpha=False)
                        page.insert_image(rect, pixmap=pix)
                    except Exception as _exc:                         # noqa: BLE001
                        # 以前这里是静默 `pass`：用户选了"黑白"，出来却是彩色，
                        # 而界面上没有任何提示（审计 A7 第 3 条）。
                        _note_once("有页面转灰度失败，已按**彩色**输出（用黑白打印机时，"
                                   f"驱动仍会按黑白打，但文件本身是彩色的）：{_exc}")
                        page.show_pdf_page(rect, work, pno)
                else:
                    page.show_pdf_page(rect, work, pno)
            if settings.get("启用页眉页脚", False):
                _draw_header(page, settings, display_name,
                             idx=page.number + 1, total=n)
            _draw_watermark(page, settings)
            if progress:
                progress(idx, n)

        # 按页逐份：每页连续出够份数
        page_copies = max(1, int(page_copies or 1))
        if page_copies > 1 and out.page_count:
            per_page = pymupdf.open()
            for i in range(out.page_count):
                for _ in range(page_copies):
                    per_page.insert_pdf(out, from_page=i, to_page=i)
            out.close()
            out = per_page

        # 按文档逐份：整份内容重复
        copies = max(1, int(copies or 1))
        if copies > 1 and out.page_count:
            multi = pymupdf.open()
            for _ in range(copies):
                multi.insert_pdf(out)
            out.close()
            out = multi
        return out
    finally:
        try:
            src.close()
        except Exception:
            pass
        try:
            if rotation and work is not None:
                work.close()
        except Exception:
            pass


def apply_page_numbers(doc: pymupdf.Document, settings, skip_cover: bool = False,
                       unit: str = "页", skip_front: int = 0, name: str = ""):
    """合并完成后统一写页脚与页码（第 X 页 / 共 Y 页）。

    `skip_cover=True` 时封面不盖页码，而且**正文从第 1 页重新起算** ——
    2026-10-11 审计（S4-B）：原来封面被盖上"第 1 页 / 共 N 页"，
    正文于是整体多 1 页，和原文档页码对不上。
    `unit="张"` 用于拼版/小册子：那时一"页"其实是一张纸。
    `skip_front=N`：最前面 N 页（封面 + 目录页）都不盖页码，正文从第 1 页算。
    """
    if not settings.get("启用页眉页脚", False):
        return
    start = max(1 if (skip_cover and doc.page_count > 1) else 0, int(skip_front or 0))
    start = min(start, max(0, doc.page_count - 1))
    total = doc.page_count - start
    for i in range(start, doc.page_count):
        _draw_footer(doc[i], settings, i + 1 - start, total, unit, name=name)


def make_cover_page(doc: pymupdf.Document, settings, title: str = "") -> None:
    """在文档最前面插入一页封面（对标 Print Conductor 的封面页）。"""
    pw, ph = paper_size_pt(settings.get("纸张", "A4"), False,
                           settings.get("自定义纸宽毫米", 210.0),
                           settings.get("自定义纸高毫米", 297.0))
    # new_page(0, ...) = 插入到最前面（第 1 页）
    page = doc.new_page(0, width=pw, height=ph)
    text = str(title or settings.get("封面页文字", "") or settings.get("PDF标题", "") or "打印文件汇总").strip()
    size = min(36.0, max(16.0, ph / 12))
    tw = _text_width(text, size)
    x = max(40, (pw - tw) / 2)
    _insert_text_safe(page, (x, ph * 0.42), text, size, (0.15, 0.15, 0.15))
    sub = time.strftime("%Y 年 %m 月 %d 日")
    tw2 = _text_width(sub, 14)
    _insert_text_safe(page, (max(40, (pw - tw2) / 2), ph * 0.42 + size + 18), sub, 14, (0.4, 0.4, 0.4))
    try:
        line = str(settings.get("PDF作者", "") or "").strip()
        if line:
            tw3 = _text_width(line, 12)
            _insert_text_safe(page, (max(40, (pw - tw3) / 2), ph * 0.78), line, 12, (0.45, 0.45, 0.45))
    except Exception:
        pass


def bookletize(doc: pymupdf.Document, settings) -> pymupdf.Document:
    """装订成册（骑马订小册子）：按书本顺序重排页面，两页拼一张横向纸。

    页数不足 4 的倍数时补空白页。适合打印后对折装订的手册、画册。
    """
    n = doc.page_count
    if n == 0:
        return doc
    # 补齐到 4 的倍数
    while doc.page_count % 4 != 0:
        r = doc[0].rect
        doc.new_page(width=r.width, height=r.height)
    n = doc.page_count

    order: list[int] = []
    for i in range(n // 2):
        if i % 2 == 0:
            order += [n - 1 - i, i]
        else:
            order += [i, n - 1 - i]

    src_w = doc[0].rect.width
    src_h = doc[0].rect.height
    gap = float(settings.get("拼版间距毫米", 3.0)) * MM_TO_PT
    out = pymupdf.open()
    for k in range(0, n, 2):
        left, right = order[k], order[k + 1]
        pw = src_w * 2 + gap
        ph = src_h
        if settings.get("方向方式", "").startswith("纵向"):
            pw, ph = src_w, src_h * 2 + gap      # 纵向纸上下排
            rects = [pymupdf.Rect(0, 0, src_w, src_h),
                     pymupdf.Rect(0, src_h + gap, src_w, src_h * 2 + gap)]
        else:
            rects = [pymupdf.Rect(0, 0, src_w, ph),
                     pymupdf.Rect(src_w + gap, 0, src_w * 2 + gap, ph)]
        page = out.new_page(width=pw, height=ph)
        page.show_pdf_page(rects[0], doc, left)
        page.show_pdf_page(rects[1], doc, right)
    # 书签（大纲）要跟着走：2026-10-11 审计（S4-B）—— 小册子是**新建**文档再拼页，
    # 原来的 `return out` 让整份书签凭空消失（几十页的手册尤其明显）。
    try:
        old_toc = doc.get_toc(simple=True) or []
    except Exception:                                             # noqa: BLE001
        old_toc = []
    if old_toc:
        # 原页号 → 新"张号"：一页纸含两个原文页，所以两页会映射到同一张。
        page_to_sheet: dict[int, int] = {}
        for k in range(0, n, 2):
            page_to_sheet[order[k]] = k // 2
            page_to_sheet[order[k + 1]] = k // 2
        new_toc = []
        for item in old_toc:
            try:
                lvl, title, pno = int(item[0]), str(item[1]), int(item[2])
            except Exception:                                     # noqa: BLE001
                continue
            sheet = page_to_sheet.get(max(0, pno - 1))
            if sheet is None:
                continue
            new_toc.append([lvl, title, sheet + 1])
        if new_toc:
            try:
                out.set_toc(new_toc)
                _note_once("小册子模式下书签已保留，但指向的是**张**："
                           "一张纸对折含两个原文页，落在同一张上的书签会指向同一张。")
            except Exception:                                     # noqa: BLE001
                pass
    return out


def set_meta(doc: pymupdf.Document, settings):
    meta = {
        "title": str(settings.get("PDF标题", "") or "批量打印合并输出"),
        "author": str(settings.get("PDF作者", "") or "小可批量打印助手"),
        "subject": "由小可批量打印助手合并生成",
        "creator": "小可批量打印助手",
        "producer": "小可批量打印助手",
    }
    try:
        doc.set_metadata(meta)
    except Exception:
        pass


def _clamp(value, lo, hi, default=None):
    """把设置里的数值夹进安全范围。

    2026-10-11 审计（A7 第 2 条）：界面上的 Spinbox `to=` 只管**箭头点击**，
    直接键入 `999999` / `-5` / `0` 会原样写进设置；而设置文件本身又不做范围校验，
    手改或旧配置同样能绕过去 —— 引擎侧必须自己兜一道。
    """
    try:
        v = float(value)
    except Exception:                                             # noqa: BLE001
        return default
    if v != v:                       # NaN
        return default
    return max(float(lo), min(float(hi), v))


_noted_once: set = set()


def _note_once(msg: str) -> None:
    """同一句提醒一个进程里只说一次（批量几百个文件别刷屏）。"""
    if msg in _noted_once:
        return
    _noted_once.add(msg)
    try:
        from .converters import _warn
        _warn(msg)
    except Exception:                                             # noqa: BLE001
        pass


_MAX_GRAY_PIXELS = 80_000_000      # 约 240 MB（8 位灰度）；超过就按比例降 dpi


def _safe_gray_dpi(page_rect, dpi: float, max_pixels: int = _MAX_GRAY_PIXELS) -> float:
    """给一页的灰度渲染 dpi 设上限：像素总量不超过 `max_pixels`。

    2026-10-11 审计（A7 第 3 条）：dpi 夹到 1200 仍不够 —— 大纸张乘高 dpi 一样爆内存
    （A0 @1200dpi ≈ 31 亿像素 ≈ 3 GB 位图）。这里按实际页尺寸反推安全 dpi。
    """
    try:
        w = max(1.0, float(page_rect.width)) / 72.0
        h = max(1.0, float(page_rect.height)) / 72.0
        d = max(1.0, float(dpi))
    except Exception:                                             # noqa: BLE001
        return dpi
    px = (w * d) * (h * d)
    if px <= max_pixels:
        return dpi
    return max(36.0, d * ((max_pixels / px) ** 0.5))


def source_guard(path: str, password: str = "") -> tuple[str, int | None]:
    """**一次打开**同时拿到两样：禁止打印的原因 + 需要保留的权限位。

    以前 engine 对每个 PDF 文件分别调 `print_forbidden_reason()` 和
    `source_permissions()` —— 同一份文件被 PyMuPDF 打开两遍。本地盘上每次打开也就
    一两毫秒，但用户的文件常常在网络盘/OneDrive 上，**每次打开都是一次远程往返**；
    2026-10-11 剖面实测（40 个文件）每个文件被打开 7 次，其中这两次纯粹是重复。

    返回 `(禁止打印的原因, 权限位或 None)`；原因非空表示不该打印。
    """
    forbidden: str = ""
    perm: int | None = None
    try:
        doc = pymupdf.open(path)
    except Exception:                                             # noqa: BLE001
        return "", None
    try:
        if not doc.is_pdf:
            return "", None
        if doc.needs_pass and password:
            try:
                doc.authenticate(password)
            except Exception:                                     # noqa: BLE001
                pass
        if doc.needs_pass:
            # 打不开的走"要密码/报错"那条流程，这里不下结论
            return "", None
        # 注意：**不能**用 `doc.is_encrypted` 当条件 —— 空用户密码的加密 PDF 会被
        # MuPDF 透明解密，`is_encrypted` 是 False，可权限位照样是受限的
        # （实测 permissions=-3904、允许打印=False）。只要权限位里没有打印位就拒绝。
        bits = int(doc.permissions)
        if not (bits & pymupdf.PDF_PERM_PRINT):
            forbidden = ("这份 PDF 的作者设置了「禁止打印」权限（可能是受控文件），"
                         "本程序不会打印它；如果确实需要，请先取得授权或让对方解除限制。")
        if bits == -1 or (bits & 0xF3C) == 0xF3C:
            perm = None                    # 各项都允许，没什么可保留的
        else:
            perm = bits
        return forbidden, perm
    except Exception:                                             # noqa: BLE001
        return "", None
    finally:
        try:
            doc.close()
        except Exception:                                         # noqa: BLE001
            pass


def print_forbidden_reason(path: str, password: str = "") -> str:
    """作者是否禁止打印这份 PDF？是就返回中文原因，否则返回空串。

    2026-10-11 审计（A2 第 3 条）：程序原来只看 `needs_pass`（"能不能打开"），
    对"能打开、但权限位禁止打印"的 PDF 完全无感 —— 照排照打；而且重新输出的副本
    还会**丢掉限制**（实测 `permissions` 由 -8 变 -4，`允许打印` 由 False 变 True），
    等于把受控文件洗成了一份无限制副本。这里给出明确的拒绝理由。
    """
    return source_guard(path, password)[0]


def source_permissions(path: str, password: str = "") -> int | None:
    """源 PDF 带"限制权限"吗？带就返回那组权限位（输出时保留），否则 None。

    2026-10-11 审计（A2 第 3 条）实测：源文件 `permissions=-8`（允许打印=False），
    而程序另存出来的副本是 `permissions=-4`（允许打印=True）—— 等于把受控文件
    洗成了一份无限制副本。这里把原权限位取出来，输出时尽量带上。
    判断"全开"看的是 2~11 位（打印/修改/复制/批注/表单/无障碍…）。
    """
    return source_guard(path, password)[1]


def save_pdf(doc: pymupdf.Document, path: str, settings=None,
             keep_permissions: int | None = None, fast: bool = False) -> str:
    """保存 PDF。这是所有输出链路的最后一步。

    `fast=True`：**只用于"打完就删"的中间文件**（待打印的临时 PDF）。
    它跳过字体子集化、并把 `garbage` 从 3 降到 0（不重整对象表）。
    2026-10-11 在本机交叉复测（同一份排版后的文档，交替跑三轮取各轮值）：

        100 页：原状 17~20 ms  →  fast 7~11 ms
          3 页：原状  5~10 ms  →  fast 4~7  ms

    省的是"子集化 + 重整对象表"，交付给用户时那两件事不能省（文件会明显变大），
    但待打印的临时文件打完就删，没必要讲究。
    注意**不能**只关压缩却留着子集化：那会重新生成未压缩的字体流，
    实测 99 KB 的 Word 转 PDF 会涨到 421 KB（越省越慢）—— 所以 fast 档
    `deflate` 仍然是 True。
    """
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    # 一旦要加密/保留权限，就不走快档：那两条路径的开销在加密本身，
    # 省这点保存时间不值得为此多冒一次"权限没写上"的风险。
    if fast and keep_permissions is None and not str(
            (settings or {}).get("打开密码", "") or ""):
        kwargs = {"deflate": True, "garbage": 0}
        try:
            tmp_path = os.path.join(os.path.dirname(os.path.abspath(path)) or ".",
                                    f".{os.path.basename(path)}.{os.getpid()}.part")
            doc.save(tmp_path, **kwargs)
            os.replace(tmp_path, path)
            return path
        except Exception:
            # 快档失败就退回正常档重来一次，别让"为了快"变成"存不下来"
            try:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
            except Exception:
                pass
            fast = False
    try:
        # 保存前先做字体子集化：只保留页面真正用到的字形。
        # 对文本/CSV 转出来的 PDF 效果极其明显（整个中文字体被嵌进去时，
        # 45 页文本 PDF 有 11.8 MB、压缩要 0.6 秒；子集化后 0.07 MB、压缩只要 9 毫秒）。
        # 必须放在最后一步——之前不能调，否则后面再加页码/水印会缺字形。
        doc.subset_fonts()
    except Exception:
        pass          # 个别字体子集化失败不影响保存，照常输出
    kwargs = {"deflate": True, "garbage": 3}
    pwd = ""
    if settings:
        pwd = str(settings.get("打开密码", "") or "")
        if pwd:
            kwargs["encryption"] = pymupdf.PDF_ENCRYPT_AES_256
            kwargs["user_pw"] = pwd
            kwargs["owner_pw"] = pwd
    if keep_permissions is not None:
        # 保留源文件的权限限制（审计 A2：别把受控文件洗成无限制副本）。
        # 关键坑：`owner_pw=""` 时 MuPDF **根本不做加密**，权限位会被丢掉
        # （实测 permissions=0 进去、出来还是 -4"全允许"）。所以所有者口令必须非空：
        #   · 用户自己设了「打开密码」→ 就用它当所有者口令（用户自己知道）；
        #   · 没设 → 用一个随机口令，并把它写进本机任务日志，
        #     这样限制对**收件人**生效，而用户本人随时能解锁自己的文件。
        import secrets
        owner = pwd or ("xk" + secrets.token_hex(8))
        kwargs["encryption"] = pymupdf.PDF_ENCRYPT_AES_256
        kwargs["permissions"] = int(keep_permissions)
        kwargs["user_pw"] = pwd
        kwargs["owner_pw"] = owner
        if not pwd:
            _note_once("源文件带权限限制，输出的副本已保留该限制（打开不需要口令）；"
                       f"副本所有者口令「{owner}」已记在本日志里，"
                       "以后要解除限制可以用它")
    try:
        # 先写同目录的临时文件、再原子替换成目标路径（2026-10-11 审计 A3 第 3 条）：
        # 原来直接写最终路径，磁盘写满时会**留下一个几千字节的半截 PDF**，既不清理
        # 也不标记为坏；如果目标文件本来就有，还会被截断毁掉。临时文件方式下，
        # 失败就等于什么都没发生，旧文件原样保留。
        tmp_path = os.path.join(os.path.dirname(os.path.abspath(path)) or ".",
                                f".{os.path.basename(path)}.{os.getpid()}.part")
        doc.save(tmp_path, **kwargs)
        os.replace(tmp_path, path)
    except Exception as exc:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except Exception as cleanup_exc:                           # noqa: BLE001
            from . import errlog
            errlog.note_once("保存 PDF：清理临时文件失败", cleanup_exc)
        # 最常见的情况：这个 PDF 正被阅读器打开着（Windows 上文件被独占），
        # PyMuPDF 抛的是英文的 `FzErrorSystem: cannot save ...` 甚至只有错误码，
        # 用户看不懂、也不知道该怎么办（二轮审查 B7）。
        msg = str(exc)
        low = msg.lower()
        if any(k in low for k in ("no space", "disk full", "enospc", "errno 28",
                                  "空间不足", "磁盘已满")):
            raise ConvertError(
                "保存失败：磁盘空间不足 —— 请清理磁盘（程序的输出目录里也会越攒越多）"
                f"或换一个输出目录后重试。\n  {path}\n（原始错误：{msg[:120]}）") from exc
        if any(k in low for k in ("fzerror", "system", "permission", "denied",
                                  "errno 13", "cannot open", "being used")):
            raise ConvertError(
                "保存失败：目标文件可能正被别的程序打开着，或者这个目录没有写入权限 ——\n"
                f"  {path}\n"
                "请先关掉打开它的阅读器（或换一个输出目录）再重试。"
                f"（原始错误：{msg[:120]}）") from exc
        raise ConvertError(f"保存 PDF 失败：{msg}") from exc
    return path


_TOC_LINE_H = 24.0
_TOC_TOP = 96.0
_TOC_BOTTOM = 70.0


def _toc_capacity(ph: float) -> int:
    """目录页一页能放多少行（按页高算，至少 8 行）。"""
    return max(8, int((ph - _TOC_TOP - _TOC_BOTTOM) / _TOC_LINE_H))


def _make_toc_doc(rows: list, pw: float, ph: float) -> pymupdf.Document:
    """按书签行生成目录页（可能多页）。`rows` 里的页码已由调用方偏移好。"""
    per_page = _toc_capacity(ph)
    doc = pymupdf.open()
    pages = max(1, -(-len(rows) // per_page))
    for pno in range(pages):
        page = doc.new_page(width=pw, height=ph)
        _insert_text_safe(page, (56, 58), "目  录", 20, (0.12, 0.12, 0.12))
        y = _TOC_TOP
        for lvl, title, page_no in rows[pno * per_page:(pno + 1) * per_page]:
            indent = 0.0 if int(lvl) <= 1 else 22.0
            label = str(title)
            if len(label) > 40:
                label = label[:39] + "…"
            _insert_text_safe(page, (56 + indent, y), label, 11, (0.15, 0.15, 0.15))
            num = str(page_no)
            tw = _text_width(num, 11)
            _insert_text_safe(page, (pw - 56 - tw, y), num, 11, (0.15, 0.15, 0.15))
            y += _TOC_LINE_H
    return doc


def merge_docs(docs: Iterable[pymupdf.Document], names: Iterable[str], settings,
               groups: Iterable[str] | None = None, front_extra: int = 0,
               return_front: bool = False):
    """合并多个文档，可选书签、分隔页、每文件后空一页、目录页。

    `groups`：与 names 等长的文件夹标签。开启「书签按文件夹分组」且确实来自
        多个不同文件夹时，书签做成「文件夹 → 文件」两级；否则仍是一级。
    `front_extra`：正文前面**还要插入**的页数（目前是封面）。只影响书签与
        目录里写的页码，不改变正文本身。
    `return_front`：返回 `(doc, front)`，front = 本次插到最前的目录页数
        （不含封面）；调用方写页码时用它算 `skip_front`。

    目录页生成条件：有书签 + 开了「合并时生成目录页」+ **不是小册子**。
    小册子会按骑马订重排每张纸，目录页塞进去只会被打散、页码也对不上。
    """
    out = pymupdf.open()
    toc: list = []
    docs = list(docs)
    names = list(names)
    groups = (list(groups)
              if groups is not None and len(groups) == len(names) else None)
    split = (bool(groups) and bool(settings.get("书签按文件夹分组", False))
             and len(set(groups)) > 1)
    last_group = None
    for idx, (doc, name) in enumerate(zip(docs, names)):
        if doc.page_count == 0:
            continue
        start_page = out.page_count
        if settings.get("合并时插入分隔页", False):
            _draw_separator(out, settings, name)
        out.insert_pdf(doc)
        if settings.get("合并时插入书签", True):
            if split:
                g = str(groups[idx] or "根目录")
                if g != last_group:
                    toc.append([1, g, start_page + 1])
                    last_group = g
                toc.append([2, name, start_page + 1])
            else:
                toc.append([1, name, start_page + 1])
        if settings.get("每文件后空一页", False):
            pw, ph = paper_size_pt(settings.get("纸张", "A4"), False,
                                   settings.get("自定义纸宽毫米", 210.0),
                                   settings.get("自定义纸高毫米", 297.0))
            out.new_page(width=pw, height=ph)
    front = 0
    want_toc = (bool(toc) and bool(settings.get("合并时生成目录页", False))
                and not settings.get("装订成册（小册子）", False))
    if want_toc:
        pw, ph = paper_size_pt(settings.get("纸张", "A4"), False,
                               settings.get("自定义纸宽毫米", 210.0),
                               settings.get("自定义纸高毫米", 297.0))
        if out.page_count:
            r = out[0].rect
            if r.width > 0 and r.height > 0:
                pw, ph = r.width, r.height      # 跟随正文实际纸张（A3 / 横向）
        front = max(1, -(-len(toc) // _toc_capacity(ph)))
    # 书签只加**目录页**偏移：封面是之后才插入的，提前把 front_extra 加进
    # set_toc 会让页码超出当时的页数，PyMuPDF 会把它夹到最后一页（实测：
    # 3 页正文 + 1 页目录，c 的页码 5 被夹成 4，插封面后又 +1 变成 5 —— 错位）。
    # 封面插入页时 PyMuPDF 会自动把所有书签 +1，这里只要保证 set_toc 时
    # 页码还在当前文档范围内即可。
    if front:
        for row in toc:
            row[2] += front
    if want_toc:
        # 目录页上写的页码要含封面（读者看到的是插完封面后的最终页码）
        display = [[lvl, title, page_no + int(front_extra or 0)]
                   for lvl, title, page_no in toc]
        toc_doc = _make_toc_doc(display, pw, ph)
        try:
            out.insert_pdf(toc_doc, start_at=0)
        finally:
            toc_doc.close()
    if toc:
        try:
            out.set_toc(toc)
        except Exception:
            pass
    return (out, front) if return_front else out


def count_pages(path: str) -> int:
    try:
        doc = pymupdf.open(path)
        n = doc.page_count
        doc.close()
        return n
    except Exception:
        return 0
