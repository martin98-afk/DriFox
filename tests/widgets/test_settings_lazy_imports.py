# -*- coding: utf-8 -*-
"""设置首开 import 下沉回归（#31：mcp SDK / PersonalInfoPage 两链懒化）

plan #29 实测：点设置同步 import 主卡 909ms，大头 = mcp_setting_card 顶部
import plugins.tool_backend.toolkit.mcp_tools（mcp SDK 全家桶 cum 598.9ms）+ PersonalInfoPage 链
（gateway.auth + requests ~155ms）。下沉后：
- PersonalInfoPage：import 下沉到 _setup_content（主卡构造期才拉链）
- mcp_setting_card 整模块下沉：MCP 页懒构造（_ensure_page_ready），进页才拉
  mcp SDK 与 mcp-eventloop 常驻线程

断言用子进程口径（sys.modules 全局态不受 pytest 同进程其他测试污染）。
"""

import ast
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("PyQt5.QtWidgets")

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
_SRC = _REPO_ROOT / "plugins" / "qt_frontend" / "widgets" / "cards" / "settings" / "llm_settings_card.py"

_PROBE = r"""
import sys
import time

t0 = time.perf_counter()
from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import LLMSettingsCard  # noqa: E401,F401

# 快照 1：仅导入主卡，尚未构造实例
at_import = {
    "mcp_tools": "plugins.tool_backend.toolkit.mcp_tools" in sys.modules,
    "personal_info_page": "plugins.qt_frontend.widgets.cards.settings.personal_info_page" in sys.modules,
    "requests": "requests" in sys.modules,
    "gateway": any(m.startswith("plugins.integrations.gateway") for m in sys.modules),
}
t_import = time.perf_counter() - t0

import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt5.QtWidgets import QApplication  # noqa: E402

app = QApplication.instance() or QApplication([])
card = LLMSettingsCard()

# 快照 2：主卡构造后（MCP 页保持懒 / personalInfoPage 已建）
after_construct = {
    # MCP 已迁到能力管理，主设置卡不再持有此属性。下方另验能力页首次进入时创建桥。
    "mcp_list_card_none": not hasattr(card, "mcpListCard"),
    "personal_info_page_built": getattr(card, "personalInfoPage", None) is not None,
}

# 进 MCP 页：懒构造拉 SDK
from importlib import import_module
from unittest.mock import patch
Page = import_module('plugins.capability-manager.ui.page').CapabilityPage
with patch.object(Page, '_create_view'), patch.object(Page, 'load'), patch('plugins.extension_host.host.PluginHostService.get_instance'):
    panel = Page()
    assert panel.mcpListCard is None
    panel.payload('mcp')
after_page = {
    "mcp_tools": "plugins.tool_backend.toolkit.mcp_tools" in sys.modules,
    "mcp_list_card_built": panel.mcpListCard is not None,
    "in_list_cards": panel.mcpListCard in card._list_cards,
}

import json

state = {
    "import_s": round(t_import, 4),
    "at_import_mcp_tools": at_import["mcp_tools"],
    "at_import_personal_info_page": at_import["personal_info_page"],
    "at_import_requests": at_import["requests"],
    "at_import_gateway": at_import["gateway"],
    "after_construct_mcp_none": after_construct["mcp_list_card_none"],
    "after_construct_personal_built": after_construct["personal_info_page_built"],
    "after_page_mcp_tools": after_page["mcp_tools"],
    "after_page_card_built": after_page["mcp_list_card_built"],
    "after_page_in_list_cards": after_page["in_list_cards"],
}

print("@@PROBE@@" + json.dumps(state))
"""


def _run_probe() -> dict:
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen", "PYTHONIOENCODING": "utf-8"}
    proc = subprocess.run(
        [sys.executable, "-c", _PROBE],
        capture_output=True,
        text=True,
        cwd=str(_REPO_ROOT),
        timeout=180,
        env=env,
    )
    for ln in proc.stdout.splitlines():
        if ln.startswith("@@PROBE@@"):
            return json.loads(ln[len("@@PROBE@@") :])
    raise AssertionError(f"探针无输出（stderr 尾部）: {proc.stderr[-500:]}")


def test_top_level_imports_sinked():
    """AST 守卫：主卡模块顶层不得再 import personal_info_page / mcp_setting_card"""
    tree = ast.parse(_SRC.read_text(encoding="utf-8"), filename=str(_SRC))
    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            mod = getattr(node, "module", "") or ""
            names = " ".join(a.name for a in getattr(node, "names", []))
            blob = mod + " " + names
            assert "personal_info_page" not in blob, "PersonalInfoPage import 回退顶层（首开 155ms 回归）"
            assert "mcp_setting_card" not in blob, "mcp_setting_card import 回退顶层（首开 599ms 回归）"


def test_import_phase_clean_and_construct_semantics():
    """子进程实测：import <0.4s 且四链未拉；构造后 personal 建而 MCP 页保持懒"""
    state = _run_probe()
    assert state["import_s"] < 0.4, f"import 主卡仍超时: {state['import_s']}s（对照 909ms 基线）"
    assert state["at_import_mcp_tools"] is False, "import 期不得拉起 mcp SDK"
    assert state["at_import_personal_info_page"] is False, "import 期不得拉起 personal_info_page 链"
    assert state["at_import_requests"] is False, "import 期不得拉起 requests"
    assert state["at_import_gateway"] is False, "import 期不得拉起 gateway.auth"
    assert state["after_construct_personal_built"] is True, "个人信息首屏页 personalInfoPage 构造期正常"
    assert state["after_construct_mcp_none"] is True, "主卡构造后 MCP 页必须保持懒（None）"


def test_entering_mcp_page_pulls_sdk_and_registers():
    """进 MCP 页：懒构造拉起 mcp SDK，卡片构建为网页兼容层（功能可用口径）"""
    state = _run_probe()
    assert state["after_page_mcp_tools"] is True, "进 MCP 页必须拉起 mcp SDK（功能可用）"
    assert state["after_page_card_built"] is True, "进页后 mcpListCard 必须构建"
    assert state["after_page_in_list_cards"] is False, "MCP 页已网页化，不再加入手风琴列表"


def test_widget_exports_are_resolvable(qapp):
    """两个包声明的组件应当都能按需加载，避免已下线的卡片留在导出表中。"""
    from plugins.qt_frontend import widgets
    from plugins.qt_frontend.widgets.cards import settings

    for package in (widgets, settings):
        for name in package.__all__:
            assert getattr(package, name) is not None, name


def test_capabilities_are_not_system_settings():
    from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import LLMSettingsCard

    migrated = {"agents", "skills", "mcp", "tools", "lsp", "hooks"}
    nav = {name for _, entries in LLMSettingsCard.NAV_GROUPS for name, _, _ in entries}
    assert not migrated.intersection(nav)
    assert not migrated.intersection(LLMSettingsCard._LAZY_PAGE_BUILDERS)
    assert "context" in nav
