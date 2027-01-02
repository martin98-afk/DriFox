# -*- coding: utf-8 -*-
"""pytest 全局 fixtures"""

import os
from pathlib import Path

import pytest

from loguru import logger

from tests._desktop_isolation import isolate_desktop

isolate_desktop()

from drifox_zero import configure

configure(Path(__file__).resolve().parents[1])


@pytest.fixture
def isolated_ui_plugin_registry(monkeypatch):
    """测试独占 registry；不能清空仍被 session 级 ui_app 持有的窗口及上下文。"""
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

    with monkeypatch.context() as patch:
        patch.setattr(UIPluginRegistry, "_instance", None)
        registry = UIPluginRegistry.get_instance()
        try:
            yield registry
        finally:
            # 个别单测会主动 reset 后重建自身的单例；清理当前测试实例，
            # monkeypatch 恢复外层 registry，而非把外层的 provider 一并销毁。
            if current := UIPluginRegistry._instance:
                current.reset()


@pytest.fixture
def output_config_schema(monkeypatch):
    import json
    from plugins.extension_host.contracts.plugin_config import parse_config_schema
    from plugins.extension_host.registries.plugin_config_registry import PluginConfigRegistry

    name = 'system-message-output'
    path = Path(__file__).resolve().parents[1] / 'plugins' / name / '.drifox-plugin' / 'plugin.json'
    registry = PluginConfigRegistry()
    registry.register(parse_config_schema(name, json.loads(path.read_text(encoding='utf-8'))['config_schema']))
    monkeypatch.setattr(PluginConfigRegistry, 'get_instance', lambda: registry)

# ⚠️ 必须模块级（收集期生效）：pytest 收集测试文件即触发 app 模块链式
# import → provider 加载 → codebuddy._bootstrap 启动守护线程；session
# fixture 首测试前才运行，届时线程已在 urlopen 阻塞（退出期竞态 0x8001010D）。
# codebuddy._bootstrap 读该变量跳过线程启动。
os.environ["DRIFOX_NO_CODEBUDDY_REFRESH"] = "1"
# General tests must not start public provider announcement polling.
os.environ["DRIFOX_NO_CODEX_RESET_FEED"] = "1"

# ⚠️ 同理必须模块级（早于任何 Settings 单例构造）：把测试进程的 app_data_dir
# 隔离到仓库内 .drifox-test/（已被 /.drifox*/ gitignore 覆盖），杜绝测试写入
# 真实用户配置 .drifox/app.config（D3 实证污染过 Tools/OffBehavior 等键）。
# setdefault：外部显式指定 DRIFOX_DATA_DIR 时尊重外部值。
os.environ.setdefault(
    "DRIFOX_DATA_DIR", str(Path(__file__).resolve().parent.parent / ".drifox-test")
)

# Servo 临时 profile 清扫只在真实启动时进行；测试默认关闭，避免清到本机真实
# LocalAppDataLow/DriFox/Servo 下的目录（专项测试自行打开并隔离 _profile_root）。
os.environ.setdefault("DRIFOX_SERVO_SWEEP", "0")


def _load_im_test_package() -> None:
    """测试按包内相对导入核对同一份 IM 代码。生产加载器则给每代分配独立的包。"""
    import importlib.util
    import sys

    entry = Path(__file__).resolve().parents[1] / "plugins" / "system-im" / "services" / "__init__.py"
    spec = importlib.util.spec_from_file_location("im_services", entry)
    package = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = package
    spec.loader.exec_module(package)


_load_im_test_package()


@pytest.fixture
def bind_im_manager(monkeypatch):
    """旧 gateways/ 重载器仅发布事件，由 IM 处理连接的释放和重建。"""
    from plugins.foundation.infra.ui_event_bus import UIEventBus
    from im_services.gateway import GatewayService

    bus = UIEventBus.get_instance()
    monkeypatch.setattr(GatewayService, "_instance", None)
    service = GatewayService()
    bus.subscribe("plugin.component.stopping", service.on_component_stopping)
    bus.subscribe("plugin.component.ready", service.on_component_ready)
    yield lambda mgr: setattr(service, "_manager", mgr)
    bus.unsubscribe("plugin.component.stopping", service.on_component_stopping)
    bus.unsubscribe("plugin.component.ready", service.on_component_ready)


