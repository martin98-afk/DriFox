"""只保存能力引用，调用时解析当前提供者。"""

from drifox_zero.application import link

base_tokens = link("service.foundation:tokens")
delivery_evidence = link("service.tool_service:delivery_evidence")
message_content_api = link("service.session_service:message_content_api")
model_capabilities_api = link("service.model_service:model_capabilities_api")
plugin_config_store = link("service.extension_host:plugin_config_store")
provider_profile_api = link("service.model_service:provider_profile_api")
requests = link("service.model_service:requests")
runtime_audit_api = link("service.runtime_service:runtime_audit_api")
session_io = link("service.session_service:session_io")
storage = link("service.session_storage:storage")
