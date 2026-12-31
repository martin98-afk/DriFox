from drifox_zero.application import link

preference_owner = link("service.foundation:preference_owner")
bind_preferences = link("service.foundation:bind_preferences")
session_records = link("service.session_storage:session_records")
dispatch = link("service.foundation:dispatch")
plugin_host = link("service.extension_host:host_service")