@pytest.fixture(scope="session", autouse=True)
def _ensure_split_system_plugins_enabled():
    """system 单体拆分为 system-* 系列后的测试环境白名单补录（内存态，不落盘）。

    Provider/ModelAdapter 等启动链 warmup 在 PluginManager 未初始化时按
    Settings.enabled_plugins 白名单过滤插件；无此补录时新拆分插件会被
    整体跳过（注册表为空 → session_header 等声明能力丢失）。
    """
    try:
        from plugins.foundation.utils.config import Settings
        from plugins.extension_host.managers.plugin_manager import PluginManager

        cfg = Settings.get_instance()
        enabled = [n for n in (cfg.enabled_plugins.value or []) if n != "system"]
        # 独立功能插件（不在 system 拆分族 _SPLIT_COMPONENT_TO_PLUGIN 内，但产品
        # 默认启用）：缺补录时其工具被整载跳过（plugin_tool_loader 日志「跳过已
        # 禁用插件的工具」），subagent_para 等工具描述缺后缀 → 依赖完整工具
        # 形态的用例（如 schema_cache 的 agent 维度断言）失败（诊 #16）。
        _standalone_plugins = (
            "assistant_hub",
            "fox-runtime",
            "plugin-marketplace",
            "system-handoff",
            "system-subagent",
            "system-timer",
            "system-im",
            "worktree-manager",
            "terminal",
        )
        missing = [
            n
            for n in (
                *PluginManager._SPLIT_COMPONENT_TO_PLUGIN.values(),
                *PluginManager._SPLIT_TOOL_PLUGINS,
                *_standalone_plugins,
            )
            if n not in enabled
        ]
        if missing:
            cfg.set(cfg.enabled_plugins, enabled + missing, save=False)
    except Exception:
        pass


@pytest.fixture(scope="session", autouse=True)
def _disable_codebuddy_refresh_loop():
    """codebuddy 守护线程 urlopen/DNS 与解释器退出竞态（0x8001010D）→ 测试环境禁用

    codebuddy._bootstrap 读 DRIFOX_NO_CODEBUDDY_REFRESH=1 时跳过线程启动；
    避免测试进程退出期被后台网络请求击中（Windows fatal exception）。
    """
    import os

    os.environ["DRIFOX_NO_CODEBUDDY_REFRESH"] = "1"


@pytest.fixture(scope="session", autouse=True)
def _setup_qt_attributes():
    """在测试 QApplication 创建前统一设置 Qt::AA_ShareOpenGLContexts"""
    from PyQt5.QtCore import QCoreApplication, Qt

    QCoreApplication.setAttribute(Qt.AA_ShareOpenGLContexts, True)


@pytest.fixture(scope="session", autouse=True)
def _ensure_context_tiers_loaded():
    """测试期加载 system-context 内置 tier 链（session 级，幂等）。

    上下文压缩已迁到 ContextPipeline：build_messages / UI 估算不再直接调
    compactor，而是跑 registry 里的 tier 链。单个测试进程不会走真实启动链的
    warmup_runtime_components()，故此 fixture 补一次扫描，让依赖真实 cascade
    行为的用例（如 tool 结果截断集成测试）拿到非空链。
    """
    try:
        from plugins.extension_host.loaders.runtime_component_loader import _make_loader

        _make_loader("context_tiers").scan_roots()
        _make_loader("budget_resolvers").scan_roots()
    except Exception:
        pass


@pytest.fixture(scope="session")
def qapp(_setup_qt_attributes):
    """PyQt5 QApplication 单例（Phase F：UIModule 测试需要 Qt 事件循环）"""
    from PyQt5.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    from plugins.qt_frontend.dispatch import install_dispatcher

    install_dispatcher()
    yield app

@pytest.fixture(scope="session", autouse=True)
def _qapp_keepalive(_setup_qt_attributes):
    """QApplication 必须活到会话结束（autouse，先于各模块自建 _qapp 生效）。

    多个测试模块自带 module 级 `_qapp`（`QApplication.instance() or QApplication()`）。
    若本 fixture 不存在，模块结束后其返回值失去引用，QApplication 被 GC 销毁；
    Settings 单例（QConfig）挂在 app 下会一起销毁，后续任何测试访问
    `Settings.llm_*` 抛「wrapped C/C++ object of type QConfig has been deleted」
    （2026-10-30 实测：test_capability_badges 之后 model_config_card 全崩）。
    """
    from PyQt5.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    from plugins.qt_frontend.dispatch import install_dispatcher

    install_dispatcher()
    yield app


