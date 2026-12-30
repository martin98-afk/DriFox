# -*- coding: utf-8 -*-
"""plugin-hub 插件 UI 注册入口

职责：
- 注册左侧浮动卡「插件扩展」（``container="left"``）：网格列出自定义条目和用户固定的条目，
  左键激活，悬停或右键切方位 / 弹出，菜单可固定到常驻区。
- 注册侧栏条目并声明 ``metadata["replaces_builtin_entry"] = "custom_plugins"``：
  宿主据此把写死的「插件扩展」行交给本插件（位置与样式仍由宿主维护），
  点击开关上面那张卡。插件停用/卸载后该声明随之消失，宿主自动回落内置弹窗。

注册后自动获得 ``/plugin-hub`` 命令（UIPluginRegistry 命令账本联动注册）。
"""

import sys

from loguru import logger

_PLUGIN_NAME = "plugin-hub"


def _create_page(parent=None):
    from .page import PluginHubPage

    return PluginHubPage(parent=parent)


def register_ui(registry):
    """注册 plugin-hub 的 UI 组件"""
    # 清理旧子模块缓存（热重载兼容，避免沿用旧类的 QWidget 子类）
    safe_name = "plugin_hub"
    prefix = f"ui_plugin_{safe_name}."
    for key in [k for k in sys.modules if k.startswith(prefix)]:
        del sys.modules[key]

    try:
        registry["ui.slots"](
            "register",
            slot="card:floating",
            entry_id="plugin-hub",
            widget_class=_create_page,
            container="left",
            title="插件扩展",
            default_visible=False,
            metadata={"hide_sidebar": True},
        )
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[plugin-hub] 注册浮动卡失败（入口将缺失）: {e}")

    try:
        registry["ui.slots"](
            "register",
            slot="sidebar",
            entry_id="plugin-hub",
            label="插件扩展",
            group="system",
            card_id="plugin-hub",
            metadata={"replaces_builtin_entry": "custom_plugins"},
        )
        logger.info("[plugin-hub] 已接管侧栏「插件扩展」入口")
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[plugin-hub] 注册侧栏条目失败（回落内置弹窗）: {e}")
