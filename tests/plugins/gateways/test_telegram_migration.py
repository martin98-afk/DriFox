# -*- coding: utf-8 -*-
"""Telegram 试点迁移收官后验证：manager/config 零平台分支 + 6 def 齐备（社区仓）。

E2 Task 4：TelegramAdapter 迁出 plugins/integrations/gateway/adapters/telegram.py 至
plugins/system/gateways/telegram.py（register 暴露 GatewayPlatformDef）。
manager/config 仅对 Telegram 走 registry 优先；其余 5 平台保留旧内置段。

E2 Task 5：6 平台全部迁至 plugins/system/gateways/<id>.py。

E2 Task 6（主仓清理）：
- 6 platform 模块已迁至社区仓 drifox-plugins2/plugins/gateway-*/。
- 平台模块具体断言（TelegramAdapter 类、register 流程、display_name 全字段）
  随 platform 模块迁出；这些断言在 drifox-plugins2 仓 tests/ 下复刻。
- 本文件保留：
  - manager / config 零硬编码「if platform == Platform.X」分支断言
    （inspect.getsource 锁，与 platform 模块所在位置无关）
  - 「6 def 齐备」断言：默认 skip；环境变量 DRIFOX_GATEWAY_PLUGINS2 指向
    社区仓根时启用，读取 services/ 中的平台定义，兼容旧版 gateways/。
"""

from __future__ import annotations

import runpy
from pathlib import Path
import inspect
import os

import pytest


class TestNoHardcodedPlatformBranches:
    """manager / config 不再硬编码 if/elif platform == Platform.<X> 段。"""

    def test_manager_no_platform_if_chain(self):
        """manager.py 不再硬编码 'if/elif platform == Platform.<X>' 段"""
        src = inspect.getsource(__import__("im_services.core.manager", fromlist=["x"]))
        assert "if platform == Platform." not in src, "manager.py 仍存在 'if platform == Platform.X' 硬编码分支"
        assert "elif platform == Platform." not in src, "manager.py 仍存在 'elif platform == Platform.X' 硬编码分支"

    def test_config_module_removed(self):
        """GatewayConfigHelper 已删（平台配置由插件自管，宿主无配置结构）"""
        with pytest.raises(ModuleNotFoundError):
            __import__("im_services.core.config", fromlist=["x"])


class TestAdaptersPackageDeleted:
    """adapters/ 整目录删除（E2 Task 5 收官）"""

    def test_adapters_package_deleted(self):
        import os

        assert not os.path.exists("plugins/integrations/gateway/adapters"), "plugins/integrations/gateway/adapters/ 仍存在——Task 5 须整目录删除"


# 6 个内置平台 id（与 drifox-plugins2/plugins/gateway-*/ 一一对应）
BUILTIN_IDS = ["wecom", "dingtalk", "telegram", "discord", "feishu", "slack"]


def _load_all_from_plugins2(plugins2_root: str):
    """从社区仓根加载 6 个 platform 模块并注册到 fresh registry"""
    from plugins.integrations.registries.gateway_platform_registry import GatewayPlatformRegistry

    reg = GatewayPlatformRegistry()
    for pid in BUILTIN_IDS:
        plugin = Path(plugins2_root) / "plugins" / f"gateway-{pid}"
        service = plugin / "services" / f"{pid}.py"
        if service.is_file():
            # 只检查平台定义与回调，不读取本机配置，也不启动连接。
            definition = runpy.run_path(str(service))["definition"]
            reg.register(definition({}.get, lambda key, value: True), source=plugin.name)
        else:
            runpy.run_path(str(plugin / "gateways" / f"{pid}.py"))["register"](reg)
    return reg


@pytest.mark.skipif(
    not os.environ.get("DRIFOX_GATEWAY_PLUGINS2"),
    reason=(
        "6 platform 模块已迁至社区仓 drifox-plugins2。"
        "设置环境变量 DRIFOX_GATEWAY_PLUGINS2=<社区仓根绝对路径> 启用此断言。"
    ),
)
class TestAllDefsRegistered:
    """6 def 齐备 + 全字段断言（依赖 DRIFOX_GATEWAY_PLUGINS2 指向社区仓根）"""

    def test_six_defs_with_full_callbacks(self):
        plugins2_root = os.environ["DRIFOX_GATEWAY_PLUGINS2"]
        reg = _load_all_from_plugins2(plugins2_root)
        try:
            for pid in BUILTIN_IDS:
                d = reg.get(pid)
                assert d is not None, f"{pid} 未注册"
                assert d.adapter_factory is not None, f"{pid} 缺 adapter_factory"
                assert callable(d.is_enabled), f"{pid} 缺 is_enabled"
                assert callable(d.set_enabled), f"{pid} 缺 set_enabled"
                assert callable(d.validate), f"{pid} 缺 validate"
                assert d.check_requirements is not None, f"{pid} 缺 check_requirements"
                assert d.display_name, f"{pid} 缺 display_name"
        finally:
            with reg._lock:
                for pid in BUILTIN_IDS:
                    reg._defs.pop(pid, None)
