# -*- coding: utf-8 -*-
"""离屏实拍：深色主题下 hub 卡可读性（临时调试脚本）"""
import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PyQt5.QtCore import Qt  # noqa: E402
from PyQt5.QtGui import QIcon, QPixmap  # noqa: E402
from PyQt5.QtWidgets import QApplication  # noqa: E402

OUT = ROOT / ".drifox" / "tmp"
app = QApplication.instance() or QApplication(sys.argv)

from app.utils.design_tokens import Colors  # noqa: E402
from app.utils.theme_manager import theme_manager  # noqa: E402

theme = theme_manager.get_theme("true-black") or {}
colors = theme.get("colors") or {}
print("dark tokens sample:", {k: colors.get(k) for k in ("card_bg", "text_primary", "text_muted", "hover_bg", "divider_color", "border")})

# 把深色主题色注入 Colors（渲染验证用，不改全局设置）
for attr, yaml_key in (
    ("CARD_BG", "card_bg"),
    ("TEXT_PRIMARY", "text_primary"),
    ("TEXT_SECONDARY", "text_secondary"),
    ("TEXT_MUTED", "text_muted"),
    ("HOVER_BG", "hover_bg"),
    ("HOVER_BG_STRONG", "hover_bg_strong"),
    ("DIVIDER_COLOR", "divider_color"),
    ("BORDER", "border"),
    ("TAB_ACTIVE_BG", "tab_active_bg"),
):
    if colors.get(yaml_key):
        val = colors[yaml_key]
        if attr == "CARD_BG":
            val = val.rsplit(",", 1)[0] + ", {alpha})" if val.startswith("rgba(") else val
        setattr(Colors, attr, val)
Colors._cached_theme_items = frozenset({"forced-dark"})

spec = importlib.util.spec_from_file_location(
    "hub_card_probe", ROOT / "plugins" / "plugin-hub" / "ui" / "hub_card.py"
)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


def fake_entries():
    names = ["上下文洞察", "2048", "B站值班", "Git 仪表盘", "Git 面板", "magpie",
             "WebDAV 备份", "中国象棋", "像素团队工作室", "定时任务",
             "快捷键管理", "打砖块"]
    return [{"kind": "card", "key": f"k{i}", "title": n, "plugin_name": f"p{i}", "pinned": False}
            for i, n in enumerate(names)]


card = mod.PluginHubCard()
card._custom_entries = fake_entries
icon = QIcon(str(ROOT / "plugins" / "plugin-hub" / "icon.svg"))
card._entry_icon = lambda _e: icon
card.reload()
card.resize(360, 480)
card.show()
app.processEvents()
pix = QPixmap(card.size())
pix.fill(Qt.transparent)
card.render(pix)
pix.save(str(OUT / "hub_dark.png"))
print("saved dark", pix.size())
