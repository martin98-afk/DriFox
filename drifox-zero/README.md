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

## 用 Zero 开发一个产品

安装后可使用 `zero` 或 `python -m drifox_zero`。不需要应用仓库、Qt 或用户插件目录。以下命令从空目录创建 TypeScript 数据服务、Python 组合入口和网页前端插件。先确认本机 Node.js 24+、PATH 和待执行的代码可信。

```bash
zero init stats --template typescript-data
zero add report --use stats:summarize
zero add panel --template frontend --use report:run
zero inspect panel --with-deps --json
zero check panel --with-deps --strict
zero run panel --with-deps --use-path --args '[[1,2,3]]' --json
zero types panel --with-deps --lang typescript > services.d.ts
```

一次调用应返回 `{"ok":true,"result":{"count":3,"sum":6,"min":1,"max":3}}`。每个插件都可以独立检查和替换。将下面的 JSON 保存为 `cases.json`。

```json
[{"operation":"request","args":[[1,2,3]],"expect":{"count":3,"sum":6,"min":1,"max":3}}]
```

```bash
zero test panel --with-deps --use-path --cases cases.json --json
zero dev panel request --with-deps --use-path --args '[[1,2,3]]' --json
```

`test` 会真实加载、核对注入、重载前置插件和入口、验证用例、关闭服务并检查残留。用例按顺序执行在同一实例上，失败报告给出操作和从 1 开始的编号。测试文件限 4 MiB。`dev` 使用同一个服务项目监视源码变化，按 Ctrl+C 退出。只在显式写出操作名时重放，勿重放有破坏性或外部副作用的请求。必需插件集合变化时请核对并重启。

### 给 AI 开发助手的约定

1. 先选择产品入口，再按可替换的职责划分服务。普通业务用 `zero init NAME --lang python|javascript|typescript|swift --action OP`。更多模板见 `zero init --help`。命令只新建目录，成功后会指出该编辑的文件。
2. 重复 `--use NAME:OP` 会生成 Python 顺序调用代码，首项接收全部参数，之后每项接收上一步的单个返回值。并行、分支、状态或多参数映射可直接编辑组合插件的 `services/__init__.py`。保留精确授权、声明依赖和 `inject`，同时更新清单中的签名与示例。跨插件通过服务调用，避免直接导入。
3. 用 `inspect DIR --with-deps --json` 获取所选服务的依赖和声明。用 `check DIR --strict` 先检查清单、能力和 Python 语法。两者不执行插件。JS、TS、Swift 实现的可运行性要用 `test` 和实际用例验证，类型检查仍由各语言工具完成。
4. 将正常输入、边界输入和已修复的问题保存为回归用例。调用 `run DIR OP --args '[]' --json` 读取结果。只有一个精确导出时可省略 OP。`run --jsonl` 从标准输入逐行读取位置参数数组，保留实例和行号，一行最多 4 MiB。首个失败会结束进程。应用层可自行约定可恢复错误的返回结构。
5. 读取退出码与 `ok`。先修复清单或授权，再看加载、调用、输出阶段。声明、实际发布、业务结果、真实宿主交互是四项不同的验证。试载不隔离操作系统权限，插件自身的 stderr 可能含业务信息。

默认不运行同级目录里的其他插件。仅在可信项目使用 `--with-deps`，或通过 `--with-plugin DIR` 按顺序选择。没有默认的 PATH 查找授权。`--use-path` 只在本次执行中解析 Node.js 和 Swift。指定绝对路径可用 `--runtime` 或 `--runtime-for stats=/absolute/path/to/node`。解释器绑定到插件和运行时标识，不能指向插件自身。

### 前端也由插件提供

`--template frontend` 生成 `frontend/`、清单及 `request` 服务。可不绑定服务，或用单个 `--use` 绑定业务入口。`drifox_zero.frontend.mount` 在插件作用域里发布它。宿主负责创建窗口、原生权限、页面隔离和资源协议。引擎不导入 Electron 或任何图形库。

| request 的位置参数 | 结果 |
| --- | --- |
| `[]` 或 `["@view"]` | 入口 HTML 和声明资源的内容摘要 |
| `["@asset","style.css"]` | 声明文件的 MIME 与 Base64，适合映射到宿主的受限资源协议 |
| `["@call", ...args]` | 向绑定的业务入口传参，省略 args 可调用无参服务 |
| 其他参数 | 原样转发到同一精确服务，页面不能指定任意服务 ID |

