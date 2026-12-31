"""启动入口通过 Zero 的清单契约绑定，界面提供者通过作用域注册。"""


def register_system(services):
    if services.surface == "runtime":
        from drifox_zero.loaders.registration import publish
        from ..entries import available, launch

        publish(services)
        services.provide("launch", launch)
        services.provide("available", available)
        return

    from ..routes import browser, document

    if services.surface == "ui":
        services.register("browser.register", browser.registration)
        services.register("document.preview.register", document.registration)
        services.register("document.preview", document.request)
    if services.surface in ("ui", "tool"):
        services.register("browser.open", browser.request)
