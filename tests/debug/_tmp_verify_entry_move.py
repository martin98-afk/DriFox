# -*- coding: utf-8 -*-
"""临时验证：轨迹 / 助手注册后不派生常驻 tab，侧栏条目落 custom 组。"""
import sys
from types import SimpleNamespace

sys.path.insert(0, r"D:/work/DriFox")

from app.plugins.registries.sidebar_entries import collect_sidebar_entries
from app.plugins.registries.ui_plugin_registry import UIPluginRegistry


class FakeWidget:
    pass


reg = UIPluginRegistry.get_instance()
reg.reset()

for plugin_name, card_id, title in (
    ("agent_trace", "agent_trace", "轨迹"),
    ("assistant_hub", "assistant_hub", "助手中心"),
):
    reg.register_floating_card(
        plugin_name=plugin_name,
        card_id=card_id,
        widget_class=FakeWidget,
        container="full",
        title=title,
        default_visible=False,
        metadata={"full_card": True, "sidebar_group": "custom"},
    )


class PM:
    def get_plugin(self, name):
        return SimpleNamespace(is_system=True, overridden_by="")


snapshot = collect_sidebar_entries(PM())
print("titlebar tabs:", [t.tab_id for t in reg.get_titlebar_tabs()])
print("custom:", [(e["kind"], e["key"], e["group"]) for e in snapshot["custom"]])
print("system:", [(e["kind"], e["key"], e["group"]) for e in snapshot["system"]])
reg.reset()
