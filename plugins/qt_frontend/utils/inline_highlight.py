"""Qt 和网页代码块所用的内联配色。只复用格式化器，不保存代码或渲染结果。"""

from threading import local
from typing import Literal

_state = local()


def inline_formatter(style: Literal["dracula", "friendly", "monokai"]):
    """每个渲染线程按主题复用 Pygments 的样式表，避免不同线程共享可变状态。"""
    formatter = getattr(_state, style, None)
    if formatter is None:
        from pygments.formatters.html import HtmlFormatter

        formatter = HtmlFormatter(style=style, noclasses=True, nowrap=True)
        setattr(_state, style, formatter)
    return formatter
