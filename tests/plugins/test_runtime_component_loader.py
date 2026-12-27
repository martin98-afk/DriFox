# -*- coding: utf-8 -*-
"""运行时组件加载器：扫描插件目录三类组件 → register(registry) → source 清理"""

import shutil
import sys
import threading

import pytest


def test_scan_and_register_engine_plugin(tmp_path, plugin_enabled):
    """engines 目录扫描：plugins/<name>/engines/*.py 的 register(registry) → EngineRegistry.factories()

    与 LoopPolicy 测试同构：临时插件目录 → scan_roots → 断言 factories() 含工厂 → 删除插件目录重扫 → 断言清理。
    """
    from plugins.extension_host.loaders.runtime_component_loader import RuntimeComponentLoader
    from plugins.conversation_engine.registries.engine_registry import EngineRegistry

    plugin_dir = tmp_path / "demo-engine-plugin"
    (plugin_dir / "engines").mkdir(parents=True)
    (plugin_dir / "engines" / "minimal.py").write_text(
        "# -*- coding: utf-8 -*-\n"
        "from plugins.conversation_engine.contracts.dialogue_engine import ENGINE_SLOT_UI\n\n"
        "class MinimalEngineFactory:\n"
        '    id = ENGINE_SLOT_UI  # 槽位 = "ui"\n'
        '    tag = "minimal"\n\n'
        "    def create(self, **kwargs):\n"
        "        # 测试不触发 create（构造真实 UIEngine 依赖 Qt），仅验证工厂注册与 source 清理\n"
        "        raise NotImplementedError('test factory: create 不应被调用')\n\n"
        "def register(registry):\n"
        "    registry.register(MinimalEngineFactory())\n",
        encoding="utf-8",
    )
    restore = plugin_enabled("demo-engine-plugin")

    # 隔离本测试：新建临时 EngineRegistry 实例（不影响全局单例——避免污染其它测试）
    reg = EngineRegistry()
    loader = RuntimeComponentLoader(
        comp_dir="engines",
        registry=reg,
        register_attr="register",
        unregister_attr="unregister_source",
    )
    loaded = loader.scan_roots([tmp_path])  # 显式传入扫描根（测试不依赖全局 plugins/）
    assert loaded == {"demo-engine-plugin"}

    factories = reg.factories()
    assert "ui" in factories, f"应注册 'ui' 槽位工厂，实际 {list(factories)}"
    assert factories["ui"].tag == "minimal"

    # 卸载语义：重扫时源插件已删除 → 注册清理
    shutil.rmtree(plugin_dir)
    loader.scan_roots([tmp_path])
    assert "ui" not in reg.factories(), f"插件目录删除后工厂应清理，实际 {list(reg.factories())}"
    restore()


def test_scan_and_register_loop_policy_plugin(tmp_path, plugin_enabled):
    from plugins.extension_host.loaders.runtime_component_loader import RuntimeComponentLoader
    from plugins.conversation_engine.registries.loop_policy_registry import LoopPolicyRegistry

    # 造一个插件目录：loop_policies/minimal.py
    plugin_dir = tmp_path / "demo-plugin"
    (plugin_dir / "loop_policies").mkdir(parents=True)
    (plugin_dir / "loop_policies" / "minimal.py").write_text(
        "# -*- coding: utf-8 -*-\n"
        "from plugins.conversation_engine.contracts.loop_policy import LoopDecision\n\n"
        "class MinimalLoopPolicy:\n"
        '    id = "minimal"\n\n'
        "    def should_continue(self, state):\n"
        "        return LoopDecision.STOP\n\n"
        "    def max_rounds(self, llm_config):\n"
        "        return 1\n\n"
        "def register(registry):\n"
        "    registry.register(MinimalLoopPolicy())\n",
        encoding="utf-8",
    )
    restore = plugin_enabled("demo-plugin")

    reg = LoopPolicyRegistry()
    loader = RuntimeComponentLoader(
        comp_dir="loop_policies",
        registry=reg,
        register_attr="register",
        unregister_attr="unregister_source",
    )
    loaded = loader.scan_roots([tmp_path])  # 显式传入扫描根（测试不依赖全局 plugins/）
    assert loaded == {"demo-plugin"}

    assert "minimal" in reg.policies()
    # 卸载语义：重扫时源插件已删除 → 注册清理
    shutil.rmtree(plugin_dir)
    loader.scan_roots([tmp_path])
    assert "minimal" not in reg.policies()
    restore()


