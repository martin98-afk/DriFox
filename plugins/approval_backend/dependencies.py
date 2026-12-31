"""只保存能力引用，调用时解析当前提供者。"""

from drifox_zero.application import link

base_paths = link("service.foundation:paths")
dispatch = link("service.foundation:dispatch")
message_content_api = link("service.session_service:message_content_api")
runtime_audit_api = link("service.runtime_service:runtime_audit_api")
sandbox = link("service.tool_service:sandbox")
selection_api = link("service.model_service:selection_api")
team_review_api = link("service.runtime_service:team_review_api")
teams = link("service.tool_service:teams")
tools_registry = link("service.tool_service:registry")
tool_names = link("service.tool_service:tool_names")
base_settings = link("service.foundation:settings")
tools_team_members = link("service.tool_service:team_members")
tool_permission_controller = link("service.tool_service:tool_permission_controller")
requests = link("service.model_service:requests")
