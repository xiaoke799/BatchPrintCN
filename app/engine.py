# -*- coding: utf-8 -*-
"""任务执行引擎：转换 → 排版 → 合并/输出/打印。"""

from __future__ import annotations

import contextlib
import os
import shutil
import time
import traceback
from datetime import datetime
from pathlib import Path

import pymupdf

from . import config, converters, pdfops, printer
from .config import (KIND_EXCEL, MM_TO_PT, OUT_DIR, SCRATCH_DIR, TMP_DIR,
                     load_history, save_history)
from .models import FileItem, JobResult, PrintSettings
from .utils import (MAX_PATH, clamp_copies, fit_output_path, low_disk_note, path_too_long,
                    safe_filename, unique_path)

# 攒够这么多个待打印文件就提交一次（一个 SumatraPDF 进程打多个文件）。
# 不设成无限大是因为每个待打印文件都要先落盘，攒太多会白白占磁盘。
PRINT_BATCH_MAX = 20
# **第一批**只攒这么多就先交出去：让打印机早点开始出纸，别让用户干等满 20 个文件
# 转换完（Office 转换一个要 1~3 秒，攒满就是半分钟没动静）。之后仍按 20 个一批。
PRINT_BATCH_FIRST = 6

# 批量预转换一次交给 LibreOffice 的文件数（见 Engine._prebake_office）。
# 不设太大：一批里混进一个坏文件时，超时是按整批算的；也不设太小，
# 不然冷启动省不下来（每批一次冷启动）。20~30 之间都合适。
_PREBAKE_CHUNK = 24

# 真正会把作业提交给打印机的输出方式。只有这几类才允许做「打印后处理」
# （移动/复制/删除源文件），因为那几项的动作语义是"打印完之后"。
_PRINTING_MODES = ("发送到打印机", "合并为一个 PDF 并打印")
# 把全部文件合成一个 PDF 的输出方式
_MERGE_MODES = ("合并打印到同一个 PDF 文件", "合并为一个 PDF 并打印")
# 按输入文件夹分组、每个文件夹合成一个 PDF（2026-12-01 新增）
_FOLDER_MERGE_MODE = "每个文件夹合并成一个 PDF"


class JobCancelled(Exception):
    pass


def _copies_for_driver(copies: int, baked: int) -> int:
    """份数已经折进 PDF 时，交给驱动/SumatraPDF 的份数必须是 **1**。

    2026-10-11 审计（A1：「份数被算两遍」）：`逐份方式=按页`（以及合并模式的按文档
    逐份）会把份数**复制进 PDF 内容**，而 `-print-settings` 里又照发 `Nx` →
    每页实际出 N×N 份：实测 3 页文档打 3 份，提交给 SumatraPDF 的临时 PDF 本身
    已经 9 页、令牌还是 `3x`，于是每页出 9 份＝27 张纸（用户要 3 份）。
    `baked > 1` 说明份数已经在 PDF 里了，那份数只能交给**其中一套**机制。
    """
    try:
        if int(baked) > 1:
            return 1
        return max(1, int(copies))
    except Exception:                                             # noqa: BLE001
        return 1


def _layout_is_noop(settings, copies_eff: int = 1, page_copies: int = 1) -> bool:
    """这一份文件的排版参数"什么都没改"吗？是就不用重排一遍。

    2026-10-11 速度实测（本机）：`layout_pdf` 是打印链路上**最贵**的一步 ——
    100 页的 PDF 重排一遍约 117 毫秒，而"纸张=跟随原文件 + 无水印/页眉页脚/
    拼版/旋转/灰度/页码范围"时，重排出来的内容和原文件**一模一样**，
    这 117 毫秒纯属白花。大批量（几百个文件）时它是最主要的等待来源。

    判定必须保守：任何一项会改动页面的参数开着，就老老实实重排。
    拿不准的地方一律返回 False（宁可慢一点，也不能出不同的结果）。
    """
    try:
        # 纸张固定成具体纸型时，程序要把每页重排到那张纸上（不是原样）
        if str(settings.get("纸张", "A4")) != "跟随原文件":
            return False
        # 拼版：把多页摆到一张纸上
        if int(settings.get("每张纸页数", 1) or 1) != 1:
            return False
        if int(settings.get("旋转角度", 0) or 0) != 0:
            return False
        # 黑白要把每一页栅格化成灰度位图（逐页渲染，天生慢，但那是用户要的）
        if str(settings.get("色彩", "彩色")) != "彩色":
            return False
        # 页码范围：写了就不是"全部页"
        if str(settings.get("页码范围", "") or "").strip():
            return False
        if bool(settings.get("跳过空白页", False)):
            return False
        if bool(settings.get("启用水印", False)):
            return False
        # 页眉页脚是在排版那一步画上去的
        if bool(settings.get("启用页眉页脚", False)):
            return False
        # 份数已经折进内容里的话，页面数会变，不能算"没改"
        if max(1, int(copies_eff or 1)) > 1 or max(1, int(page_copies or 1)) > 1:
            return False
    except Exception:                                             # noqa: BLE001
        return False
    return True


def _pdf_unprintable_reason(path: str) -> str:
    """这个待打印的 PDF 能不能交给 SumatraPDF？能则返回空串，不能则返回人话原因。

    为什么要在**提交整批之前**查一遍：批量提交是一次进程调用打多个文件，
    其中一个打不开就整批失败，之后我们回退成逐个重试 —— 而"整批失败"时
    前面的文件可能已经进了打印队列，重试就会重复出纸（白纸白墨，用户最恼火）。
    提前挑出坏的，批次里只剩能打的，这条风险就基本不会触发。
    """
    try:
        if not os.path.exists(path):
            return "中间 PDF 不在了（可能被杀毒软件拦了或磁盘满了）"
        size = os.path.getsize(path)
        if size < 64:
            return f"中间 PDF 是空的（{size} 字节）"
        import pymupdf
        doc = pymupdf.open(path)
        try:
            n = doc.page_count
            if n < 1:
                return "中间 PDF 里没有页面"
        finally:
            doc.close()
    except Exception as exc:
        return f"中间 PDF 打不开（{exc}）"
    return ""


def merged_output_path(settings, items) -> str:
    """合并输出文件的最终位置——「合并输出到输入目录」选项在这里生效。

    「输出文件」里填的内容：
      · 选项关闭 → 原样使用（老行为，可以是完整路径）；
      · 选项开启 → 只取其中的文件名，目录换成**第一个**输入文件所在的文件夹。
    多个文件来自不同文件夹时以第一个为准（和处理顺序、书签顺序一致）。

    两个安全阀：
      · 第一个文件在程序临时目录里（压缩包展开出来的）时不跟过去 —— 那里会被
        启动清理/任务收尾回收，成品放进去等于白做；
      · 输出名恰好和某个输入文件重名时不覆盖源文件，自动改成 "(1)"。
    """
    configured = str(settings.get("输出文件") or (OUT_DIR / "合并输出.pdf"))
    if not bool(settings.get("合并输出到输入目录", True)):
        return configured
    first = ""
    for it in items or []:
        p = getattr(it, "path", "")
        if p:
            first = str(p)
            break
    if not first:
        return configured
    parent = Path(first).parent
    try:
        abs_parent = parent.resolve()
        for root in (Path(TMP_DIR), Path(SCRATCH_DIR)):
            r = root.resolve()
            if abs_parent == r or r in abs_parent.parents:
                return configured
    except Exception:                                             # noqa: BLE001
        pass
    out = str(parent / Path(configured).name)
    try:
        sources = {os.path.normcase(os.path.abspath(str(getattr(i, "path", ""))))
                   for i in (items or [])}
        if os.path.normcase(os.path.abspath(out)) in sources:
            out = unique_path(out)
    except Exception:                                             # noqa: BLE001
        pass
    return out