def test_warmup_component_is_idempotent_per_component(monkeypatch, tmp_path):
    """组件级 warmup：同一 loader 重复调用返回 None（不重扫），首轮返回插件集合。

    async 后台化后 warmup 会与 watcher 路径并发进入，组件级幂等是「不重复 exec
    插件模块」的唯一保证；戳记按 loader id 而非布尔，是为 registry 单例被替换
    （测试 monkeypatch get_instance）时能重建重扫。
    """
    from plugins.extension_host.loaders import runtime_component_loader as rcl

    from plugins.conversation_engine.registries.loop_policy_registry import LoopPolicyRegistry

    # 同一进程的其他宿主测试可能已预热真实注册表。给首轮使用独立的加载器和扫描根。
    loader = rcl.RuntimeComponentLoader("loop_policies", LoopPolicyRegistry())
    monkeypatch.setattr(rcl, "_persistent_loader", lambda _: loader)
    monkeypatch.setattr(rcl, "_plugin_roots", lambda: [tmp_path])
    monkeypatch.setattr(rcl, "_warmup_component_stamps", {})
    monkeypatch.setattr(rcl, "_warmup_component_done", {})
    first = rcl.warmup_component("loop_policies")
    assert first is not None, "首轮 warmup 应返回扫描结果（None 表示被跳过）"
    second = rcl.warmup_component("loop_policies")
    assert second is None, "同一 loader 二次 warmup 未跳过（重复扫全量插件）"

    with pytest.raises(KeyError):
        rcl.warmup_component("not_a_component")


def test_warmup_covers_all_components_after_partial():
    """先逐组件预热，再整体 warmup：整体轮次应返回空 dict（全部已扫过）。"""
    from plugins.extension_host.loaders import runtime_component_loader as rcl

    for comp in rcl._LOADER_SPECS:
        rcl.warmup_component(comp)
    assert rcl.warmup_runtime_components() == {}


def test_warmup_registers_system_builtin_first():
    """warmup 后全局单例含系统插件实现（三家族/default/sqlite 不丢）"""
    from plugins.extension_host.loaders.runtime_component_loader import warmup_runtime_components

    warmup_runtime_components()
    from plugins.conversation_engine.registries.model_adapter_registry import ModelAdapterRegistry
    from plugins.conversation_engine.registries.loop_policy_registry import LoopPolicyRegistry
    from plugins.session_storage.registries.storage_registry import StorageRegistry

    adapters = ModelAdapterRegistry.get_instance().adapters()
    assert {"openai-family", "gemini-family", "deepseek-family"} <= set(adapters)
    assert "default" in LoopPolicyRegistry.get_instance().policies()
    assert StorageRegistry.get_instance().get_active().id in ("sqlite",)


def test_cross_root_user_overrides_system(tmp_path, monkeypatch, plugin_enabled):
    """跨根覆盖：两个 tmp 根（伪造 system / user），同 id 注册，后者覆盖前者。"""
    from plugins.extension_host.loaders import runtime_component_loader as rcl
    from plugins.extension_host.loaders.runtime_component_loader import RuntimeComponentLoader
    from plugins.conversation_engine.registries.loop_policy_registry import LoopPolicyRegistry

    system_root = tmp_path / "system"
    user_root = tmp_path / "user"
    for root in (system_root, user_root):
        plugin_dir = root / "shared-plugin"
        (plugin_dir / "loop_policies").mkdir(parents=True)

    # system 插件：基线实现
    (system_root / "shared-plugin" / "loop_policies" / "shared.py").write_text(
        "# -*- coding: utf-8 -*-\n"
        "from plugins.conversation_engine.contracts.loop_policy import LoopDecision\n\n"
        "class SystemSharedLoopPolicy:\n"
        '    id = "shared"\n'
        '    tag = "system"\n\n'
        "    def should_continue(self, state):\n"
        "        return LoopDecision.STOP\n\n"
        "    def max_rounds(self, llm_config):\n"
        "        return 1\n\n"
        "def register(registry):\n"
        "    registry.register(SystemSharedLoopPolicy())\n",
        encoding="utf-8",
    )
    # user 插件：同名 id 但 tag 标记为 user（用于断言 user 胜出）
    (user_root / "shared-plugin" / "loop_policies" / "shared.py").write_text(
        "# -*- coding: utf-8 -*-\n"
        "from plugins.conversation_engine.contracts.loop_policy import LoopDecision\n\n"
        "class UserSharedLoopPolicy:\n"
        '    id = "shared"\n'
        '    tag = "user"\n\n'
        "    def should_continue(self, state):\n"
        "        return LoopDecision.STOP\n\n"
        "    def max_rounds(self, llm_config):\n"
        "        return 1\n\n"
        "def register(registry):\n"
        "    registry.register(UserSharedLoopPolicy())\n",
        encoding="utf-8",
    )

    # monkeypatch _root_kind：按 root 路径返回 system / user
    kind_map = {system_root: "system", user_root: "user"}

    def fake_root_kind(root):
        return kind_map.get(root, "system")

    monkeypatch.setattr(rcl, "_root_kind", fake_root_kind)
    restore = plugin_enabled("shared-plugin")

    reg = LoopPolicyRegistry()
    loader = RuntimeComponentLoader(
        comp_dir="loop_policies",
        registry=reg,
        register_attr="register",
        unregister_attr="unregister_source",
    )
    # system 先扫、user 后扫 → user 应当覆盖 system
    loaded = loader.scan_roots([system_root, user_root])
    assert loaded == {"shared-plugin"}

    policy = reg.policies()["shared"]
    assert policy.tag == "user", f"期望 user 覆盖 system，实际 tag={policy.tag}"
    restore()