资源清单只允许 `frontend/` 下的单层普通文件名，拒绝链接、重复文件名和未声明资源。每个文件最多 2 MiB，合计最多 8 MiB，最多 128 项，视频等大文件应走宿主媒体通道。每次装载保存快照，资源改变参与版本计算。无法读取新资源时旧服务仍然可用。宿主可先验证新的页面和脚本再切换，关闭旧作用域会撤销服务句柄。

开发工具也可以直接导入 `drifox_zero.dev` 的 `create_service`、`check_plugin`、`check_project`、`inspect_project`、`service_index`、`generate_types` 和 `smoke_test`。API 复用同一套模板和校验规则。

## 从一个入口运行多语言项目

[Pulse 请求回放台](examples/pulse/README.md) 提供可运行的四插件示例。TypeScript 清洗请求，Swift 计算分位数，两个 Python 服务负责判定异常和组合数据。运行示例需要本机 Node 和 Swift。独立引擎本身仍只需要 Python 标准库。

```bash
python drifox-zero/examples/pulse/replay.py --node "$(command -v node)" --swift "$(command -v swift)" --out pulse.html
```

用 `ServiceProject` 选择一个可信的目标目录，直接调用目标插件的操作。以下代码在已有的 asyncio 循环中运行。

```python
from drifox_zero import ServiceProject

async def analyze(rows, node, swift):
    runtimes = {("pulse-ingest", "node"): node, ("pulse-stats", "swift"): swift}
    async with ServiceProject("drifox-zero/examples/pulse/pulse-report", runtimes=runtimes) as project:
        return await project.call("analyze", rows)
```

