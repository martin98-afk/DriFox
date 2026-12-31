"""只保存能力引用，调用时解析当前提供者。"""

from drifox_zero.application import link

base_paths = link("service.foundation:paths")
base_settings = link("service.foundation:settings")
dispatch = link("service.foundation:dispatch")
extensions_manager = link("service.extension_host:manager")
session_io = link("service.session_service:session_io")
tool_names = link("service.tool_service:tool_names")
tools_registry = link("service.tool_service:registry")
engine_messages = link("service.session_service:messages")
engine_usage = link("service.context_service:usage")
tools_results = link("service.tool_service:results")
session_hooks = link("service.session_service:session_hooks")
usage_api = link("service.context_service:usage_api")
message_content_api = link("service.session_service:message_content_api")
tools_team_members = link("service.tool_service:team_members")
teams = link("service.tool_service:teams")
session_reference_api = link("service.context_service:session_reference_api")
