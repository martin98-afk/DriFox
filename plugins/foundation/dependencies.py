"""该组件使用的运行时契约。绑定不会加载提供方或保留过期实例。"""

from drifox_zero.application import link, optional

context_policy = link("service.conversation_engine:context_policy")
provider_profiles = link("service.conversation_engine:provider_profiles")
provider_registry = link("service.conversation_engine:provider_registry")
request_control = link("service.conversation_engine:request_control")
stream_sink = link("service.conversation_engine:stream_sink")
contribution_registry = link("service.extension_host:contribution_registry")
extensions_host = link("service.extension_host:host")
host_service = link("service.extension_host:host_service")
extensions_manager = link("service.extension_host:manager")
plugin_config_store = link("service.extension_host:plugin_config_store")
gateway_platform_registry = link("service.integrations:gateway_platform_registry")
meta_recorder = link("service.integrations:meta_recorder")
provider_vault = link("service.integrations:provider_vault")
repository = link("service.integrations:repository")
session_records = link("service.session_storage:session_records")
tools_registry = link("service.tool_runtime:registry")
task_limits = link("service.extension_host:task_limits")
frontend_plugins = optional("frontend.plugins")
appearance = optional("frontend.appearance")
frontend_identity = optional("frontend.identity")
