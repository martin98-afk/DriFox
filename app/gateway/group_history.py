"""旧平台插件的 SDK 入口。存档由 IM 插件提供。"""


def get_group_history_store():
    from app.plugins.capabilities.providers.platform import im_action

    return im_action("group_history")()
