"""该组件使用的运行时契约。绑定不会加载提供方或保留过期实例。"""

from drifox_zero.application import link

builtin_fallback = link("service.conversation_engine:builtin_fallback")
engine_messages = link("service.conversation_engine:messages")
session_hooks = link("service.conversation_engine:session_hooks")
base_paths = link("service.foundation:paths")
base_resources = link("service.foundation:resources")
base_tokens = link("service.foundation:tokens")
tab_manager = link("service.qt_frontend:tab_manager")
ui_helpers = link("service.qt_frontend:ui_helpers")
teams = link("service.tool_runtime:teams")
dispatch = link("service.foundation:dispatch")
extensions_components = link("service.extension_host:components")
