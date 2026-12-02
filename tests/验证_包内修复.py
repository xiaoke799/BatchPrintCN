# -*- coding: utf-8 -*-
"""开包验证：修复真的随包发出去了吗？

从 PyInstaller 产物里把 app.* 模块掏出来，检查这些修复的标记是否存在：
  · 一轮：writes_pdf_file / used_outputs（虚拟打印机不弹「另存为」）
  · 二轮：临时文件唯一化、提交前预校验、解压上限、EXIF 转正、错误日志、页码严格解析
不靠"打包成功"这种说法，只看包里的字节 —— 源码改了但产物没重打，这里就会红。
"""
import marshal
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]

MARKERS = {
    "app.printer": ["writes_pdf_file", "is_virtual_printer", "output_paths",
                    "_print_each_with_output"],
    "app.engine": ["writes_pdf_file", "used_outputs", "_virtual_output_path",
                   # 二轮：中间文件名带 PID+运行标记、提交前自检、批量失败的重试提示
                   "_run_tag", "_pdf_unprintable_reason", "没有提交打印",
                   # 五轮（2026-10-10）：「文件一页打成两页」的解释与固定纸张提醒
                   "_explain_extra_pages", "overfull_files",
                   # 六轮（2026-10-10）：把 converters/printer 的告警真正接进任务日志
                   # （这两个模块的 _warn 一直没被 set_logger 接上，提示写进空气里）
                   "set_logger",
                   # 七轮（2026-10-10）：临时目录被程序修过要让用户看见
                   "TEMP_FIX_NOTE",
                   # 十一轮（2026-10-10 晚）：份数被折进 PDF 两次（3 页 3 份 =
                   # 27 页）、预计用纸重复计份数、虚拟打印机提交失败被记成「完成」
                   "_mark_print_failed", "counted", "per_copy_pages", "baked",
                   # 十二轮（2026-10-10 深夜）：Office 通道确定没戏时，把后面同类文件
                   # 交给**一次** LibreOffice 调用（实测 5 个 xlsx 14.10s → 3.77s），
                   # 分块执行、批间响应暂停/取消（见 converters.libreoffice_batch）
                   "_prebake_office", "_take_prebaked", "_prebaked", "_PREBAKE_CHUNK",
                   # 十三轮（2026-10-11）：打印提速与「合并成一个文件输出」——
                   #   · _layout_is_noop：参数一个字都没改就**不做重排**，直接把源文件
                   #     交给打印机（省掉一次整篇重排 + 一次落盘）；
                   #   · PRINT_BATCH_FIRST：首批只攒 6 个就提交，打印机早早响（原来要
                   #     干等满 20 个，Office 文件就是干等 20~60 秒）；
                   #   · _batch_limit / _flushed_batches：首批小门槛、之后回到 20 个一批；
                   #   · in_scratch：打印队列收尾只删**程序自己的**中间文件，
                   #     用户的源文件一个字节都不动（免重排后排队里可能就是源文件！）。
                   "_layout_is_noop", "PRINT_BATCH_FIRST", "_batch_limit",
                   "_flushed_batches", "合并成一个文件", "in_scratch",
                   # 十五轮（2026-10-11 深夜，每文件开销）：40 个文件的剖面显示每个文件
                   # 被 PyMuPDF 打开 7 次、做 12 次 Path.resolve()、32 次 stat ——
                   #   · `in_scratch()` 先做不碰盘的 abspath 前缀判断，中间目录只 resolve
                   #     一次（`_scratch_roots`）；
                   #   · 「禁止打印」与「保留权限」合成一次打开（`source_guard`）；
                   #   · 免重排时复用刚打开的那份文档，不再开第二遍。
                   "source_guard",
                   # 十六轮：批量预转换走独立的 lo-batch 缓存通道，不与 to_pdf 串扰
                   "lo-batch", "convcache"],
    "app.utils": ["ARCHIVE_MAX_ENTRIES", "ARCHIVE_MAX_TOTAL_BYTES", "safe_mkstemp",
                  # 十一轮（2026-10-10 晚）：DWG 分支原来用 tempfile.mkdtemp ——
                  # 它和 mkstemp 是同一套"失败就换个名字接着试"的无限重试循环
                  "safe_mkdtemp",
                  "unique_path", "需要额外的第三方组件"],
    "app.converters": ["exif_transpose", "MAX_PIXELS", "mupdf_warnings",
                     # 十五轮：中间目录只 resolve 一次（`in_scratch` 不再每次碰盘）
                     "_scratch_roots",
                       "_office_fallback",
                       # 五轮（2026-10-10）：缩放到一页改成离线改工作表 XML，
                       # 以及"整机级失败只试一次"（打印机离线时不再每文件白等冷启动）
                       "patch_ooxml_fit", "fitToPage", "_printer_level_failure",
                       "_com_channel_failure",
                       # 六轮（2026-10-10）：竖排(rot=255)合并单元格贴左边 —— 给
                       # LibreOffice 的副本去掉 wrapText；打印机离线时临时切换默认
                       # 打印机以保住 Office 通道（排版最忠实），用完还原
                       "fix_stacked_text_for_lo", "_strip_wrap_on_stacked_text",
                       "switch_default_printer", "restore_default_printer",
                       "_retry_with_safe_printer",
                       # 七轮（2026-10-10）：打包版 119 份全部「impl_store 存不下去」
                       # 的兜底 —— 换新配置目录/换输出目录重试、完整输出落盘
                       "_lo_convert_with_self_heal", "_reset_lo_profile",
                       "_dump_lo_output", "LibreOffice失败输出.txt",
                       # 十二轮（2026-10-10 深夜）运行稳定性/转换效率/静默转换：
                       #   · 编组：_run_with_watchdog 在新线程里调 COM 属于跨公寓用法，
                       #     实测立刻报 RPC_E_WRONG_THREAD，然后整条 Office 通道被拉黑
                       #     → 全批退化到 LibreOffice。现在创建线程编组、执行线程换接口。
                       #   · 批量预转换：Office 通道确定没戏时，一次 soffice 调用转多个
                       #     文件（实测 5 个 xlsx：14.10s → 3.77s，快 3.7 倍）。
                       #   · 静默：按组件关掉宏提示/链接询问/文档恢复；带密码的文件
                       #     提前认出来（否则弹隐藏密码框 → 卡 120 秒 → 拖垮整批）。
                       "_marshal_app", "_unmarshal_app", "_com_wrong_thread",
                       "_harden_com_app", "_open_hidden", "office_encrypted",
                       "libreoffice_batch", "office_batchable", "com_dead_for",
                       # 十二轮附带修掉的真问题：safe_mkdtemp 原来用 os.mkdir(…, 0o700)，
                       # 而 tempfile.mkdtemp 内部正是这么干的 —— 这种目录建出来连
                       # 创建它的进程都写不进去（"建目录成功、往里拷文件失败"）。
                       # 现在 utils.safe_mkdtemp 不带 mode，自测里有可写性断言兜着。
                       "_QUIET_PER_FAMILY", "_com_family", "_set_com_prop",
                       # 十六轮：to_pdf 加缓存包装；降级引擎打标记、产物不进缓存
                       "to_pdf", "_to_pdf_uncached", "_mark_fallback",
                       "_CONV_STATE", "convcache"],
    # 十轮（2026-10-10）：临时目录探测原来用 tempfile.mkstemp —— 它在 Windows 上
    # 失败会**无上限重试**，于是启动过程空转：进程活着、窗口不出、exe 被占住，
    # 用户看到的就是「运行不了，解压的也运行不了，还删除不了」。现在只试一次 + 限时，
    # 建临时文件一律走 utils.safe_mkstemp。这几条标记就是"包里确实是新逻辑"的凭据。
    "app.config": ["_ensure_usable_temp_dir", "TEMP_FIX_NOTE", "_temp_writable",
                   "_probe_file", "_probe_with_timeout", "_PROBE_OPEN",
                   "PROBE_TIMEOUT", "_LAST_PROBE_STUCK",
                   # 十六轮：缓存目录独立 + TMP 指向不可达 UNC 时启动不卡 42 秒
                   "CACHE_DIR", "_is_network_path"],
    "app.errlog": ["错误日志.txt", "report_callback_exception",
                   # 十六轮：同处同异常只记一次的 note_once（300 个文件不刷屏）
                   "note_once", "reset_notes"],
    # 十一轮（2026-10-10 晚）：现场信息回流。
    # 真机复盘发现"启动阶段的故障根本进不了历史记录"（历史只记跑完的任务），
    # 用户报"运行不了"时开发者手里一条失败都没有。这两条就是那次的凭据：
    #   · 启动留痕：走到事件循环才清标记，下次启动把"上次卡在哪一步"讲给用户；
    #   · 一键诊断包：环境 + 日志 + 历史 + 设置打成一个 zip。
    "app.diagnose": ["build_bundle", "env_lines", "startup_note", "诊断包_",
                     "上次启动未完成.txt", "怎么用.txt"],
    "app.pdfops": ["没有页面", "正被别的程序打开", "source_guard",
                   # 五轮（2026-10-10）：末页只剩一点点内容 → 认得出"只差一点点"
                   "last_page_almost_empty"],
    # 三轮补做：多显示器下对话框/提示框要摆到主窗口所在那台显示器上
    "app.ui_dialogs": ["place_on_master_monitor", "work_area_of", "MonitorFromPoint",
                       "GetMonitorInfoW",
                       # 四轮：程序里能看第三方许可证（AGPL/GPL 合规）
                       "NoticesDialog", "第三方组件与许可证",
                       # 九轮（2026-10-10）：对话框顶层底色跟上主题（深色下不再露浅灰边）
                       "paint_dialog", "CHECK_STYLE",
                       # 十一轮（2026-10-10 晚）：「关于」里一键导出诊断包（现场信息回流）
                       "_export_diagnose", "导出诊断包",
                       # 十六轮：环境自检窗口 / 任务完成中文按钮 / 历史重打与清空
                       "EnvCheckDialog", "TaskDoneDialog", "HistoryDialog",
                       "重新打印这一批"],
    "app.ui_main": ["place_on_master_monitor", "work_area_of", "NoticesDialog",
                    # 八轮（2026-10-10）：文件列表列宽按内容自适应（用户反馈"表头能拖
                    # 但不会自适应，每次打开都显示不全"），手工宽度当地板、只有真拖了
                    # 分隔线才记进设置
                    "autofit_columns", "autofit_column", "_needed_widths",
                    "MAX_WIDTHS", "_trim_to_viewport", "_shrink_order",
                    # 九轮（2026-10-10）：勾选框自画 ✓（clam 自带的选中态是个小叉，
                    # 用户说"像关闭"），提示文字切主题后跟着刷新
                    # 十轮（2026-10-10）：用户报"运行不了、解压的也运行不了、还删除不了"——
                    # 现场抓到 5 个无窗口进程在空转；开窗过程中的打印机/纸盒查询改成
                    # 后台线程 + 限时，主线程不再被它拖住
                    "_query_with_timeout", "_apply_printer_list", "_show_saved_printer",
                    "PRINTER_QUERY_TIMEOUT",
                    "install_check_style", "CHECK_STYLE", "preview_bg",
                    # 十四轮（2026-10-11 晚，多文件不卡顿）：300 个文件实测出来的两处
                    # 主线程热点 ——
                    #   · 任务运行时一秒几百条日志，逐条 insert + see("end") 让**每一轮
                    #     消息处理**最慢占到 134ms；改成攒一轮一次性写入（_log_buf /
                    #     _in_poll / _flush_logs），最慢一轮降到 12ms；
                    #   · 加 300 个文件时列宽自适应一次卡 518ms：量宽度先按"字数 × 单字
                    #     上限"粗筛（_max_char_px），收尾的视口微调在长列表上最多 2 轮。
                    "_log_buf", "_in_poll", "_flush_logs", "_max_char_px",
                    # 十六轮：帮助菜单自检入口 / 单实例收件轮询 / 历史批次重载
                    "open_env_check", "_poll_inbox", "_reload_history_batch",
                    "打印环境自检",
                    # 十七轮（2026-11-17）：用户报「这里能滑动出来一片空白」——
                    # 页签滚动区域改为顶部恒为 0、高度取 max(内容, 画布)，
                    # 内容放得下收起滚动条、滚轮先确认指针在本页签里。
                    "_in_this_tab", "winfo_containing", "need_scroll",
                    "grid_remove", "canvasy"],
    # 九轮新增模块：勾选框图标 + 对话框底色
    "app.uistyle": ["CHECK_STYLE", "install_check_style", "_draw_icon",
                    "paint_dialog", "current_theme", "set_current_theme"],
    # 十六轮（2026-11-17）：环境自检 / 单实例 / 转换缓存 / 异常收敛四块。
    # 这三个是**新模块**，而且大多走运行时动态 import —— 只改源码没重打包，
    # 或 PyInstaller 没把它们收进 PYZ，这里会立刻变红（比"打包成功"可靠）。
    "app.envcheck": ["run_checks", "format_report", "report_json",
                     "_quick_process", "CheckResult", "summarize"],
    "app.single_instance": ["acquire", "deliver", "poll_inbox", "cli_files",
                            "MUTEX_NAME"],
    "app.convcache": ["make_key", "lookup", "store", "cleanup", "SCHEMA",
                      "BP_DISABLE_CONV_CACHE", "lo-batch", "stale"],
}

