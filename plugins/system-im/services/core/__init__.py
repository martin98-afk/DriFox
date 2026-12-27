"""IM 路由、平台连接、群聊存档、命令、交互与投递。

平台插件通过 service.system-im:register_platform 注册。IM 只保存聊天到宿主
会话的映射，模型执行和历史由 session.background 提供。
"""