- `drifox_zero.project.service_dependencies(path)` 仅读取清单并按依赖顺序给出必需的同级服务目录。只跟随 `dependencies.plugins` 中的必需项。可选插件、无关邻居和依赖目录链接不会被自动加载。版本不符、环和必需项缺失会在执行入口前报告。
- `ServiceProject` 用异步目录管理器试载。每次 `await project.call("操作名", ...)` 使用当前代的操作。同步函数直接在调用线程执行。保存后调用 `await project.reload()`，返回变化的插件名元组。改变必需插件集合时核对后重新创建项目。退出上下文会等待资源清理。
- `ServiceProject` 和 `PluginManager` 都接受 `runtimes`。键是插件名与清单运行时标识组成的元组，值是插件目录之外的可信可执行文件绝对路径。传入时按实例复制并绑定到该根目录，空字典拒绝所有外部运行时。省略时继续按 `DRIFOX_SERVICE_RUNTIMES` 逐目录检查。运行时授权不隔离插件对操作系统的访问。
- DriFox 应用另有 [宿主开发命令](../docs/plugins/managed-extensions.md#不安装插件也能验证)。独立包不包含应用的 CLI、Qt 或示例目录。

### 高频调用

在 Python 插件激活时用 `fn = ctx["source:read"]` 保存本次注入的操作。独立宿主用 `fn = project.bind("read")`。同步服务可以直接 `fn(value)`，异步服务用 `await fn(value)`。绑定只省去反复查名，仍检查调用方、权限、服务代际和依赖。旧句柄在服务被替换或释放后失效。重载后重新绑定，或者始终用 `await project.call("read", value)` 跟随当前代。

安装本地包后，运行 `python examples/bench_calls.py` 比较相同函数直接执行、持有句柄和按名称查找三条路径。每种输入预热后，交替测量 7 组各 20,000 次，输出每组平均耗时的中位数，单位为微秒。极短函数的权限检查可能超过计算本身。可在业务允许时用一次调用处理一组数据。

### 可撤销的直接绑定

Python 插件可用同一接口发布同步计算函数、通过 ctypes 取得的原生函数，以及内嵌 JavaScript 等运行时提供的可调用对象。引擎只依赖标准库。外部运行时和动态库由宿主或可信插件选择、加载和管理。固定参数、无需获知调用者身份且不会返回协程的同步服务适合 `direct`。

```python
from drifox_zero import Context, direct

ctx = Context(name="prices")

def empty():
    pass

def total(price, count):
    return price * count

stop = ctx.provide("total", direct(total))
ctx.provide("ping", empty)
calculate = ctx["prices:total"]
assert calculate(50, 3) == 150
stop()
# 此后 calculate(50, 3) 抛出 PermissionError
ctx.dispose()
```

普通的无参 Python 函数如果没有使用外部名字、闭包、嵌套代码或附加元数据，Zero 会自动为它选择直接绑定。带业务参数的服务由发布者显式声明。Python 函数保留固定形参和关键字调用，带默认值、可变参数、仅限关键字参数、异步函数和需要 `current_service_caller()` 的服务继续使用普通 `provide`。通过 `direct` 声明的函数在快速路径上不切换调用方上下文。不要用它进行基于调用方身份的授权，或返回需要延后复核的协程。

以下示例需要宿主额外安装 `quickjs-ng`。函数在创建它的线程上同步执行。

```python
import quickjs
from drifox_zero import Context, direct

ctx = Context(name="math")
runtime = quickjs.Context()
multiply = runtime.eval("(a, b) => a * b")
ctx.provide("multiply", direct(multiply, arity=2))
assert ctx["math:multiply"](6, 7) == 42
ctx.dispose()
```

其他运行时提供的可调用对象需要声明 0 到 64 个位置参数。原生库先按实际 ABI 配置参数和返回类型，再调用 `direct(library.total, arity=2)`。同进程代码共享宿主权限、线程和对象，适合可信模块。独立 Node、Swift 等 stdio 插件继续使用原有通信和进程管理流程，普通运行时授权不会自动变成进程内执行授权。

绑定时核对权限、发布代际和传递依赖，调用时通过可撤销的函数引用执行原始实现。没有缓存业务结果。权限收窄、上游变化或作用域关闭时，已发出的引用切回普通校验路径，不能指向下一代。试载、运行时会话路由、绑定时存在回合快照或禁用了 GIL 时保留逐次检查。长循环应在本轮激活时取一次句柄，按名称查找、启动、跨进程往返及异步等待的时间单独计算。

```bash
python examples/bench_direct.py --check
python examples/bench_direct.py --native --javascript --stdio --check
```

第二条命令需要 Unix 系统 C 编译器、`quickjs-ng` 和 Node。每项交替测量原始函数与通过 `ctx.inject` 获得的句柄，默认 31 组，每组 10 万次。中位数和 P95 均按各组平均耗时计算。`--check` 检查两项耗时比是否都不超过 2。单独输出未声明直接绑定的上下文服务和独立 Node 进程的往返耗时，这两项不计入同进程门槛。`--ordinary` 可以在没有 `direct` 接口的旧版本上复测同一套输入。

### 在 Node 宿主执行已授权的纯函数

此模式适用于可信、同步、无状态、耗时短的单文件函数。只能接收一个普通 JSON 值，不修改输入，不依赖进程环境、模块状态、文件或宿主 API。宿主和调用方共享引用，省去序列化和进程往返。模块会在宿主权限下运行，纯函数约定由开发者审核，**没有沙箱、独立超时或自动复制**。涉及鉴权、转换、日志、状态或其他副作用的中间步骤不得声明透明转发。需要这些语义的服务继续经 stdio 调用。

1. 叶子插件照常声明 `service_process.stdio.runtime` 为 `node` 并发布操作。在清单顶层增加 `"node_local": {"double": "actions.mjs"}`。在 `services/actions.mjs` 中导出 `export function double(n) { return 2 * n }`。可用 Node 支持直接擦除类型的 `.mts`，上限 2 MiB。模块通过 data URL 加载，不使用相对导入。
2. Python 入口须实际注入该服务。对于以下实现，授权操作是 `compute`。中间服务仅透传操作时使用 `@forward_local("service.client:run")`。引擎的 `frontend.mount` 已为绑定的业务入口声明转发，`@` 开头的宿主请求始终经原入口处理。

```python
from drifox_zero.node import local_action

inject = ["service.math:double"]

def apply(ctx):
    double = ctx[inject[0]]

    @local_action("compute", inject[0])
    async def run(op, payload):
        if op != "compute":
            raise ValueError(op)
        return await double(payload)

    ctx.provide("run", run)
```

3. 使用 `zero run plugins/client --with-deps --runtime-for math=/absolute/path/to/node --jsonl --node-bindings` 启动专用子进程。用安装该包的 Python 执行 `from drifox_zero.node import BRIDGE` 取得随 wheel 分发的适配器路径。宿主自行保存审核后的完整链、文件名和 SHA-256。不要用启动时读取的文件自动给自身授权。

```js
const { connect } = require(bridgePath)
const graph = connect(child, {
  root: pluginsDirectory,
  grants: {
    compute: {
      chain: ['service.client:run', 'service.math:double'],
      file: 'actions.mjs', sha256: reviewedHash,
    },
  },
})
try {
  const value = await graph.call('compute', 21)
  console.log(value, graph.localRoutes())
} finally {
  graph.end()
}
```

默认直接返回函数结果，执行失败时拒绝 Promise。如果分派器约定返回 `{success: true, value}` 或 `{success: false, error: 'ServiceError'}`，装饰器与授权须分别声明 `outcome=True`、`outcome: true`。本地执行失败不会重试。

每个会话只绑定启动时的一代。引擎核对已发布的依赖和通过试载的代码快照，宿主另行核对审核摘要与实际加载字节。首条请求、尚有排队请求、未授权或版本不一致时沿用 JSONL。普通 `--jsonl` 不发送控制帧。会话关闭、进程退出或收到撤销通知时清空本地表。宿主主动撤权先调用 `graph.revoke()`，之后的请求仍通过原服务。更换插件或权限时建立新会话，关闭旧会话。需要逐次跨进程复核的服务请保留默认路径。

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

### 高频读取和批量操作

在声明注入的插件里，可在每次激活时取出服务，再在本次激活期间多次使用。服务换代时由注入回调重新绑定。独立上下文会复用最近一次按名称查询的单项服务视图，授权或注册表发生变化后重新解析。已经取出的操作仍逐次检查调用方、发布者和依赖。不要把它放进跨实例的全局缓存。

如果每条记录互相独立，提供方可以保留单条入口，并另外发布一个批量入口。目录插件必须在清单中为两个入口分别声明精确的服务 ID，调用方也要声明它实际使用的入口。

```python
def tokenizer(ctx):
    def split(text):
        return text.casefold().split()

    ctx.provide("split", split)
    ctx.provide("split_many", lambda rows: [split(row) for row in rows])
```

一次批量调用在进入服务时校验授权。业务需要中途停止、按条检查权限或逐条触发外部副作用时，应保留逐条调用或拆成有界小批次。已开始执行的用户代码不会被强制中断。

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

### 用 Python 上下文管理器管理资源

可以用标准库的上下文管理器为每代插件申请独立资源。下面的临时目录在插件工作期间一直存在，替换、卸载或试载失败时由引擎删除。

```python
from tempfile import TemporaryDirectory


def apply(ctx):
    directory = ctx.enter_context(TemporaryDirectory(prefix="preview-"))
    ctx.provide("directory", lambda: directory)
```

异步插件可以混用 `ctx.enter_context(...)` 和 `await ctx.enter_async_context(...)`，分别接收支持 `with` 和 `async with` 的对象。引擎按登记的逆序释放，同步入口只支持前者。资源在调用时立即取得，清理相当于正常退出上下文，不会把试载异常传给 `__exit__`。数据库事务等需要依据异常判断提交或回滚的代码应保留在自己的 `with` 语句内。

使用能力池的插件可调用 `pool.enter_context(...)` 让资源随插件或分支退出。资源只依赖某一次 `pool.inject(..., callback)` 绑定时，在回调内调用 `ready.enter_context(...)`，依赖撤回或重绑会释放该次占用。旧的 `on_dispose` 入口继续可用。

### 试载失败时补偿外部操作

优先用 `ctx.effect` 推迟外部写入。必须在试载中申请临时资源时，可以调用 `ctx.on_rollback(callback)`，只在本次候选失败或提交前被取消时撤销。提交成功后引擎释放回调引用，正常卸载不会触发这些回调。需要每次卸载都执行的动作仍用 `ctx.on_dispose` 或 `ctx.on_dispose_async`。

```python
async def apply(ctx):
    draft = await ctx["store:create_draft"]()
    ctx.on_rollback(draft.discard)
    await draft.validate()
    ctx.provide("read", draft.read)
```

示例假定清单允许创建草稿和发布自己的读取服务。撤销动作应操作本次创建的资源，并且能够重复执行。声明多个补偿动作时，在同一清理栈内按登记逆序执行。异步入口可传同步或异步函数，同步入口只接受同步函数。仅限直接挂载与目录服务的试载阶段，已提交的回调和原地更新处理器不适用。引擎不会自动推断外部数据库、文件和网络请求的逆操作，也不会为清理重新授予已撤销的能力。

## 一次提交的可见范围

在一次 `ctx.plugin(...)` 的入口里可以直接发布多项服务，也可以挂载有独立名字的子插件。引擎先核对整批直接发布的服务名。任一名称冲突时，该批服务都不会交给消费者。已存在的监听器只在整批发布后收到依赖更新。

目录插件在同一次 `manager.start()` 或 `manager.reload_changed(names)` 中换代时也遵守这一约定。例如，一个消费者把两个服务都列为可选依赖，两项服务一起更新时，它只会对完整的新组合重新初始化一次。移除其中一项时，它会收到剩下的那一项。服务替换前保存的调用不能访问新实例。

同一批目录候选中，已经具备必需依赖的顶层 `inject` 和 `Context.inject` 入口会在提交前试运行。入口可以调用同批候选服务。任一入口或健康检查失败时，旧服务和旧绑定继续工作，候选资源被释放。请把需要提交后才生效的操作放进 `ctx.effect`。

仍缺少必需项的回调、原始 `pool.inject` 订阅及本批以外的消费方在提交后按正常通知机制启动。这些回调后续失败不会撤销已提交的批次。跨批次、异步任务和插件自行执行的外部操作不具备事务保证。

### 按目录事件合并更新

独立引擎宿主有文件监听时，可在首次 `start()` 后调用 `manager.reload_changed(["source", "consumer", "source"])`。同一批里的重复目录名会合并，返回值是内容变化的插件名元组，依赖引起的间接启停不计入。无变化返回空元组。仅源码变化时复用依赖顺序，安装、删除和清单变化会重新检查依赖。整批试载失败时保留旧服务，修好后重送整批目录名或调用 `start()` 重新核对。显式 `reload(name)` 仍强制试载。宿主应串行提交批次，并发或递归提交会立即抛出 `RuntimeError`，避免旧批次覆盖新状态。

同步的 `reload(name)` 和单目标 `reload_changed(...)` 在小型单入口服务中使用一次事务内的源码快照。加载时使用发现阶段读到的字节，提交前重新读取清单和入口，检查是否新增 Python 模块。试载中任一项发生变化则放弃发布。多文件包继续走完整发现流程。清单和启用状态未变的活跃插件可复用依赖顺序，显式重载即使源码没变也会重新执行入口。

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

## 局部隔离和动态依赖

独立宿主用 `root.isolate("db")` 为一项服务建立独立的发布和订阅空间。其余服务和事件仍共享。相同根下的 `root.isolate("db", label="team")` 可以加入同一个空间。标签应当可哈希。跨插件请使用带发布者的名字，例如 `root.isolate("storage:db", label="team")`。不传参数的 `isolate()` 仍创建完全独立的注册表。

用 `fork.set_inject(["source:read"], optional=["log:write"])` 修改当前订阅。仅调整相同依赖的排列顺序时保留实例。必需服务缺失时进入 `waiting`，恢复后重新挂载。独立宿主可用 `root.snapshot()` 查看服务、订阅和直接挂载的异步插件，或用 `fork.snapshot()` 查看单个挂载的状态、缺失项及错误类型。诊断不调用服务或输出配置值。

## 异步插件

在调用者自己的 asyncio 循环中，用已提交的独立 Context 挂载。原有的同步挂载和目录插件无需创建事件循环。

```python
import asyncio
from drifox_zero import Context


async def counter(ctx, config):
    value = config["value"]

    async def update(new):
        nonlocal value
        value = new["value"]

    ctx.accept(update, keys="value")
    ctx.provide("read", lambda: value)
    ctx.task(ctx.signal.wait, cancel=False)


async def main():
    root = Context()
    try:
        fork = await root.plugin_async(counter, {"value": 1})
        read = root["counter:read"]
        await fork.update({"value": 2})
        assert read() == 2
        await fork.dispose()
        assert root.get("counter:read") is None
    finally:
        await root.adispose()


asyncio.run(main())
```

- 入口可以返回清理函数，也可以用 `ctx.on_dispose_async(cleanup)` 或 `release = await ctx.effect_async(setup)` 登记。后者要求 setup 返回清理函数。提前执行 `await release()` 只会释放一次。
- `ctx.task(work)` 接收协程或返回协程的无参函数。卸载时先设置 `ctx.signal`，再取消仍未结束的默认任务，等待它们和依赖方收尾，最后逆序清理异步资源。`cancel=False` 适用于自行响应信号的任务。忽略退出信号且拒绝取消的任务会阻塞卸载。
- 使用 `await fork.set_inject(...)`、`await fork.settle()`、`await fork.dispose()` 与 `await root.adispose()` 等待状态稳定。同步 `root.dispose()` 可发出关闭请求。需要等待收尾时，在创建挂载的循环退出前调用 `adispose()`。
- `validate=` 可以接收同步或异步函数。返回值是生效的配置，异常表示拒绝。并发更新时，较晚通过验证的配置优先，已被取代的请求会收到 `UpdateSupersededError`。较晚的无效更新不会挤掉仍在等待的有效请求。
- 直接异步挂载的 `ctx.accept` 支持异步处理器。未覆盖的字段或返回 `False` 会触发重启。首次挂载失败时向调用方抛错。已有实例重启时，候选版本先在独立作用域内初始化。发布前 `fork.status` 为 `updating`，旧配置、服务及退出信号保持原状。候选入口抛错、服务冲突、更新被取消时，旧版本继续运行。成功提交才切换配置和服务、撤销旧引用并等待旧实例退出。
- 试载期可能同时存在两个实例。独占端口、进程外写入和原地更新处理器已做的改动无法自动恢复。清理器应幂等，独占资源可由稳定的宿主服务持有。依赖本身消失时仍会撤销相应服务。

### 从目录加载异步插件

同一目录可以混用同步和异步服务。普通进程内插件的清单、能力名和服务目录不变。下面是 `sample/services/__init__.py` 的示例，清单需声明 `service.sample:read`。

```python
async def apply(ctx):
    ctx.provide("read", lambda: 42)
    ctx.task(ctx.signal.wait, cancel=False)

async def __drifox_health__():
    return True
```

已有事件循环的宿主用 `await main()`。独立进程可以直接运行以下示例。

```python
from drifox_zero import PluginManager, run

async def main():
    manager = PluginManager("plugins")
    try:
        root = await manager.start_async()
        assert root["sample:read"]() == 42
        changed = await manager.reload_changed_async(["sample"])
        assert changed == ()
        await manager.unload_async("sample")
        await manager.enable_async("sample")
        await manager.reload_async("sample")
    finally:
        await manager.aclose()

run(main())
```

- `start_async()` 扫描目录，`reload_changed_async(names)` 核对指定目录并返回实际变化的名字，`reload_async(name)` 强制重新加载。单个管理器绑定启动它的循环。同一个批次内会试载受影响的 `inject` 依赖链。并发或递归提交会抛出 `RuntimeError`。目录中存在已加载的异步插件时，请继续使用异步更新方法。
- 支持 `async def apply(ctx[, config])` 和 `async def register_services(pool)`。前者支持 `inject`、可选依赖、`ctx.task` 和异步清理。二者均可返回一个清理函数。普通函数经装饰后返回协程时，可在模块中显式标记 `__drifox_async__ = True`。可选的 `__drifox_health__` 可以同步或异步执行，须返回 `True`。
- 磁盘配置的异步入口按新实例试载。初始化、健康检查、候选依赖、源码和清单复核通过后一次发布。旧服务保持到切换时，新服务失败或取消时会清理候选实例。尚未满足的必需依赖允许插件等待。外部宿主补齐或撤销服务后，可用 `await manager.settle()` 等待重绑和清理。
- 目录扫描和多文件复核交给工作线程。模块导入、同步回调及最后的源码检查仍有同步开销。耗时的阻塞操作应由插件自行转移到合适的执行器。独立进程服务、Qt 界面和桌面监听器沿用各自的入口约定。
- 始终使用 `await manager.aclose()` 等待异步清理完成。清理器需要的资源应在初始化时取得。已撤权的上下文不能再申请新的宿主调用。提交后旧实例的清理出错会报告异常，已发布的新版本继续提供服务。

### 定向更新和安全检查

对单个目录的定向请求，若服务包中只有一个不超过 256 KiB 的 Python 入口，加载器会在工作线程读取一次清单与源码，用同一份源码做检查、编译和执行。快照只在当前请求内保留。提交前会重新从磁盘读取并逐字节比对，同时检查新增的 Python 文件。文件大小与修改时间相同也会复核。多文件、较大入口和独立进程组件沿用完整路径。

只改动已启用的插件源码时，复用最近一次提交的清单依赖顺序。反向索引按注入服务的归属查找所有直接与间接消费者，覆盖可选依赖和等待中的插件。入口改动了 `inject` 时，成功提交后重建索引。清单、能力或启停状态变化时仍要重新计算整个加载计划。

### 独立进程的默认循环

独立进程可用 `from drifox_zero import run` 和 `run(main())` 代替示例末尾的 `asyncio.run(main())`。它负责创建和关闭事件循环，支持显式传入 `loop_factory=` 及 `debug=`。直接使用标准库时也可以显式传入相同的工厂。

```python
from drifox_zero import standalone_loop

asyncio.run(main(), loop_factory=standalone_loop)
```

在 macOS 上，少量 I/O 使用标准库 `SelectSelector`。超过 32 个登记的描述符或遇到 `select` 不支持的描述符时，将现有登记一次性迁移到系统默认选择器。计数包含事件循环的内部唤醒管道。其他平台调用 `asyncio.new_event_loop()`。该选项不会更改全局策略。使用现有 Qt 或 asyncio 循环的宿主直接在原循环中调用 `await root.plugin_async(...)`。实际收益取决于事件循环和同时监听的 I/O。

### 已有 asyncio 循环的短时唤醒

macOS 的 CPython 原生 kqueue 循环在插件连续初始化、重启和清理时，可能花较长时间等待一次零超时轮询。Zero 在有就绪任务时短暂登记一个可写管道，将同一循环的多个请求合并。每次登记或续期最多持续 32 轮。仅有内部唤醒管道时，队列一空即退出。另有 I/O 时，连续空闲 16 轮也会退出。根上下文异步关闭时主动释放。该策略短时占用两个文件描述符，等待网络响应时可能增加进程 CPU 时间。

实现只读检查 CPython 的选择器和就绪队列，保留原有事件循环、任务工厂、网络连接和全局策略。自定义任务工厂、调试模式、其他平台、其他事件循环、无法分配描述符等情况继续按原方式调度。独立入口使用自适应选择器时无需另外启用该路径。

## 事件分发

`on` 和 `once` 支持 `prepend=True`。原有 `emit` 继续同步返回列表。单监听器只需一次加锁即可选定回调，执行回调时已释放注册表锁。`once` 在进入回调前撤下，多监听器场景中途撤下的回调仍跳过并在对应位置返回 `None`。需要等待异步监听器时，用 `await ctx.emit_async(event, ...)` 并发执行，按登记顺序返回结果。它会等待全部监听器结束，再以异常组报告失败。

`ctx.bail(...)` 与 `await ctx.bail_async(...)` 依次执行，遇到首个非 `None` 结果时停止，保留 `False` 和 `0`。`ctx.cascade("query", request, finish)` 把 `(request, proceed)` 交给各层，`proceed()` 最多调用一次。最后调用无参函数 `finish()`。异步链由调用方等待。

## 与 Cordis 的对应关系

| 需求 | Python 接口 | 生命周期 |
| --- | --- | --- |
| 挂载与释放 | `ctx.plugin(callback, config, name=...)` | 返回 `Fork`。`dispose()` 可重复调用，先清理子级 |
| 必需或可选依赖 | `inject=...`、`optional=...`、`ctx.inject(...)` | 必需项未就绪时等待，依赖替换后重新绑定。已经撤销的旧调用会被拒绝 |
| 服务 | `ctx.provide(key, callable)`、`ctx.get(key)` | 可调用的 `Service` 实例另有 `start()` 和 `stop()` |
| 事件与资源 | `ctx.on`、`ctx.once`、`ctx.emit`、`ctx.effect`、`ctx.on_dispose` | 监听和清理函数随作用域释放，按逆序收回资源 |
| 配置 | `fork.update(config)`、`ctx.accept(callback)` | 接受变更时保留实例，返回 `False` 时重新挂载 |
| 隔离 | `ctx.isolate()`、`ctx.isolate(key, label)` | 整体隔离或仅隔离指定服务 |
| 异步生命周期 | `root.plugin_async`、`ctx.task`、`ctx.effect_async`、`root.adispose` | 在调用方的事件循环内完成挂载、取消和清理 |

同步入口 `apply` 可返回一个清理函数。引擎不会自动回滚插件自行写入的文件、网络请求或自行启动的线程。能力声明负责约束可见接口，运行不可信 Python 代码仍需进程级隔离。Python 接口不直接加载 Cordis 的 JavaScript 模块。

## 随包源码更新与存量对象

普通方法更新不需要注册迁移钩子。需要保留运行状态时，可为类声明整数 `LIVE_SCHEMA`，用 `drifox_zero.live.LiveObject` 持有实例。共享写入用 `shared=True` 及 `invoke`。同一类型更新时，受管对象先补齐构造器中新加、无条件且唯一赋值的字面量字段；复杂资源可由 `migrate_live(self, *, changes, undo)` 负责。用 `undo.callback` 注册回滚，`undo.after_commit` 只做提交后清理。可选的 `validate_live(self)` 与迁移钩子都须同步返回 `True`。变更方法直接读取的新字段仍缺失时，事务拒绝发布。检查不扫描未登记的实例，也不推断条件初始化、动态属性或外部副作用。

显式变更 `LIVE_SCHEMA` 走 `dump_live()` / `restore_live(version, data)` 的整类交接。宿主也可通过 `system_services.refresh` 获取 `(changes, undo)`，用 `change.previous_type` 定位自己管理的旧实例。若需让新描述符触发自动换类，用 `live_type_bases` 和 `live_descriptors` 分别登记已加载的直接基类和描述符类型，格式为 `模块:类型`。只给受信类型声明此权限。服务提供者可用 `live_service_descriptors` 登记 `服务名.成员名`，用于原类已存在同类型描述符的无参声明。

随包清单的 `system_services.live_enum_owners` 可登记已加载的原生枚举外层类型，格式为 `模块:类型`。仅从该类型字典核对嵌套类型与成员。`live_cache_decorators` 可登记同插件内受信的同步缓存工厂，格式为 `模块:函数`，接受整型关键字参数 `maxsize` 和 `max_bytes`。工厂应返回保留 `__wrapped__`、提供 `cache_clear()` 的包装函数。工厂在更新时会执行，只登记无外部副作用的实现。标准库 `lru_cache(maxsize=...)` 无需登记。新缓存装饰器仅适用于模块级普通函数，上限分别为 65,536 条和 64 MiB。已有私有函数加上缓存后，原来的直接引用仍调用原位更新过的函数，重新查询模块属性可使用新缓存。

`drifox_zero.loaders.live_source.reload_status(name)` 在提交成功后给出 `methods_replaced`、`fields_migrated`、`instances_checked`、`instances_rebuilt` 和 `signals_connected`。计数只包含引擎和适配器明确记录的操作，不包含自定义代码内部的动作。`validation=not_applicable` 表示没有实例检查或重建。失败查看 `stage`、`reason`、`file` 和 `symbol`。

## 验证

```bash
cd drifox-zero
python3.14 -I -S -B -c 'import sys, unittest; sys.path.insert(0, "."); unittest.main(module=None, argv=["", "discover", "-s", "tests"])'
```

测试只依赖本目录和标准库。部署方如需额外的组件类型、入口、能力和 SDK，须在首次发现前调用 `configure(root, mode=...)`。模式名由分发方定义。若插件声明了 `system_services.modes`，则只在匹配的模式下加载。用 `system_services.implements` 将角色映射到插件发布的服务，用 `system_services.uses` 声明需要的角色。调用方通过 `drifox_zero.application.optional(role)` 获取可选依赖，同一模式下同一角色只能有一个提供者。部署清单与热更新实例见[应用接入文档](../docs/plugins/drifox-zero.md)。
