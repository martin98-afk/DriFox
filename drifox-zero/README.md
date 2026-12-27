# drifox-zero

独立的 Python 3.14+ 插件引擎。运行时只用 Python 标准库。`drifox-zero` 是发行包名，`drifox_zero` 是导入名。宿主可以只安装这个目录，工作目录里不需要任何应用文件。

```bash
uv pip install ./drifox-zero
```

## 让两个插件通过服务协作

```python
from drifox_zero import Context


def source(ctx, value):
    ctx.provide("read", lambda: value)


def consumer(ctx):
    read = ctx["source:read"]
    ctx.provide("twice", lambda: 2 * read())


root = Context()
try:
    client = root.plugin(consumer, name="client", inject="source:read")
    assert client.status == "waiting"
    provider = root.plugin(source, 3, name="source")
    assert root["client:twice"]() == 6
    provider.update(4)
    assert root["client:twice"]() == 8
    provider.dispose()
    assert client.status == "waiting"
    assert root.get("client:twice") is None
finally:
    root.dispose()
```

`provide("read", fn)` 发布在当前插件名下。`source:read` 是 `service.source:read` 的简写。服务调用返回什么由发布者约定。每个 `Context()` 都有独立注册表。`ctx.isolate()` 生成独立注册表，父级释放会同时释放子级。单独释放隔离上下文也会注销它在父级的清理动作。直接嵌套挂载插件时，外层入口成功返回后才会发布子插件的服务并启动依赖与 `effect`。

## 目录插件

创建 `extensions/source/.drifox-plugin/plugin.json` 和 `extensions/source/services/__init__.py`。

```json
{
  "name": "source",
  "version": "1.0.0",
  "components": {"services": true},
  "capabilities": ["service.source:read"],
  "config": {"value": 3}
}
```

```python
def apply(ctx, config):
    ctx.provide("read", lambda: config["value"])
```

宿主选择扫描路径并决定刷新时机。入口中没有 `config` 时 `apply` 只收一个参数。磁盘插件发布和使用的服务都需要声明完整 ID。依赖其他插件时在自己的清单里列出 `"capabilities": ["service.source:read"]`，在 `services/__init__.py` 顶层声明 `inject = ["service.source:read"]` 或调用 `ctx.inject(...)`。入口内其他模块用相对导入。

```python
from drifox_zero import PluginManager

manager = PluginManager("extensions")
try:
    ctx = manager.start()
    assert ctx["source:read"]() == 3
    manager.reload("source")
    manager.unload("source")
    assert ctx.get("source:read") is None
    manager.enable("source")
finally:
    manager.close()
```

再次调用 `start()` 会核对清单和源码内容，仅试载变化的服务。调用 `manager.close()` 或返回的根上下文的 `dispose()` 都会释放目录插件及其动态模块。批量试载失败不会撤销仍在工作的旧版本。宿主可把文件监听、目录选择和界面线程调度交给自己的插件。

## 与 Cordis 的对应关系

| 需求 | Python 接口 | 生命周期 |
| --- | --- | --- |
| 挂载与释放 | `ctx.plugin(callback, config, name=...)` | 返回 `Fork`。`dispose()` 可重复调用，先清理子级 |
| 必需或可选依赖 | `inject=...`、`optional=...`、`ctx.inject(...)` | 必需项未就绪时等待，依赖替换后重新绑定。已经撤销的旧调用会被拒绝 |
| 服务 | `ctx.provide(key, callable)`、`ctx.get(key)` | 可调用的 `Service` 实例另有 `start()` 和 `stop()` |
| 事件与资源 | `ctx.on`、`ctx.once`、`ctx.emit`、`ctx.effect`、`ctx.on_dispose` | 监听和清理函数随作用域释放，按逆序收回资源 |
| 配置 | `fork.update(config)`、`ctx.accept(callback)` | 接受变更时保留实例，返回 `False` 时重新挂载 |
| 隔离 | `ctx.isolate()` | 新建独立的服务与事件空间 |

接口使用同步 Python 回调。`apply` 可返回一个清理函数。引擎不会自动回滚插件自行写入的文件、网络请求或自行启动的线程。能力声明负责约束可见接口，运行不可信 Python 代码仍需进程级隔离。这里对齐的是作用域和服务行为，未实现 Cordis 的 JavaScript 模块格式或异步调用协议。

## 验证

```bash
cd drifox-zero
python3.14 -I -S -B -c 'import sys, unittest; sys.path.insert(0, "."); unittest.main(module=None, argv=["", "discover", "-s", "tests"])'
```

测试只依赖本目录和标准库。部署方如需额外的组件类型、入口、能力和 SDK，须在首次发现前调用 `configure(root, mode=...)`。模式名由分发方定义。若插件声明了 `system_services.modes`，则只在匹配的模式下加载。用 `system_services.implements` 将角色映射到插件发布的服务，用 `system_services.uses` 声明需要的角色。调用方通过 `drifox_zero.application.optional(role)` 获取可选依赖，同一模式下同一角色只能有一个提供者。部署清单与热更新实例见[应用接入文档](../docs/plugins/drifox-zero.md)。