def test_module_registered_in_sys_modules(tmp_path, plugin_enabled):
    """加载后 sys.modules 含 drifox_rt_<comp_dir>_<plugin>_<stem> 模块名。"""
    from plugins.extension_host.loaders.runtime_component_loader import RuntimeComponentLoader
    from plugins.conversation_engine.registries.loop_policy_registry import LoopPolicyRegistry

    plugin_dir = tmp_path / "demo-plugin"
    (plugin_dir / "loop_policies").mkdir(parents=True)
    (plugin_dir / "loop_policies" / "minimal.py").write_text(
        "# -*- coding: utf-8 -*-\n"
        "from plugins.conversation_engine.contracts.loop_policy import LoopDecision\n\n"
        "class MinimalLoopPolicy:\n"
        '    id = "minimal"\n\n'
        "    def should_continue(self, state):\n"
        "        return LoopDecision.STOP\n\n"
        "    def max_rounds(self, llm_config):\n"
        "        return 1\n\n"
        "def register(registry):\n"
        "    registry.register(MinimalLoopPolicy())\n",
        encoding="utf-8",
    )
    restore = plugin_enabled("demo-plugin")

    reg = LoopPolicyRegistry()
    loader = RuntimeComponentLoader(
        comp_dir="loop_policies",
        registry=reg,
        register_attr="register",
        unregister_attr="unregister_source",
    )
    loader.scan_roots([tmp_path])

    expected_prefix = "drifox_rt_loop_policies_demo-plugin_"
    matched = [name for name in sys.modules if name.startswith(expected_prefix)]
    assert matched, f"sys.modules 中未找到 {expected_prefix}* 模块名"
    assert "minimal" in reg.policies()
    restore()


def test_scan_lock_concurrent(tmp_path, plugin_enabled, monkeypatch):
    """两线程并发 scan_roots → 最终状态稳定，无重复 / 无遗漏。"""
    from plugins.extension_host.loaders.runtime_component_loader import RuntimeComponentLoader
    from plugins.conversation_engine.registries.loop_policy_registry import LoopPolicyRegistry

    plugin_dir = tmp_path / "demo-plugin"
    (plugin_dir / "loop_policies").mkdir(parents=True)
    (plugin_dir / "loop_policies" / "minimal.py").write_text(
        "# -*- coding: utf-8 -*-\n"
        "from plugins.conversation_engine.contracts.loop_policy import LoopDecision\n\n"
        "class MinimalLoopPolicy:\n"
        '    id = "minimal"\n\n'
        "    def should_continue(self, state):\n"
        "        return LoopDecision.STOP\n\n"
        "    def max_rounds(self, llm_config):\n"
        "        return 1\n\n"
        "def register(registry):\n"
        "    registry.register(MinimalLoopPolicy())\n",
        encoding="utf-8",
    )
    restore = plugin_enabled("demo-plugin")

    reg = LoopPolicyRegistry()
    loader = RuntimeComponentLoader(
        comp_dir="loop_policies",
        registry=reg,
        register_attr="register",
        unregister_attr="unregister_source",
    )

    # 在实际模块加载时观测是否持锁，兼容由上下文管理器统一管理扫描与清理的实现。
    held = []
    load_module = loader._load_module

    def observe(*args, **kwargs):
        held.append(loader._scan_lock.locked())
        return load_module(*args, **kwargs)

    monkeypatch.setattr(loader, "_load_module", observe)

    # 行为级：两线程并发扫描 8 轮 → 最终 registry 只含一份 'minimal'
    barrier = threading.Barrier(2)

    def worker():
        barrier.wait()
        for _ in range(8):
            loader.scan_roots([tmp_path])

    t1 = threading.Thread(target=worker)
    t2 = threading.Thread(target=worker)
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    assert held == [True] * 16 and not loader._scan_lock.locked()
    policies = reg.policies()
    assert "minimal" in policies
    assert len(policies) == 1, f"并发 scan 后注册表应仅一份，实际 {len(policies)} 条"
    restore()


