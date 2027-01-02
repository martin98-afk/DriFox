# -*- coding: utf-8 -*-
"""能力目录：全量定义完整性 / 命名空间 / 别名 / 通配展开 / 旧键映射。"""

import json
import re
from pathlib import Path
from types import SimpleNamespace

_HIGH_UI_OPERATIONS = {
    "browser.register",
    "document.preview",
    "document.preview.register",
    "runtime.session.metrics",
    "runtime.turn.describe",
    "runtime.turn.metrics",
    "runtime.turn.subscribe",
    "session.message_action",
    "team.dispatch",
    "ui.surfaces",
}


def test_catalog_size_and_ids():
    from drifox_zero.capabilities import catalog

    # 独立核对随包清单，防止漏载插件、同名替换或错误归属被总数掩盖。
    expected = {}
    for path in (Path(__file__).resolve().parents[2] / "plugins").glob("*/.drifox-plugin/plugin.json"):
        manifest = json.loads(path.read_bytes())
        for cid, item in manifest.get("system_services", {}).get("provides", {}).items():
            assert cid not in expected, (path, cid)
            expected[cid] = (manifest["name"], item["level"], frozenset(item["surfaces"]))
    assert {
        cid: (catalog.OWNERS[cid], spec.level.value, spec.surfaces) for cid, spec in catalog.CATALOG.items()
    } == expected
    assert {"interaction.entry.register", "runtime.executor.register"} <= catalog.FLAGS["entry_only"]
    assert _HIGH_UI_OPERATIONS | {"browser.open", "input.attach"} <= catalog.FLAGS["guard"]
    assert catalog.CATALOG["browser.open"].surfaces == {"ui", "tool"}
    assert catalog.CATALOG["input.attach"].level.value == "medium"
    assert catalog.CATALOG["project.workspace_dialog"].surfaces == {"ui"}
    assert catalog.CATALOG["project.workspace_dialog"].level.value == "medium"
    assert catalog.CATALOG["ui.card.show"].surfaces == {"ui", "tool"}
    assert catalog.CATALOG["log.routes"].surfaces == {"tool"}
    for cid in (
        *_HIGH_UI_OPERATIONS,
        "input.attach",
        "plugin.config.reset",
        "plugin.tools.manage",
        "platform.status",
        "project.roots",
        "ui.provider.connect_local",
        "ui.post",
        "ui.tray.notify",
        "ui.welcome.refresh",
    ):
        assert catalog.CATALOG[cid].surfaces == {"ui"}
    assert catalog.CATALOG["team.member.open"].surfaces == {"ui"}
    assert catalog.CATALOG["team.member.open"].level.value == "medium"
    assert catalog.CATALOG["ui.session_preview"].surfaces == {"ui"}
    for cid in ("session.active", "session.approval", "plugin.preferences", "ui.panels", "ui.slots"):
        assert catalog.CATALOG[cid].surfaces == {"ui"}
    assert catalog.CATALOG["input.suggest"].surfaces == {"ui"}
    assert catalog.CATALOG["input.suggest"].level.value == "medium"
    assert catalog.CATALOG["session.library"].surfaces == {"ui"}
    # 插件自检是精确声明的服务，不能通过宿主能力通配符取得。
    assert "service.extension_host:inspect" not in catalog.expand(["*"])
    for name in ("ui.settings.open", "ui.settings.close", "input.subscribe", "ui.clipboard.write", "ui.url.open"):
        assert catalog.CATALOG[name].surfaces == {"ui"}
        assert catalog.CATALOG[name].value_style == "factory"
    assert catalog.CATALOG["task.compute"].surfaces == {"ui", "tool"}
    assert catalog.CATALOG["plugin.trial"].surfaces == {"ui"}
    assert catalog.CATALOG["session.lifecycle"].surfaces == {"ui"}
    assert catalog.CATALOG["session.handoff"].surfaces == {"tool"}
    for cid, spec in catalog.CATALOG.items():
        assert spec.id == cid
        assert re.fullmatch(r"[a-z]+(\.[a-z][a-z_]*)+", cid), cid
        assert spec.group == cid.split(".")[0], cid
        assert spec.summary.strip(), cid


def test_agent_read_returns_a_query_object_on_both_surfaces(monkeypatch):
    from drifox_zero.capabilities import bootstrap, catalog
    from drifox_zero.capabilities.registry import CapabilityRegistry

    role = SimpleNamespace(name="helper", prompt="original")
    manager = SimpleNamespace(list_agents=lambda: [role], get_agent=lambda _: role)
    host = SimpleNamespace(
        backend=SimpleNamespace(agent_manager=manager), _builtin_tools=SimpleNamespace(_agent_manager=manager)
    )
    registry = CapabilityRegistry()
    monkeypatch.setattr(CapabilityRegistry, "_instance", registry)
    monkeypatch.setattr(bootstrap, "_READY", {})
    try:
        for surface in ("ui", "tool"):
            bootstrap.ensure_registered(surface)
            pool = registry.build_pool(plugin="reader", host=host, surface=surface, declared={"agent.read"})
            agents = pool["agent.read"]
            assert not callable(agents)
            agents.list_agents()[0].prompt = "edited"
            assert agents.get_agent("helper").prompt == "original"
            assert pool.legacy("get_agent_prompt", "agent.read")("helper") == "original"
        assert catalog.CATALOG["agent.read"].value_style == "value"
    finally:
        registry.clear()


def test_every_surface_valid():
    from drifox_zero.capabilities import catalog

    for cid, spec in catalog.CATALOG.items():
        assert spec.surfaces, cid
        if cid in catalog.FLAGS["entry_only"]:
            assert spec.surfaces == {"runtime"} and cid not in catalog.expand(["*"])
        else:
            assert spec.surfaces <= {"ui", "tool"}, cid


