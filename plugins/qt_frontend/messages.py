"""桌面消息格式化入口。后端的默认文本格式化不查询桌面渲染器。"""

from loguru import logger

from .dependencies import engine_messages


def _render_custom(kind, data):
    from .ui_plugin_registry import UIPluginRegistry

    try:
        renderer = UIPluginRegistry.get_instance().get_content_renderer(kind)
        if renderer is None:
            return None
        html = renderer.render_func(data, None)
        return f'<div class="custom-block" data-type="{kind}">\n{html}\n</div>'
    except Exception as exc:
        logger.error(f"[content_to_markdown] 渲染自定义块失败 {kind}: {exc}")
        return f"[自定义内容块 {kind} 渲染失败]"


def content_to_markdown(content):
    return engine_messages.content_to_markdown(content, render_custom=_render_custom)
