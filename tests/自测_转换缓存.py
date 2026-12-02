# -*- coding: utf-8 -*-
"""转换结果缓存自测：内容哈希 / 参数指纹不误命中 / 原子落盘 / 清理 / 两条转换路径。

退出码：0 = 全部通过，1 = 有断言失败。
安全约定：不调 Office、不真打印；用假转换函数造 PDF，缓存目录隔离在临时 BP_DATA_DIR。
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
os.chdir(str(BASE))

_TMP = tempfile.mkdtemp(prefix="bp_convcache_")
os.environ.setdefault("BP_DATA_DIR", _TMP)

from app import convcache                                         # noqa: E402
from app.config import CACHE_DIR                                   # noqa: E402

PASSED = 0
FAILED = 0
SKIPPED = 0


def check(name: str, cond: bool, extra: str = ""):
    global PASSED, FAILED
    print(("  [通过] " if cond else "  [失败] ") + name + ((" —— " + extra) if extra else ""))
    if cond:
        PASSED += 1
    else:
        FAILED += 1
    return bool(cond)


def make_pdf(path: Path, text: str = "cache-test") -> str:
    import pymupdf
    doc = pymupdf.open()
    p = doc.new_page()
    p.insert_text((72, 100), text)
    doc.save(str(path))
    doc.close()
    return str(path)


def fresh(name: str, content: bytes = b"source-v1") -> Path:
    p = Path(_TMP) / name
    p.write_bytes(content)
    return p


S1 = {"Excel缩放方式": "原样（保留原设置）", "Excel导出范围": "全部工作表",
      "份数": 1, "纸张": "A4"}

print("=== 0. 准备：隔离缓存目录，关掉自动清理，后面单独测 ===")
# 缓存 key 只认「文件内容 + 类型 + 参数」，**不认路径**。上一轮跑完留在隔离数据目录
# 里的条目会让本轮「第一次转换」直接命中，第 4 节的转换次数断言会集体错位
# （实测表现：calls 一直是 0）。所以开头必须把测试隔离目录里的缓存清空。
# 只动 BP_DATA_DIR 指到的那一份（脚本自己 setdefault 到临时目录），不碰用户真实数据。
for _p in CACHE_DIR.glob("*"):
    try:
        _p.unlink()
    except Exception:                                              # noqa: BLE001
        pass
convcache._CLEANED = True
check("缓存目录在 data/cache/conv 下", str(CACHE_DIR).endswith("cache\\conv")
      or str(CACHE_DIR).endswith("cache/conv"), str(CACHE_DIR))

print("=== 1. key：内容哈希 + 精简参数指纹 ===")
src = fresh("报表.docx")
k1 = convcache.make_key(str(src), "Word", S1)
check("能算出 key", bool(k1) and len(k1) == 64)
check("同一文件同参数 → 同一个 key", k1 == convcache.make_key(str(src), "Word", S1))
check("改份数 / 纸张（排版参数）不影响 key",
      k1 == convcache.make_key(str(src), "Word", dict(S1, 份数=9, 纸张="A3")))
check("改水印 / 打印机（打印参数）不影响 key",
      k1 == convcache.make_key(str(src), "Word",
                               dict(S1, 启用水印=True, 打印机="某台打印机")))
check("改 Excel 缩放方式 → key 变",
      k1 != convcache.make_key(str(src), "Word", dict(S1, Excel缩放方式="缩放到一页")))
check("改 Excel 导出范围 → key 变",
      k1 != convcache.make_key(str(src), "Word", dict(S1, Excel导出范围="仅第一张工作表")))
check("改 PDF 打开密码 → key 变",
      k1 != convcache.make_key(str(src), "Word", dict(S1, PDF打开密码="secret")))
check("口令没有出现在 key 明文里", "secret" not in k1)
src.write_bytes(b"source-v2-modified")
check("源文件内容被原地覆盖 → key 变（inode 不变也不误命中）",
      k1 != convcache.make_key(str(src), "Word", S1))
check("PDF 类文件不缓存", convcache.make_key(str(src), "PDF", S1) is None)
check("不存在的文件不缓存", convcache.make_key(str(Path(_TMP) / "没有.docx"), "Word", S1) is None)
check("同内容不同 kind → key 不同",
      convcache.make_key(str(src), "Word", S1) != convcache.make_key(str(src), "PPT", S1))
check("LO 批量通道与 COM 单文件通道的 key 不互通（防串扰）",
      convcache.make_key(str(src), "Word", S1)
      != convcache.make_key(str(src), "Word", S1, channel="lo-batch"))

print("=== 2. 环境变量开关 ===")
os.environ["BP_DISABLE_CONV_CACHE"] = "1"
check("BP_DISABLE_CONV_CACHE=1 时 make_key 返回 None",
      convcache.make_key(str(src), "Word", S1) is None)
check("关闭后 lookup 也不命中", convcache.lookup(k1 or "x") is None)
os.environ.pop("BP_DISABLE_CONV_CACHE", None)
check("恢复后重新可用", bool(convcache.make_key(str(src), "Word", S1)))

print("=== 3. store / lookup：原子落盘与校验 ===")
out = make_pdf(Path(_TMP) / "转换产物.pdf", "page-one")
key = convcache.make_key(str(src), "Word", S1)
check("store 成功", convcache.store(key, out, {"src": str(src), "kind": "Word"}))
hit = convcache.lookup(key)
check("lookup 命中", bool(hit) and Path(hit).is_file(), str(hit))
import pymupdf                                                      # noqa: E402
_d = pymupdf.open(hit)
check("命中文件是有效的一页 PDF", _d.page_count == 1)
_d.close()
from app.converters import in_scratch                               # noqa: E402
check("缓存路径不在中间目录（engine 不会删它）", not in_scratch(hit))
check("没有留下 .part 半成品", not list(CACHE_DIR.glob("*.part")))
meta = json.loads((CACHE_DIR / (key + ".json")).read_text(encoding="utf-8"))
check("元数据不含源文件全路径", str(src.parent) not in json.dumps(meta, ensure_ascii=False))
check("元数据不含任何口令明文", "secret" not in json.dumps(meta, ensure_ascii=False))
check("元数据记录了版本与页数",
      meta.get("version") == __import__("app.config", fromlist=["APP_VERSION"]).APP_VERSION
      and meta.get("pages") == 1)
(CACHE_DIR / (key + ".json")).unlink()
check("元数据丢了就不敢命中", convcache.lookup(key) is None)
check("坏 PDF（非 PDF）不会被存进缓存",
      convcache.store("b" * 64, str(fresh("坏文件.txt", b"not a pdf")), {}) is False)
check("0 页/打不开的文件不会被当缓存",
      convcache.lookup("b" * 64) is None)

print("=== 3.5 旧版本缓存不命中、且会被清理收走（v3 修的降级产物污染）===")
legacy = "c" * 64
shutil.copyfile(out, str(CACHE_DIR / (legacy + ".pdf")))
(CACHE_DIR / (legacy + ".json")).write_text(
    json.dumps({"key": legacy, "version": convcache.APP_VERSION, "pages": 1},
               ensure_ascii=False), encoding="utf-8")
check("v2 及更早的缓存不会被命中", convcache.lookup(legacy) is None)
r0 = convcache.cleanup()
check("cleanup 把旧版本缓存收走",
      r0["stale"] >= 1 and not (CACHE_DIR / (legacy + ".pdf")).exists(), str(r0))

print("=== 4. to_pdf：真的少转一次，且参数变化立刻失效 ===")
import app.converters as C                                          # noqa: E402
orig_uncached = C._to_pdf_uncached
calls: list = []
counter = [0]


def fake_uncached(s, kind, settings=None):
    calls.append((Path(s).name, kind))
    counter[0] += 1
    return make_pdf(Path(_TMP) / f"fake_{counter[0]}.pdf", f"round{counter[0]}")


C._to_pdf_uncached = fake_uncached
try:
    s2 = fresh("文档A.docx", b"A-content")
    a1 = C.to_pdf(str(s2), "Word", S1)
    check("第一次真的转了一次", len(calls) == 1 and Path(a1).is_file())
    a2 = C.to_pdf(str(s2), "Word", S1)
    check("同参数第二次命中缓存、不再转换", len(calls) == 1 and a2 != a1)
    check("命中返回的是缓存目录里的文件", str(CACHE_DIR) in a2)
    C.to_pdf(str(s2), "Word", dict(S1, 份数=5, 纸张="A3", 启用水印=True))
    check("只改排版/打印参数 → 仍然命中（不白转）", len(calls) == 1)
    C.to_pdf(str(s2), "Word", dict(S1, Excel缩放方式="缩放到一页"))
    check("改了真正影响转换的参数 → 重新转换", len(calls) == 2,
          f"实际转换次数 {len(calls)}（期望 2）")
    C.to_pdf(str(s2), "Word", dict(S1, PDF打开密码="pw"))
    check("改了口令 → 重新转换", len(calls) == 3,
          f"实际转换次数 {len(calls)}（期望 3）")
    before = len(calls)
    C.to_pdf(str(s2), "PDF", S1)
    C.to_pdf(str(s2), "PDF", S1)
    check("PDF 类永远不进缓存（每次都走原逻辑）", len(calls) == before + 2,
          f"实际 {len(calls)}（期望 {before + 2}）")
    s2.write_bytes(b"A-content-CHANGED")
    C.to_pdf(str(s2), "Word", S1)
    check("源文件内容变了 → 不会命中旧缓存", len(calls) == before + 3,
          f"实际 {len(calls)}（期望 {before + 3}）")
finally:
    C._to_pdf_uncached = orig_uncached

print("=== 4.5 后备引擎（LibreOffice 降级）的产物绝不进缓存 ===")
conv_src = (BASE / "app" / "converters.py").read_text(encoding="utf-8")
check("_office_fallback 会给本次转换打降级标记",
      "_mark_fallback()" in conv_src)
check("to_pdf 按降级标记跳过写缓存",
      'getattr(_CONV_STATE, "fallback", False)' in conv_src)
_metas = list(CACHE_DIR.glob("*.json"))
check("新写入的缓存元数据都带 schema",
      bool(_metas) and all(json.loads(m.read_text(encoding="utf-8")).get("schema")
                           == convcache.SCHEMA for m in _metas))


def fake_fallback(s, kind, settings=None):
    C._mark_fallback()
    return make_pdf(Path(_TMP) / "降级产物.pdf", "lo-version")


C._to_pdf_uncached = fake_fallback
try:
    fb = fresh("降级来的表格.xlsx", b"lo-source")
    n_before = len(list(CACHE_DIR.glob("*.json")))
    C.to_pdf(str(fb), "Excel", S1)
    check("降级转换确实没写缓存",
          len(list(CACHE_DIR.glob("*.json"))) == n_before,
          f"之前 {n_before} 条，现在 {len(list(CACHE_DIR.glob('*.json')))} 条")
finally:
    C._to_pdf_uncached = orig_uncached

print("=== 5. 批量旁路接线（libreoffice_batch 不走 to_pdf）===")
eng = (BASE / "app" / "engine.py").read_text(encoding="utf-8")
check("engine 在批量预转换里查缓存（独立通道，不与 to_pdf 串扰）",
      'convcache.make_key(it.path, kind, s, channel="lo-batch")' in eng
      and "convcache.lookup(ck)" in eng)
check("engine 在批量成功后写缓存", "convcache.store(ck, path" in eng)
check("缓存命中项不会进 jobs", "self._prebaked[i] = hit" in eng)
check("config 建缓存目录", "CACHE_DIR" in (BASE / "app" / "config.py").read_text(encoding="utf-8"))

print("=== 6. cleanup：过期 / 超额 / 孤儿 ===")
for p in CACHE_DIR.glob("*"):
    try:
        p.unlink()
    except Exception:
        pass
old_src = fresh("旧文件.docx", b"old")
old_key = convcache.make_key(str(old_src), "Word", S1)
old_pdf = make_pdf(Path(_TMP) / "旧产物.pdf")
convcache.store(old_key, old_pdf, {"src": str(old_src)})
new_src = fresh("新文件.docx", b"new")
new_key = convcache.make_key(str(new_src), "Word", S1)
new_pdf = make_pdf(Path(_TMP) / "新产物.pdf")
convcache.store(new_key, new_pdf, {"src": str(new_src)})
old_time = time.time() - 20 * 86400
for suffix in (".pdf", ".json"):
    os.utime(str(CACHE_DIR / (old_key + suffix)), (old_time, old_time))
r = convcache.cleanup(max_age_days=14, max_mb=512)
check("20 天前的缓存被清掉", r["expired"] == 1, str(r))
check("新缓存还在", (CACHE_DIR / (new_key + ".pdf")).is_file())

# 2026-12-01 审查 P3：store() 是先落 PDF、再写元数据。另一个实例在这两步之间
# 调 cleanup 时，不能把这份"刚出现、还没有元数据"的 PDF 当孤儿删掉。
orphan = CACHE_DIR / ("orphan" + ".pdf")
shutil.copyfile(new_pdf, orphan)
r_grace = convcache.cleanup(max_age_days=14, max_mb=512)
check("刚出现的孤儿不删（可能是别的实例正在写）",
      r_grace["orphan"] == 0 and orphan.exists(), str(r_grace))
stale_orphan = time.time() - convcache.ORPHAN_GRACE_SECONDS - 60
os.utime(str(orphan), (stale_orphan, stale_orphan))
r_orphan = convcache.cleanup(max_age_days=14, max_mb=512)
check("超过宽限期的孤儿 pdf 才被清掉",
      r_orphan["orphan"] == 1 and not orphan.exists(), str(r_orphan))
r2 = convcache.cleanup(max_age_days=9999, max_mb=0)
check("超额时按最旧优先清理", r2["oversize"] >= 1 and convcache.stats()["条数"] == 0,
      str(r2))
check("stats 能读", isinstance(convcache.stats()["字节"], int))

shutil.rmtree(_TMP, ignore_errors=True)
print(f"\n结果：通过 {PASSED}，失败 {FAILED}，跳过 {SKIPPED}")
sys.exit(1 if FAILED else 0)
