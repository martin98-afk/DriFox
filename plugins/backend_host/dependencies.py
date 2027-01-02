from drifox_zero.application import link

preference_owner = link("service.foundation:preference_owner")
bind_preferences = link("service.foundation:bind_preferences")
bind_desktop = link("service.session_storage:bind_desktop")
session_records = link("service.session_storage:session_records")
resources = link("service.foundation:resources")
paths = link("service.foundation:paths")
dispatch = link("service.foundation:dispatch")
plugin_host = link("service.extension_host:host_service")

prepare_storage = link("service.session_storage:prepare")
finish_storage = link("service.session_storage:finish")
