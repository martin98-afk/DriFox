"""该组件使用的运行时契约。绑定不会加载提供方或保留过期实例。"""

from drifox_zero.application import link

chat_session = link("service.session_service:chat_session")
provider_catalog = link("service.model_service:provider_catalog")
extensions_components = link("service.extension_host:components")
extensions_manager = link("service.extension_host:manager")
http_client = link("service.foundation:http_client")
base_paths = link("service.foundation:paths")
base_settings = link("service.foundation:settings")
storage = link("service.session_storage:storage")
tools_registry = link("service.tool_service:catalog")
turn_snapshot = link("service.tool_service:turn_snapshot")
backend_serve = link("service.backend_host:serve")
dispatch = link("service.foundation:dispatch")
plugin_host = link("service.extension_host:host_service")
session_command = link("service.session_service:session_command")
session_state = link("service.session_service:session_state")
session_subscribe = link("service.session_service:session_subscribe")
active_storage = link("service.session_storage:active")
tool_workspace = link("service.tool_service:workspace")
