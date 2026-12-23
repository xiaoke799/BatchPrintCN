# -*- coding: utf-8 -*-
"""多语言支持。

中文原文就是默认语言包：所有界面/日志文案在源码里保持中文，
需要显示时统一走 ``tr()``。英文等译文放在 ``app/locales`` 里。

设计取舍：
  · 设置文件里的 ``主题``/``纸张``/``输出模式`` 等**值仍是中文**，这是内部稳定 key，
    引擎、命令行参数和自测都依赖它们。翻译只发生在显示层，切换语言不会让旧设置失效。
  · 语言选择存在设置文件里；调用 ``set_language`` 只改当前进程状态并保存设置，
    由调用方决定何时重建界面。
"""

from __future__ import annotations

from .config import load_settings, save_settings

LANG_ZH = "中文"
LANG_EN = "English"
SUPPORTED = (LANG_ZH, LANG_EN)
SETTING_KEY = "界面语言"


def tr(text: str) -> str:
    """把中文原文翻译成当前语言；没有译文或不是字符串时原样返回。

    刻意接受任意对象：日志里会拼进 int/path/异常对象，直接 ``return text``
    可以让调用点不必先判断类型。
    """
    if not isinstance(text, str) or not text:
        return text
    if _language == LANG_ZH:
        return text
    table = _get_table()
    return table.get(text, text)


# 常见调用点别名：读代码的人一眼能看出"这句是要翻译的"。
t = tr


def tf(template: str, **kwargs) -> str:
    """翻译带占位符的模板，再代入参数（``{name}`` 风格）。

    中文原文作为 key；英文语言包里放同样占位符的模板。找不到译文或占位符
    对不上时退回中文模板，绝不因为翻译问题让日志/状态栏抛异常。
    """
    s = tr(template)
    try:
        return s.format(**kwargs)
    except Exception:                                             # noqa: BLE001
        try:
            return str(template).format(**kwargs)
        except Exception:                                         # noqa: BLE001
            return s


def current_language() -> str:
    return _language


def set_language(lang: str, save: bool = True) -> str:
    """切换当前语言；未知语言一律回退到中文。返回实际生效的语言。"""
    global _language
    _language = lang if lang in SUPPORTED else LANG_ZH
    if save:
        data = load_settings()
        data[SETTING_KEY] = _language
        save_settings(data)
    return _language


def init_from_settings() -> str:
    """从设置文件读取语言；坏文件/旧版本没有该键时保持中文。"""
    try:
        lang = load_settings().get(SETTING_KEY, LANG_ZH)
    except Exception:
        lang = LANG_ZH
    return set_language(str(lang), save=False)


def _get_table() -> dict[str, str]:
    global _table
    if _table is None:
        try:
            from .locales.en import TRANSLATIONS
            _table = TRANSLATIONS
        except Exception:
            _table = {}
    return _table


_language: str = LANG_ZH
_table: dict[str, str] | None = None
