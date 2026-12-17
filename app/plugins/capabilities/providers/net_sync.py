"""云同步内容注册能力。"""

from typing import Any

from loguru import logger


def sync_register(host: Any, ctx: Any):
    """注册本地目录进入云同步监控（目录内容将打包备份到云端）。

    返回 ``register(provider_id, label, local_dir, remote_path="", enabled=True) -> bool``。
    """

    def register(
        provider_id: str,
        label: str = "",
        local_dir: str = "",
        remote_path: str = "",
        enabled: bool = True,
    ) -> bool:
        try:
            from app.core.sync.config_sync import register_sync_content_provider

            return register_sync_content_provider(
                provider_id=provider_id,
                label=label,
                local_dir=local_dir,
                remote_path=remote_path,
                enabled=enabled,
                plugin_name=ctx.plugin,
            )
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[Capability:sync.register] 注册同步内容失败 ({provider_id}): {e}")
            return False

    return register