class Engine:
    def __init__(self, items: list[FileItem], settings: PrintSettings,
                 on_log=None, on_progress=None, on_file_state=None, should_cancel=None,
                 should_pause=None):
        self.items = [i for i in items if i.enabled]
        # 参数**快照**：任务一旦开始，界面上再改「份数/纸张/打印后操作」
        # 就不该影响正在跑的这一单（以前是每个文件重新读同一份设置对象，
        # 跑到一半改参数会从下一个文件起静默生效）。
        self.settings = settings.copy()
        self.on_log = on_log or (lambda m: None)
        self.on_progress = on_progress or (lambda *a: None)
        self.on_file_state = on_file_state or (lambda item, state: None)
        self.should_cancel = should_cancel or (lambda: False)
        self.should_pause = should_pause or (lambda: False)
        self.temp_docs: list = []
        self.scratch_files: list[str] = []
        self.paused_seconds = 0.0
        # 「发送到打印机」模式下攒起来待打印的文件：(item, res, 路径, 参数指纹, 参数, 打印机, 输出文件名)
        self.print_queue: list = []
        # 虚拟打印机已经发出去过的输出文件名（驱动异步落盘，光看磁盘会漏判重名）
        self.used_outputs: set[str] = set()
        # 「最后一页只有一点点内容」的文件：任务结束时统一解释一次（见 _explain_extra_pages）
        self.overfull_files: list[str] = []
        self.overfull_kinds: set[str] = set()
        # 「提交后校验队列」在本单里是否已被关闭（第一次没看到新作业就关掉，避免刷屏）
        self._queue_verify_disabled = False
        self.ok_count = 0
        self.fail_count = 0
        # 本次运行的唯一标记：中间文件名带上它，跨实例/跨运行都不会撞名
        self._run_tag = f"{os.getpid()}_{int(time.time() * 1000) % 100000000}"
        # 批量预转换（见 _prebake_office）：工作序号 -> 已经转好的中间 PDF
        self._prebaked: dict[int, str] = {}
        # 已经为哪几类文件试过批量预转换（避免每个文件都去试一次）
        self._prebake_done: set[str] = set()
        # 本次已经交出去几批打印（首批用更小的门槛，见 _batch_limit）
        self._flushed_batches = 0

    # --------------------------------------------------------------
    def _check(self):
        if self.should_cancel():
            raise JobCancelled()

    def _wait_if_paused(self):
        """暂停：停在「文件与文件之间」，等「继续」或「取消」。

        故意不打断正在进行的那个文件——转换/打印做到一半中断会留下残包，
        所以最坏情况是当前这一个文件做完才停下来。
        """
        if not self.should_pause():
            return
        self._log("⏸ 任务已暂停（点「继续」恢复；当前这个文件会先处理完）")
        t0 = time.time()
        while self.should_pause():
            self._check()          # 暂停期间点「取消」照样能退出
            time.sleep(0.15)
        self.paused_seconds += time.time() - t0
        self._log(f"▶ 已继续（暂停了 {self.paused_seconds:.0f} 秒）")

    def _log(self, msg: str):
        self.on_log(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}")

    def run(self) -> dict:
        """任务入口。

        整个任务里复用一个 Office 进程：批量转 Excel 时，Office 启动一次要 5.7 秒，
        复用后每个文件只要 0.4 秒。任务一结束就必须把这些进程关掉，
        否则会在后台攒下一堆隐藏的 Word/Excel 进程，把内存吃光。
        """
        # converters / printer 里的告警（改指虚拟打印机、改用 LibreOffice、排版可能
        # 与 Office 有差异、纸盒枚举失败……）本来靠各自的 set_logger 接进界面日志，
        # 但**全仓库没有任何地方调用过它**，这些提示一直只写进空气里 —— 用户既看不到
        # "这次动了什么"，也看不到"排版为什么可能不一样"。这里接上（on_log 已经是
        # 线程安全的队列投递），任务结束再还原成进来之前那个。
        prev_sinks = (converters._log_sink, printer._log_sink)
        converters.set_logger(self._log)
        printer.set_logger(self._log)
        # 取消标志同样注入给 printer：打印等待是**最长**的一段阻塞（打印机卡住时），
        # 以前用 subprocess.run(timeout=600) 完全不看取消，用户点了取消要等 10 分钟。
        # 用注入而不是加函数参数，是为了不打断测试里的假打印器（见 printer.py 注释）。
        printer.set_cancel_check(self.should_cancel)
        # 系统临时目录不可写时，config 已经把 TMP/TEMP 指到 data\temp（否则 Office /
        # LibreOffice 内部写临时文件会失败，症状是"内容转得出来、PDF 存不下去"）。
        # 这件事必须让用户看见，不然出了问题没人知道程序动过环境变量。
        note = getattr(config, "TEMP_FIX_NOTE", "")
        if note:
            self._log(note)
        try:
            # 2026-12-01 审查 P3：begin 里会调 restore_default_printer_if_left()（碰打印机
            # 和注册表），必须放进 try —— 否则它一抛异常，下面的 finally 不执行，
            # logger 和取消检查就永久指向这个已经失败的 Engine。
            converters.begin_office_session()
            return self._run()
        finally:
            # end 里同样会碰打印机（restore_default_printer）；它失败不能挡住后面的
            # 还原，否则又是一次全局状态泄漏。
            try:
                converters.end_office_session()
            except Exception as exc:                               # noqa: BLE001
                from . import errlog
                errlog.note_once("收尾：结束 Office 会话失败", exc)
            converters.set_logger(prev_sinks[0])
            printer.set_logger(prev_sinks[1])
            printer.set_cancel_check(None)
            # 取消（JobCancelled）或中途异常时，`_run()` 里那段"收尾关文档"根本不会执行，
            # 打开的 PyMuPDF 文档会一直占着内存/句柄，`_clean_scratch()` 也可能因此删不掉
            # 中间文件。放在 finally 里最稳：重复 close() 是无害的。
            self._close_temp_docs()
            self._clean_scratch()

    def _compose_merged(self, docs, names, groups=None):
        """把一组文档合成一个 PDF：书签 / 分隔页 / 小册子 / 封面 / 目录 / 页码。

        从 `_run()` 里抽出来，让「合并成一个文件」和「每个文件夹合并成一个」
        共用同一套排版逻辑 —— 复制一份必然走偏（份数、页码单位这些坑都踩过）。

        `groups`：每个文件的文件夹标签（全局合并时传，用来做两级书签）；
        「每个文件夹合并」每组只有一个文件夹，不需要。
        """
        _has_cover = bool(self.settings.get("插入封面页", False))
        _booklet = bool(self.settings.get("装订成册（小册子）", False))
        if _booklet and self.settings.get("合并时生成目录页", False):
            self._log("提示：装订成册（小册子）模式下不生成目录页 —— "
                      "目录会被按骑马订顺序打散，页码也对不上")
        # 封面是 merge_docs 之后插到最前的，先告诉它"前面还会有 1 页"，
        # 这样书签和目录里写的页码从一开始就是对的。
        merged, _front = pdfops.merge_docs(
            docs, names, self.settings, groups=groups,
            front_extra=1 if _has_cover else 0, return_front=True)
        if _booklet:
            self._log("正在按小册子（骑马订）顺序重新排版……")
            booklet = pdfops.bookletize(merged, self.settings)
            merged.close()
            merged = booklet
            self.temp_docs.append(merged)
        if _has_cover:
            pdfops.make_cover_page(merged, self.settings,
                                   str(self.settings.get("封面页文字", "") or names[0]))
            self._log("已在最前面插入封面页（封面不盖页码，正文页码从 1 起算）")
        # 拼版/小册子时一"页"其实是一张纸：页脚单位要用「张」，
        # 否则用户拿着"第 3 页"去对原文页码会对不上（2026-10-11 审计 S4-B）。
        _unit = "页"
        try:
            _nup_now = int(self.settings.get("每张纸页数", 1) or 1)
        except Exception:                                         # noqa: BLE001
            _nup_now = 1
        if _nup_now > 1 or self.settings.get("装订成册（小册子）", False):
            _unit = "张"
        # 封面和目录页都不盖页码，正文从第 1 页重新起算
        pdfops.apply_page_numbers(
            merged, self.settings,
            skip_front=_front + (1 if _has_cover else 0), unit=_unit)
        pdfops.set_meta(merged, self.settings)
        return merged

    def _merge_by_folder(self, docs, names, doc_items, doc_perms, outputs):
        """每个输入文件夹合成一个 PDF（2026-12-01 新增）。

        用户场景：竣工资料按桩号分目录（K0+100、K0+200…），每个目录要一份
        完整的 PDF。以前只能"全部合成一个"或"每个文件一个"，中间这一档没有。

        · 文件名用文件夹名，冲突自动加 (1)，绝不覆盖源文件；
        · 「合并输出到输入目录」开着（默认）就各回各家，关着就统一放「输出目录」；
        · 一个文件夹失败不影响其他文件夹，最后把失败数报出来。
        """
        groups: dict[str, dict] = {}
        for doc, name, item, perm in zip(docs, names, doc_items, doc_perms):
            folder = os.path.dirname(os.path.abspath(str(item.path)))
            g = groups.setdefault(os.path.normcase(folder),
                                  {"folder": folder, "docs": [], "names": [],
                                   "perm": None})
            g["docs"].append(doc)
            g["names"].append(name)
            if perm is not None:
                g["perm"] = perm if g["perm"] is None else (g["perm"] & perm)
        self._log(f"按文件夹合并：共 {len(groups)} 个文件夹，每个文件夹出一个 PDF")
        same_dir = bool(self.settings.get("合并输出到输入目录", True))
        base_dir = str(self.settings.get("输出目录") or OUT_DIR)
        failed = 0
        for g in groups.values():
            self._check()
            folder = g["folder"]
            label = Path(folder).name or folder
            self._log(f"正在合并「{label}」：{len(g['docs'])} 个文件……")
            try:
                outdir = folder if same_dir else base_dir
                os.makedirs(outdir, exist_ok=True)
                out = unique_path(
                    fit_output_path(outdir, (safe_filename(label) or "合并输出") + ".pdf"))
                merged = self._compose_merged(g["docs"], g["names"])
                try:
                    pdfops.save_pdf(merged, out, self.settings,
                                    keep_permissions=g["perm"])
                finally:
                    # 关闭失败不影响已经保存好的文件（suppress 不计入静默吞点）
                    with contextlib.suppress(Exception):
                        merged.close()
            except JobCancelled:
                raise
            except Exception as exc:                              # noqa: BLE001
                failed += 1
                self._log(f"⚠ 文件夹「{label}」合并失败：{exc}")
                continue
            outputs.append(out)
            self._log(f"合并完成：{out}（共 {pdfops.count_pages(out)} 页）")
        if failed:
            self._log(f"⚠ 有 {failed} 个文件夹合并失败（其余文件夹已正常输出）")

    def _close_temp_docs(self):
        """关掉本次任务里打开过的所有 PyMuPDF 文档（幂等）。"""
        for d in list(self.temp_docs):
            try:
                d.close()
            except Exception:
                pass
        self.temp_docs.clear()

    def _clean_scratch(self):
        """删掉本次任务产生的中间 PDF（源文件不在这个目录，不会误删）。"""
        for path in self.scratch_files:
            try:
                if os.path.exists(path):
                    os.remove(path)
            except Exception as exc:                               # noqa: BLE001
                # 中间文件删不掉会一直占系统 temp，用户只会看到"盘满了"；
                # 记一次就够（300 个文件可能连着失败 300 次）
                from . import errlog
                errlog.note_once("收尾：删除中间 PDF 失败", exc)
        self.scratch_files.clear()

    # ---------------------------------------------------------- 批量预转换
    def _take_prebaked(self, idx: int, item, work_items: list, total: int) -> str:
        """取出批量预转换好的中间 PDF；必要时先把后面的文件整批转掉。

        触发条件是"这一类的 Office 通道**已经确定没戏**"（没装 Office/WPS，
        或者本次运行里它已经因为卡死/不可用被拉黑）—— 那种情况下后面的文件
        注定要走 LibreOffice，而 LibreOffice 每个文件一次冷启动太贵了。
        """
        path = self._prebaked.pop(idx, "")
        if path and os.path.exists(path):
            return path
        kind = item.kind
        if kind in self._prebake_done:
            return ""
        if not converters.office_batchable(item.path, kind):
            return ""
        if not converters.com_dead_for(kind):
            return ""
        self._prebake_office(work_items, idx, total, kind)
        path = self._prebaked.pop(idx, "")
        return path if path and os.path.exists(path) else ""

    def _prebake_office(self, work_items: list, start_idx: int, total: int,
                        kind: str) -> None:
        """把后面注定要走 LibreOffice 的文件**一次**交给 LibreOffice 转掉。

        为什么值得（2026-10-10 在本机实测，同一批 5 个 xlsx）：
            逐个转（每个文件一个进程）：14.10 秒，2.82 秒/个
            一条命令批量转：            3.77 秒，0.75 秒/个 —— 快 3.7 倍
        差距全在冷启动上（约 2.6 秒），真正的转换只要 0.2 秒。而"Office 通道不可用"
        恰恰是**整批**都落到 LibreOffice 的场景：119 个文件逐个转就是 5 分钟起步
        （本文件里原来那句注释按老机器算的是 40 分钟）。

        只做"雪中送炭"，不做"锦上添花"：Office 通道好用时一个字都不改（还是逐文件
        转换）。批量里没转出来的文件**不受影响**，会照原来的单文件路径重试。
        """
        self._prebake_done.add(kind)
        from . import convcache          # 转换结果缓存：命中就不必再进批量任务
        jobs: list = []
        where: dict[int, int] = {}
        cache_keys: dict[int, str] = {}
        hits = 0
        for i in range(start_idx, len(work_items) + 1):
            if i in self._prebaked:
                continue
            it = work_items[i - 1]
            if it.kind != kind or not converters.office_batchable(it.path, kind):
                continue
            try:
                s = it.effective(self.settings)
            except Exception:
                continue
            fit = str(s.get("Excel缩放方式", "") or "")
            first_only = str(s.get("Excel导出范围", "") or "") == "仅第一张工作表"
            # 批量旁路（libreoffice_batch）不走 to_pdf，得在这里单独查/存缓存：
            # 否则「Office 通道不可用」时整批文件永远吃不到缓存，隔天还要全量重转。
            # ⚠ 必须用独立的 channel：LO 与 Excel COM 转出来的 PDF 不等价
            # （中文渲染实测有差异），共用一个 key 会互相污染。
            ck = convcache.make_key(it.path, kind, s, channel="lo-batch")
            hit = convcache.lookup(ck) if ck else None
            if hit:
                self._prebaked[i] = hit
                hits += 1
                continue
            cache_keys[len(jobs)] = ck
            where[len(jobs)] = i
            jobs.append((len(jobs), it.path, fit, first_only))
        if hits:
            self._log(f"其中 {hits} 个文件命中转换结果缓存，已跳过重复转换")
        if len(jobs) < 2:
            # 只剩一个文件：批量省不下冷启动，直接走单文件老路（也就不会更慢）
            return
        self._log(f"Office 通道对「{kind}」不可用：把后面 {len(jobs)} 个文件交给"
                  f"一次 LibreOffice 调用（省去逐个冷启动）")
        t0 = time.time()
        done = 0
        for start in range(0, len(jobs), _PREBAKE_CHUNK):
            self._check()                 # 取消要能在分块之间生效
            self._wait_if_paused()
            chunk = jobs[start:start + _PREBAKE_CHUNK]
            self.on_progress(start_idx, total,
                             f"正在批量预转换 {done + len(chunk)}/{len(jobs)} 个文件…")
            try:
                got = converters.libreoffice_batch(chunk)
            except Exception as exc:       # 整批失败不该拖垮任务，按老路径逐个来
                self._log(f"批量预转换没能完成（不影响后面的逐个转换）：{exc}")
                got = {}
            for key, path in got.items():
                real = where.get(key)
                if real:
                    self._prebaked[real] = path
                    if converters.in_scratch(path):
                        # 登记进待清理清单：任务取消/异常时也会被收尾删掉
                        self.scratch_files.append(path)
                    # 存的是**复制件**：上面那个中间 PDF 随后被删也不影响缓存
                    ck = cache_keys.get(key)
                    if ck:
                        convcache.store(ck, path,
                                        {"src": jobs[key][1], "kind": kind,
                                         "channel": "lo-batch"})
                    done += 1
        if done:
            self._log(f"批量预转换完成：{done} 个文件用了 {time.time() - t0:.1f} 秒"
                      f"（逐个转大约要 {done * 2.6:.0f} 秒）")
        if done < len(jobs):
            self._log(f"其中 {len(jobs) - done} 个没能批量转出来，会按单个文件重试")

    def _run(self) -> dict:
        started = time.time()
        results: list[JobResult] = []
        # 合并输出时保留源文件权限限制用：所有源都受限才保留（取交集）
        merged_perm: int | None = None
        mode = self.settings.get("输出模式", "")
        orig_mode = mode
        # 「合并成一个文件输出」（2026-10-11 新增）：勾了之后，不管选的是**哪种**
        # 打印机，都先把全部文件合成一个 PDF 落到「合并输出文件」里，再去处理。
        # 用户原话诉求：选了合并，就该是"一个文件"，不该受打印机类型限制。
        # 实现上直接按「合并为一个 PDF 并打印」这条已成熟的链路跑 —— 它天然就是
        # 「先合成一个文件、再送打印机」，真实打印机和虚拟打印机都走得通。
        merge_to_one = (mode == "发送到打印机"
                        and bool(self.settings.get("合并成一个文件输出", False)))
        if merge_to_one:
            mode = "合并为一个 PDF 并打印"
        total = len(self.items)
        self._log(f"开始任务：共 {total} 个文件，输出方式「{orig_mode}」")
        if merge_to_one:
            self._log("已勾选「合并成一个文件输出」：先把全部文件合成一个 PDF 写入"
                      "「合并输出文件」，再按所选打印机处理 —— 不管选的是真实打印机"
                      "还是虚拟打印机，产物都是这一个文件；"
                      "单个文件单独设的参数本次不生效（合成一份只能用一套参数）。")
        # 工作顺序要先定下来：「合并输出到输入目录」取第一个文件所在文件夹，
        # 而「反向顺序」会改变谁排第一；磁盘预检也要查真正的输出盘。
        work_items = list(self.items)
        if self.settings.get("反向顺序", False):
            work_items = list(reversed(work_items))
            self._log("已按反向顺序处理文件")
        # 磁盘空间预检（2026-10-11 审计 A3 第 3 条）：写满时表现是"保存失败"，
        # 用户会以为是文件被别的程序占用。提前说一句能省很多排查时间。
        if mode == _FOLDER_MERGE_MODE and work_items:
            # 产物落在各自输入文件夹；预检第一个文件所在的盘就够了
            _space = low_disk_note(str(Path(work_items[0].path).parent))
        elif mode in _MERGE_MODES:
            _space = low_disk_note(
                str(Path(merged_output_path(self.settings, work_items)).parent))
        else:
            _space = low_disk_note(str(self.settings.get("输出目录") or OUT_DIR))
        if _space:
            self._log(_space)
        # 「同打印机」方向：Windows 没有公开接口能问出打印机装的是横纸还是竖纸
        # （2026-10-11 审计 S4-B）。放在这里是因为它跟纸张选什么都无关，
        # 而 pdfops 里那段在「纸张=跟随原文件」时会提前 return、根本走不到。
        if str(self.settings.get("方向方式", "")).startswith("同打印机"):
            self._log("「方向方式：同打印机」—— 系统查不到打印机实际装的是横向还是纵向，"
                      "纸张按纵向准备；打印时驱动仍会按自己的设置出纸。"
                      "如果成品方向不对，请把方向方式改成「横向」或「同文档」。")
        # 「格式变了」最常见的原因就是把纸张固定成了某个纸型：这时程序必须把每页
        # 重排到那张纸（按可用区域缩放居中），原文件的页边距和比例会有细微差别。
        # 用户看到的就是"字变小了/位置挪了"，但未必知道是自己选了固定纸型。
        paper = str(self.settings.get("纸张", "跟随原文件"))
        # 拼版 + 跟随原文件（2026-10-11 审计 S4-E）：此时每张纸的尺寸按该批第一页的
        # 尺寸决定，同一份文档里尺寸不同的页面会各自成张 —— 用户以为拼版会统一成一种纸。
        try:
            _nup_note = int(self.settings.get("每张纸页数", 1) or 1)
        except Exception:                                             # noqa: BLE001
            _nup_note = 1
        if _nup_note > 1 and paper == "跟随原文件":
            self._log(f"提示：纸张是「跟随原文件」且每张纸排 {_nup_note} 页 —— "
                      "每张纸按它所含那一页的尺寸来定，同一份文档里尺寸不同的页面会各自成张。"
                      "想要每张纸都一样大，请把纸张固定成 A4 等具体纸型。")
        if paper != "跟随原文件" and str(self.settings.get("缩放方式", "")) == "适应纸张":
            self._log(f"注意：纸张固定为「{paper}」，程序会把每页重排到该纸型"
                      f"（按可用区域缩放居中，比例和页边距会与原文有细微差别）。"
                      f"要完全按原样出纸，请把「纸张」改成「跟随原文件」。")

        docs: list = []
        names: list[str] = []
        # 与 docs/names 一一对应：分组合并要知道每份文档来自哪个文件夹、权限位是什么
        doc_items: list = []
        doc_perms: list = []
        outputs: list[str] = []
        self.ok_count = 0
        self.fail_count = 0
        sheets_estimate = 0

        for idx, item in enumerate(work_items, 1):
            self._check()
            self._wait_if_paused()
            self.on_progress(idx, total, f"正在处理：{item.name}")
            self.on_file_state(item, "处理中")
            res = JobResult(file_path=item.path)
            try:
                s = item.effective(self.settings)
                # 长路径预检（2026-10-11 审计 A8）：超长路径在各环节报的都是英文
                # 底层错误（Office 的 "filename or path is too long"、PyMuPDF 的
                # FzErrorSystem），用户完全想不到是路径长度问题。这里直接说清楚。
                if path_too_long(item.path):
                    raise converters.ConvertError(
                        f"这个文件的完整路径太长（超过 Windows 的 259 字符上限）：\n"
                        f"  {item.path}\n"
                        f"（长度 {len(os.path.abspath(item.path))}）\n"
                        "建议把文件复制到更靠前的目录（例如 D:\\打印\\）再处理。")
                pre = self._take_prebaked(idx, item, work_items, total)
                if pre:
                    self._log(f"转换：{item.name}（{item.kind}）"
                              f"—— 已由批量预转换完成，跳过逐个转换")
                    pdf_path = pre
                else:
                    self._log(f"转换：{item.name}（{item.kind}）")
                    pdf_path = converters.to_pdf(item.path, item.kind, s)
                # 立刻登记进待清理清单：后面排版/盖章/保存任何一步抛异常，收尾的
                # `_clean_scratch()` 都会把它删掉。以前只在**全部成功之后**才登记，
                # 于是"转换成功但排版失败"每失败一次就留一个中间 PDF（二轮审查 A4）。
                if converters.in_scratch(pdf_path):
                    self.scratch_files.append(pdf_path)
                # 作者禁止打印的 PDF：不打印（2026-10-11 审计 A2）。
                # 注意要查**源文件**——中间副本早就把权限位丢了，查它永远是"允许"。
                # 源 PDF 若带"限制权限"，输出副本也要带上（否则等于把受控文件洗白）。
                # 关键：**每轮都要先重置**。2026-10-11 全量自测抓到两个真 bug：
                #   · 非 PDF 源文件（Word/Excel/图片…）时 `_perm` 从未赋值，
                #     保存那步直接 NameError → 整批全失败（批量预转换 5 个文件全灭）；
                #   · 若前面处理过带限制的 PDF，后面的非 PDF 项会**串用**它的权限位，
                #     给无关文件套上别人的限制。
                # 2026-10-11 晚：这两件事以前各开一次文件（同一份 PDF 被 PyMuPDF 打开
                # 两遍，网络盘上就是两次远程往返），现在合成一次 `source_guard()`。
                _perm = None
                if item.kind == "PDF":
                    _pw = str(s.get("打开密码", "") or "")
                    if mode in _PRINTING_MODES:
                        why, _perm = pdfops.source_guard(item.path, _pw)
                        if why:
                            raise converters.ConvertError(why)
                    else:
                        _perm = pdfops.source_permissions(item.path, _pw)
                    if _perm is not None:
                        merged_perm = _perm if merged_perm is None else (merged_perm & _perm)
                copies = clamp_copies(s.get("份数", 1))
                collate = str(s.get("逐份方式", "按文档（一份一份出）"))
                # 「按页逐份」和「整份重复」是 `layout_pdf` 里两套**独立**的机制
                # （先按页复制、再整份复制），所以份数只能交给其中一套：
                #   · 交给打印机 → 两套都不用，内容只出一份，份数由驱动控制；
                #   · 按页逐份   → 只给 page_copies；
                #   · 按文档逐份 → 只给 copies，而且只有「合并输出」才把份数折进 PDF。
                # 老代码在「合并 + 按页逐份」时两个都传了份数，两个 3 份相乘：
                # 实测 3 页的文件打 3 份，合并出来的 PDF 是 **27 页**（内容多了 9 倍）。
                if collate.startswith("交给打印机"):
                    copies_eff, page_copies = 1, 1
                elif collate.startswith("按页"):
                    page_copies, copies_eff = copies, 1
                else:
                    page_copies = 1
                    copies_eff = copies if mode == "合并打印到同一个 PDF 文件" else 1
                # 一次打开同时拿两样：原文档页面尺寸（界面要显示）+ 有没有口令。
                # 以前这行在排版**之后**，只为尺寸又开了一次文件；现在提前到排版之前，
                # 免重排快路径要靠它判断"源文件是不是加密的"（加密的原样交给
                # SumatraPDF 会打不开，那种情况必须走排版，因为排版会解开口令）。
                # 2026-10-11 晚：这份文档**不再立刻关掉** —— 免重排时它就是我们要用的
                # `doc`。剖面实测（40 个文件）每个文件被 PyMuPDF 打开 7 次，其中连着
                # 两次就是这里"看尺寸"+"拿来用"，网络盘上等于白付两次远程打开。
                src_encrypted = True          # 打不开就当加密处理 → 不走快路径
                src_doc = None
                try:
                    src_doc = pymupdf.open(pdf_path)
                    src_encrypted = bool(src_doc.needs_pass)
                    if src_doc.page_count:
                        r = src_doc[0].rect
                        item.page_size = (
                            f"{r.width / MM_TO_PT:.0f}×{r.height / MM_TO_PT:.0f}毫米"
                            f"{'（横）' if r.width > r.height else ''}")
                except Exception:
                    src_doc = None
                # 免重排快路径：参数一个都没改、源文件也没加密 → 直接复用转换结果
                # 合并模式下 copies_eff>1 时 `_layout_is_noop` 已经自己返回 False，
                # 所以这里不必再按 mode 排除。
                noop = _layout_is_noop(s, copies_eff, page_copies) and not src_encrypted
                if noop and src_doc is not None:
                    # 只跳过"重排"这一步，**仍然**生成待打印/输出用的文件：
                    # 直接把源文件交给打印机看着更省，但那样待打印队列里就会混进
                    # 用户自己的文件（命名、回收、失败重试全都得跟着改），
                    # 而重排本身才是那 117 毫秒的大头，省它已经够了。
                    doc = src_doc              # 复用刚打开的那一份，同一个文件不开两遍
                else:
                    if src_doc is not None:
                        with contextlib.suppress(Exception):
                            src_doc.close()
                    if mode == "合并打印到同一个 PDF 文件":
                        doc = pdfops.layout_pdf(pdf_path, s, display_name=item.name,
                                                copies=copies_eff, page_copies=page_copies)
                    else:
                        doc = pdfops.layout_pdf(pdf_path, s, display_name=item.name,
                                                copies=1, page_copies=page_copies)
                res.pages = doc.page_count
                item.pages = res.pages
                # 记下「只差一点点」的文件：原设置排出来不止一页，最后一页却几乎
                # 只有一小块内容。这种最容易被读成"程序把一页拆成了两页"，
                # 任务结束时统一把原因和改法说清楚（见 _explain_extra_pages）。
                if res.pages > 1 and pdfops.last_page_almost_empty(doc):
                    self.overfull_files.append(item.name)
                    self.overfull_kinds.add(item.kind)
                nup = max(1, int(s.get("每张纸页数", 1) or 1))
                # 份数若已经折进 PDF（copies_eff / page_copies），`res.pages` 里就**已经含了
                # 份数**，这里必须先把"一份"的页数还原出来再乘份数，否则同一个份数被算两遍：
                # 实测 3 页的文件打 3 份 → 合并 PDF 真的 9 页，老代码却报「预计用纸 27 张」；
                # 「合并 + 按页逐份」更离谱，报 81 张（内容本身也被复制了 9 倍，见上面）。
                per_copy_pages = res.pages
                baked = max(1, copies_eff * page_copies)
                if baked > 1:
                    per_copy_pages = -(-res.pages // baked)
                sheets_estimate += -(-per_copy_pages // nup) * copies
                # 只有合并模式才需要把这份文档留在内存里（后面要 insert_pdf 拼起来），
                # 其余模式下面几行就用完了。登记进 temp_docs 只为"异常时也一定关掉"。
                if mode in _MERGE_MODES or mode == _FOLDER_MERGE_MODE:
                    docs.append(doc)
                    names.append(item.name)
                    doc_items.append(item)
                    doc_perms.append(_perm)
                self.temp_docs.append(doc)

                if mode == "每个文件单独输出 PDF":
                    outdir = str(self.settings.get("输出目录") or OUT_DIR)
                    os.makedirs(outdir, exist_ok=True)
                    # 必须查重：不同目录下的同名文件（a\报告.docx 与 b\报告.doc）
                    # 以前会静默互相覆盖，两条日志还都写「已输出」。
                    out = unique_path(
                        fit_output_path(outdir, safe_filename(Path(item.path).stem) + ".pdf"))
                    # 目录本身太长时截短文件名也救不了（审计 A8）：这时要说清楚
                    # 是"输出目录"的问题，而不是让 PyMuPDF 抛英文错误。
                    if path_too_long(out):
                        raise converters.ConvertError(
                            f"输出路径太长（{len(os.path.abspath(out))} 字符，"
                            f"上限 {MAX_PATH}）：\n  {out}\n"
                            "文件名已经自动截短过，但输出目录本身太深了 —— "
                            "请把「输出目录」改到更靠前的位置（例如 D:\\打印输出\\）再重试。")
                    pdfops.apply_page_numbers(doc, s, name=item.name)
                    pdfops.set_meta(doc, s)
                    pdfops.save_pdf(doc, out, s, keep_permissions=_perm)
                    res.output = out
                    outputs.append(out)
                    self._log(f"已输出：{out}（{res.pages} 页）")
                elif mode == "发送到打印机":
                    pr = s.get("打印机", "") or printer.default_printer()
                    if printer.writes_pdf_file(pr):
                        # 打印到 PDF / XPS 这类虚拟打印机：程序自己直接输出文件。
                        # 绕驱动只会更慢、还可能被驱动吞掉（本机实测「导出为WPS PDF」
                        # 喂 output= 之后不弹窗也不产出文件），自己写又快又准。
                        out = self._virtual_output_path(item.name)
                        # 这里**不**因为免重排就改成"直接复制源文件"：
                        # 那份文件是要交给用户的，必须过一遍正式保存
                        # （写标题/作者、加打开口令、保留原权限限制）。
                        # 免重排省掉的只是重排那一步，保存仍要做。
                        pdfops.apply_page_numbers(doc, s, name=item.name)
                        pdfops.set_meta(doc, s)
                        pdfops.save_pdf(doc, out, s, keep_permissions=_perm)
                        self._log(f"「{pr}」是打印到文件的虚拟打印机，已直接输出："
                                  f"{out}（{res.pages} 页，不经过打印机驱动）")
                        res.output = out
                        outputs.append(out)
                    else:
                        # 待打印文件必须**每次运行都唯一**：中间目录
                        # （系统 temp\XiaoKeBatchPrint_tmp）是所有实例共用的，老代码用
                        # 「待打印_{序号}.pdf」，两个实例同时跑、或者上一单选了
                        # 「打印后不等待」还没打完后一单又来了，就会同名互相覆盖 ——
                        # 严重时会把 A 的文档当 B 的文档打出去。带上 PID 与本次运行的
                        # 时间戳，跨实例、跨运行都不会撞名。
                        tmp = str(SCRATCH_DIR / f"待打印_{self._run_tag}_{idx}.pdf")
                        pdfops.apply_page_numbers(doc, s, name=item.name)
                        # 打完就删的临时文件用快档保存（省掉子集化与对象表重整）
                        pdfops.save_pdf(doc, tmp, keep_permissions=_perm, fast=True)
                        self.scratch_files.append(tmp)
                        res.output = pr
                        # 其它虚拟打印机（传真、OneNote 等）没法自己写文件，
                        # 只能过驱动 —— 那就必须提前把输出文件名喂进去，
                        # 否则会一路弹「另存为」，用户按取消还会继续弹下一个。
                        out_path = ""
                        if printer.is_virtual_printer(pr):
                            out_path = self._virtual_output_path(item.name)
                        # 份数若已折进这份 PDF，就别再让驱动也打 N 份（否则 N×N）。
                        s_print = s
                        _drv = _copies_for_driver(s.get("份数", 1), baked)
                        if _drv != max(1, int(s.get("份数", 1) or 1)):
                            s_print = s.copy()
                            s_print.set("份数", _drv)
                            self._log(f"份数已含在 PDF 里（{baked} 份），"
                                      f"交给打印机按 1 份出纸，避免重复打印")
                        self._queue_print(item, res, tmp, printer.print_signature(s_print),
                                          s_print, pr, out_path)
                # 这一份用完了：非合并模式的文档可以关掉（免重排时它开的是中间 PDF，
                # 不关就删不掉，几百个文件会一路攒到任务结束）。
                if mode not in _MERGE_MODES and mode != _FOLDER_MERGE_MODE:
                    try:
                        doc.close()
                    except Exception:                                     # noqa: BLE001
                        pass
                    if doc in self.temp_docs:
                        self.temp_docs.remove(doc)
                # 转换出来的中间 PDF 用完就删（原文件不在此目录，不会误删）
                # `pdf_path != item.path` 这层不能省：源文件自己也可能就在中间目录里
                # （比如用户把文件放在临时目录），那就变成"删用户的源文件"了。
                if converters.in_scratch(pdf_path) and \
                        os.path.abspath(pdf_path) != os.path.abspath(item.path):
                    try:
                        os.remove(pdf_path)
                        if pdf_path in self.scratch_files:
                            self.scratch_files.remove(pdf_path)
                    except Exception:
                        pass
                if res.ok:
                    # 只有走到这一行才算这一份成功。注意「发送到打印机」里带
                    # output_path 的虚拟打印机是在 `_queue_print()` 里**立刻**提交的：
                    # 失败时 `_mark_print_failed()` 已经把 res.ok 置成 False、写好原因、
                    # 记好失败数，这里绝不能再无条件翻成成功 —— 老代码就是这么把
                    # 「没打上」显示成「完成（N 页）」的（导出报告算成功，重跑还会跳过它）。
                    res.counted = True
                    self.ok_count += 1
                    self.on_file_state(item, f"完成（{res.pages} 页）")
            except JobCancelled:
                raise
            except Exception as exc:
                res.ok = False
                res.message = str(exc) or traceback.format_exc(limit=1)
                self.fail_count += 1
                self.on_file_state(item, "失败")
                self._log(f"失败：{item.name} —— {res.message}")
            results.append(res)

        self._check()
        self._wait_if_paused()
        self._explain_extra_pages()
        # 把攒下的待打印文件提交出去（一个进程打多个文件，省掉每文件约 0.4 秒启动开销）
        self._flush_print_queue()
        merged_path = ""
        if mode in ("合并打印到同一个 PDF 文件", "合并为一个 PDF 并打印") and docs:
            self.on_progress(total, total, "正在合并为同一个 PDF 文件……")
            self._log("正在合并所有文件为同一个 PDF……")
            # 两级书签用：每个文件来自哪个文件夹。开启「书签按文件夹分组」且
            # 确实有多个文件夹时才生效，否则 merge_docs 内部保持一级。
            _group_labels = [Path(str(getattr(i, "path", ""))).parent.name or "根目录"
                             for i in doc_items]
            merged = self._compose_merged(docs, names, groups=_group_labels)
            configured = str(self.settings.get("输出文件") or (OUT_DIR / "合并输出.pdf"))
            out = merged_output_path(self.settings, work_items)
            if (os.path.normcase(os.path.abspath(out))
                    != os.path.normcase(os.path.abspath(configured))):
                self._log(f"「合并输出到输入目录」已开启：结果放在 "
                          f"{os.path.dirname(out)}"
                          f"（文件名仍用「合并输出文件」里填的名字）")
                _folders = {os.path.normcase(os.path.abspath(str(
                    getattr(i, "path", "")))) for i in work_items}
                if len(_folders) > 1:
                    self._log("这些文件来自不同文件夹，按第一个文件所在文件夹为准")
                if Path(out).name != Path(configured).name:
                    self._log(f"输出名与某个源文件相同，为避免覆盖已改为 "
                              f"{Path(out).name}")
            os.makedirs(os.path.dirname(os.path.abspath(out)) or ".", exist_ok=True)
            # 合并输出用的是用户指定的固定文件名，会**覆盖**上一份（2026-10-11 审计
            # A3 第 2 条：原来一声不响就把上次的结果盖掉了，用户还以为两份都在）。
            if os.path.exists(out):
                self._log(f"提示：输出文件已存在，本次会覆盖它 —— {out}"
                          "（想保留上一份，请先改名或另选「输出文件」）")
            pdfops.save_pdf(merged, out, self.settings, keep_permissions=merged_perm)
            merged_path = out
            outputs.append(out)
            try:
                merged.close()
            except Exception:
                pass
            self._log(f"合并完成：{out}（共 {pdfops.count_pages(out)} 页）")

            if mode == "合并为一个 PDF 并打印":
                self._wait_if_paused()
                pr = self.settings.get("打印机", "") or printer.default_printer()
                if printer.writes_pdf_file(pr):
                    # 合并后的 PDF 本身就已经写到「输出文件」了，
                    # 再送去虚拟打印机只会多一份副本，直接说明即可。
                    self._log(f"「{pr}」是打印到文件的虚拟打印机，合并结果已经就是 "
                              f"{merged_path}，不再重复输出")
                else:
                    tmp_settings = self.settings.copy()
                    # 2026-10-11 审计（S4-C）：设了「打开密码」时，合并出来的文件是加密的，
                    # 而 SumatraPDF 不会弹口令框 —— 喂它加密文件必然失败，
                    # 于是"合并并打印"在开了密码的情况下**必定打不出来**。
                    # 这里另存一份不带口令的副本专门喂打印机；交付文件保持加密。
                    print_target = merged_path
                    _deliver_pwd = str(self.settings.get("打开密码", "") or "")
                    if _deliver_pwd:
                        tmp_settings.set("打开密码", "")
                        _plain = os.path.join(str(SCRATCH_DIR),
                                              f"合并待打印_{os.getpid()}.pdf")
                        _src = pymupdf.open(merged_path)
                        _authed = 0
                        try:
                            _authed = _src.authenticate(_deliver_pwd)
                        except Exception:                             # noqa: BLE001
                            _authed = 0
                        if _authed:
                            pdfops.save_pdf(_src, _plain, None)       # 不传设置＝不加密
                            print_target = _plain
                            self.scratch_files.append(_plain)
                            self._log("交付文件带了「打开密码」（保持加密）；"
                                      "送去打印的是另一份不带口令的副本 —— "
                                      "打印机不接受带口令的 PDF")
                        else:
                            self._log("⚠ 合并文件带「打开密码」，但程序没能解开它，"
                                      "只能把加密文件直接交给打印机（可能打印失败）")
                        try:
                            _src.close()
                        except Exception:                             # noqa: BLE001
                            pass
                    # 合并出来的 PDF 里同样**已经含了份数**（按页逐份、或合并模式下的
                    # 按文档逐份都是复制进内容的），所以只要不是「交给打印机」，令牌必须是 1x
                    # —— 否则就是那次实测的 27 张（2026-10-11 审计 A1）。
                    _merged_copies = clamp_copies(self.settings.get("份数", 1))
                    _merged_collate = str(self.settings.get("逐份方式", "按文档（一份一份出）"))
                    if _merged_collate.startswith("交给打印机"):
                        tmp_settings.set("份数", _merged_copies)
                    else:
                        tmp_settings.set("份数", 1)
                        if _merged_copies > 1:
                            self._log(f"份数已含在合并 PDF 里（{_merged_copies} 份），"
                                      f"交给打印机按 1 份出纸，避免重复打印")
                    out_path = ""
                    if printer.is_virtual_printer(pr):
                        # 虚拟打印机不喂文件名就会弹「另存为」，这里提前定好名字
                        out_path = self._virtual_output_path(Path(merged_path).name)
                    before_ids = None if out_path else self._queue_ids_before(pr, tmp_settings)
                    # msg 里是 SumatraPDF 的回执（"已提交到打印机：…"），一起写进日志：
                    # 以前它被算出来就丢掉，用户只能看到"已发送打印"，看不到驱动那边说了什么。
                    try:
                        msg = printer.print_pdf(print_target, tmp_settings, pr,
                                                output_path=out_path)
                    except printer.PrintCancelled as exc:
                        self._log("已取消打印。⚠ 已经提交进打印队列的作业不会自动撤销，"
                                  "请到「设置 → 打印队列…」里把它们取消，避免继续出纸")
                        raise JobCancelled(str(exc) or "已取消打印") from None
                    except Exception as exc:
                        # 合并打印的**最后一步**失败：绝不能让异常逃出引擎。
                        # 2026-10-11 审计 A8 实测：异常逃出去以后，所有文件都停在
                        # 「完成」、历史不记录、重跑还会全部跳过 —— 用户以为打完了。
                        self._log(f"合并 PDF 已生成（{merged_path}），但送去打印失败：{exc}")
                        for _it, _rs in zip(work_items, results):
                            if getattr(_rs, "ok", False):
                                self._mark_print_failed(_it, _rs, f"合并打印未提交：{exc}")
                    else:
                        if out_path:
                            self._log(f"已输出：{merged_path} → {out_path}")
                        else:
                            self._log(f"已发送打印：{merged_path} → {pr}（{msg}）")
                            self._verify_queue_seen(pr, before_ids)

        elif mode == _FOLDER_MERGE_MODE and docs:
            self._merge_by_folder(docs, names, doc_items, doc_perms, outputs)
            if outputs:
                merged_path = outputs[0]

        # 收尾（关文档这一步在 run() 的 finally 里也做了一遍，那边管"取消/异常"的情况）
        self._close_temp_docs()

        # 打印后处理源文件（对标 Print Conductor 的 move / copy / delete）
        # 只在**真正提交过打印**的输出方式下做：以前这里无条件执行，
        # 于是「合并成一个 PDF」「每个文件单独输出 PDF」这两种根本不打印的模式
        # 也会把源文件删掉/搬走 —— 用户以为"打印完才归档"，实际文件已经没了。
        if mode in _PRINTING_MODES:
            try:
                self._after_print(work_items, results)
            except JobCancelled:
                # 打印本身已经完成，只是收尾的文件搬运被取消了，不该把整单算作"已取消"
                self._log("打印后处理被取消：部分源文件未搬迁/删除")
        elif str(self.settings.get("打印后操作", "不处理")) != "不处理":
            self._log(f"当前输出方式「{mode}」不打印，已跳过打印后处理"
                      f"（源文件未改动）")

        if self.settings.get("完成后打开文件夹", False) and outputs:
            try:
                os.startfile(os.path.dirname(os.path.abspath(outputs[0])))  # noqa
            except Exception as exc:
                # 任务本身成功了，只是"自动打开"没成——要说一声，不然用户以为
                # 输出没生成（其实文件好好地在输出目录里）
                self._log(f"输出已生成，但自动打开文件夹失败：{exc}")
        if self.settings.get("完成后打开 PDF", False) and merged_path:
            try:
                os.startfile(merged_path)  # noqa
            except Exception as exc:
                self._log(f"合并 PDF 已生成，但自动打开失败：{exc}")

        elapsed = time.time() - started
        net = elapsed - self.paused_seconds          # 扣除暂停时间，报"实际干活"的耗时
        paused_note = f"，其中暂停 {self.paused_seconds:.0f} 秒" if self.paused_seconds >= 1 else ""
        summary = (f"任务结束：成功 {self.ok_count} 个，失败 {self.fail_count} 个，"
                   f"预计用纸约 {sheets_estimate} 张，耗时 {net:.1f} 秒{paused_note}")
        self._log(summary)
        # 输出目录只增不减（2026-10-11 审计 A3 第 6 条）：不删用户的东西，但说一声，
        # 免得"磁盘莫名就满了"。
        try:
            _od = Path(str(self.settings.get("输出目录") or OUT_DIR))
            if _od.is_dir():
                _n = 0
                _sz = 0
                for _e in os.scandir(_od):
                    if _n >= 5000:
                        break
                    try:
                        if _e.is_file():
                            _n += 1
                            _sz += _e.stat().st_size
                    except OSError:
                        pass
                if _n >= 200 or _sz >= 500 * 1024 * 1024:
                    self._log(f"输出目录里已经攒了 {_n} 个文件、约 {_sz / 1048576:.0f} MB"
                              f"（{_od}）—— 程序不会自动删用户文件，"
                              "不需要的可以自己清理，或改用别的输出目录")
        except Exception:                                             # noqa: BLE001
            pass                     # 统计失败不影响任务结果
        try:
            hist = load_history()
            hist.append({
                "时间": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                # 记**用户在界面上选的那个**，而不是内部替换后的 ——
                # 否则历史里会冒出一个他从没选过的输出方式。
                "输出方式": (f"{orig_mode}（已合并为一个文件）" if merge_to_one
                             else orig_mode),
                "文件数": total,
                "成功": self.ok_count,
                "失败": self.fail_count,
                # 2026-10-11 审计（S4-E）：以前只存 5 个输出路径，批量几十上百个文件时
                # 历史里"输出"这一栏等于没用；存 20 个并标明总数。
                "输出": outputs[:20],
                "输出总数": len(outputs),
                # 「打印历史 → 重新打印这一批」要用：只存**源文件路径**，
                # 不存参数（设置里有 PDF 口令，历史文件会被诊断包原样收走）。
                # 上限 500 条：几百个文件的任务也不会把历史撑成几 MB。
                "文件": [str(getattr(it, "path", "")) for it in self.items[:500]
                         if getattr(it, "path", "")],
            })
            # `save_history` 现在会**返回成败**（2026-10-11 审计 A3 第 8 条）：
            # 以前它内部 `except: pass` 且不返回，于是下面那句提示永远不可能触发。
            if not save_history(hist):
                self._log("历史记录没有存上（本次任务结果不受影响）："
                          "可能是磁盘满、data 目录只读，或被别的程序占用")
        except Exception as exc:
            # 历史记录写不进去（磁盘满 / data 目录只读）不影响本次结果，
            # 但"任务历史里查不到这一单"会让人以为程序漏记了
            self._log(f"历史记录保存失败（本次任务结果不受影响）：{exc}")
        return {
            "成功数": self.ok_count,
            "失败数": self.fail_count,
            "输出": outputs,
            "合并文件": merged_path,
            "明细": results,
            "耗时": net,
            "暂停秒数": self.paused_seconds,
            "预计用纸": sheets_estimate,
            "摘要": summary,
        }

    # --------------------------------------------------------------
    def _explain_extra_pages(self):
        """把「多出来的那一小块尾页」解释清楚，并给出一键改法。

        2026-10-10 用户反馈：「文件是一页，打印出来有两页，没正确识别原文件缩放
        比例和布局」。实测他那批施工日志：A4 纵向、上下页边距 0.79 英寸、35 行
        × 22pt = 770pt，而一页可用高度只有 728pt —— 原文件里**没有**「调整为
        1 页」这个设置，所以 Excel、WPS、LibreOffice 谁打都是 2 页；程序只是
        忠实还原（像素级对照差异 0.00%）。这类"看着是一页"的文件必须解释一句，
        否则用户只会以为是程序拆的页。
        """
        if not self.overfull_files:
            return
        n = len(self.overfull_files)
        sample = self.overfull_files[0]
        self._log(f"提示：{n} 个文件的最后一页只有一点点内容（例如「{sample}」）——"
                  f"这是原文件自己的分页决定的：内容比一页纸刚好高出一小截，"
                  f"超出的一小块就排到了第 2 页，程序没有改过缩放比例。")
        if KIND_EXCEL in self.overfull_kinds:
            mode = str(self.settings.get("Excel缩放方式", ""))
            if mode == "原样（保留原设置）":
                self._log("      想压掉这些尾页省纸：把右侧「Excel 缩放」设为"
                          "「缩放到一页」即可（按比例缩一点点，其余参数都不用动）。")
            else:
                self._log(f"      当前「Excel 缩放」已经是「{mode}」，如果还是多出一页，"
                          f"说明原文件超出得不止一点点，建议核对打印区域。")

    # --------------------------------------------------------------
    def _virtual_output_path(self, name: str) -> str:
        """给虚拟打印机算一个输出文件名，避免驱动弹「另存为」对话框。

        落在「输出目录\\虚拟打印机输出\\」下，用原文件名；重名自动加 (2)(3)……

        去重要同时看两处：
          · 磁盘上已有的文件（别覆盖用户的东西）
          · **本次任务里已经发出去的输出名** —— 打印驱动是异步落盘的，
            SumatraPDF 都退出了文件还可能没写完，光看 os.path.exists 会漏判，
            导致两个同名源文件拿到同一个目标名、后者把前者覆盖掉。
        """
        outdir = Path(str(self.settings.get("输出目录") or OUT_DIR)) / "虚拟打印机输出"
        try:
            outdir.mkdir(parents=True, exist_ok=True)
        except Exception:
            outdir = OUT_DIR
        stem = safe_filename(Path(name).stem) or "打印输出"
        cand = outdir / f"{stem}.pdf"
        n = 2
        while (str(cand).lower() in self.used_outputs) or cand.exists():
            cand = outdir / f"{stem}({n}).pdf"
            n += 1
            if n > 9999:
                break
        self.used_outputs.add(str(cand).lower())
        return str(cand)

    def _mark_print_failed(self, item, res, message: str) -> None:
        """把一份文件的打印结果记为失败，并把计数从「成功」栏挪到「失败」栏。

        为什么不能只看 `res.ok`：它的默认值就是 True（`JobResult()` 刚建出来时
        还没跑任何一步）。批量打印又是**攒一批再提交**的：
          · 延迟提交（普通打印机）：提交时这一份早就过了"记成功"那一行 → `counted=True`，
            要把已经加上的成功数减回来；
          · 立刻提交（虚拟打印机带 output_path）：这一份**还没**记成功 → `counted=False`，
            只需记一次失败，绝不能去减成功数（老代码减成了 -1，随后又被
            `res.ok = True` 翻回成功，于是"没打上"显示成"完成"）。
        """
        if res.counted:
            res.counted = False
            self.ok_count -= 1
        self.fail_count += 1
        res.ok = False
        res.message = message
        self.on_file_state(item, "失败")

    def _queue_print(self, item, res, path: str, signature: tuple, settings,
                     printer_name: str, out_path: str = ""):
        """把待打印的 PDF 攒起来，攒够一批或打印参数变了就交出去。

        SumatraPDF 一次调用可以打多个文件，把 N 个文件的打印合成一次进程调用，
        就省掉了 N-1 次约 0.4 秒的进程启动开销（纯 PDF 批量打印时这是主要耗时）。
        但攒着不交会白占磁盘，所以到 PRINT_BATCH_MAX 个就先提交一批。

        虚拟打印机（带 out_path）没法合并：`output=` 是一个作业写一个文件，
        多个作业写同一路径会互相打架，所以这类只能一个文件一次调用。
        """
        if out_path:
            # 虚拟打印机的输出必须逐个来，先把攒下的交掉，别再往同一批里塞
            self._flush_print_queue()
            self.print_queue.append((item, res, path, signature, settings, printer_name, out_path))
            self._flush_print_queue()
            return
        if self.print_queue and self.print_queue[0][3] != signature:
            self._flush_print_queue()          # 打印参数不一样，先交上一批
        elif len(self.print_queue) >= self._batch_limit():
            self._flush_print_queue()
        self.print_queue.append((item, res, path, signature, settings, printer_name, ""))

    def _batch_limit(self) -> int:
        """这一批攒够几个就提交。

        **首批用小门槛**（PRINT_BATCH_FIRST）：攒批是为了省 SumatraPDF 的进程启动
        开销（每批约 0.2 秒），但代价是"第一张纸要等满一批才出来"。Office 文件转换
        一个要 1~3 秒，攒满 20 个就意味着用户点完「开始」要先干等 20~60 秒才听见
        打印机响 —— 那正是"这软件怎么半天没反应"的来源。
        让第一批只攒 6 个就先交出去，打印机早早动起来，后面再回到 20 个一批。
        """
        # 取小：自测会把 PRINT_BATCH_MAX 临时改成 3 来验分批，那时首批也得跟着 3，
        # 否则测出来的是 6+1 而不是 3+3+1（2026-10-11 实测踩到）。
        if self._flushed_batches == 0:
            return min(PRINT_BATCH_FIRST, PRINT_BATCH_MAX)
        return PRINT_BATCH_MAX

    def _flush_print_queue(self):
        """把攒下的文件按顺序提交给打印机。"""
        if not self.print_queue:
            return
        self._flushed_batches += 1
        entries, self.print_queue = self.print_queue, []
        # 提交前先自检一遍：批量提交是**一次进程调用打多个文件**，其中任何一个
        # 打不开（0 字节、截断、被删掉了）都会让整批返回失败，然后我们会逐个重试 ——
        # 而"整批失败"时前面的文件可能已经进了打印队列，重试就会**重复出纸**。
        # 提前把打不了的挑出来单独判失败，批次里就只剩能打的，这条路基本不再触发。
        ok_entries, bad = [], []
        for entry in entries:
            why = _pdf_unprintable_reason(entry[2])
            if why:
                bad.append((entry, why))
            else:
                ok_entries.append(entry)
        for entry, why in bad:
            item, res = entry[0], entry[1]
            self._mark_print_failed(item, res, f"没有提交打印：{why}")
            self._log(f"跳过打印：{item.name} —— {why}")
        entries = ok_entries
        if not entries:
            return
        paths = [e[2] for e in entries]
        settings, pr = entries[0][4], entries[0][5]
        outs = [e[6] for e in entries]
        if any(outs):
            # 虚拟打印机：每个文件单独指定输出名，逐个提交，绝不弹「另存为」。
            # 正常情况下这批要么全是虚拟打印机、要么只有一个，这里仍按最坏情况兜底。
            for entry in entries:
                op = [entry[6]] if entry[6] else None
                self._print_group([entry], [entry[2]], entry[4], entry[5], output_paths=op)
        elif len(entries) > 1:
            before_ids = self._queue_ids_before(pr, settings)
            try:
                msg = printer.print_pdf_batch(paths, settings, pr)
                self._log(f"已一次提交 {len(entries)} 个文件：{msg}")
                for item, res, path, *_ in entries:
                    self._log(f"已打印：{item.name} → {pr}（{res.pages} 页）")
                self._verify_queue_seen(pr, before_ids)
            except JobCancelled:
                raise
            except printer.PrintCancelled as exc:
                # 取消时绝不走"逐个重试"（那会把已经进队列的再打一遍）
                raise JobCancelled(str(exc) or "已取消打印") from None
            except Exception as exc:
                # 一批里只要有一个文件有问题就会连累整批，退回去逐个重试，
                # 保住其中能正常打印的那些，也顺便定位到底是谁的问题。
                # ⚠ 但如果这一批其实已经**部分进了队列**（比如打印机中途报错），
                # 逐个重试就会把这些再打一遍。这里明确提醒用户去队列里看一眼。
                self._log(f"批量提交失败（{exc}），改为逐个重试 —— "
                          f"⚠ 若打印队列里已有部分作业，请先到「设置 → 打印队列…」里取消，"
                          f"避免重复出纸")
                for entry in entries:
                    self._print_group([entry], [entry[2]], entry[4], entry[5])
        else:
            self._print_group(entries, paths, settings, pr)
        # 清理待打印文件（选了「打印后不等待」就不能删，SumatraPDF 还在读它）
        keep = bool(settings.get("打印后不等待", False))
        left = 0
        for entry in entries:
            path = entry[2]
            if path in self.scratch_files:
                self.scratch_files.remove(path)     # 摘出待清理清单，别被收尾时删掉
            # ⚠ 只能删**程序自己产生的中间文件**。2026-10-11 加「免重排快路径」
            # 之后，排队里的路径可能是用户的**源文件**（参数没改动时直接把源文件
            # 交给打印机，省一次重排）；而这里原来是无条件 os.remove ——
            # 那会把用户的原文件删掉。以前排队里的永远是临时文件，所以一直没暴露。
            if not converters.in_scratch(path):
                continue                      # 用户的文件：一个字节都不动
            if keep:
                left += 1
                continue
            try:
                os.remove(path)
            except Exception as exc:                               # noqa: BLE001
                from . import errlog
                errlog.note_once("收尾：删除待打印文件失败", exc)
        if left:
            self._log(f"按「打印后不等待」保留了 {left} 个待打印文件"
                      f"（打印完由下次启动时的临时文件清理回收）")

    def _print_group(self, entries, paths, settings, printer_name: str,
                     output_paths=None):
        """提交一组（一般是一个）待打印文件，并更新每个文件的状态。"""
        before_ids = None
        if not output_paths:
            before_ids = self._queue_ids_before(printer_name, settings)
        try:
            msg = printer.print_pdf_batch(paths, settings, printer_name,
                                          output_paths=output_paths)
        except JobCancelled:
            raise
        except printer.PrintCancelled as exc:
            # 用户点了取消：这**不是**"这个文件打印失败"，而是整单要停下。
            # 交给上层按取消处理，避免把剩余文件一个个都标成失败。
            # 已提交进 spooler 的作业不会因为我们停下就消失，必须说清楚去哪儿清。
            self._log("已取消打印。⚠ 已经提交进打印队列的作业不会自动撤销，"
                      "请到「设置 → 打印队列…」里把它们取消，避免继续出纸")
            raise JobCancelled(str(exc) or "已取消打印") from None
        except Exception as exc:
            for item, res, path, *_ in entries:
                self._mark_print_failed(item, res, str(exc))
                self._log(f"打印失败：{item.name} —— {exc}")
            return
        for i, (item, res, path, *_) in enumerate(entries):
            if output_paths and i < len(output_paths):
                res.output = output_paths[i]
                self._log(f"已输出：{item.name} → {output_paths[i]}（{res.pages} 页）")
            else:
                self._log(f"已打印：{item.name} → {printer_name}（{res.pages} 页）{msg}")
        if not output_paths:
            self._verify_queue_seen(printer_name, before_ids)

    # ------------------------------------------------------------- 提交后校验
    # 2 秒而不是 6 秒（2026-10-11）：小作业在快打印机上常常"进队即出队"，
    # 轮询**永远抓不到**那个作业号，于是每批白等满 6 秒 —— 100 个文件分 5 批
    # 就是半分钟纯空转，而用户看到的是"打完了却还卡在那儿"。
    # 2 秒足够覆盖"作业确实进队"的正常情况，又不会把等待拖长。
    QUEUE_VERIFY_TIMEOUT = 2.0

    def _queue_ids_before(self, printer_name: str, settings):
        """提交前抓作业号快照；返回 None 表示这次不校验。

        不校验的三种情况：
          · 「打印后不等待」—— SumatraPDF 还在后台启动/灌数据，队列里暂时没有
            不代表没提交，校验只会制造假警报；
          · 本单里已经校验失败过一次（避免 100 个文件刷 100 条一样的警告）；
          · 队列读不到（queue_job_ids 返回 None，网络打印机掉线等）。
        """
        if self._queue_verify_disabled:
            return None
        if settings.get("打印后不等待", False):
            return None
        return printer.queue_job_ids(printer_name)

    def _verify_queue_seen(self, printer_name: str, before_ids):
        """提交成功后再确认一眼：队列里真的出现了新作业（软校验，不打断流程）。

        为什么需要：SumatraPDF 返回 0 只代表"它把活交出去了"，个别驱动会把作业
        **静默吞掉**（本机实测「导出为WPS PDF」干过这事）。队列里看不到新作业时
        给一条警告，指路到「设置 → 打印队列…」，让用户自己确认。
        """
        if before_ids is None:
            return
        seen = printer.wait_for_new_job(printer_name, before_ids,
                                        timeout=self.QUEUE_VERIFY_TIMEOUT)
        if seen is None:
            return                      # 队列读不到：跳过，不误报
        if not seen:
            self._queue_verify_disabled = True      # 本单不再重复提示，避免刷屏
            self._log(f"⚠ 提交完成，但在「{printer_name}」的打印队列里暂未看到对应作业 —— "
                      f"如果打印机一直没动静，请到「设置 → 打印队列…」看一眼，"
                      f"或检查打印驱动与连接（个别驱动会吞作业）")

    # --------------------------------------------------------------
    def _after_print(self, items, results):
        """打印成功后对源文件的处理：移动 / 复制 / 删除。"""
        action = str(self.settings.get("打印后操作", "不处理"))
        if action == "不处理":
            return
        folder = str(self.settings.get("打印后文件夹", "") or "")
        for item, res in zip(items, results):
            # 每轮都要检查取消：否则用户点了「取消」，源文件还是会被删/被搬走。
            self._check()
            if not res.ok:
                continue
            self._wait_if_paused()
            try:
                src = item.path
                if not os.path.exists(src):
                    continue
                if action == "删除源文件":
                    os.remove(src)
                    self._log(f"打印后已删除：{item.name}")
                elif action in ("移动到文件夹", "复制到文件夹"):
                    if not folder:
                        self._log("打印后处理已跳过：未指定目标文件夹")
                        return
                    os.makedirs(folder, exist_ok=True)
                    # 目标就是源文件所在目录时（2026-10-11 审计 S4-E）：
                    # 「移动」是个空动作，却会生成"报告 (1).pdf"这种莫名其妙的副本；
                    # 「复制」则会悄悄多出一份同名文件。两种都要说清楚。
                    _same_dir = (os.path.normcase(os.path.abspath(folder))
                                 == os.path.normcase(os.path.abspath(os.path.dirname(src))))
                    if _same_dir and action == "移动到文件夹":
                        self._log(f"打印后无需移动：{item.name} 本来就在目标文件夹里")
                        continue
                    if _same_dir:
                        self._log(f"注意：目标文件夹与源文件所在文件夹相同，"
                                  f"会在同目录再生成一份副本（名字会加序号）：{item.name}")
                    dst = unique_path(os.path.join(folder, os.path.basename(src)))
                    if action == "移动到文件夹":
                        try:
                            shutil.move(src, dst)
                        except Exception as exc:
                            if os.path.exists(dst) and os.path.exists(src):
                                # 跨盘移动＝复制+删源：删源失败会**留下两份**，
                                # 必须告诉用户，否则他以为文件已经搬走了。
                                self._log(f"⚠ 已复制到目标，但源文件删不掉（多半正被别的"
                                          f"程序打开）：{src}\n   目标：{dst}\n"
                                          f"   请关掉打开它的程序后手动删除源文件，"
                                          f"否则同一份文件会留两份（{exc}）")
                                continue
                            raise
                    else:
                        try:
                            shutil.copy2(src, dst)
                        except Exception as exc:
                            raise RuntimeError(
                                f"复制失败：{exc}（目标可能正被占用，或磁盘空间不足）") from exc
                    self._log(f"打印后已{'移动' if action.startswith('移动') else '复制'}：{item.name}")
            except Exception as exc:
                # 占用/权限这类问题给出"怎么办"，而不是只把系统错误码丢出来
                _hint = ""
                _low = str(exc).lower()
                if any(k in _low for k in ("permission", "denied", "being used",
                                           "errno 13", "占用", "拒绝访问")):
                    _hint = ("—— 源文件多半正被别的程序打开着；关掉它（或重启资源管理器）"
                             "之后再手动处理这个文件")
                self._log(f"打印后处理失败（{item.name}）：{exc}{_hint}")
