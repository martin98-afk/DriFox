# 交互启动入口

此组件供受信的随包前端使用。普通用户插件可以在草稿里编写和静态检查回调。宿主只从受信的服务装配中收集启动入口，创建目录或自行声明能力无法获得启动权限。

在 `interaction_entries/demo.py` 定义启动函数和注册回调。将实际启动逻辑放在 `launch` 内，收集入口时不要打开窗口。

```python
def launch():
    return "demo"


def register(pool):
    pool["interaction.entry.register"]("demo", launch)
```

随包前端在清单的 `system_services.implements` 中将 `interaction.entries` 映射到 `register_entries`，在 `capabilities` 中声明 `interaction.entry.register`。在 `services/__init__.py` 的 `register_system(services)` 中，仅当 `services.surface == "runtime"` 时，用 `services.provide("register_entries", register)` 发布从本插件相对导入的回调。

启动模式名称必须唯一。注册回调返回后，登记权限立即失效。
