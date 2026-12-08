# -*- coding: utf-8 -*-
"""离屏实拍 plugin-hub 卡：验证布局/样式/关闭钮位置（临时调试脚本）

不走能力池（离屏无插件宿主），直接给卡片塞假条目渲染，检查：
- 关闭钮在右上、不压标题
- 网格两列、卡片表面/hover 样式生效
- 空态与有内容两种形态
"""
import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PyQt5.QtCore import QSize, Qt  # noqa: E402
from PyQt5.QtGui import QIcon, QPixmap  # noqa: E402
from PyQt5.QtWidgets import QApplication  # noqa: E402

OUT = ROOT / ".drifox" / "tmp"
OUT.mkdir(parents=True, exist_ok=True)

app = QApplication.instance() or QApplication(sys.argv)

try:
    from qfluentwidgets import Theme, setTheme

    setTheme(Theme.DARK)
except Exception as e:  # noqa: BLE001
    print("theme init skipped:", e)

from app.utils.design_tokens import Colors  # noqa: E402

Colors.refresh()
print("CARD_BG =", Colors.CARD_BG.format(alpha=190))
print("TEXT_PRIMARY =", Colors.TEXT_PRIMARY, "| BORDER =", Colors.BORDER)

spec = importlib.util.spec_from_file_location(
    "hub_card_probe", ROOT / "plugins" / "plugin-hub" / "ui" / "hub_card.py"
)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


def fake_entries():
    names = [
        "上下文洞察", "2048", "B站值班", "Git 仪表盘", "Git 面板",
        "magpie", "WebDAV 备份", "中国象棋", "像素团队工作室", "定时任务",
        "快捷键管理", "打砖块",
    ]
    return [
        {"kind": "card", "key": f"k{i}", "title": n, "plugin_name": f"p{i}", "pinned": False}
        for i, n in enumerate(names)
    ]


def render(card, path, w=380, h=520):
    card.resize(w, h)
    card.show()
    app.processEvents()
    pix = QPixmap(card.size())
    pix.fill(Qt.transparent)
    card.render(pix)
    pix.save(str(path))
    print("saved", path, pix.size())


card = mod.PluginHubCard()
card._custom_entries = fake_entries  # 顶替能力池
real_icon = QIcon(str(ROOT / "plugins" / "plugin-hub" / "icon.svg"))
print("probe icon null =", real_icon.isNull())
card._entry_icon = lambda _e: real_icon
card.reload()
render(card, OUT / "hub_filled.png")
render(card, OUT / "hub_narrow.png", 330, 520)

empty = mod.PluginHubCard()
empty._custom_entries = lambda: []
empty._entry_icon = lambda _e: QIcon()
empty.reload()
render(empty, OUT / "hub_empty.png", 380, 260)

print("close_btn geo =", card._close_btn.geometry())
print("create_btn geo =", card._create_btn.geometry())
print("count text =", card._count_label.text())
