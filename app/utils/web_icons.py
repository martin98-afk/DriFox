"""将主程序单色 SVG 嵌入独立 HTML，不依赖 Qt、文件系统或外部网络。"""

import re
from base64 import b64encode
from functools import lru_cache
from html import escape

from app.utils.web_icon_data import WEB_ICON_SVG


@lru_cache(maxsize=128)
def icon_url(name: str, color: str) -> str:
    svg = WEB_ICON_SVG[name].replace("#ffffff", escape(color, quote=True))
    data = b64encode(svg.encode()).decode("ascii")
    return f'url("data:image/svg+xml;base64,{data}")'


def icon_css(style: str, *, light: bool | None = None) -> str:
    """只嵌入当前样式引用的图标。固定主题的报告无需携带另一份资源。"""
    names = sorted(set(re.findall(r"var\(--df-icon-([a-z-]+)\)", style)))

    def rule(selector: str, color: str) -> str:
        declarations = "".join(f"--df-icon-{name}:{icon_url(name, color)};" for name in names)
        return f"{selector}{{{declarations}}}"

    if light is not None:
        return rule(":root", "#333333" if light else "#ffffff")
    return rule(":root", "#333333") + rule(":root[data-scheme=dark]", "#ffffff")
