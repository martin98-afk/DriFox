from ..bindings import factory


def register(services):
    services.register("model.metadata", factory("model.tool_model_metadata"), surface="tool")
    services.register("model.schema", factory("model.tool_model_schema"), surface="tool")
    services.register("model.config", factory("model.tool_model_config"), surface="tool")
    services.register("model.config_for", factory("model.tool_model_config_for"), surface="tool")
    services.register("model.complete", factory("model.tool_model_complete"), surface="tool")
    services.register("provider.list", factory("model.tool_provider_list"), surface="tool")
    services.register("model.enumerate", factory("model.tool_model_enumerate"), surface="tool")
