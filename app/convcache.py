# -*- coding: utf-8 -*-
"""转换结果文件级缓存：同一份源文件 + 同样的转换参数，隔天再打不再重转 Office。

设计要点（都是踩过的坑，别改回去）：
  · **key 用文件内容的 SHA-256**，不用路径 / inode / mtime：源文件被原地覆盖保存时
    inode 不变、mtime 也可能被保留，只有内容哈希能发现它变了。
  · **参数指纹只取真正影响转换结果的 3 个键**（Excel 缩放 / 导出范围 / PDF 口令），
    不照抄预览缓存的「整份 settings」：否则改份数、改打印机、改水印都会白白重转。
    口令不落明文，只把它的哈希放进 key。
  · **PDF 类文件不缓存**：`from_pdf` 未加密时直接返回用户原文件，缓存等于复制用户
    文件；而且总入口的「后缀 .pdf 其实内容是图片」探测也不能被绕过。
  · 缓存放 `data\\cache\\conv\\`（独立目录）：不能放 SCRATCH_DIR —— 那里的文件会被
    engine 判为中间文件「用完即删」；也不能放 data\\temp —— 启动清理会删 >24h 残留。
  · **原子落盘 + 校验页数**：只缓存 `to_pdf` 成功返回、且能打开、页数 > 0 的产物；
    写 `.part` 再 `os.replace`，绝不把半成品当命中。
  · `in_scratch()` 对缓存路径返回 False，engine 不会把它登记进清理清单，也不会删。
  · **schema 版本**：改缓存格式就升 `SCHEMA`，旧条目 key 自然失配、并在首次清理时
    直接收走。v3 的由来：v2 之前「后备引擎 LibreOffice 的降级产物」也会被缓存，
    Excel 列宽不足时中文被截成 ####，之后每次都命中这份次品。现在降级产物不进
    缓存（converters.to_pdf 判断 `_CONV_STATE.fallback`），旧的一律清掉。

关闭方式：环境变量 `BP_DISABLE_CONV_CACHE=1`（排障用）。缓存按「最近使用」保留
14 天 / 512 MB，第一次用到时同步清一次（不拖慢启动、也不会和 lookup 抢文件）。
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import threading
import time
import uuid
from pathlib import Path

from .config import APP_VERSION, CACHE_DIR

# 缓存格式版本：改动 key 组成 / 元数据含义时 +1，旧条目自动失效并被清理。
SCHEMA = 3
MAX_AGE_DAYS = 14
MAX_MB = 512
# 没有元数据的 PDF 至少"活"这么久才允许当孤儿清掉（秒）。
# store() 是先落 PDF、再写元数据，两步之间另一个实例的 cleanup 会把它当孤儿
# 删掉（2026-12-01 审查 P3）。缓存按天过期，孤儿晚 10 分钟清没有任何损失。
ORPHAN_GRACE_SECONDS = 600
_MB = 1024 * 1024
_HASH_CHUNK = 1024 * 1024

# 真正影响 to_pdf 输出的设置（其余都是排版/打印阶段的参数，不进指纹）
_FIT_KEY = "Excel缩放方式"
_SCOPE_KEY = "Excel导出范围"
_PWD_KEY = "PDF打开密码"
_DEFAULT_FIT = "原样（保留原设置）"
_DEFAULT_SCOPE = "全部工作表"

_LOCK = threading.Lock()
_CLEANED = False
_DISABLED_ENV = "BP_DISABLE_CONV_CACHE"


def enabled() -> bool:
    return str(os.environ.get(_DISABLED_ENV, "")).strip().lower() not in ("1", "true", "是")


def ensure_dir() -> Path:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    return CACHE_DIR


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(_HASH_CHUNK)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _params(settings, fit=None, first_only=None) -> dict:
    def get(key, default):
        if settings is None:
            return default
        try:
            v = settings.get(key, default)
        except Exception:
            return default
        return default if v in (None, "") else str(v)

    f = str(fit) if fit is not None else get(_FIT_KEY, _DEFAULT_FIT)
    if first_only is not None:
        scope = "仅第一张工作表" if first_only else _DEFAULT_SCOPE
    else:
        scope = get(_SCOPE_KEY, _DEFAULT_SCOPE)
    pwd = get(_PWD_KEY, "")
    # 口令只参与指纹，绝不明文写进元数据/日志
    pwd_hash = hashlib.sha256(pwd.encode("utf-8")).hexdigest()[:16] if pwd else ""
    return {"fit": f, "scope": scope, "pwd": pwd_hash}


def make_key(src: str, kind: str, settings=None, *, fit=None, first_only=None,
             channel: str = "auto") -> str:
    """算出缓存键；返回 None 表示「这个不该缓存」（不影响正常转换）。

    `channel` 必须区分「to_pdf 单文件主路径（auto）」和「libreoffice_batch
    批量旁路（lo-batch）」：同一个 xlsx 用 Excel COM 和用 LibreOffice 转出来的
    PDF **并不等价**（2026-11-17 回归实测：混用会让 Excel 中文渲染结果串到
    COM 路径上，测试里表现为中文丢字）。
    """
    if not enabled() or kind == "PDF":
        return None
    try:
        p = Path(src)
        if not p.is_file():
            return None
        st = p.stat()
        payload = {
            "v": SCHEMA,
            "app": APP_VERSION,
            "sha256": _sha256_file(str(p)),
            "size": st.st_size,
            "kind": str(kind),
            "ext": p.suffix.lower(),
            "params": _params(settings, fit, first_only),
            "channel": str(channel),
        }
        raw = json.dumps(payload, sort_keys=True, ensure_ascii=False,
                         separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()
    except Exception:                                              # noqa: BLE001
        return None     # 读不到/占用中：这次就不缓存，照常转换


def _paths(key: str) -> tuple[Path, Path]:
    return CACHE_DIR / (key + ".pdf"), CACHE_DIR / (key + ".json")


def lookup(key: str) -> str | None:
    """命中就返回可直接当 PDF 用的路径；任何异常都当作未命中（绝不抛给调用方）。"""
    if not key or not enabled():
        return None
    _ensure_cleaned()
    pdf, meta = _paths(key)
    try:
        if not (pdf.is_file() and meta.is_file() and pdf.stat().st_size > 0):
            return None
        data = json.loads(meta.read_text(encoding="utf-8"))
        if (data.get("schema") != SCHEMA or data.get("key") != key
                or data.get("version") != APP_VERSION):
            return None
        # 只读打开校验：防止上次进程被强杀留下半截文件
        import pymupdf
        doc = pymupdf.open(str(pdf))
        pages = doc.page_count
        is_pdf = bool(doc.is_pdf)
        doc.close()
        # pymupdf 也能把 .txt / .xps 当文档打开且页数为 1，
        # 必须确认它真是 PDF，否则会把「转换失败留下的文本」当缓存命中
        if pages < 1 or not is_pdf:
            return None
        # 命中即刷新 mtime：清理按「最近使用」算，常打的文件不该被过期清掉
        try:
            os.utime(str(pdf), None)
        except Exception:
            pass
        return str(pdf)
    except Exception:                                              # noqa: BLE001
        return None


def store(key: str, pdf_path: str, meta: dict | None = None) -> bool:
    """把一次成功转换的产物复制进缓存。原子写；失败一律静默（缓存是增值功能）。"""
    if not key or not enabled():
        return False
    _ensure_cleaned()
    try:
        import pymupdf
        doc = pymupdf.open(str(pdf_path))
        pages = doc.page_count
        is_pdf = bool(doc.is_pdf)
        doc.close()
        if pages < 1 or not is_pdf:
            return False
        ensure_dir()
        pdf, metaf = _paths(key)
        part = CACHE_DIR / (f".{key}.{os.getpid()}.{uuid.uuid4().hex[:8]}.part")
        with _LOCK:
            try:
                shutil.copyfile(str(pdf_path), str(part))
                os.replace(str(part), str(pdf))
            except Exception:                                      # noqa: BLE001
                try:
                    part.unlink()
                except Exception:
                    pass
                return False
            data = dict(meta or {})
            data.update({"key": key, "version": APP_VERSION, "schema": SCHEMA,
                         "created": time.time(), "pages": pages})
            # 元数据里不存源文件全路径，只存文件名（诊断包会收 data 下的文件）
            if "src" in data:
                data["src"] = Path(str(data["src"])).name
            tmp = CACHE_DIR / (f".{key}.{os.getpid()}.json.part")
            try:
                tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                               encoding="utf-8")
                os.replace(str(tmp), str(metaf))
            except Exception:                                      # noqa: BLE001
                try:
                    tmp.unlink()
                except Exception:
                    pass
                return False
        return True
    except Exception:                                              # noqa: BLE001
        return False


def cleanup(max_age_days: float = MAX_AGE_DAYS, max_mb: float = MAX_MB) -> dict:
    """清掉过期/超额的缓存，并顺手收走没有元数据的孤儿 pdf。返回统计。"""
    out = {"expired": 0, "oversize": 0, "orphan": 0, "stale": 0,
           "bytes": 0, "kept": 0}
    try:
        ensure_dir()
        cutoff = time.time() - max_age_days * 86400
        live: list[tuple[float, int, Path, Path]] = []
        for metaf in CACHE_DIR.glob("*.json"):
            pdf = CACHE_DIR / (metaf.stem + ".pdf")
            # 旧版本 / 损坏 / 对不上 key 的元数据：key 已经不可能匹配，留着只会占位
            # 和误导。v3 之前可能存着 LibreOffice 降级产物，这里一次性收走。
            try:
                old = json.loads(metaf.read_text(encoding="utf-8"))
                ok = (old.get("schema") == SCHEMA and old.get("key") == metaf.stem
                      and old.get("version") == APP_VERSION)
            except Exception:                                      # noqa: BLE001
                ok = False
            if not ok:
                _unlink_pair(pdf, metaf)
                out["stale"] += 1
                continue
            try:
                mtime = pdf.stat().st_mtime if pdf.is_file() else metaf.stat().st_mtime
                size = pdf.stat().st_size if pdf.is_file() else 0
            except OSError:
                mtime, size = 0.0, 0
            if mtime < cutoff:
                _unlink_pair(pdf, metaf)
                out["expired"] += 1
                out["bytes"] += size
                continue
            live.append((mtime, size, pdf, metaf))
        for pdf in CACHE_DIR.glob("*.pdf"):
            metaf = CACHE_DIR / (pdf.stem + ".json")
            if metaf.is_file():
                continue
            try:
                # 别的实例可能刚把 PDF 落盘、元数据还在写（store 的两步之间）。
                # 太新的"孤儿"一律当成"正在写"，留给下次清理 —— 否则会把人家
                # 刚存好的缓存删掉，白丢一次转换（2026-12-01 审查 P3）。
                if time.time() - pdf.stat().st_mtime < ORPHAN_GRACE_SECONDS:
                    continue
                if metaf.is_file():          # 再确认一次，缩小竞态窗口
                    continue
                size = pdf.stat().st_size
                pdf.unlink()
                out["orphan"] += 1
                out["bytes"] += size
            except Exception:
                pass
        total = sum(row[1] for row in live)
        if total > max_mb * _MB:
            for mtime, size, pdf, metaf in sorted(live, key=lambda r: r[0]):
                if total <= max_mb * _MB:
                    break
                _unlink_pair(pdf, metaf)
                out["oversize"] += 1
                out["bytes"] += size
                total -= size
        out["kept"] = sum(1 for row in live
                          if row[2].is_file() and row[3].is_file())
    except Exception:                                              # noqa: BLE001
        pass
    return out


def _unlink_pair(pdf: Path, metaf: Path) -> None:
    for p in (pdf, metaf):
        try:
            p.unlink()
        except Exception:
            pass


def stats() -> dict:
    """给自测/报告用：条目数与占用体积。"""
    try:
        pdfs = list(CACHE_DIR.glob("*.pdf"))
        return {"条数": len(pdfs), "字节": sum(p.stat().st_size for p in pdfs)}
    except Exception:
        return {"条数": 0, "字节": 0}


def _ensure_cleaned() -> None:
    """每进程只清一次，并且**在第一次查/存之前同步做完**。

    不能放后台线程：那样可能出现「lookup 刚确认文件在 → 清理线程把它删了 →
    engine 打开时文件没了」。同步做只在首个文件上多花几毫秒，换来零竞态。
    """
    global _CLEANED
    if _CLEANED:
        return
    with _LOCK:
        if _CLEANED:
            return
        _CLEANED = True
    try:
        cleanup()
    except Exception:                                              # noqa: BLE001
        pass
