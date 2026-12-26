---
description: Gateways（消息网关平台适配器）开发指南——文件位置、最小模板、关键约束、排障与样例
---

# Gateways（消息网关平台适配器）组件开发

接入新通讯平台（钉钉/QQ/Telegram…）。三段式：依赖检测 + Adapter 实现 + GatewayPlatformDef 注册。

平台 SDK 等第三方依赖写 manifest `dependencies.pip`（CI 打包自动进 tarball，仓库不放 deps/）；`check_requirements()` 只做 import 探测。本地开发把依赖装到插件 `deps/<platform>/` 自测可以，勿提交。

### 通过 IM 服务注册

在 `.drifox-plugin/plugin.json` 声明 `components.ui` 和 `service.system-im:register_platform`。在 `ui/__init__.py` 的 `register_ui` 中使用 `pool.inject` 等待 IM。直接复制 [config-schema-plugin](../../examples/config-schema-plugin/ui/__init__.py) 可获得配置读写和注册的完整示例。

```python
from app.plugins.sdk import GatewayPlatformDef, pool_for
from .adapter import MyAdapter


def register_ui(registry):
    pool = pool_for(surface="ui")
    register = "service.system-im:register_platform"

    def attach(ready):
        definition = GatewayPlatformDef("my-platform", "My Platform", MyAdapter, is_enabled=lambda: True)
        return ready[register]("my-gateway", definition)

    pool.inject(register, attach)
```

第一个参数填本插件清单名。返回注销函数后，卸载会自动释放平台。适配器继承公开 SDK 的 `BasePlatformAdapter`，实现 `connect`、`disconnect`、`send`、`get_chat_info`。连接在后台线程完成，收到数据后调用 `await self.handle_message(event)`。断连应关闭连接并等待接收任务退出。

旧插件的 `gateways/*.py` 入口保留兼容。迁移时只保留一种注册方式。平台无需自行实现引擎或申请 `session.background`。
