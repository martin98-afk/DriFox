<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/wordmark-dark.svg">
    <img src="assets/wordmark.svg" width="420" alt="drifox-zero">
  </picture>
</h1>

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

## 试载与延迟通知

`ctx.on` 和 `ctx.once` 在所属挂载提交后才接收事件。试载失败或提前取消的监听器不会收到通知。旧实例退出时，即使事件已排队，派发前也会检查实例和订阅是否仍有效。

通过 `ctx.inject` 挂载的功能和其中嵌套的子插件发布服务时，会记录上游绑定。上游被替换或撤销后，即使清理通知尚未送达，已保存的派生服务调用也会抛出 `PermissionError`。上游恢复后请从当前上下文重新获取调用入口。已开始执行的外部操作仍需插件自行处理取消。

## 一次提交的可见范围

在一次 `ctx.plugin(...)` 的入口里可以直接发布多项服务，也可以挂载有独立名字的子插件。引擎先核对整批直接发布的服务名。任一名称冲突时，该批服务都不会交给消费者。已存在的监听器只在整批发布后收到依赖更新。

目录插件在同一次 `manager.start()` 或 `manager.reload_changed(names)` 中换代时也遵守这一约定。例如，一个消费者把两个服务都列为可选依赖，两项服务一起更新时，它只会对完整的新组合重新初始化一次。移除其中一项时，它会收到剩下的那一项。服务替换前保存的调用不能访问新实例。

这个保证覆盖直接发布到同一注册表的服务。由 `inject` 回调进一步派生的服务要等上游就绪后再启动。跨多次调用、异步任务和插件自行执行的外部操作没有跨批事务保证。

### 按目录事件合并更新

独立引擎宿主有文件监听时，可在首次 `start()` 后调用 `manager.reload_changed(["source", "consumer", "source"])`。同一目录只读一次，返回值是内容变化的插件名元组，依赖引起的间接启停不计入。无变化返回空元组。仅源码变化时复用依赖顺序，安装、删除和清单变化会重新检查依赖。整批试载失败时保留旧服务，修好后重送整批目录名或调用 `start()` 重新核对。显式 `reload(name)` 仍强制试载。宿主应串行提交批次，并发或递归提交会立即抛出 `RuntimeError`，避免旧批次覆盖新状态。

当 `start()` 或 `reload_changed()` 发现单个活跃插件仅修改了清单中的 `config`，且无需同时装卸其他服务时，可以由插件原地处理。例如，以下服务只在显示值改变时更新内存中的值，现有消费者保留同一个调用入口。

```python
def apply(ctx, config):
    state = {"value": config["value"]}

    def update(new):
        state["value"] = new["value"]

    ctx.accept(update, keys="value")
    ctx.provide("read", lambda: state["value"])
```

未覆盖的字段、回调返回 `False`、源码或权限变化均走候选试载。回调收到完整新配置，应先验证再修改状态。引擎无法撤回回调已产生的外部副作用。桌面宿主仍由 `extension_host` 负责文件监听和设置管理。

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
