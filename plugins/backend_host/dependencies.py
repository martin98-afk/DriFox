from drifox_zero.application import link

dispatch = link("service.foundation:dispatch")
plugin_host = link("service.extension_host:host_service")
activity = link("service.session_service:activity")
chat_session = link("service.session_service:chat_session")
command = link("service.session_service:session_command")
state = link("service.session_service:session_state")
subscribe = link("service.session_service:session_subscribe")
workspace = link("service.tool_service:workspace")
permissions = link("service.tool_service:tool_permission_controller")
