"""该组件使用的运行时契约。绑定不会加载提供方或保留过期实例。"""

from drifox_zero.application import link

chat_session = link("service.conversation_engine:chat_session")
provider_registry = link("service.conversation_engine:provider_registry")
extensions_components = link("service.extension_host:components")
extensions_manager = link("service.extension_host:manager")
http_client = link("service.foundation:http_client")
base_paths = link("service.foundation:paths")
base_settings = link("service.foundation:settings")
storage = link("service.session_storage:storage")
tools_registry = link("service.tool_runtime:registry")
turn_snapshot = link("service.tool_runtime:turn_snapshot")
dispatch = link("service.foundation:dispatch")
plugin_host = link("service.extension_host:host_service")
session_command = link("service.conversation_engine:session_command")
session_state = link("service.conversation_engine:session_state")
session_subscribe = link("service.conversation_engine:session_subscribe")
active_storage = link("service.session_storage:active")
tool_workspace = link("service.tool_runtime:workspace")