TARGETS = [
    # 只验文件夹版：它是现在唯一的 exe 形态，也是 MSI 的**原料**——
    # 它旧了，MSI 装出来的就全是旧逻辑（2026-10-09 真出过这种事）。
    ("文件夹版", BASE / "发行版" / "小可批量打印助手" / "小可批量打印助手.exe"),
]

# 必须随包发出的数据文件（不在模块里，走 --add-data）
NEED_DATA = [
    "app/images/donation_wechat.png",
    "app/images/donation_alipay.png",
    "tools/SumatraPDF.exe",
    "tools/SumatraPDF-GPLv3.txt",
    # 四轮：第三方组件与许可证声明 + 各组件许可证全文（AGPL/GPL 义务）
    "第三方组件与许可证.txt",
    # 程序里那个查看窗口的索引：缺了就退化成按文件名列目录（能看，但少了组件名/版本/许可证名）
    "许可证索引.json",
    "licenses/AGPL-3.0.txt",
    "licenses/Pillow-MIT-CMU.txt",
    "licenses/NumPy-BSD-3-Clause.txt",
    "licenses/matplotlib-LICENSE.txt",
    "licenses/PyMuPDF-与-MuPDF-AGPL-3.0.txt",
]


def read_pyz(exe: Path):
    """把 exe 里的 PYZ 归档读成 {名字: 字节}。"""
    from PyInstaller.archive.readers import CArchiveReader
    out = {}
    car = CArchiveReader(str(exe))
    toc = getattr(car, "toc", {})
    pyz_name = None
    for name in toc:
        if str(name).endswith(".pyz") or str(name).lower() == "pyz-00.pyz":
            pyz_name = name
            break
    if pyz_name is None:
        return out
    data = car.extract(pyz_name)
    from PyInstaller.archive.readers import ZlibArchiveReader
    import tempfile
    with tempfile.NamedTemporaryFile(suffix=".pyz", delete=False) as f:
        f.write(data)
        tmp = f.name
    try:
        z = ZlibArchiveReader(tmp)
        for key in z.toc:
            try:
                out[key] = z.extract(key)
            except Exception:
                pass
    finally:
        import os
        try:
            os.remove(tmp)
        except Exception:
            pass
    return out


