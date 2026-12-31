"""绑定本管理插件声明的下游契约。"""

from drifox_zero.application import link, operations

operation, factory = operations()
worker_directory = link("service.session_service:worker_directory")

open_client = operation("session.open_client")
observe_members = operation("session.observe_members")
set_preference = operation("session.set_preference")
activity_service = operation("session.activity")