def test_unload_plugin_precise_no_other_plugin_touched(tmp_path, monkeypatch, plugin_enabled):
    """unload_plugin 精准卸载单插件组件，不波及他插件（含跨根覆盖恢复）"""
    from plugins.extension_host.loaders import runtime_component_loader as rcl
    from plugins.extension_host.loaders.runtime_component_loader import RuntimeComponentLoader
    from plugins.conversation_engine.registries.loop_policy_registry import LoopPolicyRegistry

    system_root = tmp_path / "system"
    user_root = tmp_path / "user"
    # system 插件：shared（基线）+ other（无关）
    for name in ("shared-plugin", "other-plugin"):
        (system_root / name / "loop_policies").mkdir(parents=True)
    (system_root / "shared-plugin" / "loop_policies" / "shared.py").write_text(
        "# -*- coding: utf-8 -*-\n"
        "from plugins.conversation_engine.contracts.loop_policy import LoopDecision\n\n"
        "class S:\n"
        '    id = "shared"\n'
        '    tag = "system"\n\n'
        "    def should_continue(self, state):\n"
        "        return LoopDecision.STOP\n\n"
        "    def max_rounds(self, llm_config):\n"
        "        return 1\n\n"
        "def register(registry):\n"
        "    registry.register(S())\n",
        encoding="utf-8",
    )
    (system_root / "other-plugin" / "loop_policies" / "other.py").write_text(
        "# -*- coding: utf-8 -*-\n"
        "from plugins.conversation_engine.contracts.loop_policy import LoopDecision\n\n"
        "class O:\n"
        '    id = "other"\n\n'
        "    def should_continue(self, state):\n"
        "        return LoopDecision.STOP\n\n"
        "    def max_rounds(self, llm_config):\n"
        "        return 1\n\n"
        "def register(registry):\n"
        "    registry.register(O())\n",
        encoding="utf-8",
    )
    # user 插件覆盖 shared
    (user_root / "shared-plugin" / "loop_policies").mkdir(parents=True)
    (user_root / "shared-plugin" / "loop_policies" / "shared.py").write_text(
        "# -*- coding: utf-8 -*-\n"
        "from plugins.conversation_engine.contracts.loop_policy import LoopDecision\n\n"
        "class U:\n"
        '    id = "shared"\n'
        '    tag = "user"\n\n'
        "    def should_continue(self, state):\n"
        "        return LoopDecision.STOP\n\n"
        "    def max_rounds(self, llm_config):\n"
        "        return 1\n\n"
        "def register(registry):\n"
        "    registry.register(U())\n",
        encoding="utf-8",
    )

    kind_map = {system_root: "system", user_root: "user"}

    def fake_root_kind(root):
        return kind_map.get(root, "system")

    monkeypatch.setattr(rcl, "_root_kind", fake_root_kind)
    restore1 = plugin_enabled("shared-plugin")
    restore2 = plugin_enabled("other-plugin")

    reg = LoopPolicyRegistry()
    loader = RuntimeComponentLoader(
        comp_dir="loop_policies",
        registry=reg,
        register_attr="register",
        unregister_attr="unregister_source",
    )
    loader.scan_roots([system_root, user_root])
    assert reg.policies()["shared"].tag == "user", "user 应覆盖 system"

    # 删除 user 插件目录 → 精准卸载
    import shutil

    shutil.rmtree(user_root / "shared-plugin", ignore_errors=True)
    loader.unload_plugin("shared-plugin")

    # 1) shared 恢复为 system（跨根覆盖恢复）
    assert reg.policies()["shared"].tag == "system", f"system 应恢复，实际 {reg.policies()['shared'].tag}"
    # 2) 无关插件 other 未被波及
    assert "other" in reg.policies(), "无关插件 other 不应被卸载"
    restore1()
    restore2()