def read_archive_toc(exe: Path) -> set:
    """取 CArchive 的条目名（--add-data / --add-binary 放的东西在这里）。"""
    from PyInstaller.archive.readers import CArchiveReader
    try:
        car = CArchiveReader(str(exe))
    except Exception:
        return set()
    return {str(n).replace("\\", "/").lstrip("/") for n in getattr(car, "toc", {})}


def data_present(exe: Path, rel: str, toc: set) -> bool:
    """数据文件在不在产物里。

    两种产物的摆法不一样，别用同一套判定：
      · 文件夹版：随包的数据在 exe 同级目录与 `_internal\\` 下，两处都查；
      · 文件夹版：内容**平铺在磁盘上**（PyInstaller 6 放在 `_internal\\` 下），
        查 exe 同级与 `_internal\\` 两处。
    （早先这里只查 TOC，于是文件夹版被判"没带赞赏码/SumatraPDF"，纯属误报。）
    """
    if rel in toc:
        return True
    return (exe.parent / rel).exists() or (exe.parent / "_internal" / rel).exists()


def main() -> int:
    fails = 0
    for label, exe in TARGETS:
        print("=" * 70)
        print(f"{label}：{exe}")
        if not exe.exists():
            print("  ❌ 不存在")
            fails += 1
            continue
        import datetime
        print("  文件时间:", datetime.datetime.fromtimestamp(exe.stat().st_mtime),
              f"大小 {exe.stat().st_size:,} 字节")
        try:
            mods = read_pyz(exe)
        except Exception as exc:
            print("  ❌ 读归档失败:", exc)
            fails += 1
            continue
        print(f"  归档里共 {len(mods)} 个模块")
        for mod, marks in MARKERS.items():
            blob = None
            for k, v in mods.items():
                if str(k).replace("/", ".").startswith(mod):
                    blob = v
                    break
            if blob is None:
                print(f"  ❌ 找不到模块 {mod}")
                fails += 1
                continue
            hit, miss = [], []
            raw = marshal.dumps(blob) if hasattr(blob, "co_code") else (
                blob if isinstance(blob, (bytes, bytearray)) else b"")
            for m in marks:
                (hit if m.encode("utf-8") in raw else miss).append(m)
            ok = not miss
            print(f"  {'✅' if ok else '❌'} {mod}"
                  f"  命中 {len(hit)}/{len(marks)}"
                  + (f"  缺: {miss}" if miss else ""))
            if miss:
                fails += 1

        # 随包的数据文件（赞赏码、SumatraPDF）——「关于」里没有收款码就是这里漏了
        toc = read_archive_toc(exe)
        for need in NEED_DATA:
            ok = data_present(exe, need, toc)
            print(f"  {'✅' if ok else '❌'} 数据文件 {need}"
                  + ("" if ok else "   ← 不在产物里，「关于」里会看不到二维码 / 打不了印"))
            if not ok:
                fails += 1
    print("=" * 70)
    print("结论：", "✅ 修复与资源都已随包发出" if fails == 0 else f"❌ {fails} 项没通过")
    return 0 if fails == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
