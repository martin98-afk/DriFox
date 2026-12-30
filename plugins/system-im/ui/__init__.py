"""IM 设置卡。重建界面不参与网关服务的启停。"""

from loguru import logger

from .settings_card import ImGatewaySettingsCard

_PLUGIN_NAME = "system-im"


def register_ui(registry) -> None:
    try:
        registry.register_settings_card(
            _PLUGIN_NAME,
            "im_gateway",
            "即时通讯网关",
            ImGatewaySettingsCard,
            section="plugins",
            priority=20,
            metadata={
                "description": "IM 服务开关与平台在线状态",
                "search_items": ImGatewaySettingsCard.search_items,
            },
        )
    except Exception as e:  # noqa: BLE001 - 注册失败不拖垮宿主设置页
        logger.warning(f"[{_PLUGIN_NAME}] 设置卡注册失败: {e}")
