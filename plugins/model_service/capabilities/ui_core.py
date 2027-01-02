from ..bindings import factory


def register(services):
    services.register("model.config", factory("model.ui_model_config"), surface="ui")
    services.register("model.config_for", factory("model.ui_model_config_for"), surface="ui")
    services.register("model.complete", factory("model.ui_model_complete"), surface="ui")
    services.register("model.schema", factory("model.ui_model_schema"), surface="ui")
    services.register("model.metadata", factory("model.ui_model_metadata"), surface="ui")
    services.register("provider.list", factory("model.ui_provider_list"), surface="ui")
    services.register("model.enumerate", factory("model.ui_model_enumerate"), surface="ui")
    services.register("model.directory", factory("model.ui_model_directory"), surface="ui")