def test_reload_plugin_precise_no_other_plugin_touched(tmp_path, monkeypatch, plugin_enabled):
    """reload_plugin 精准重载单插件（更新路径），不波及他插件"""
    from plugins.extension_host.loaders import runtime_component_loader as rcl
    from plugins.extension_host.loaders.runtime_component_loader import RuntimeComponentLoader
    from plugins.conversation_engine.registries.loop_policy_registry import LoopPolicyRegistry

    plugin_dir = tmp_path / "demo-plugin"
    (plugin_dir / "loop_policies").mkdir(parents=True)
    (plugin_dir / "loop_policies" / "minimal.py").write_text(
        "# -*- coding: utf-8 -*-\n"
        "from plugins.conversation_engine.contracts.loop_policy import LoopDecision\n\n"
        "class MinimalLoopPolicy:\n"
        '    id = "minimal"\n'
        '    tag = "v1"\n\n'
        "    def should_continue(self, state):\n"
        "        return LoopDecision.STOP\n\n"
        "    def max_rounds(self, llm_config):\n"
        "        return 1\n\n"
        "def register(registry):\n"
        "    registry.register(MinimalLoopPolicy())\n",
        encoding="utf-8",
    )
    restore = plugin_enabled("demo-plugin")

    reg = LoopPolicyRegistry()
    loader = RuntimeComponentLoader(
        comp_dir="loop_policies",
        registry=reg,
        register_attr="register",
        unregister_attr="unregister_source",
    )
    loader.scan_roots([tmp_path])
    assert reg.policies()["minimal"].tag == "v1"

    # 热更新：tag 改 v2 + 新增 second 实现
    (plugin_dir / "loop_policies" / "minimal.py").write_text(
        "# -*- coding: utf-8 -*-\n"
        "from plugins.conversation_engine.contracts.loop_policy import LoopDecision\n\n"
        "class MinimalLoopPolicy:\n"
        '    id = "minimal"\n'
        '    tag = "v2"\n\n'
        "    def should_continue(self, state):\n"
        "        return LoopDecision.STOP\n\n"
        "    def max_rounds(self, llm_config):\n"
        "        return 1\n\n"
        "class SecondLoopPolicy:\n"
        '    id = "second"\n\n'
        "    def should_continue(self, state):\n"
        "        return LoopDecision.STOP\n\n"
        "    def max_rounds(self, llm_config):\n"
        "        return 1\n\n"
        "def register(registry):\n"
        "    registry.register(MinimalLoopPolicy())\n"
        "    registry.register(SecondLoopPolicy())\n",
        encoding="utf-8",
    )
    loader.reload_plugin("demo-plugin")

    # 新代码生效 + 新增实现注册
    assert reg.policies()["minimal"].tag == "v2", "热更新后 tag 应生效"
    assert "second" in reg.policies(), "新增实现应注册"
    restore()


def test_ensure_watcher_starts_no_polling_thread():
    """[双通道拆除回归] ensure_*_watcher 只做 scan_now，不再起 5s 轮询线程。

    原双通道：watchfiles 主链精准重载一次后，轮询线程 ≤5s 内 snapshot diff
    再重载第二遍（主链不更新 _sigs）；且 11 个 daemon 线程常驻无 stop 出口。
    退役后（对齐 ProviderWatcher.start 先例）冷启动不得残留 rt-watcher 线程。
    """
    from plugins.extension_host.loaders.runtime_component_loader import (
        ensure_model_adapter_watcher,
        ensure_transport_watcher,
    )

    before = {t.name for t in threading.enumerate() if t.name.startswith("rt-watcher-")}
    assert not before, f"进入测试前不应存在 rt-watcher 线程（残留: {before}）"

    for ensure in (ensure_model_adapter_watcher, ensure_transport_watcher):
        watcher = ensure()
        assert watcher is not None, f"{ensure.__name__} 应返回 watcher 实例"
        # scan_now 仍可用（重载链与冷启动预热依赖）
        watcher.scan_now()

    after = {t.name for t in threading.enumerate() if t.name.startswith("rt-watcher-")}
    assert not after, f"ensure 调用后不得创建轮询线程（发现: {after}）"


def test_watcher_start_retired_noop():
    """[双通道拆除回归] _RuntimeWatcher.start() 已退役：显式调用也不创建线程。"""
    from plugins.extension_host.loaders.runtime_component_loader import _RuntimeWatcher, _make_transport_loader

    watcher = _RuntimeWatcher(_make_transport_loader(), "transports")
    watcher.start()  # 旧调用点兼容：空转
    assert watcher._thread is None, "退役后 start() 不得创建轮询线程"
    rt = [t for t in threading.enumerate() if t.name.startswith("rt-watcher-")]
    assert not rt, f"start() 调用后不得出现 rt-watcher 线程（发现: {[t.name for t in rt]}）"