@pytest.fixture()
def log_capture():
    """同时收集独立引擎的标准日志和插件的 loguru 告警。"""
    import logging

    class Capture(logging.Handler):
        def emit(self, record):
            records.append(self.format(record))

    engine = logging.getLogger("drifox_zero")
    handler = Capture(logging.WARNING)
    engine.addHandler(handler)
    records = []
    sink_id = logger.add(lambda m: records.append(str(m)), level="WARNING")
    try:
        yield records
    finally:
        engine.removeHandler(handler)
        logger.remove(sink_id)


@pytest.fixture()
def plugin_enabled():
    """把插件名临时加入 Settings.enabled_plugins（P0-1 加载过滤适配），返回恢复函数。

    build P0-1 后 load_plugin_tools 以 Settings.enabled_plugins 为准过滤插件；
    临时插件名不在白名单会被跳过。本 fixture 自动加入并在测试结束后恢复原值。
    （30f26d89 重构时误删导致 15+ 测试文件 ERROR，7c0a6b1a 后由 F1 恢复）
    """

    def _enable(plugin_name: str):
        from plugins.foundation.utils.config import Settings

        cfg = Settings.get_instance()
        saved = list(cfg.enabled_plugins.value or [])
        if plugin_name not in saved:
            cfg.enabled_plugins.value = saved + [plugin_name]

        def restore():
            cfg.enabled_plugins.value = saved

        return restore

    return _enable


@pytest.fixture
def plugin_reload_host(tmp_path, monkeypatch, qapp):
    """真实宿主分派与插件发现，所有插件、发现缓存和注册表均隔离。"""
    from plugins.extension_host.host import PluginHostService
    from drifox_zero import kernel
    from plugins.extension_host.builtin_reloaders import register_builtin_reloaders
    from plugins.extension_host.managers.plugin_manager import PluginManager

    pm = PluginManager()
    pm._SYSTEM_PLUGIN_DIR = tmp_path / "system"
    pm._CLAUDE_USER_SKILLS_DIR = tmp_path / "claude"
    pm._CLAUDE_PLUGIN_CACHE_DIR = tmp_path / "claude-cache"
    pm._app_data_dir = tmp_path / "data"
    pm._initialized = True
    monkeypatch.setattr(pm, "_discovery_cache_path", lambda: tmp_path / "cache.json")
    monkeypatch.setattr(pm, "_restore_enabled_from_settings", lambda: None)
    monkeypatch.setattr(pm, "is_enabled", lambda name: True)
    monkeypatch.setattr(PluginManager, "_instance", pm)
    dispatcher = kernel.ComponentReloaderRegistry()
    monkeypatch.setattr(kernel, "_registry", dispatcher)
    # 隔离幂等登记簿，避免临时 dispatcher 被进程单例持有。
    monkeypatch.setattr("plugins.extension_host.builtin_reloaders._BUILTIN_REGISTERED", [])
    register_builtin_reloaders(dispatcher)
    svc = PluginHostService.__new__(PluginHostService)
    return pm, svc


@pytest.fixture
def share_file_provider(monkeypatch):
    """通过正式插件入口注册文件策略和导出事件，并在测试结束时卸载。"""
    from plugins.integrations.sync.config_sync import list_sync_content_providers
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

    registry = UIPluginRegistry()
    monkeypatch.setattr(UIPluginRegistry, "_instance", registry)
    plugin = Path(__file__).resolve().parents[1] / "plugins" / "share-history"
    assert registry.load_plugin("share-history", plugin)
    try:
        yield next(p for p in list_sync_content_providers() if p.provider_id == "file:share_records")
    finally:
        registry.unload_plugin("share-history")


@pytest.fixture
def local_session_client(qapp):
    """经实际能力池连接桌面适配器与引擎。测试可在引擎侧单独替换模型或执行器。"""
    from uuid import uuid4

    from plugins.session_backend.services import clients
    from plugins.qt_frontend.session_client import SessionClient

    scope = uuid4().hex
    client = SessionClient(scope, None, transport=clients)
    backend = clients.by_scope(scope).backend
    try:
        yield client, backend
    finally:
        client.cleanup()


@pytest.fixture
def optional_trace_ui(monkeypatch):
    """显式指定社区插件源码目录时，额外验证 Agent Trace。"""
    from importlib import import_module

    root = os.environ.get("DRIFOX_TEST_PLUGINS")
    if not root:
        return None
    monkeypatch.syspath_prepend(root)
    return import_module("agent-trace.ui")


@pytest.fixture
def trace_collector_class(optional_trace_ui):
    from importlib import import_module

    if optional_trace_ui is None:
        pytest.skip("需设置 DRIFOX_TEST_PLUGINS 以测试社区插件 Agent Trace")
    return import_module("agent-trace.ui.trace_collector").TraceCollector
