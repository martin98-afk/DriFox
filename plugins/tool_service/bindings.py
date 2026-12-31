"""绑定本管理插件声明的下游契约。"""

from drifox_zero.application import link, operations

operation, factory = operations()
file_operations = link("service.tool_service:file_operations")
