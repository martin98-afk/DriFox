"""该组件使用的运行时契约。绑定不会加载提供方或保留过期实例。"""

from drifox_zero.application import link

engine_messages = link("service.session_service:messages")
base_paths = link("service.foundation:paths")
base_resources = link("service.foundation:resources")
base_tokens = link("service.foundation:tokens")
teams = link("service.tool_service:teams")
dispatch = link("service.foundation:dispatch")
require_local = link("service.session_storage:require_local")
active = link("service.session_storage:active")
contracts = link("service.session_storage:storage")

base_settings = link("service.foundation:settings")
