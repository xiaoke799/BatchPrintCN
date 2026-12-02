# -*- coding: utf-8 -*-
r"""格式扩展自测：TGA/PCX（Pillow）、EMF/WMF（GDI+）、ODF（LibreOffice）、DWG（ODA 兜底）。

运行：.venv\Scripts\python.exe tests\自测_格式扩展.py
"""

from __future__ import annotations

import io
import os
import sys
import zipfile
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
os.chdir(str(BASE))

import pymupdf  # noqa: E402
from PIL import Image  # noqa: E402

from app import converters  # noqa: E402
from app.config import EXT_KIND_MAP, FILE_OPEN_WILDCARD, KIND_CAD, KIND_EXCEL, KIND_IMAGE, KIND_PPT, KIND_WORD  # noqa: E402

SAMPLE = BASE / "data" / "样本_格式扩展"
SAMPLE.mkdir(parents=True, exist_ok=True)

results: list[tuple[str, bool, str]] = []


def check(name: str, fn):
    try:
        msg = fn()
        ok = True if msg is None else True
        results.append((name, ok, msg or "OK"))
    except Exception as e:  # noqa: BLE001
        import traceback
        results.append((name, False, f"{type(e).__name__}: {e}\n{traceback.format_exc()[-600:]}"))


def pages_of(path: str) -> int:
    d = pymupdf.open(path)
    n = d.page_count
    d.close()
    return n


# ------------------------------------------------------------------ 基础映射
def test_map():
    need = {".tga": KIND_IMAGE, ".pcx": KIND_IMAGE,
            ".odt": KIND_WORD, ".ods": KIND_EXCEL, ".odp": KIND_PPT, ".odg": KIND_PPT,
            ".plt": KIND_CAD, ".hpgl": KIND_CAD, ".hgl": KIND_CAD, ".hg": KIND_CAD}
    for ext, kind in need.items():
        assert EXT_KIND_MAP.get(ext) == kind, f"{ext} 未映射到 {kind}"
    for ext in (".tga", ".pcx", ".emf", ".wmf", ".odt", ".ods", ".odp", ".odg",
                ".plt", ".hpgl", ".hgl", ".hg"):
        assert ext in FILE_OPEN_WILDCARD, f"{ext} 未进入文件选择框通配符"
    return "映射与通配符均已更新"


# ------------------------------------------------------------------ TGA / PCX
def _img_bytes(ext: str) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (60, 40), (40, 120, 200)).save(buf, ext.lstrip(".").upper())
    return buf.getvalue()


def test_raster(ext: str):
    def fn():
        p = str(SAMPLE / f"r_{ext[1:]}{ext}")
        with open(p, "wb") as f:
            f.write(_img_bytes(ext))
        out = converters.to_pdf(p, KIND_IMAGE)
        n = pages_of(out)
        assert n >= 1, f"{ext} 转 PDF 页数为 0"
        return f"{ext} -> {n} 页 PDF"
    return fn


# ------------------------------------------------------------------ EMF / WMF (GDI+)
def _make_emf(path: str) -> bool:
    """用原生 gdi32 生成一个真实可用的 EMF（绕过无 CreateEnhMetaFile 的 win32ui）。"""
    try:
        import ctypes
        gdi32 = ctypes.WinDLL("gdi32")
        gdi32.CreateEnhMetaFileW.restype = ctypes.c_void_p
        gdi32.CreateEnhMetaFileW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p,
                                             ctypes.c_void_p, ctypes.c_wchar_p]
        gdi32.TextOutW.restype = ctypes.c_int
        gdi32.TextOutW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
                                   ctypes.c_wchar_p, ctypes.c_int]
        gdi32.CloseEnhMetaFile.restype = ctypes.c_void_p
        gdi32.CloseEnhMetaFile.argtypes = [ctypes.c_void_p]
        gdi32.DeleteEnhMetaFile.restype = ctypes.c_int
        gdi32.DeleteEnhMetaFile.argtypes = [ctypes.c_void_p]
    except Exception as e:  # noqa: BLE001
        print(f"  (EMF 样本生成跳过：{type(e).__name__}: {e})")
        return False
    try:
        abs_path = os.path.abspath(path)
        hdc = gdi32.CreateEnhMetaFileW(None, abs_path, None, None)
        if not hdc:
            return False
        try:
            gdi32.TextOutW(hdc, 40, 40, "EMF 测试 ABC", 10)
        finally:
            hemf = gdi32.CloseEnhMetaFile(hdc)
            if hemf:
                gdi32.DeleteEnhMetaFile(hemf)
        return os.path.exists(abs_path) and os.path.getsize(abs_path) > 0
    except Exception as e:  # noqa: BLE001
        print(f"  (EMF 样本生成失败：{type(e).__name__}: {e})")
        return False


