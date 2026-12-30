"""只保存能力引用，调用时解析当前提供者。"""

from drifox_zero.application import link

base_events = link("service.foundation:events")
capability_delivery = link("service.tool_service:capability_delivery")
command_manager_api = link("service.session_service:command_manager_api")
delivery_evidence = link("service.tool_service:delivery_evidence")
extensions_capabilities = link("service.extension_host:capabilities")
tools_registry = link("service.tool_service:registry")
dispatch = link("service.foundation:dispatch")
