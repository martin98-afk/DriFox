# -*- coding: utf-8 -*-
"""离屏集成验证：plugin-hub 卡接入 CardContainer+CardManager 的行为

验证三点（临时调试脚本，验完删）：
1. 点击格子 → 触发 activate + 本卡 closed 信号；
2. closed 连到 hide_card（宿主既有接线）→ 卡片真的隐藏、容器折叠；
3. 右上关闭钮点击 → closed 信号emit。
"""
import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PyQt5.QtCore import Qt  # noqa: E402
from PyQt5.QtGui import QIcon  # noqa: E402
from PyQt5.QtWidgets import QApplication, QWidget  # noqa: E402

app = QApplication.instance() or QApplication(sys.argv)

from app.widgets.cards.card_container import CardContainer  # noqa: E402
from app.widgets.cards.card_manager import CardManager, ContainerType  # noqa: E402

spec = importlib.util.spec_from_file_location(
    "hub_card_probe", ROOT / "plugins" / "plugin-hub" / "ui" / "hub_card.py"
)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

WID = "probe-window"
cm = CardManager.get_instance()
cm.register_window(WID)

host = QWidget()
host.resize(400, 600)
container = CardContainer(ContainerType.LEFT)
container.bind_card_manager(cm, WID)
container.setParent(host)
container.setGeometry(0, 0, 380, 600)
host.show()
container.show()

card = mod.PluginHubCard(container)
card._entry_icon = lambda _e: QIcon()
activated = []
fake_entries = [{"kind": "card", "key": "target-card", "title": "目标卡", "plugin_name": "p", "pinned": False}]
card._custom_entries = lambda: fake_entries
card._api = lambda: {"activate": lambda kind, key: activated.append((kind, key))}
card.reload()

container.add_card("plugin-hub", card)
cm.register_card(WID, ContainerType.LEFT, "plugin-hub", card, system_card=True)
# 宿主既有接线（与 ui_plugin_registry 首建分支一致）
card.closed.connect(lambda c="plugin-hub", w=WID: cm.hide_card(c, w))

cm.show_card("plugin-hub", WID)
app.processEvents()
print("show 后 visible =", card.isVisible(), "| manager visible =", cm.is_card_visible("plugin-hub", WID))

# 1) 点格子
cell = next(w for w in card._grid_items if hasattr(w, "click"))
cell.click()
app.processEvents()
print("activated =", activated)
print("点格子后 visible =", card.isVisible(), "| manager visible =", cm.is_card_visible("plugin-hub", WID))

# 2) 重新打开后点右上关闭钮
cm.show_card("plugin-hub", WID)
app.processEvents()
print("再次 show 后 visible =", card.isVisible(), "| manager =", cm.is_card_visible("plugin-hub", WID))
card._close_btn.click()
app.processEvents()
print("关闭钮后 visible =", card.isVisible(), "| manager visible =", cm.is_card_visible("plugin-hub", WID))

# 3) 点自身条目不应自关（key == card_id 早退）
cm.show_card("plugin-hub", WID)
app.processEvents()
self_entry = {"kind": "card", "key": "plugin-hub", "title": "插件扩展", "plugin_name": "plugin-hub"}
card._activate_entry(self_entry)
app.processEvents()
print("点自身条目后 visible =", card.isVisible())

print("DONE")
