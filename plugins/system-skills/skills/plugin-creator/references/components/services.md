# 服务插件

在清单中声明 `"api_version": 2` 和 `"components": {"services": true}`，在 `services/__init__.py` 定义 `apply(ctx)`。不要导入其他插件的模块。使用自己清单里的真实短名作为服务所有者。发布和消费都要在 `capabilities` 中列出完整 ID，通配符不会授予跨插件服务。

## 发布

名为 `message-source` 的插件声明 `"capabilities": ["service.message-source:read"]`。

```python
def apply(ctx):
    ctx.provide("read", lambda: "ready")
```

## 消费

另一个插件声明相同的 ID。发布方尚未就绪时，引擎等待服务。服务消失时引擎回收本次激活创建的资源，恢复后重新执行入口。

```python
inject = ["service.message-source:read"]


def apply(ctx):
    read = ctx.get("service.message-source:read")
    print(read())
```

使用 `ctx.on_dispose(cleanup)` 登记清理函数。兼容入口 `register_services(pool)` 可以直接使用 `pool.provide("service.message-source:read", callback)` 和 `pool.inject(...)`。同一个插件只需实现一种入口。模块顶层只做定义，避免试载失败后留下未登记的资源。