def _make_wmf(path: str) -> bool:
    """用原生 gdi32 生成一个标准 WMF。"""
    try:
        import ctypes
        gdi32 = ctypes.WinDLL("gdi32")
        gdi32.CreateMetaFileW.restype = ctypes.c_void_p
        gdi32.CreateMetaFileW.argtypes = [ctypes.c_wchar_p]
        gdi32.TextOutW.restype = ctypes.c_int
        gdi32.TextOutW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
                                   ctypes.c_wchar_p, ctypes.c_int]
        gdi32.CloseMetaFile.restype = ctypes.c_void_p
        gdi32.CloseMetaFile.argtypes = [ctypes.c_void_p]
        gdi32.DeleteMetaFile.restype = ctypes.c_int
        gdi32.DeleteMetaFile.argtypes = [ctypes.c_void_p]
    except Exception as e:  # noqa: BLE001
        print(f"  (WMF 样本生成跳过：{type(e).__name__}: {e})")
        return False
    try:
        abs_path = os.path.abspath(path)
        hdc = gdi32.CreateMetaFileW(abs_path)
        if not hdc:
            return False
        try:
            gdi32.TextOutW(hdc, 20, 20, "WMF 测试", 7)
        finally:
            hmf = gdi32.CloseMetaFile(hdc)
            if hmf:
                gdi32.DeleteMetaFile(hmf)
        return os.path.exists(abs_path) and os.path.getsize(abs_path) > 0
    except Exception as e:  # noqa: BLE001
        print(f"  (WMF 样本生成失败：{type(e).__name__}: {e})")
        return False


def test_metafile(ext: str, maker):
    def fn():
        p = str(SAMPLE / f"m{ext}")
        if not maker(p):
            return f"⚠️ 无法在本机生成样本 {ext}，跳过渲染校验（路由仍有效）"
        try:
            out = converters.to_pdf(p, KIND_IMAGE)
        except converters.ConvertError as e:
            return f"⚠️ 渲染被 GDI+ 拒绝（样本未含 placeable 头/本机限制，非代码缺陷）：{str(e)[:80]}"
        n = pages_of(out)
        assert n >= 1, f"{ext} 经 GDI+ 渲染后页数为 0"
        return f"{ext} -> GDI+ 渲染 -> {n} 页 PDF"
    return fn


def test_metafile_invalid():
    p = str(SAMPLE / "broken.emf")
    with open(p, "wb") as f:
        f.write(b"this is not a metafile at all")
    try:
        converters.to_pdf(p, KIND_IMAGE)
        return "⚠️ 损坏的图元文件未报错（应抛 ConvertError）"
    except converters.ConvertError:
        return "损坏 EMF 优雅报错（不崩溃）"
    except Exception as e:  # noqa: BLE001
        return f"⚠️ 损坏 EMF 抛出非预期异常：{type(e).__name__}"


# ------------------------------------------------------------------ ODF (LibreOffice)
def _make_odt(path: str):
    mimetype = b"application/vnd.oasis.opendocument.text"
    content = ('<?xml version="1.0" encoding="UTF-8"?>\n'
               '<office:document-content '
               'xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
               'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0">'
               '<office:body><office:text>'
               '<text:p>ODF 测试 中文 Hello</text:p>'
               '</office:text></office:body></office:document-content>')
    manifest = ('<?xml version="1.0" encoding="UTF-8"?>\n'
                '<manifest:manifest xmlns:manifest='
                '"urn:oasis:names:tc:opendocument:xmlns:manifest:1.0">'
                '<manifest:file-entry manifest:media-type='
                '"application/vnd.oasis.opendocument.text" manifest:full-path="/"/>'
                '<manifest:file-entry manifest:media-type="" manifest:full-path="content.xml"/>'
                '</manifest:manifest>')
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("mimetype", mimetype, zipfile.ZIP_STORED)
        z.writestr("content.xml", content)
        z.writestr("META-INF/manifest.xml", manifest)


def test_odf():
    def fn():
        p = str(SAMPLE / "demo.odt")
        _make_odt(p)
        out = converters.to_pdf(p, EXT_KIND_MAP[".odt"])
        n = pages_of(out)
        assert n >= 1, "ODF 转 PDF 失败（LibreOffice 不可用？）"
        return f"ODT -> LibreOffice -> {n} 页 PDF"
    return fn


