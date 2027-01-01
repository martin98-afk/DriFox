# -*- coding: utf-8 -*-
"""plugins/ 测试共享 fixtures。

T19 批次1 上收：fresh_registry（UIPluginRegistry 变体）原散布于本目录 24 个
测试文件，定义体一致：新建实例并 monkeypatch 单例入口，
用例结束由 monkeypatch 自动还原 get_instance；_instance 直接赋值覆盖。
"""
import importlib.util
import os
from pathlib import Path

import pytest

from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry


@pytest.fixture(scope="session")
def community_plugins_dir() -> Path:
    """按显式来源或本地安装位置加载插件，独立源码包不需要复制个人配置。"""
    source = os.environ.get("DRIFOX_COMMUNITY_SOURCE")
    root = Path(source).expanduser() if source else Path(__file__).resolve().parents[2] / ".drifox"
    return root / "plugins"


@pytest.fixture(scope="module")
def project_dashboard(community_plugins_dir):
    path = community_plugins_dir / "project-dashboard" / "ui" / "dashboard.py"
    assert path.is_file(), f"找不到 {path}，可通过 DRIFOX_COMMUNITY_SOURCE 指定 DriFoxPlugins 仓库根目录"
    spec = importlib.util.spec_from_file_location("pd_dashboard", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture()
def tool_settings_snapshot():
    """工具策略三 ConfigItem 快照/还原（function 级，非 autouse）。

    供直接写 Settings.tool_toggles / tool_off_behavior / tool_permission_policy
    的用例显式声明，退出时还原进参值（D3 隔离方案的一部分：避免测试态
    写穿到真实配置，与 tests/conftest.py 的 DRIFOX_DATA_DIR 隔离互补）。
    """
    from plugins.foundation.utils.config import Settings

    s = Settings.get_instance()
    snap = (s.tool_toggles.value, s.tool_off_behavior.value, s.tool_permission_policy.value)
    yield s
    s.tool_toggles.value, s.tool_off_behavior.value, s.tool_permission_policy.value = snap
    s.save()


@pytest.fixture()
def fresh_registry(monkeypatch):
    """每用例独立 UIPluginRegistry（绕过单例状态污染）。"""
    reg = UIPluginRegistry()
    monkeypatch.setattr(UIPluginRegistry, "_instance", reg)
    monkeypatch.setattr(UIPluginRegistry, "get_instance", classmethod(lambda cls: reg))
    return reg


@pytest.fixture(autouse=True)
def isolated_secret_store(monkeypatch):
    """密钥库隔离：password 类型字段会写系统密钥库（macOS Keychain / Windows
    凭据管理器），测试必须拦在内存里——否则用例互相污染，还会往开发机真实
    钥匙串里塞测试数据。
    """

    class _MemorySecretStore:
        available = True
        data: dict = {}

        def __init__(self):
            pass

        def get(self, account):
            return self.data.get(account, "")

        def set(self, account, value):
            self.data[account] = value
            return True

        def delete(self, account):
            self.data.pop(account, None)

    _MemorySecretStore.data = {}
    monkeypatch.setattr("plugins.foundation.utils.secret_store.SecretStore", _MemorySecretStore)
    return _MemorySecretStore


@pytest.fixture(autouse=True)
def preserve_capability_runtime(monkeypatch):
    """隔离重置单例的测试。已加载的序列化器与其他插件仍属于原来的授权代。"""
    from drifox_zero.capabilities import bootstrap
    from drifox_zero.capabilities.registry import CapabilityRegistry

    if CapabilityRegistry._instance is not None:
        monkeypatch.setattr(CapabilityRegistry, "_instance", CapabilityRegistry._instance)
        monkeypatch.setattr(bootstrap, "_READY", dict(bootstrap._READY))


@pytest.fixture(scope="session")
def node_for_template():
    """仅在运行跨语言模板时检查本机 Node.js 能否直接加载 TypeScript。"""
    import shutil
    import subprocess
    from functools import cache

    @cache
    def resolve(template):
        node = shutil.which("node")
        if not node:
            pytest.skip("需要 Node.js")
        if template.startswith("typescript"):
            mode = subprocess.check_output([node, "-p", "!!process.features.typescript"], text=True, timeout=10)
            if mode.strip() != "true":
                pytest.skip("需要支持原生 TypeScript 的 Node.js")
        return node

    return resolve
