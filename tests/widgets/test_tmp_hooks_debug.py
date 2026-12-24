"""临时排查：hooks 详情页执行内容数据来源"""

from importlib import import_module
from pathlib import Path
from unittest.mock import MagicMock, patch

page = import_module("plugins.capability-manager.ui.page")
ROOT = Path(__file__).resolve().parents[2]


def test_tmp_dump_hook_items(qapp):
    from app.core.hooks.hook_manager import HookManager

    hm = HookManager()
    hm.reload_global_hooks(str(ROOT / "plugins" / "system-hooks" / "hooks" / "hooks.json"))
    pm = import_module("plugins.capability-manager.ui.page")
    fake_ctrl = MagicMock()
    fake_ctrl._all_windows.return_value = []
    fake_ctrl._tab_manager = None
    with (
        patch.object(page.CapabilityPage, "_create_view"),
        patch.object(page.CapabilityPage, "load"),
        patch("app.core.services.plugin_host_service.PluginHostService.get_instance"),
        patch.object(page.CapabilityPage, "refresh"),
        patch.object(pm, "get_global_card_controller", return_value=fake_ctrl),
    ):
        panel = page.CapabilityPage()
        bridge = pm._HookListBridge(panel, hm)
        bridge._hooks_config_file = ROOT / "plugins" / "system-hooks" / "hooks" / "hooks.json"
        panel.hookListCard = bridge
        data = panel._data("hooks")
        for group in data["rows"][0]["groups"]:
            for it in group["items"]:
                print(
                    "ITEM:",
                    group["key"],
                    it.get("kind"),
                    repr(it.get("label"))[:40],
                    "detail_len=",
                    len(it.get("detail") or ""),
                    "html_len=",
                    len(it.get("detailHtml") or ""),
                )
        panel._reload.stop()
        panel.deleteLater()