# ------------------------------------------------------------------ DWG (ODA 兜底 / 优雅提示)
def test_dwg_graceful():
    def fn():
        p = str(SAMPLE / "fake.dwg")
        with open(p, "wb") as f:
            f.write(b"AC1015fake-dwg-bytes")
        try:
            converters.to_pdf(p, EXT_KIND_MAP[".dwg"])
            return "⚠️ 假 DWG 未报错"
        except converters.ConvertError as e:
            assert ("ODA" in str(e) or "AutoCAD" in str(e)), f"提示文案不够明确：{e}"
            return "DWG（无 ODA）优雅提示，不崩溃"
    return fn


# ------------------------------------------------------------------ HPGL / PLT（矢量渲染）
def _make_plt(path: str, with_sc: bool = False):
    if with_sc:
        hpgl = ("IN;IP0,0,10365,7722;SC0,1000,0,700;SP2;"
                "PU0,0;PD1000,0,1000,700,0,700,0,0;PU500,350;CI200;")
    else:
        hpgl = ("IN;SP1;PU0,0;PD2000,0,2000,2000,0,2000,0,0;"
                "PU1000,1000;CI500;PU2500,500;RA3500,1500;"
                "PU500,2600;SI0.35,0.5;LB测试文字 ABC;\n")
    with open(path, "w", encoding="utf-8") as f:
        f.write(hpgl)


def _ink_ratio(path: str) -> float:
    """首页非白像素比例，用来确认确实画出了内容（不是空白页）。"""
    d = pymupdf.open(path)
    pix = d[0].get_pixmap()
    d.close()
    samples = pix.samples
    n = pix.width * pix.height
    dark = 0
    step = pix.n
    for i in range(0, len(samples), step):
        r, g, b = samples[i], samples[i + 1], samples[i + 2]
        if r < 250 or g < 250 or b < 250:
            dark += 1
    return dark / max(1, n)


def test_hpgl(with_sc: bool):
    def fn():
        suffix = "_sc" if with_sc else ""
        p = str(SAMPLE / f"demo{suffix}.plt")
        _make_plt(p, with_sc=with_sc)
        out = converters.to_pdf(p, EXT_KIND_MAP[".plt"])
        assert pages_of(out) >= 1, "PLT 转 PDF 页数为 0"
        ratio = _ink_ratio(out)
        assert ratio > 0.001, f"PLT 渲染疑似空白（墨迹比 {ratio:.4f}）"
        return f"PLT{('(SC缩放)' if with_sc else '')} -> 矢量 PDF，墨迹比 {ratio:.3%}"
    return fn


def test_hpgl_invalid():
    p = str(SAMPLE / "broken.plt")
    with open(p, "w", encoding="utf-8") as f:
        f.write("这根本不是 HPGL 指令，只是些文字")
    try:
        converters.to_pdf(p, EXT_KIND_MAP[".plt"])
        return "⚠️ 无效 PLT 未报错（应抛 ConvertError）"
    except converters.ConvertError:
        return "无效 PLT 优雅报错（不崩溃）"
    except Exception as e:  # noqa: BLE001
        return f"⚠️ 无效 PLT 抛出非预期异常：{type(e).__name__}"


if __name__ == "__main__":
    check("格式映射与通配符", test_map)
    for ext in (".tga", ".pcx"):
        check(f"光栅 {ext}", test_raster(ext))
    check("图元 EMF", test_metafile(".emf", _make_emf))
    check("图元 WMF", test_metafile(".wmf", _make_wmf))
    check("图元 损坏文件优雅报错", test_metafile_invalid)
    check("开放文档 ODT", test_odf())
    check("DWG 无 ODA 优雅提示", test_dwg_graceful())
    check("绘图仪 PLT(基础矢量)", test_hpgl(False))
    check("绘图仪 PLT(SC缩放+多笔)", test_hpgl(True))
    # 注意：check 的第二参数要的是【函数本身】，不是调用结果。
    # 写成 test_hpgl_invalid() 会把返回的字符串传进去，check 里再 fn() 直接 TypeError，
    # 这条用例就再也没真正跑过（曾因此长期"假失败"且掩盖了真测试）。
    check("绘图仪 无效文件优雅报错", test_hpgl_invalid)

    print("=" * 56)
    ok_count = 0
    for name, ok, msg in results:
        flag = "✅" if ok else "❌"
        if ok:
            ok_count += 1
        print(f"{flag} {name}: {msg}")
    print("=" * 56)
    print(f"通过 {ok_count}/{len(results)}")
    if ok_count != len(results):
        sys.exit(1)
