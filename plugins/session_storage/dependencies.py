from drifox_zero.application import link

gateway = link("service.session_storage:gateway")
dispatch = link("service.foundation:dispatch")
extensions_components = link("service.extension_host:components")