def test_high_level_set_is_stable():
    """高危能力的集合变更必须显式改测试（防止悄悄降级）。"""
    from drifox_zero.capabilities import catalog
    from drifox_zero.contracts.capabilities import CapabilityLevel

    high = {cid for cid, s in catalog.CATALOG.items() if s.level is CapabilityLevel.HIGH}
    assert high == {
        *_HIGH_UI_OPERATIONS,
        "browser.open",
        "interaction.entry.register",
        "runtime.executor.register",
        "context.budget.register",
        "context.tier.register",
        "gateway.register",
        "hook.policy.register",
        "model.adapter.register",
        "model.provider.register",
        "model.serializer.register",
        "model.stream.register",
        "model.transport.register",
        "runtime.policy.register",
        "runtime.register",
        "session.engine.register",
        "storage.register",
        "context.implementation.register",
        "model.implementation.register",
        "permission.implementation.register",
        "session.implementation.register",
        "hook.implementation.register",
        "runtime.implementation.register",
        "tool.implementation.register",
        "event.implementation.register",
        "storage.implementation.register",
        "tool.provider.register",
        "model.config",
        "session.manage",
        "app.restart",
        "capability.manage",
        "ui.provider.connect_local",
        "permission.control",
        "tool.inject",
        "subagent.run",
        "engine.session",
        "engine.session.resume",
        "session.background",
        "session.active",
        "session.approval",
        "session.interaction",
        "plugin.preferences",
        "ui.panels",
        "ui.slots",
        "session.command",
        "session.state",
        "session.events",
        "session.library",
        "session.thread",
        # 既有漏登（HIGH 但先前未进守护集合），随本次能力补件一并登记
        "session.title.commit",
        "engine.stack",
        "platform.send",
        "mcp.call",
        "sync.register",
        "plugin.control",
        "plugin.trial",
        "plugin.enable",
        "plugin.tools.manage",
        "host.raw",
        "process.start",
        # 2026-10-29 历史/项目/团队会话面（一次性收敛 history-manager 的宿主耦合）
        "session.history.write",
        "project.write",
        "team.session",
        # 2026-11-01 子智能体插件抽离：模型解析与通用 DB 执行面
        "model.config_for",
        "storage.db",
        # 2026-11-09 能力池 model.set：改窗口模型实例态，高危需显式登记
        "model.set",
        # 2026-11-09 补登记：此前 catalog 已有但守护测试漏登的既有高危项
        "team.manage",
        "team.spawn",
        # 2026-11-12 能力池补件：通用 HTTP 请求（数据外发），及此前漏登的 reload_components
        "net.http",
        "plugin.reload_components",
        # 2026-11-12 运行时工具注册：等于让 LLM 能调插件代码
        "tool.register",
        # 2026-11-13 IM 网关插件化：服务/平台连接控制面
        "platform.control",
    }


def test_legacy_map_targets_exist():
    from drifox_zero.capabilities import catalog

    for old, cap in catalog.LEGACY_MAP.items():
        assert cap in catalog.CATALOG, f"{old} → {cap} 不在 catalog"


def test_legacy_map_covers_engine_host_keys():
    """EngineHost 契约仍受支持的服务键全部有旧键映射（P3 投影的前提）。

    get_model_config / get_provider_config / get_tools_schema 已退役：自家插件
    已全部迁移到命名空间能力（model.config / model.schema），投影不再提供。
    """
    from drifox_zero.capabilities import catalog

    expected = {
        "get_agent_manager",
        "get_agent_prompt",
        "set_workdir",
        "get_workdir",
        "conversation_stack",
        "create_engine_session",
        "save_messages_to_session",
        "enter_exclusive_ui_mode",
        "exit_exclusive_ui_mode",
        "hide_card",
        "sync_working_directory",
        "notify",
        "send_to_platform",
        "list_platform_sessions",
        "list_platforms",
    }
    assert expected <= set(catalog.LEGACY_MAP)


def test_expand_wildcards_and_aliases():
    from drifox_zero.capabilities import catalog

    assert catalog.expand(["tool.*"]) == {
        "tool.read",
        "tool.inject",
        "tool.register",
        "tool.unregister",
    }
    assert catalog.expand(["*"]) == set(catalog.CATALOG) - catalog.FLAGS["entry_only"]
    # A3 时代扁平名别名已退役：不再自动展开，原样保留（池构建时不可用）
    assert catalog.expand(["lsp"]) == {"lsp"}
    assert catalog.expand([]) == frozenset()
    assert catalog.expand(["session.read", "session.read"]) == {"session.read"}


def test_get_unknown_returns_none():
    from drifox_zero.capabilities import catalog

    assert catalog.get("nope.nope") is None
    spec = catalog.get("session.read")
    assert spec is not None and spec.group == "session"


def test_unknown_declared_flags_typos_and_stale_ids():
    """加载期语义校验：typo / 已删除能力 / 不存在的组通配被挑出。"""
    from drifox_zero.capabilities import catalog

    # 正常 ID + 通配 + 组通配全部放行（A3 扁平名别名已退役，lsp 不再放行）
    assert catalog.unknown_declared(["model.config", "*", "ui.*"]) == []
    # typo、已删除能力（ui.control 已从 catalog 移除）与已退役扁平名
    assert catalog.unknown_declared(["session.Read", "ui.control", "lsp"]) == [
        "session.Read",
        "ui.control",
        "lsp",
    ]
    # 不存在的组
    assert catalog.unknown_declared(["badgroup.*"]) == ["badgroup.*"]
    # 非法类型 / 空值安全
    assert catalog.unknown_declared(None) == []
    assert catalog.unknown_declared("model.config") == []
    assert catalog.unknown_declared([]) == []
