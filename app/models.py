# -*- coding: utf-8 -*-
"""数据模型：文件条目与打印参数。"""

from __future__ import annotations

import itertools
import os
from dataclasses import dataclass, field
from typing import Optional

from .config import DEFAULT_SETTINGS
from .utils import file_kind, format_size

# 每个文件条目一个**稳定且唯一**的编号，用来当界面列表的行标识（iid）。
# 以前用 `str(id(item))`：对象释放后 id 会被复用，理论上会撞行；
# 而且列表刷新时无法在删除前先记下"选中了谁"。计数器不受生命周期影响。
_item_uid = itertools.count(1)


@dataclass
class PrintSettings:
    """一份打印参数。全局一份，每个文件可有覆盖项。"""
    data: dict = field(default_factory=lambda: dict(DEFAULT_SETTINGS))

    def get(self, key: str, default=None):
        return self.data.get(key, DEFAULT_SETTINGS.get(key, default))

    def set(self, key: str, value) -> None:
        self.data[key] = value

    def copy(self) -> "PrintSettings":
        return PrintSettings(dict(self.data))

    def summary(self) -> str:
        nup = self.get("每张纸页数", 1)
        parts = [
            self.get("纸张", "A4"),
            self.get("方向", "自动"),
            self.get("单双面", "单面"),
            self.get("色彩", "彩色"),
            f"{self.get('份数', 1)}份",
        ]
        if int(nup) > 1:
            parts.append(f"{nup}合1")
        rng = str(self.get("页码范围", "")).strip()
        if rng:
            parts.append(f"页码{rng}")
        return " / ".join(parts)


@dataclass
class FileItem:
    path: str
    name: str = ""
    kind: str = ""
    size_text: str = ""
    size_bytes: int = 0
    pages: int = 0
    enabled: bool = True
    status: str = "待处理"
    page_size: str = ""                              # 原文档页面尺寸，如 297×210毫米（横）
    override: Optional[PrintSettings] = None     # None = 跟随全局
    extra: str = ""                              # 备注 / 错误信息
    uid: int = field(default_factory=lambda: next(_item_uid))   # 界面列表行标识

    @property
    def iid(self) -> str:
        """界面列表里的行标识（稳定、唯一、与对象生命周期无关）。"""
        return f"f{self.uid}"

    def __post_init__(self):
        if not self.name:
            self.name = os.path.basename(self.path)
        if not self.kind:
            self.kind = file_kind(self.path)
        try:
            self.size_bytes = os.path.getsize(self.path)
            self.size_text = format_size(self.size_bytes)
        except Exception:
            self.size_text = "-"

    def uses_global(self) -> bool:
        return self.override is None

    def effective(self, global_settings: PrintSettings) -> PrintSettings:
        return global_settings if self.override is None else self.override

    @property
    def succeeded(self) -> bool:
        """这次任务里成功过没有。

        引擎成功的状态形如「完成（12 页）」；失败是「失败」，没跑到的是「待处理」。
        用前缀判断而不是枚举全表，以后加新状态也不会漏。
        """
        return str(self.status).startswith("完成")

    def to_dict(self) -> dict:
        return {
            "路径": self.path,
            "启用": self.enabled,
            "参数": None if self.override is None else self.override.data,
        }

    @staticmethod
    def from_dict(d: dict) -> "FileItem":
        path = d.get("路径", "")
        if not path or not os.path.exists(path):
            raise ValueError("文件不存在")
        item = FileItem(path=path)
        item.enabled = bool(d.get("启用", True))
        ov = d.get("参数")
        if isinstance(ov, dict):
            merged = dict(DEFAULT_SETTINGS)
            merged.update(ov)
            item.override = PrintSettings(merged)
        return item


@dataclass
class JobResult:
    file_path: str = ""
    ok: bool = True
    message: str = ""
    pages: int = 0
    output: str = ""
    # 打印份数是否已经计入成功数：延迟提交时先记成功（counted=True），
    # 队列里发现没打出来再回滚；立刻提交时还没记成功（counted=False）。
    counted: bool = False


def pending_items(items: list[FileItem]) -> list[FileItem]:
    """过滤出还没成功的文件（失败 / 待处理 / 处理中）——「重跑未成功项」用。

    注意：任务被取消时没跑到的文件状态是「待处理」，也会被算进来 —— 这正是
    想要的（取消后接着跑没做完的部分）。
    """
    return [i for i in items if not i.succeeded]
