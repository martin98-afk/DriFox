"""将插件发现的本机模型同步到模型选择器，不开放整个服务商配置。"""

from __future__ import annotations

import threading


def connect_local(host, ctx):
    """调用方只能传入服务商名和模型名，目的地址取当前注册定义。"""
    from ..dependencies import editor_settings
    from ..widgets.cards.global_card_controller import get_global_card_controller

    def sync(provider_name, models):
        if threading.current_thread() is not threading.main_thread():
            raise RuntimeError("请在界面线程接入服务商")
        if ctx.check_access:
            ctx.check_access()
        controller = get_global_card_controller()
        if controller is None:
            raise RuntimeError("对话窗口尚未就绪")
        status = editor_settings.sync_local_provider(ctx.plugin, provider_name, models)
        if status in {"created", "updated"}:
            for window in controller._all_windows():
                window._load_model_configs()
        return status

    return sync
