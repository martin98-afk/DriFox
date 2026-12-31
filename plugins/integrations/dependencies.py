"""该组件使用的运行时契约。绑定不会加载提供方或保留过期实例。"""

from drifox_zero.application import link, optional

agents = link("service.session_service:agents")
chat_engine = link("service.session_service:chat_engine")
chat_session = link("service.session_service:chat_session")
engine_registry = link("service.session_service:engine_registry")
provider_profiles = link("service.model_service:provider_profiles")
provider_registry = link("service.model_service:provider_registry")
session_hooks = link("service.session_service:session_hooks")
_sessions = link("service.session_service:connect")


def session_command(token, name, *args, **kwargs):
    return _sessions().command(token, name, *args, **kwargs)


def session_subscribe(token, name, callback):
    return _sessions().subscribe(token, name, callback)


extensions_host = link("service.extension_host:host")
host_service = link("service.extension_host:host_service")
plugin_config_store = link("service.extension_host:plugin_config_store")
base_configuration = link("service.foundation:configuration")
base_paths = link("service.foundation:paths")
secret_store = link("service.foundation:secret_store")
base_settings = link("service.foundation:settings")
ui_configuration = link("service.foundation:config_items")
session_files = link("service.session_storage:session_files")
storage = link("service.session_storage:storage")
tool_resources = link("service.tool_service:resources")
sandbox = link("service.tool_service:sandbox")
sandbox_config = link("service.tool_service:sandbox_config")
dispatch = link("service.foundation:dispatch")
appearance = optional("frontend.appearance")
frontend_sync = optional("frontend.sync")
theme_mode = optional("frontend.theme_mode")
