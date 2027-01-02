# 插件能力池（Capability Pool）

引擎由 `drifox-zero` 提供。对话、窗口、工具、存储和 IM 都由插件发布服务。完整接入示例见 [drifox-zero](drifox-zero.md)。

## 0. 调用约定

在 `plugin.json` 声明需要的操作，在回调中从 `ctx["capabilities"]` 取用。普通服务插件可以直接使用 `apply(ctx)` 的 `ctx.get(...)`。未获得的服务不应通过访问实现模块或窗口内部字段补齐。

能力池负责授权、审计和生命周期管理。进程内插件有 Python 代码执行权限，运行不可信代码需要独立的进程隔离。

### 注册与执行权限

领域管理插件公开注册入口。随包实现通过 `register_system(pool)` 提交契约，组件插件通过 `register(pool)` 提交实例。注册权限只在当前加载事务内有效，不包含工具执行权。领域与能力的对应关系见[后端分层](backend-layers.md)。

自动化插件使用 `engine.stack` 绑定会话和运行时，无需自行注入工具执行器。旧的 `tool.execute` 能力已删除。需要向模型开放一个操作时，通过 `tool.provider.register` 提交 schema、实现和危险级别，由本轮运行时决定是否调用。

### 开发时查能力

`drifox_zero.sdk.capability_help("session.command")` 和制作工具的 `describe` 从同一份公开清单查找操作。已取得能力池时还能看到当前插件的授权状态。

```python
matches = pool.search("当前桌面对话", limit=3)
entry = pool.describe("session.command")
sample = pool.example("session.command", "send")
```

查询不创建能力实例，不会授权或执行示例。搜索按当前入口筛选。可用性以具体池的 `status` 为准。动态服务没有公开文档时，`describe` 仍返回 ID 和状态，缺少示例时 `example` 返回空字符串。

## 1. 插件依赖的三条边界

| 类型 | 走哪 | 例子 |
|---|---|---|
| **能力型**（要宿主运行时状态、有副作用） | `ctx["capabilities"]` | `session.write`、`platform.send`、`stream.subscribe` |
| **静态型**（无宿主依赖，import 期就要用） | `drifox_zero.sdk` | `Colors`、`ToolResult`、`ElidedLabel`、`GitWorktreeDetector` |
| **注册型**（加载期登记扩展点） | UI 插件从入口获取 `registry["ui.slots"]` | 消息渲染、浮动卡、独立窗口、工作台 |

判定：需要窗口 / 会话 / 配置实例才成立的 → 能力型；不需要 → 静态型；是"告诉宿主我有这个东西" → 注册型（有对应能力时优先走能力池：授权与被裁剪、卸载清理都走同一套）。

`tools/plugin_import_guard.py --strict` 检查跨插件实现导入和引擎外部依赖。新旧插件按同一规则检查。

---

## 2. 在 plugin.json 声明

```json
{
  "api_version": 2,
  "capabilities": ["session.read", "input.read", "ui.notify"]
}
```

### 支持通配

- `"tool.*"` 包含 `tool` 组的全部宿主能力。
- `"*"` 包含宿主静态目录中的全部能力，请谨慎使用。
- [跨插件服务](#plugin-services)要求精确 ID。任何通配符都不会授予服务。

### 裁剪规则

| manifest 状态 | 行为 |
|---|---|
| `capabilities` 是数组 | 按清单和通配符裁剪 |
| `capabilities` 存在但不是数组，含 `null` | 记录警告，按空清单处理 |
| `"capabilities": []` | 只剩 `state.kv` 与 `plugin.log` |
| 无该字段，`api_version <= 1`（含缺省） | 放行当前入口的宿主能力，排除跨插件服务并记录警告 |
| 无该字段，`api_version >= 2` | 等同 `[]` |

新插件使用 `"api_version": 2` 并显式声明能力。旧版全量兼容仅适用于省略清单的旧插件。插件索引就绪后，未知、已停用或被门禁拦截的插件按空清单处理。宿主查询异常时优先沿用上次有效结果，没有缓存时按空清单处理。

> **⚠️ 升 `api_version` 前先确认宿主门槛**：`drifox-zero/drifox_zero/version_gate.py` 的
> `HOST_PLUGIN_API_VERSION` 是硬闸，插件声明值高于它会被 `VersionGate` 拒载
> （load_blocked，**该插件的任何组件都不加载**：工具 / UI / hooks 全无），
> 日志只有一行 `[VersionGate] 插件 'x' 插件 api_version=2 高于宿主支持的 1，拒载`。
> 当前宿主值为 **2**（capabilities 契约自它起生效）。
> 回归守卫：`tests/core/test_api_version_contract.py::test_shipped_plugins_declare_supported_api_version`
> 会扫仓库内全部 manifest，声明值高于宿主的直接测试失败。

### 市场安装前的能力审查

安装与安装失败后的重试使用当前市场条目。确认只对本次审查的来源、版本、下载信息和清单有效，切换来源后迟到的审查结果会被丢弃。市场条目自报的 `type=system` 也要经过审查。市场索引顶层的 `capabilities: null` 表示原清单省略字段，真实插件清单显式写 `null` 按空清单处理。

主插件下载到临时目录后、切换安装目录前，安装器复核插件名和实际能力。有限授权不能扩大、追加未审查的未知项或变成旧版兼容模式。旧版兼容或无法取得清单时的确认仍可能涵盖当前入口全部宿主能力，跨插件服务需显式声明。市场会分别复核前置插件和更新。受管安装保存本地授权记录，定向热重载与重新发现会再次核对。授权记录不能隔离同进程代码。详见[更新时会发生什么](managed-extensions.md#更新时会发生什么)。

### 能力名与旧服务键

清单请写完整 ID，例如 `lsp.query`。旧扁平名 `lsp` 不会自动展开。旧服务接口按注册时绑定的能力 ID 查验权限，不能用另一个已授权 ID 读取同一缓存键。通过 SDK 指定插件名时，宿主还会核对识别到的调用来源。

---

## 3. 插件代码怎么写

```python
def register_ui(registry):
    registry["ui.slots"]("register", slot="toolbar:input", entry_id="my-btn", icon_path="icons/a.svg", on_click=_on_click)


def _on_click(ctx):
    caps = ctx["capabilities"]

    # dict 风格取值（首次访问才执行 provider）
    session = caps["session.read"]()
    print(session["session_id"])

    # 判断是否放行
    if "platform.send" in caps:
        caps["platform.send"]("feishu", chat_id, "任务完成")

    # 审核用：已放行的全部能力
    print(caps.names())

    # 按组取
    models = caps.group("model")
```

### 同时申请能力并登记清理动作

`ScopedCapabilityPoolView` 在原有 `CapabilityPoolView` 上增加 `status`、`require` 和 `on_dispose`。下面的回调需要声明 `session.read` 和 `session.lifecycle`。

```python
def watch_session(ctx, on_session_event):
    caps = ctx["capabilities"]
    ready = caps.require("session.read", "session.lifecycle")
    snapshot = ready["session.read"]()
    handle = ready["session.lifecycle"]()["subscribe"](on_session_event)
    stop = caps.on_dispose(handle["close"])
    return snapshot, stop
```

`require` 先检查所有 ID，再按需构造实现。缺任一权限时抛出 `CapabilityDenied`，不会先执行前面几个实现的构造函数。构造函数自身抛错时，已发生的外部副作用仍由插件处理。

`on_dispose` 接受同步无参回调。可在页面关闭时主动调用返回的 `stop()`，重复调用安全。宿主在释放该插件的对应能力池时，按登记的逆序执行尚未释放的回调。单个回调报错会记录日志，其余回调继续执行。回调应快速返回，避免在 UI 线程等待网络或进程。UI 和工具分别管理资源，重载 UI 不会关闭工具池。

`caps.on_dispose` 的清理动作跟随插件加载实例，`ready.on_dispose` 的清理动作只跟随本轮依赖。提前调用返回的停止函数会立即执行清理，后续卸载不会重复调用。异步清理函数在登记时会被拒绝，普通函数误返回的协程会被关闭并报告错误。清理抛出异常或 `SystemExit` 时，卸载仍会继续执行其余动作。

通过能力池订阅 `ui.events`、`conversation.activity`、`question.control` 或 `window.events` 时，宿主按每次登记的连接清理。不同插件传入同一回调时，停用一个插件不会摘除另一个插件的连接。已排入主线程的会话活动通知在交付前会复核订阅和权限。插件直接发起的独立任务和连接仍需自行登记清理。

### 按依赖启动和停止功能

`InjectableCapabilityPoolView` 在上述接口上增加 `inject(required, setup, *, optional=())`。适合需要保持订阅的功能。下面的 UI 示例要求在插件清单中声明 `session.read` 和 `session.lifecycle`。

```python
def bind_session(ctx, render_snapshot, on_event):
    def start(ready):
        render_snapshot(ready["session.read"]())
        subscription = ready["session.lifecycle"]()["subscribe"](on_event)
        return subscription["close"]

    return ctx["capabilities"].inject(["session.read", "session.lifecycle"], start)
```

- 两个提供者均可用才调用 `start`。任一提供者下线时先清理，依赖重新齐备后再启动。更换无关能力、另一个入口的同名能力或旧服务别名不会触发重建。
- 必需项未授权、能力名无效或入口不支持时抛出 `CapabilityDenied`。等待只适用于已授权且尚无实现的能力。撤权、卸载或调用返回的停止函数后，本次登记永久结束。重新授权需要新池和新登记。
- 在 UI 主线程登记。后台连续更换提供者时，主线程合并处理，以执行时的有效绑定为准。初始化函数返回同步清理函数或 `None`。每拿到一项资源即可调用 `ready.on_dispose(close)`。本轮初始化抛错、依赖重新绑定或插件卸载时，已登记的清理函数按逆序执行。未登记的资源仍由插件自行清理。
- `optional` 可列出增强功能使用的能力。未授权的可选项会被忽略，已声明的可选项上线或下线会重新绑定。用 `ready.get(id)` 读取。返回的句柄可直接调用以停止功能，`handle.snapshot()` 查看状态，`handle.retry()` 仅重试失败的绑定。直接登记时同步抛出的异常仍由调用方处理。
- 在 UI 加载或工具定向试载期间，宿主延后执行依赖初始化。UI 注册完成并退出加载锁，或新工具表发布且旧资源释放后，仍然有效的登记才会启动。直接写在模块顶层或注册函数内的插件代码仍会立即执行。
- 只需要一次性取值时用 `require`。只需要随卸载释放资源时用 `on_dispose`。一次取多个值时，如果后一个提供者替换了前一个，宿主会拒绝返回这组值。

### 可选依赖与跨插件服务

插件可在自己的命名空间发布可调用操作。双端清单、组合服务、依赖诊断和局部重试见[跨插件服务指南](#plugin-services)。

若会话事件只用于实时刷新，可以先展示快照，再等事件能力上线。

```python
def bind_preview(ctx, render_snapshot, on_event):
    def start(ready):
        render_snapshot(ready["session.read"]())
        if "session.lifecycle" in ready:
            subscription = ready["session.lifecycle"]()["subscribe"](on_event)
            ready.on_dispose(subscription["close"])

    return ctx["capabilities"].inject("session.read", start, optional=("session.lifecycle",))
```

- 必需项全部就绪后启动。可选项未声明、被子视图裁剪或当前缺少实现时，快照省略该键。未知 ID 和错误入口仍会报错。只声明可选项时允许 `required=()`，此时首次启动可能收到空字典。
- 已获授权的可选项上线、替换或下线会触发清理，再按新的可用集合启动。判断依据是能力 ID 和实现身份，返回值为 `None` 的实现也算已注册。可选项和必需项重复时以必需项为准。
- 返回的句柄可直接调用以停止本功能。`handle.snapshot()` 可查看等待中的必需项与失败类型。延迟初始化失败时可用 `handle.retry()` 重试。同步首次初始化抛错时，调用方会直接收到异常。
- 工具入口请求 UI 能力，或 UI 入口请求工具能力时，目标入口决定可见的实现，发起调用的加载实例决定池和资源的寿命。UI 相关的依赖仍要在主线程登记。

内置示例见 [子代理档案选项](../../plugins/system-subagent/ui/profile_choices.py) 和 [助手中心](../../plugins/assistant_hub/ui/subagent_page.py)。双方在清单中精确声明 `service.system-subagent:profile_choices`。子代理用自己的 `plugin.config.read` 读取档案，通过 `ready.provide` 共享只返回 ID 和显示名的函数。助手中心打开编辑器时用 `caps_for` 取当前服务。服务缺席时保留内置档位及已保存的自定义 ID，不必向助手中心开放子代理的配置。

<a id="plugin-services"></a>

### 后台会话与 IM 平台

UI 插件显式声明高风险能力 `session.background` 后，在主线程调用 `pool["session.background"](route, session_id="", title="", project="默认项目", agent="build", model=None)`。留空 ID 会新建宿主会话，传入 ID 则核对插件名和路由后恢复。返回的字典提供 `info`、`configure`、`send`、`answer`、`final_text` 和 `stop`。`send(text, callback)` 只回调本次请求，返回的清理函数可单独取消该请求。`stop()` 会停止当前会话及其排队消息。模型配置由宿主解析，选择项只保存配置 ID、供应商名与模型名。

使用 `pool["session.background"](route, inspect_ids=[...])` 批量核对历史 ID，按 ID 返回属于当前插件和路由的 `title` 与 `project`。此模式不能同时指定会话或查询默认值。已归档、归档中、不可用及其他归属的项目会被忽略。已打开会话的 `final_text(fingerprint="")` 从宿主历史读取最近一条完整助手文本，传入 UTF-8 原文的 SHA-256 十六进制摘要可指定匹配内容。无法匹配时返回空字符串。查询不会发起新一轮生成。

显示新会话的默认模型时可调用 `pool["session.background"](route, defaults_only=True)`。此时不能指定会话 ID，返回值仅含 `config_id` 和 `model_name`，不新建会话或写入历史。

平台插件只需注入 `service.system-im:register_platform` 即可交付适配器。平台本身无需申请后台会话权限。跨插件服务见[平台接入示例](gateway-platforms.md)和[IM 服务列表](../../plugins/system-im/README.md)。

### 复用 GitHub 登录和独立设备授权

`service.integrations:github_review` 是外部集成插件提供的桌面 UI 服务。消费插件必须在清单中精确声明并获得授权。它可以使用当前 GitHub 账号查看私有代码、提交审查、应用修改建议和合并 PR。接入方应在写入前显示账号和目标并让用户明确操作。

```python
key = "service.integrations:github_review"
review = pool[key] if key in pool else None
identity = review() if review else None
if identity:
    # 在后台线程中执行网络请求。整个审查页复用同一份身份快照。
    result = review("/repos/owner/project/pulls/42", identity=identity)
```

- 无参调用只返回 `login` 和 `generation`。没有绑定 GitHub 账号时返回空值。宿主负责个人账号的登录、凭据和请求认证。接口不接受域名、自定义请求头或访问令牌。
- 通过 `method`、`params`、`body` 指定方法、查询参数和 JSON 请求体。支持当前用户、PR 搜索、差异与活动、检查、版本文件、审查评论、标签、审查人、合并及限定的 GraphQL 审查操作。具体路径见 [GitHub 审查接口](../../plugins/integrations/capabilities/github_review.py)。
- 响应包括 `status`，成功时包含 `text`，正文超过 16 MiB 时仅标记 `truncated`。登录变化后旧身份失效，应刷新列表并切换到对应账号的草稿。不要通过其他账号重试写入。

独立授权由审查页的用户操作触发。以下操作在后台线程运行。系统密钥库按数据目录和插件名分开保存授权，不绑定个人信息、创建同步仓库或返回访问令牌。

- `review(action="login", cancel=event, progress=on_code)` 打开 GitHub 设备授权页，回调只收到一次性用户验证码。登录完成后返回含 `login` 和本机绑定标识的身份快照。使用 `threading.Event` 取消等待，关闭页面时调用 `event.set()`。
- `review(action="saved")` 返回本插件的独立登录快照或空值。后续请求用 `identity` 传回快照，不能混用个人账号和独立授权。
- `review(action="logout", identity=snapshot)` 删除本机该插件的独立登录。不会撤销 GitHub 上的应用授权或断开个人同步。

### 跨插件服务的发布、重绑与排障

一个插件可以发布一个可调用操作，另一个插件用现有的能力池接入。服务可以晚于使用方加载。上游退出时，使用方只停止依赖它的功能。若整个插件都必须等待另一个插件安装且版本合适，仍应使用清单的 `dependencies.plugins`。

#### 从两个插件开始

提供方的 `.drifox-plugin/plugin.json` 如下。

```json
{
  "name": "data-store",
  "api_version": 2,
  "capabilities": ["service.data-store:read"]
}
```

在 `ui/__init__.py` 中发布。返回的撤销函数允许提前停用，重复调用安全。只需随插件卸载时自动撤销的服务可以忽略它。

```python
from drifox_zero.sdk import pool_for


def register_ui(registry):
    caps = pool_for()
    if caps is not None:
        caps.provide("service.data-store:read", lambda: "DriFox")
```

使用方同样在 `capabilities` 数组中声明 `"service.data-store:read"`。下面是使用方的完整 UI 入口，提供方到达时打印一次读取结果。用于页面时，可以在创建页面时登记，再在页面关闭时调用返回的句柄。

```python
from drifox_zero.sdk import pool_for


def register_ui(registry):
    caps = pool_for()
    if caps is None:
        return

    def start(ready):
        read = ready["service.data-store:read"]
        print(read())
        return lambda: print("已停止读取")

    caps.inject("service.data-store:read", start)
```

- ID 格式为 `service.<清单名>:<操作名>`。操作名以小写字母开头，后接小写字母、数字或下划线，总长不超过 64 个字符。带点的插件名以冒号为界。相同入口中同一个 ID 只能有一个生效的实现。子作用域与父级共用本次试载的名称登记，提前关闭子作用域后即可再次发布同名服务。
- 只有清单名匹配的插件可以发布。双方都要写精确 ID。`*`、`service.*`、旧版省略清单均不授予插件服务。安装审查把服务列为高风险，审查时应核对发布者、接收者和具体数据。
- UI 和工具入口分开解析。服务按当前进程和入口共享，不按会话自动分区。调用不会自动传递消费方的窗口、授权或执行器，也不会切换调用线程。访问 Qt 对象时须在其所属线程执行。
- 同一进程内只加载可信插件。优先返回必要的数据，避免返回宿主对象、原始配置或可继续执行的嵌套函数。已经返回的数据和已经开始的操作无法统一撤回。
- 服务实现内可 `from drifox_zero.sdk import service_caller` 读取当前正在调用的插件名（最内层消费方；不在服务调用中时返回空串）。它用于把产生的资源或界面位置登记到调用方名下，例如界面工坊的 `mount` 按调用插件归属位置，不能当权限依据，也不要长期缓存：服务调用期间派生的后台任务或协程可能继承该上下文。

#### 同时发布和更新多项服务

同一份配置生成的多个操作可以用 `provide_many` 一起发布。发布方在清单中精确声明全部 ID，使用方只申请自己需要的 ID。下面的 `read` 在更新时继续使用同一个函数对象，只有依赖 `write` 的功能会重新绑定。

```python
def publish_store(caps, read, write):
    group = caps.provide_many({"service.store:read": read, "service.store:write": write})

    def update_writer(new_write):
        group.replace({"service.store:read": read, "service.store:write": new_write})

    return update_writer, group
```

- `group.replace(...)` 在首次提交完成后可用。传入完整的原 ID 集合，操作必须可调用。按对象身份判断改动，全部复用时不会刷新订阅。需要通知依赖方时传入新的函数对象。
- 同一轮更换多个操作时，直接订阅它们的同一个功能只重绑一次。旧操作引用随对应实现失效。冲突、撤权或并发更新导致替换失败时，调用方不会覆盖当前实现。
- `group()` 可提前撤下整组，重复调用安全。任意一个发布许可被撤回，整组都会下线。需要独立撤权的操作请分别发布。句柄不能控制重载后同名的新服务。

#### 服务依赖另一个服务

同一轮同步通知中，多项服务由同一个上游派生时，宿主先按下游到上游的顺序清理旧资源，再合并本轮待启动的订阅。例如，一个面板将多个格式转换器声明为可选依赖，上游替换时，无须为每个转换器的短暂缺席重建面板。整批撤回且没有替代实现时，面板仍会按最终可用项进入降级状态。跨线程排队、分次保存和异步任务属于不同的执行时段，不保证合为一次回调。

通过 `provide_many` 发布的同组服务共用授权与上游依赖检查。试载准备和正式提交各核对一次，每个服务 ID 仍单独检查归属。提交前撤销其中一项授权，整组候选都不能发布。

中间插件 `renderer` 声明 `service.data-store:read` 和 `service.renderer:format`。在 `register_ui` 取得能力池后调用下面的函数。

```python
def bind_renderer(caps):
    def start(ready):
        read = ready["service.data-store:read"]
        ready.provide("service.renderer:format", lambda: read().upper())

    return caps.inject("service.data-store:read", start)
```

`ready.provide` 只在本轮同步初始化中有效。一次初始化声明的多个操作在回调成功返回后一起发布。若有名称冲突或初始化失败，整组不发布。上游失效时先撤回该组，再清理本轮通过 `ready.on_dispose` 或返回值登记的资源。需要随依赖重建的服务应使用 `ready.provide`。直接调用 `caps.provide` 则跟随整个入口的生命周期。

可选依赖暂缺时，插件可以通过 `ready.provide` 提供降级结果。可选项上线后，即使通知仍在排队，旧结果也会失效。调用方遇到 `CapabilityDenied` 时应等待下一轮绑定。未授权的可选项不会使当前结果失效。

在 `setup` 内需要独立管理订阅时，用 `events = ready.branch("ui.events")` 创建仅含这一项的子池。只可从本次实际注入的能力中选择。初始化失败、上游换代或手动停止时，宿主自动关闭该分支。可参考 [IM 网关的事件订阅](../../plugins/system-im/services/__init__.py)。

通过 `ready.provide` 导出的操作会核对上游绑定，包括间接依赖。即使主线程尚未处理重绑通知，原服务已撤销或换代后，旧函数和尚未开始执行的协程也不能再返回缓存的旧结果。遇到 `CapabilityDenied` 时，等待新一轮注入，避免反复调用原句柄。已返回的数据和已经开始的外部操作不在撤回范围内。

服务通知在发布锁外执行。同步链按层合并新增依赖，撤销时先处理下游，再恢复上游清理。UI 加载锁内的通知和后台发往 UI 的任务会延后，同步返回时主线程回调可能还未执行。程序对反复改变自身依赖的功能设置了保护，触发后停止该功能并写入日志。两个插件若相互等待必需服务，均会保持等待，需去掉其中一条硬依赖或把独立部分先发布。

试载与切换遵循[插件热重载](plugin-reload.md)的规则。工具试载失败不会替换原服务。UI 入口执行失败后恢复旧模块时会重新登记，旧函数引用已失效。调用方请在每次 `setup` 中重新读取服务。

#### 查明功能为何没有启动

`handle = caps.inject(...)` 返回可调用句柄。`handle()` 停止本次登记。`handle.snapshot()` 返回独立的状态字典，包含状态、必需项、可选项、缺失的必需项和异常类型。已销毁的句柄只返回 `{"status": "disposed"}`。

| 状态 | 含义和操作 |
|---|---|
| `pending` | 等待入口注册或试载提交 |
| `waiting` | 查看 `missing`，检查提供方的清单名、启用状态和入口 |
| `updating` | 更新中，或等待主线程执行 |
| `active` | 当前这一轮已经启动 |
| `failed` | 根据 `error_type` 检查日志。修复临时故障后可调用 `handle.retry()` |
| `disposed` | 登记已结束，重试不会复活它 |

主线程拒收更新时，快照显示 `failed`，`error_type` 为 `DispatchError`。调度器抛错时仅保留异常类型。主线程恢复后可以调用 `handle.retry()`，依赖再次变化也会触发核对。清理函数应使用启动时保存的退订或关闭函数，插件卸载后不能重新调用读取入口。

`retry()` 返回是否接受重试。执行完成后通过快照查看结果。直接登记时首次同步初始化抛错会原样传给调用方，并释放该次登记。延迟初始化或后续重绑失败时保留句柄，允许重试，其他功能继续运行。

已有 `plugin.control` 权限的管理界面可用 `caps["plugin.control"]()["dependencies"]("renderer")` 检查该插件的发布项和绑定。省略插件名可查看全局快照。结果不包含服务对象、调用参数、异常消息或回溯。普通插件检查自身句柄无需申请管理权限。

可运行[真实入口回归](../../tests/plugins/test_service_reload.py)、[依赖与资源回归](../../tests/plugins/test_plugin_services.py)和[三级服务基准](../perf/perf-ledger.md#service-chain-20261226)。[重绑与 Qt 热重载实测](../perf/perf-ledger.md#injection-turnover-20261227)记录了批量替换、主线程提交和心跳间隔的复测方法。

### 给子功能传递最少能力

只想让预览读取会话时，可以把子视图交给它。插件清单需声明 `session.read`。

```python
def bind_preview(ctx, render):
    preview = ctx["capabilities"].restrict("session.read")
    assert preview.status("session.write") == "restricted"

    def start(ready):
        render(ready["session.read"]())

    return preview.inject("session.read", start)
```

`RestrictableCapabilityPoolView.restrict(*ids)` 接受精确 ID，创建时不初始化提供者。可以等待已声明但暂时下线的实现。空参数得到空视图，`state.kv` 和 `plugin.log` 也要显式传入。子视图的查询、旧服务键、必需和可选依赖都受该范围约束，继续派生只能缩小范围。

子视图与父池共享插件本次加载的生命周期和撤权记录。卸载、试载失败或撤权后，重新授权也不会恢复已失效的函数。普通父池中的读取函数、命令表中的操作和受管工厂也会复核授权。已交出的数据和任意嵌套对象无法统一撤回。

### 查询能力为何不可用

`caps.status("ui.notify")` 只检查当前池，不构造实现，也不会记录首次使用。可以在构建可选菜单时查询，再决定是否显示操作。真正取值时仍会核对当前授权。

| 返回值 | 含义 | 调用方处理 |
|---|---|---|
| `available` | 当前池允许取用 | 按需取值，构造时仍可能失败 |
| `undeclared` | 当前池未获得该能力 | 检查清单与启用状态，按需重新取池 |
| `restricted` | 当前子视图未包含该能力 | 由创建视图的调用方决定传入范围 |
| `unsupported_surface` | 能力目录未列出当前 UI 或工具入口 | 在支持该能力的入口调用 |
| `unavailable` | 已声明，当前没有注册实现 | 检查提供者加载情况，暂时关闭可选功能 |
| `unknown` | 能力目录中没有这个 ID，当前池也没有可用实现 | 检查拼写和宿主版本 |
| `disposed` | 当前插件实例的作用域已关闭 | 停止使用旧引用 |

通过 `caps[cap_id]` 或 `require` 取值失败时，可读取 `CapabilityDenied.reason`。提供者在构造期间被替换会返回 `replaced`，本次旧结果不会写入新缓存。无关能力的变化不会打断本次构造。

### 热重载后的权限与引用

`caps.require(*ids)` 与 `caps.group(name)` 在返回前核对整批注册条目和已构建值。如果后一个提供者在构造时替换了先前的条目，即便新实现返回同一个 Python 对象，也会拒绝这一批取值。调用方可捕获 `CapabilityDenied` 并根据 `reason` 决定是否重新取值。已执行的构造函数产生的外部副作用仍需插件自行管理。

`caps.legacy(key, cap_id)` 仅在该入口无人登记此旧键时回退到获准的主实现。键被其他能力占用时拒绝访问。注册表按能力 ID 记录旧键，按入口区分归属，同时提交移除与替换。见[兼容键转移及批量取值回归](../../tests/plugins/test_capability_alias_precision.py)和[更新与撤销测量](../../tests/perf/test_capability_alias_turnover.py)。

相同入口和声明集合的池可共享只读的提供者索引。插件身份、窗口、有效授权、已构造的值和释放回调仍归各自的池或作用域。提供者变化时，宿主仅让相关索引失效，旧池下次访问时更新。即使索引被移出 512 项常用缓存，只要有池引用它，仍会收到更新。无声明的兼容池不会因需要显式授权的跨插件服务变动而刷新。

宿主按入口和能力 ID 建立反向索引，尚未上线的依赖也会登记。普通能力换代只访问命中的规格，兼容键转移时同时更新原属与新属能力。开放能力的变化需要刷新整个对应入口。缓存满时每次只淘汰最早插入的一项。已标记失效的规格立即退出反向索引，闲置插件保留旧池不会拖慢后续更新。

调用 `registry.clear()` 会先关闭所有受管作用域，再在锁外执行清理。清理期间禁止重新建池、试载或登记新订阅。插件应在初始化时保存专用的退订或关闭函数，使用 `on_dispose` 登记，避免在清理回调中再次申请原能力。清空完成后，新建池可以绑定下一代服务。回归见 [局部更新与清空测试](../../tests/plugins/test_capability_sparse_refresh.py)。

宿主可用 `with registry.registration_batch() as batch` 连续调用 `batch.register(...)`。主实现和旧键一起提交。准备抛错、注册表清空或待写条目被并发替换时整批取消。一次提交只通知同一依赖一次，通知在注册表锁外执行。清空或替换注册表后，UI 和工具入口首次取用会分别重新注册内置提供者。相关测量见[能力重绑实测](../perf/perf-ledger.md#plugin-reload-scope-20261226)。

- 宿主按插件作用域跟踪依赖和托管资源。复核一份清单时，只通知相关作用域内的登记。清理一条订阅失败会记录异常，其余资源继续释放。旧服务键重新指向别的实现时，通过旧键建立的托管订阅会失效，使用未变主实现的功能继续运行。
- 清单收紧后，旧池下次访问会重新检查权限。新增权限需从宿主重新取池。替换能力实现后，受影响的池会在访问时更新，未变的实例继续复用。
- 卸载使旧池失效。同名重装会拿到新的作用域。工具候选版本注册失败时只释放本次试载的资源，成功发布后才释放旧版资源。
- 高风险能力的函数、绑定方法、内建函数和 `functools.partial` 在调用时检查作用域、授权与实现。检查还覆盖直接返回的操作字典、`tool.inject` 与 `plugin.control` 工厂返回的操作、`team.manage` 白名单方法和 `storage.db` 数据库读写。保存旧函数后即使经历一次撤权再授权，旧函数也不能恢复权限。
- 插件与宿主共享进程。已返回的数据、任意嵌套对象、已启动任务和插件自建资源无法统一撤回。只加载可信插件，并为自建资源登记清理函数。

循环策略、序列化器等运行时入口使用 `pool_for`、`caps_for`、`tool_registry_api` 时，宿主按真实清单名和本次加载的模块确定资源归属。显式选择 `surface="tool"` 只改变可访问的能力集合。该入口换代后，旧回调无法重新取池，旧的高风险操作也会失效。同一插件的工具和 UI 仍按自己的生命周期运行。

重载触发、依赖顺序和测试方法见[插件热重载](plugin-reload.md)。

### 未声明时抛异常

```python
drifox_zero.capabilities.pool.CapabilityDenied:
插件 my-plugin 未获授权能力 session.write。
在 .drifox-plugin/plugin.json 的 capabilities 数组加入 "session.write" 后重载插件
```

异常里带可直接照做的修复指引。开发期看到这条就别去 `ctx["main_widget"]` 绕路。

### 旧键仍然可用（兼容投影）

`ctx["services"]` 继续存在，由能力池按 `LEGACY_MAP` 投影渲染。旧键被裁掉时 `services` 里就没这个键，因此存量插件的行为与它的声明严格一致。

新代码请用 `caps[...]`。`services` 只为存量代码保留。

---

## 4. 能力清单

`level` 标记审核等级。可用能力由清单与注册面决定，`high` 级的直接函数还会在调用时复核授权。

### 模型

| ID | level | 说明 |
|---|---|---|
| `model.metadata` | low | 当前模型的 provider / 名称 / 上下文长度 |
| `model.schema` | low | 指定 agent 视角的工具 schema |
| `model.config` | **high** | 完整模型配置，**含已解密明文 API key** |
| `model.config_for` | **high** | 按 query（模型名 / 服务商 / `服务商:模型名`）解析出可执行的完整配置（含明文 key） |
| `model.set` | **high** | 设置当前窗口的服务商与模型（只改窗口实例态，不写全局默认）；`window_id` 参数可定向到指定窗口 |
| `provider.list` | low | 已配置服务商清单（id / 名称 / 模型数，**不含密钥与 URL**） |
| `model.enumerate` | low | 指定服务商的可选模型列表（含视觉 / 思考能力标记） |
| `model.directory` | low | 一次获取服务商与模型目录（UI，`catalog=True` 可批量读取，`names_only=True` 仅轻量名称） |
| `model.complete` | medium | 用当前 / 指定模型做一次性补全（不带工具，不自动读取历史，消耗 token），返回完整文本；`prompt` 支持纯文本或 content blocks（多模态） |

> `model.complete` 是插件「要一段模型输出、不需要完整对话栈」的唯一正确入口：请求头由宿主 `resolve_extra_headers` 统一组装（OpenCode 的 `x-opencode-session`、服务商伪装头）。插件自建 client 会漏掉这层，OpenCode 网关直接 400 `MissingSessionID`。

可选参数 `history` 接受由调用方提供的纯文本用户和助手消息，只保留 `role` 与 `content`，插入在系统提示和本次 `prompt` 之间。`cancelled` 接受线程安全的无参回调，返回真时中止请求。可选参数 `retry_transient=True` 允许在同一超时预算内对可重试的临时故障再尝试一次，默认仅尝试一次。插件补全沿用目标模型的协议选择。普通 Chat 使用兼容接口，Anthropic Messages、Responses 等使用对应的隔离传输和动态认证头。轻量补全不主动开启深度思考，不改变会话的思考设置。指定追问生成模型时，按该模型自己的服务商和协议发送。

可选的 `on_progress(event)` 在调用线程上提供预览。传入时优先使用宿主已注册的协议传输，与最终回复共用一次请求。正文片段为 `{"delta": "…"}`，独立的思考事件只报告 `{"phase": "reasoning"}`。收到 `{"reset": true}` 表示重试，应清空当前预览。失败时可收到 `{"error": "billing"}` 等固定分类，不传递原始异常。回调异常不触发重新计费。调用方自行节流、跨线程投递并避免阻塞。只有最终返回的非空字符串可用作完整回答。取消、截断或失败时丢弃预览。旧宿主可先用 `inspect.signature` 检查是否支持此参数。

### 服务商

| ID | level | 说明 |
|---|---|---|
| `provider.list` | low | 已配置服务商清单（见上，与模型组同一能力） |

> `model.config` 是插件取任意服务商配置的唯一正确入口。密钥模式下磁盘 `app.config` 里的 API_KEY 是密文或空串，插件自行 `json.load` 会拿到不可用的 key（表现为 401）。

### 模型下拉怎么选（示例）

渲染「选服务商 / 选模型」下拉**不要**自己 `json.load(~/.drifox/app.config)`，
走这两个能力：

```python
caps = ctx["capabilities"]

providers = caps["provider.list"]()          # [{"id","provider_name","display_name",
                                             #   "is_current","model_count","models_dev_id"}]
models = caps["model.enumerate"]("MiniMax")  # [{"name","is_current","supports_vision",
                                             #   "supports_thinking","context_limit","note"}]

# 取到完整配置（含明文 key）再走 model.config —— 枚举结果里没有密钥
cfg = caps.legacy("get_provider_config", "model.config")(
    providers[0]["id"], models[0]["name"]
)
```

要点：

- **两级而非扁平**：`provider.list` 带 `model_count`，调用方先判断要不要展开。
  一步返回全量会在「大服务商 × 多模型」场景拼出上万组合。
- **不带 `API_KEY` / `API_URL`**。URL 看着无害，配合社工手法能把插件流量引到
  别处；需要完整配置走 `model.config`。
- **`supports_vision` 走「声明\_支持图像」优先**。第三方网关的额度与能力跟官方
  API 各自成立，用户在模型参数卡的显式声明不被 models.dev 推断值反向覆盖。
- **模型参数按服务商名和模型名保存**。上下文长度和最大输出分别控制上下文窗口和单次生成上限。
  参数页显示当前预算采用的上下文长度。模型已有上下文长度声明时，编辑该值会同步更新声明。
- **未知服务商返回空列表**，不静默串到别的服务商。
- **tool surface 也可用**：`provider.list` / `model.enumerate` 在 ui 与 tool
  双 surface 注册，工具里挑模型（如图片转发给视觉模型）不需要改 manifest surface。

### 会话

| ID | level | 说明 |
|---|---|---|
| `session.read` | medium | 当前 session_id 与消息列表（`window_id` 可定向到指定窗口） |
| `session.write` | medium | 消息写回当前会话（入库 + 刷 UI + 发事件；`window_id` 可定向，返回写入条数） |
| `session.list` | medium | 窗口内存会话列表与元数据（`host.session_manager.sessions`） |
| `session.history` | medium | **持久化**历史会话只读面（列表 / 归档 / 项目聚合 / 有界消息窗口与稳定消息定位 / 团队会话查询 / 当前窗口临时会话列表） |
| `session.history.write` | **high** | 改写持久化历史（置顶 / 移动项目 / 归档 / 恢复 / 删除 / 导入） |
| `session.manage` | **high** | 切换 / 新建 / 关闭当前会话（加载历史会话、清空开新会话、关闭临时会话），其中 `select(session_id, message_id="")` 可在打开会话后按稳定消息 ID 定位 |
| `session.interrupt` | medium | 停止当前流式输出（入队，本轮结束后执行） |
| `session.lifecycle` | medium | UI 侧按会话查询所属窗口与忙闲状态，订阅前后台事件与永久移除通知 |
| `session.handoff` | medium | 工具专用，按来源会话和当前请求登记一次交接 |
| `session.new` | medium | 新建会话（入队，停流后执行） |
| `session.send` | medium | 发消息驱动一轮对话，支持 queue 排队、skip 在目标会话忙或已有待处理请求时拒绝、hook 在目标会话流式中注入当前轮，ephemeral 不写会话且不渲染气泡，window_id 可定向到指定窗口 |

> `session.list` 与 `session.history` 不是一回事：前者是**当前窗口内存里的活跃会话对象**（`host.session_manager.sessions`），后者是 `HistoryManager` 的**跨会话落库记录**（含归档、项目归属、团队 run_id）。取历史面板数据必须用 `session.history`。

> `session.history.temp_sessions()` 返回当前窗口内存里的临时会话（不落盘、不属于任何项目），供历史列表「最近」分组显示；切走时宿主保留会话对象，点击仍走 `session.manage.select(session_id)` 切回；列表行「关闭」走 `session.manage.close_temp(session_id)`（前后台均须空闲才能关闭，只有关闭当前会话时才重置视图）。

> `session.history.message_window(session_id, limit=..., before_index=...)` 返回带绝对索引和稳定 `message_id` 的有限窗口。传入 `message_around_id` 会按该 ID 居中读取；ID 内含位置与消息摘要，旧消息改写或删除后会返回 `found=false`，避免跳到相同内容的其他消息。

> `session.manage.select(session_id, message_id=...)` 在历史会话加载完成后定位到消息所属轮次；未提供 ID 时保持普通会话切换行为。

> `session.history.write` 的写动作**内部已含宿主联动通知**（历史页刷新 + 欢迎卡片失效 + 跨窗口广播）。插件调完不必再自己调窗口方法。

> `window_id` 定位宿主，`expected_session_id` 指定动作所属会话。工具线程调用 `session.interrupt`、`session.new` 和 `session.send` 时先入队。去重、失败回滚和停止按会话隔离。旧式 `new` 仅改写同批已入队的第一条同源继续指令。
>
工具执行期间，SDK 在 tool 面解析能力时优先使用当前执行器，与工具上下文中注入的能力池一致。UI 面仍按插件绑定和活跃窗口解析。

通过 SDK 获取会话生命周期接口和订阅句柄。

~~~python
api = caps_for("session.lifecycle", surface="ui")()
status = api["status"](session_id, window_id)
handle = api["subscribe"](on_session_event)
handle["refresh"]()
# 停止监听时调用
handle["close"]()
~~~

查询返回所属窗口 ID 和忙闲状态，找不到目标时返回空字典。首次订阅和窗口变化时刷新连接。撤销 `session.lifecycle`、替换提供者或卸载插件时，宿主停止向旧订阅交付事件。后台线程撤权时先阻止回调，再将窗口信号的断开操作交给 Qt 主线程。回调参数依次是事件名、窗口 ID、会话 ID 和事件数据。收到 session_removed 时只清理对应会话。订阅不授予发送权限，发送仍需单独声明 session.send。

> 交接工具调用 `session.handoff(source_session_id=..., title=..., content=..., text=...)`。来源必须与当前工具执行上下文一致。返回 True 表示已入队，当前请求成功结束后才创建目标并发送继续指令。停止或失败会丢弃动作。目标的 `SessionStart` 上下文携带 `handoff` 字典，包括 `source_session_id`、`target_session_id` 和 `content`。插件核对目标后注入正文，不再读取旧的共享 `pending.json`。
>
> 成功切换后插件收到一次 `session_bound`。归档、删除或丢弃临时会话后，`session_removed` 携带 `window_id` 和 `session_id`，插件可据此取消该会话的定时任务等资源。确认报错或切换前台不触发移除。
>
> `session.send` 的 `mode` 按目标会话执行。queue 默认进入该会话的请求队列。skip 在调用时目标会话正在运行或已有待处理请求时返回 False，并在动作执行前再次检查，避免并发入队后重复派发。hook 在目标会话流式中经 `_hook_message_queue` 静默注入当前轮，worker 后续消费且不建卡、不打断。目标会话空闲时 hook 降级为普通发送。忙状态读取目标 runner 和 ConversationService 的运行及排队快照。

能力池消息实际开启新一轮并写入会话时，会分配持久的 `_turn_id`。子智能体完成通知和定时器触发的消息同样可以在历史刻度定位、撤销和查看本轮文件更改。流式中的 hook 投递归入正在进行的轮次。
>
> `session.read` / `session.write` / `session.send` / `model.set` 的 `window_id` 参数支持**定向到其他窗口**（空 = 当前宿主窗口，向后兼容）。用途：全局监听插件（如报错自动换模型）收到任意窗口事件后，按事件里的 `window_id` 操作目标窗口。定向失败返回 `window_not_found`（model.set）/ 空快照 / 0。

### 输入框

| ID | level | 说明 |
|---|---|---|
| `input.read` | medium | 输入框文本与附件列表 |
| `input.write` | medium | 写入输入框文本 |
| `input.attach` | medium | 向绑定窗口的草稿添加本地文件，不发送消息 |
| `input.subscribe` | medium | 订阅当前输入框的编辑和补全事件 |
| `input.suggest` | medium | 在空输入框显示可采纳的影子推荐 |

五项能力仅在 UI 入口分别授权。读、订阅或推荐权限都不授予写入、添加本地附件或发送权限。插件应在 UI 线程操作，在用户选定文件或已有文件授权范围内使用附件，失败时向用户说明原因。

- `read()` 返回绑定草稿的 `text` 和附件路径列表副本 `attachments`，输入框不可用时两者为空。`read(with_scope=True)` 额外返回 `available`、`window_id`、`session_id` 和 `draft_key`，异步写回前应重新读取，核对原会话和草稿。
- `pool["input.suggest"](window_id=wid, session_id=sid, check_only=True)` 只判断绑定会话是否无需等待草稿清空，返回布尔值，不创建推荐或返回正文和路径。传入 `allow_draft=True` 时忽略已有文字，仍要求没有附件。真正展示时另行检查输入法、忙碌状态等条件。
- `pool["input.attach"]([absolute_path, ...], expected_session_id=sid)` 在 UI 线程批量添加已有本地文件，返回实际新增的路径（保留顺序，跳过已存在的附件）。不下载 URL、不发送，也不切换窗口。异步准备文件时，开始前记录 `input.read(with_scope=True)`，完成后再次核对窗口和会话，并传入原 `session_id`（包括空字符串）；不传时直接操作绑定草稿。路径无效则整批拒绝。插件需确保文件在草稿使用期间仍然可读。
- `write(text, append=False, focus=True, preserve_mentions=True)` 把替换或追加合并为一次可撤销操作，保留原始附件引用。仅在附件栏的文件不会被额外插入正文，撤销后仍留在附件栏。`write("", focus_only=True)` 只恢复焦点。两种写法都只操作绑定的输入框，缺失时抛出 `RuntimeError`。普通写入在标签管理器上仅定位当前对话，成功后切回聊天，追加时保留撤销记录。没有目标、只读、浏览历史或恢复草稿时拒绝写入。
- `sub = pool["input.subscribe"](changed=on_edit, completion=on_hint)` 的两个回调都不带参数。内容由单独的 `input.read` 获取。面板隐藏时调用 `sub.close()`，卸载或撤权时宿主也会解绑。
- 工具栏按钮的左右键回调都能从 `ctx["capabilities"]` 取当前窗口的授权能力。没有上下文的 UI 命令可用 SDK `pool_for(plugin=PLUGIN_NAME, surface="ui", active=True)` 在调用时绑定当前对话窗口。没有可用窗口时返回 `None`。此选项不能与显式 `host` 同用。

#### 追问推荐

内置插件 `system-follow-up` 可在插件管理里单独停用。在「追问推荐 → 追问生成模型」中指定服务商和模型，留空跟随当前会话。插件通过 `session.read` 读取消息，必要时从 `session.history` 补读。选取最近最多 8 轮、合计不超过 12000 字符的用户和助手文字，保留角色和长消息首尾。不传系统提示、工具结果、附件块、内部投递和思考块。

- **实时预测**。流式回复暂停时可能提前调用 `model.complete`。收到完整回复后核对内容，仅复用匹配的预取结果。内容有变会按最终回复重新请求。预测不使用工具，不写入原会话。单次补全超时 20 秒，输出上限 1536 token，临时连接错误等可重试故障最多再试一次。切走后仍可为原会话完成预测，开始新一轮时作废旧请求。后台完成的结果只投递给正在显示该会话的窗口。
- **再次打开会话**。按会话、生成模型设置和对话内容校验缓存。已有结果优先恢复，输入框短暂只读或仍在切换时只重试展示。默认开启「打开未生成推荐的历史会话时补齐」，没有可复用结果时，停留约 650 毫秒后才补调模型。关闭后仍可使用缓存和实时预测。
- **本机缓存**。已进入历史列表的会话最多保留 64 条结果，每个会话一条。文件 `plugin_data/system-follow-up/predictions.json` 保存会话标识、模型设置、内容摘要值及推荐短句或 Esc 拒绝标记，不另存原始对话。临时会话只使用内存。移除会话或开始新一轮时清除对应记录。
- **预测结果**。首选 `{"suggestion":"再测内存"}` 或 `{"suggestion":null}`，兼容仅返回单行文字的模型。无明确后续意图时留空。模型未给出可用推荐时暂停同轮补算两分钟，之后重新打开可再尝试。Esc 拒绝的当前轮次在缓存有效期间不再提示。
- **输入框交互**。`show = pool["input.suggest"](window_id=wid, session_id=sid, on_close=callback)` 返回主线程展示回调，不满足条件时返回 `None`。`show(text)` 展示一条纯文本，`show("")` 释放。可选的 `on_close(dismissed)` 仅在用户按 Esc 拒绝时收到真值。恢复缓存时可传 `allow_draft=True`，有草稿时只保存候选。若回复结束时已有草稿且还没有预测，插件通过 `input.subscribe` 等待清空后再生成。已有推荐在编辑或组字时暂时隐藏，清空、撤销采纳或取消组字后恢复，不重复请求。按 Tab、方向右键或回车采纳为可撤销的草稿，再按回车才发送。旧版 `<ask>` 只在渲染时隐藏，不改历史记录。

### 智能体

| ID | level | 说明 |
|---|---|---|
| `agent.read` | low | agent 列表 / 提示词 / 管理器 |
| `subagent.run` | **high** | 派生子智能体 |

### 工作目录

| ID | level | 说明 |
|---|---|---|
| `workdir.read` | low | 当前工作目录 |
| `workdir.write` | medium | 切换工作目录（一次封装：实例缓存 + executor 同步 + 团队广播 + 事件） |

### 本地文件

| ID | level | 说明 |
|---|---|---|
| `file.open` | medium | `open(path, fallback=True)` 按优先级请求打开本地文件。`openers()` 查询接管顺序。注册时还需 `ui.slots` |

> **注册型能力**（`ui.slots` / `tool.register` / `sync.register` / `mcp.register`）：加载期向宿主登记扩展点，也要走能力池，不要直接 import 宿主注册表。登记后由宿主统一调用与清理（插件卸载自动注销）。
>
> `file.open` 的接管项要求插件在 manifest 声明本能力：宿主打开本地文件前按 `priority` 降序问 `can_open`，命中即调 `open_file`；返回 False 视为放弃、继续问下一家。消息卡片里点工具参数文件、成果栏双击/右键「打开文件」走的是同一条链。
>
> ```python
> from drifox_zero.sdk import caps_for
>
> api = caps_for("file.open")
> if api:
>     registry["ui.slots"]("register", slot="file:opener", entry_id="preview",
>                          can_open=can_open, open_file=open_file, priority=10)
>     api["open"](path)            # 应用内预览优先，没人接就交系统程序
>     api["open"](path, fallback=False)  # 只问接管链，没人接返回 False
> ```

### 项目

| ID | level | 说明 |
|---|---|---|
| `project.read` | low | 当前项目名 + 项目清单 + 元数据（会话数 / 工作目录数）+ 根目录映射 |
| `project.workspace_dialog` | medium | 为当前项目打开工作区设置。用户在弹窗中选择并确认，插件不能传入路径或修改项目名。临时对话和已切走的项目不打开。 |
| `project.write` | **high** | 切换 / 新建 / 提交 / 归档 / 导入导出 / 打开文件夹 / 拖拽建项目（含团队广播与 Tab 图标联动） |
| `project.workdir` | medium | **写库式**切换项目工作目录（关键文档登记 + 工作目录持久化 + 根目录标记恢复） |

历史会话菜单调用 `project.write["open_folder"](project)` 时，宿主按所选项目名查找已保存的根目录，缺失时再查窗口缓存。显式传入第二个参数 `root_dir` 时优先使用该路径。目录未设置、已失效或系统无法打开时，界面会显示提示。

> `project.write.switch` 内含「切项目 + 同步工作目录 + 新建会话 + 团队广播 + 收起面板」，插件不需要知道其中任何一步。要单独新建会话（不切项目）用 `session.manage.new()`。

> `workdir.write` 与 `project.workdir` 不是一回事：前者只改会话内状态（实例缓存 +
> tool_resources + 团队广播 + UI 同步），进程重启即失效；后者把改动落进记忆库
> （关键文档登记 + 工作目录持久化 + 根目录标记恢复）。worktree 切换两者都要调：
> 先 `project.workdir["switch"](project, path)` 再 `workdir.write(path)`。

### 外观

| ID | level | 说明 |
|---|---|---|
| `theme.read` | low | 主题 id / 名称 / 配色 / 字体 / 字号 |

### 工具

| ID | level | 说明 |
|---|---|---|
| `tool.read` | low | 工具注册表元数据查询 |
| `tool.register` | **high** | 运行时注册插件工具（source 强制 `plugin:<name>`，卸载时按来源清理） |
| `tool.unregister` | medium | 注销本插件注册的工具（仅限 source 为自己的） |
| `tool.inject` | **high** | UI 和工具入口均可登记、撤销本插件的工具 schema 过滤器，影响模型看到的工具列表 |

`caps["tool.inject"]()` 提供 `register_schema_filter(owner, fn)`、`unregister_schema_filter(owner)` 和 `apply_schema_filters(schemas, ctx)`。前两项的 `owner` 必须与插件清单名相同。同一插件只保留一个过滤器。工具重载试运行失败时保留旧过滤器，成功后再切换。UI 经 `tool_registry_api("inject")` 注册的过滤器随 UI 卸载。宿主清理旧回调时核对对象身份，避免误删同名新版本。

### 对话引擎

| ID | level | 说明 |
|---|---|---|
| `engine.session` | **high** | 创建对话引擎会话（消耗 token） |
| `engine.stack` | **high** | 对话执行栈工厂 |

### 通讯平台

| ID | level | 说明 |
|---|---|---|
| `platform.send` | **high** | 向通讯平台发送消息（数据外发） |
| `platform.read` | medium | 平台与会话列表 |

### 内部资源

| ID | level | 说明 |
|---|---|---|
| `mcp.call` | **high** | MCP 工具调用 |
| `mcp.register` | medium | 注册进程内 MCP server 工具处理器（见下） |
| `lsp.query` | medium | LSP 查询 |
| `net.http` | **high** | 通用 HTTP(S) 请求（数据外发）。宿主统一超时 / 重定向 / 系统证书链，仅 `http(s)`，响应体上限 10 MiB。默认返回 `text`；Python 调用传 `binary=True` 时改为返回原始 `body: bytes`，同样须检查 `status` 和 `truncated`。 |
| `task.compute` | medium | 受信任的纯 Python 计算，收发字节串。源码版使用同进程独立解释器，打包版使用工作线程 |
| `task.background` | medium | 在宿主线程池运行任务，返回提供 `cancelled()` 和 `progress()` 的句柄。完成和异常回调派回主线程 |

`task.background` 的任务属于创建它的 UI 或工具作用域。作用域关闭、能力撤销或提供者换代时，宿主尝试取消排队任务，向运行中任务发出协作取消请求，并在主线程执行前丢弃失效回调。同名插件重装后请重新获取能力。计算循环、分段读写等长任务应定期检查 `handle.cancelled()`，及时结束并释放自己的资源。已经执行的外部操作不会自动回滚。

`mcp.register` 是注册型能力，池值是一个注册函数，插件经 `caps_for("mcp.register", surface="ui")` 取来调用，把工具 handler 登记进宿主进程内的 `LocalMcpGateway`：

```python
from drifox_zero.sdk import caps_for
register_mcp = caps_for("mcp.register", surface="ui")
register_mcp("browser", mcp_handle, tools=MCP_TOOLS)
```

配套 `.mcp.json` 用 `type: http` + `url: ${LOCAL_MCP}/browser`，宿主连接前把占位符替换成 gateway 的运行时地址（端口 `:0` 由 OS 分配），走现成的 `streamablehttp_client`。这样 MCP server 不需要外部 python 子进程，打包版也不依赖系统解释器装了 `mcp`/`httpx`。handler 只需返回 `{"text": str}`，gateway 负责包成 `CallToolResult`。插件卸载时宿主按 plugin 自动注销 handler。

### 按面板管理任务和资源

插件继续通过 `drifox_zero.sdk.pool_for()` 取池。下面的例子假定清单声明了 `task.compute` 和 `session.read`，并在 Qt 主线程创建面板。

```python
from drifox_zero.sdk import pool_for


def count_lines(data):
    return str(len(data.splitlines())).encode()


def bind_panel(panel, session_id):
    pool = pool_for()
    if pool is None:
        return
    scope = pool.branch("task.compute", "session.read", owner=panel)
    read_title = scope.session_reader(session_id, "name")
    panel.setWindowTitle(read_title()["name"])

    def update(text):
        scope["task.compute"](
            count_lines, text.encode(), "line-count", key="lines", timeout=5,
            on_done=lambda data: panel.count.setText(data.decode()),
            on_error=lambda exc: panel.count.setText("计算失败"),
        )

    scope.connect(panel.input.textChanged, update, latest=True)
    return scope.close
```

- `restrict(*ids)` 只裁剪权限，`branch(*ids, owner=...)` 还创建独立的资源作用域。省略 ID 得到空能力集。二者都不能扩大上级授权。主动调用 `close()`、销毁 owner 或卸载插件时，子作用域按登记逆序释放。隐藏控件不会销毁它，想在隐藏时停掉任务可调用返回的关闭函数。
- `activate(setup)` 在注册提交后调用同步的 `setup()`，允许返回同步清理函数。`timer(ms, callback)` 和 `connect(signal, callback, latest=False)` 用于 Qt 主线程，都会返回提前停止函数。需要每条消息时保留默认设置。只关心最后一次更新时使用 `latest=True`。单个定时器或信号回调连续失败 3 次就被断开，其它连接继续工作。
- `session_reader(sid, *fields)` 生成一个无参数读取函数。仅可选 `session_id`、`name`、`messages`、`system_prompt`，返回所选字段的深拷贝。调用时复核授权和实际会话 ID，不传递 `extras` 加载器。长对话按需取消息，避免反复复制。
- 两条任务通道保留 `name`、`on_done`、`on_error`、`cancel()` 和 `snapshot()`。同一作用域、同一通道的非空 `key` 表示新请求取代旧请求。超额提交抛出 `RuntimeError`，界面应允许稍后重试。超时和取消都会丢弃结果，不调用完成或错误回调。需要恢复按钮时可结合界面的关闭动作和任务状态。
- `timeout` 单位为秒，涵盖试载、排队、运行和交付等待。普通任务默认不设时限，计算默认 30 秒。超期时在任务检查、执行和交付边界生效，无法强杀线程。在长循环中定期判断普通任务的 `handle.cancelled()`。计算函数没有句柄，宜拆成短小、无副作用的单元。
- 计算函数只接收一个 `bytes`，返回 `bytes`。输入、输出和编译后的函数代码各限 4 MiB。使用无闭包、无默认参数的同步 Python 函数。只依赖内置函数或函数内部导入的纯 Python 模块。禁止依赖宿主全局变量、Qt、原生扩展或插件对象。解释器仅在同一作用域内复用，空闲约 1.5 秒后关闭。打包环境在执行前选择线程路径，不重试已执行的代码。

#### 任务配额和诊断

| 通道 | 全局工作线程 | 每插件并发 | 每插件未释放 | 全局未释放 |
|---|---:|---:|---:|---:|
| `task.background` | 4 | 3 | 64 | 256 |
| `task.compute` | 2 | 1 | 8 | 24 |

UI 和工具入口共享同一插件的额度，多个插件按轮次调度。试载、排队、执行、等待主线程交付均计入未释放数量。相邻完成回调共用约 4 ms，达到预算时让 Qt 先处理其它事件。单个回调仍需控制耗时。清单可通过可选的 `task_limits` 收紧各通道的上限。各字段为正整数，`timeout_ms` 最大为一天，`max_compute_bytes` 只限制计算输入输出。示例配置如下。

```json
{
  "task_limits": {
    "max_concurrency": 1,
    "max_outstanding": 4,
    "timeout_ms": 15000,
    "max_compute_bytes": 1048576
  }
}
```

插件市场诊断报告列出活动作用域、任务压力、慢操作和断开次数。已有 `plugin.control` 授权的管理界面可调用 `pool["plugin.control"]["runtime"]("插件名")`，省略插件名查全部。聚合计数最多保留 512 个插件与操作组合，不保存任务内容和异常栈。详见[实测方法和限制](../perf/perf-ledger.md#shared-plugin-runtime-20261226)。

共享进程适用于可信插件。能力授权和数据边界约束经宿主发放的操作，无法防御任意 Python 代码直接访问系统、无限循环、耗尽内存或通过原生代码导致进程崩溃。插件自行启动的线程和外部操作需自行登记清理，涉及不受信任的实现仍需进程及系统权限隔离。

### 界面

| ID | level | 说明 |
|---|---|---|
| `ui.notify` | low | 弹 InfoBar 通知 |
| `ui.card.show` | low | 切换浮动卡，可指定只展开自己的卡 |
| `ui.provider.connect_local` | high | 仅同步调用插件自己注册的回环服务商的聊天模型，不返回凭据 |
| `ui.settings.open` | low | 打开本插件独立设置页或插件详情页签 |
| `ui.settings.close` | low | 关闭正在显示本插件的设置页 |
| `ui.clipboard.write` | medium | 在 UI 线程写入剪贴板纯文本，无读取接口 |
| `ui.url.open` | medium | 在 UI 线程通过系统浏览器打开有效的 HTTP 或 HTTPS 地址 |
| `ui.card.hide` | low | 隐藏浮动卡 |
| `ui.artifacts.show` | medium | 向消息卡片成果栏推送成果条目（image/video/html/text/file 五类分控件；`show(items, target="latest", call_id="")`，返回投递条目数；多次调用按 `path` 累积不覆盖；`ToolResult.artifacts` 字段是工具插件的免声明通道，随消息落库可在重开会话后恢复） |
| `ui.exclusive` | medium | 独占 UI 模式 |
| `ui.widgets.edge_navigator` | low | 在插件自己的 QWidget 视口左侧创建带预览、滚轮导航和书签的历史刻度 |
| `ui.diff.review` | medium | UI 线程 `prepare = pool["ui.diff.review"]()` 绑定窗口、会话和主题；后台 `present = prepare(diff_text, title=标题, project_root=仓库根, details=可选纯文本)`；UI 线程 `present()` 显示，原会话失效返回 False。每插件、会话、项目复用一个工作台页，无独立弹窗。 |
| `ui.dialog` | low | 文件 / 目录选择、确认框、单行输入（跟随主题） |
| `ui.events` | low | 订阅 / 发布 UI 事件总线（主题切换 / 欢迎页刷新 / 全局对话报错 `conversation_error` 等） |


**打开插件自己的设置**

本机网关可声明 `ui.provider.connect_local`。在用户打开插件并完成本机模型发现后，在 UI 主线程调用 `connect_local(provider_name, models)`。服务商必须属于调用插件、使用 IPv4 回环端口且配置固定的 API 地址。只支持免密本地服务，不能传入账号密钥。只创建插件专属配置或更新其模型列表，已有手动设置返回 `manual`，非空新建、更新和无变化分别返回 `created`、`updated`、`unchanged`。不替换其他连接，不改变已有模型选择。反馈由插件在发起卡显示。

在清单中声明 `ui.settings.open`。返回浮动卡时如需关闭设置，再声明 `ui.settings.close` 和 `ui.card.show`。下面是互相独立的调用示例。

```python
jump = ctx["capabilities"]["ui.settings.open"]
jump(tab="workshop")      # settings-tab 注册的局部 ID
jump(section="config")    # 插件设置 → 本插件 → 配置
jump(section="perms")     # 权限
jump(section="about")     # 关于
jump(section="auto")      # 优先配置，其次权限，最后关于
jump()                    # 优先独立页中优先级最高的一页，否则同 auto
```

没有回调上下文时从 `drifox_zero.sdk` 导入 `caps_for`，用 `caps_for("ui.settings.open", plugin=PLUGIN_NAME, surface="ui")` 获取同一能力。调用前检查它是否可调用。插件身份由能力池绑定。`tab` 和 `section` 只能选一个，不能传宿主内部路由、其他插件名或系统页面。不存在的目标、不可用的宿主和非 UI 线程调用会返回 `False`。首次创建设置页遇到窗口拖动时，`True` 表示请求已排队，宿主恢复时会复查授权。重复打开保持页面可见。`pool["ui.settings.close"]()` 仅在本插件的设置页正显示时生效。

`pool["ui.card.show"](card_id)` 保持原来的开关行为。`pool["ui.card.show"](card_id, reveal=True, payload={"angle_id": angle_id})` 只展开调用方的卡，传入字典时调用页面的 `on_card_revealed(payload)`。返回成功后再关闭设置，避免跳转失败丢失当前位置。

独立页注册时传 `metadata={"fill_height": True}` 可占满可用高度。普通表单仍贴顶。使用 SDK `refresh_field_styles(widget)` 更新字段样式，`WebView.setSelectPopupStyle(combo)` 让单选菜单沿用指定组合框，传 `None` 恢复默认。

**复用历史消息刻度**

在 `plugin.json` 的 `capabilities` 数组中加入 `"ui.widgets.edge_navigator"`。例如，在插件的列表页创建刻度，并让列表选中行与刻度联动：

```python
def attach_history_rail(ctx, list_widget):
    # list_widget 是已经填好内容的 QListWidget，每项的 UserRole 存放稳定的字符串 ID。
    from PyQt5.QtCore import Qt

    create = ctx["capabilities"]["ui.widgets.edge_navigator"]
    rail = create(list_widget.viewport(), accessible_name="运行记录刻度")
    rail.set_items([
        {"key": item.data(Qt.UserRole), "title": item.text(), "excerpt": item.toolTip()}
        for item in (list_widget.item(i) for i in range(list_widget.count()))
    ])
    rail.itemActivated.connect(list_widget.setCurrentRow)
    list_widget.currentRowChanged.connect(rail.set_reading)
    rail.set_reading(list_widget.currentRow())
    return rail
```

在 Qt UI 线程创建控件。刻度由传入的视口持有，随视口缩放、隐藏和销毁。条目顺序与从零开始的索引对应，`key` 在列表内唯一并跨刷新稳定，`title` 和可选的 `excerpt` 都是纯文本。列表内容变化时重新调用 `set_items`，传空列表可收起刻度。长列表按可用高度自动合并，每组可用滚轮逐项预览。键盘聚焦刻度后，回车展开，方向键选择，再按回车跳转。

书签默认保存在控件实例中。插件可用 `set_bookmarks(keys)` 恢复已保存的 key，并监听 `bookmarkToggled(key, checked)` 写回自己的存储。主题或字号变化时，可在插件的样式刷新回调中调用 `rail.refresh_style()`。

页签徽标（任意元素挂到工作台页签，通过 ui.slots 注册）：

```python
# 宿主已声明 region "workbench:tab"（kind=badge），插件挂载条目：
registry["ui.slots"]("register", slot='workbench:tab', entry_id='my-badge', priority=0, payload='3', metadata={'tab_id': 'git-panel', 'tooltip': '3 条未读'})
# tab_id 必填 = workbench:page 的 page_id；同 tab 多条目 priority 高者生效；
# 插件卸载时条目自动清理并通知面板重挂
```

### 对话流 / 窗口

| ID | level | 说明 |
|---|---|---|
| `stream.subscribe` | medium | 订阅对话流事件（工具调用 / 结果 / 流起止 / 错误 / 上下文更新 / 会话切换） |
| `stream.errors` | medium | 订阅**宿主窗口**对话报错事件（结构化：窗口/服务商/模型/错误类型）。**全局监听**（所有窗口）走 `ui.events` 订阅 `conversation_error` 事件 |
| `window.focus_main` | low | 无参调用，恢复并激活主窗口，保留选中的标签。无窗口时返回 False |
| `window.active` | low | 当前活跃聊天窗口**对象**（要调它的方法时用这个） |
| `window.current` | low | 当前窗口的**语义快照** dict（只读字段：backend/session_id/project/workdir） |
| `window.host` | low | 宿主顶层窗口（弹窗 / InfoBar 的合适 parent） |
| `window.list` | low | 存活窗口 id 集合 |
| `window.events` | medium | 订阅 tab 切换等窗口级事件 |
| `window.workbench` | medium | 打开 / 刷新右侧工作台页；`page(key)` 取页面实例（插件对自己的页做原位操作） |

通过 `ui.events` 可以订阅文件导出完成事件。会话和项目均在本地文件保存后发布；选择上传时，事件在上传成功或失败后发布一次。`url` 在仅保存本地文件时为空。

| 事件 | 载荷 |
| --- | --- |
| `session.exported` | `session_id`、`project`、`title`、`message_count`、`format`（`markdown` / `json` / `html`）、`path`、`url` |
| `project.exported` | `project`、`path`、`url`，项目包内的 `project.json` 包含导出时的会话数 |

> **全局对话报错事件**：backend 在错误最终回传时同步发布 `conversation_error` 到 `ui.events` 总线（与窗口内 `stream.errors` 同源，payload 相同）。字段：`window_id` / `session_id` / `provider` / `model` / `message` / `error_type` / `timestamp`；`error_type` 粗分类为 `timeout` / `rate_limit` / `auth` / `network` / `unknown`。全局监听插件（如报错自动换模型）用它收所有窗口的事件，再按 `window_id` 调 `model.set` / `session.send` 定向处理：
>
> ```python
> bus = caps_for("ui.events")()
> bus["subscribe"]("conversation_error", lambda p: handle(p["window_id"], p["error_type"]))
> ```

### 跨前端窗口操作

Qt 与 Web 前端按需在清单和 `register_chat_frontend` 的 `features` 中声明各自的能力。
用 `api.desktop("describe")` 查询当前连接的动作。窗口动作均通过 `api.desktop` 或 Web 桥同名动作调用。

| 所需能力 | 动作与结果 |
| --- | --- |
| `window.active` | 同名动作返回选中窗口的 `{window_id}`，无窗口返回 null |
| `window.current` | 同名动作优先读取绑定宿主，否则读取选中窗口。返回 `{window_id, session_id, project, workdir}` 字符串字段或 null |
| `window.list` | 同名动作返回排序、去重的非空窗口 ID 数组 |
| `window.events` | 同名动作首次调用开始监听并返回 `{revision: 0, index: null}`。再次读取返回本连接累计切换次数和最近一次标签索引。退出或撤权时断开 |
| `window.focus_main` | 同名动作尝试恢复主窗口并返回布尔值，保留选中标签 |
| `window.workbench` | `window.workbench.open(key)`、`.refresh()`、`.collapse_if_auto()`、`.close_tab(tab_id)`、`.update_tab(tab_id, title)` 返回布尔值。参数均为具名字符串，更新和关闭限本插件 |

### 本地 Qt 窗口接口

只有本地 Qt 能力池提供 `window.host`、默认 `window.active()` 窗口对象、默认
`window.current()` 的 backend、`window.events(callback)` 回调和工作台的 `page`、`open_tab` 组件接口。
仅读字段时使用 `view=True`。

```python
snap = caps["window.current"](view=True)
snap["project"], snap["workdir"], snap["session_id"]

# 窗口对象：需要调方法时用
win = caps["window.active"]()
win._on_history_session_selected(index)
```

`stream.subscribe` 支持两种形态：

```python
# 列表 + 单一回调（按参数形状自行分派）
caps["stream.subscribe"](["stream_started", "stream_finished"], cb)

# 映射（同签名信号无法按参数区分时用这个）
caps["stream.subscribe"]({
    "stream_finished": on_finished,
    "error_occurred": on_error,
})
```

#### 流订阅的生命周期

`stream.subscribe` 返回已连接的名称列表。调用列表的 `.close()` 可提前断开本次连接，重复调用安全。其他视图用同一个回调建立的连接保持有效。能力提供者被替换或移除、权限被撤销、插件卸载时，宿主也会清理连接。`stream.errors` 继续返回布尔值，连接遵循相同的回收规则。已经进入 Qt 队列的事件仍可能送达。

需要在提供者重新上线后自动订阅时，可在 UI 主线程使用 `inject`。清单仍须声明 `stream.subscribe`。

```python
def bind_stream(ready):
    connection = ready["stream.subscribe"]("stream_finished", on_finished)
    return connection.close


stop = caps.inject(["stream.subscribe"], bind_stream)
# 视图提前关闭或改绑其他后端时调用 stop()
```

`inject` 等到该组能力全部可用时调用一次初始化函数。提供者下线时先调用清理函数，依赖重新就绪后再次初始化。撤权或卸载结束这次登记，重新授权后要从新实例的能力池重新登记。初始化和清理都应快速、同步地返回。实际用法见 [社区插件 Agent Trace 的采集器](https://github.com/martin98-afk/drifox-plugins/blob/main/plugins/agent-trace/ui/trace_collector.py)。在插件市场搜索「智能体轨迹」即可安装。主程序不再内置该插件。运行宿主集成测试时，可将 `DRIFOX_TEST_PLUGINS` 设为社区仓库的 `plugins` 目录。

### 插件管理 / 命令

| ID | level | 说明 |
|---|---|---|
| `plugin.read` | low | 已安装插件列表 / 元数据 |
| `plugin.entries` | low | 侧栏插件条目快照（已按常驻区 / 插件扩展弹窗分组，含 `pinned` 标记和卡片当前方位 `container`）、按条目激活、卡片方位迁移（仅 `card` 类）、`popout(kind, key)` 弹出卡片或前置独立窗口（`card` / `window`，成功返回 `True`）、读插件主题图标、固定标记读写。分组口径与主程序侧栏同源，插件不得自行重算 `is_system`。接管内置入口：在 `sidebar` 的 `metadata["replaces_builtin_entry"]="custom_plugins"` 即可替换写死的「插件扩展」行（位置与样式仍由宿主维护，条目不进常驻/自定义分组） |
| `plugin.config.read` | low | 读本插件自己的配置（env → 存储值 → `config_schema` 默认） |
| `plugin.config.write` | medium | 写本插件 `config_schema` 字段或 `config_keys` 声明的自管键 |
| `plugin.deps` | low | 查询本插件依赖安装状态（缺失清单 / 环境问题；安装仍由市场流程负责） |
| `plugin.control` | **high** | 按插件名重载组件、在主线程卸载 UI、停止网关及配对暂停和恢复文件监听 |
| `plugin.enable` | **high** | 启用 / 禁用其他插件：写启停配置 → 主线程全组件补载或清理 → `plugin_changed` 广播 → 刷新侧栏。返回 `{ok, name, enabled, reason}`，`reason` 区分 `missing` / `self`（拒绝对自身禁用）/ `protected`（核心插件不可禁用）/ `no_change` / `timeout` / `unavailable` / `error`（`detail` 带原始消息） |
| `command.read` | low | 命令列表、UI 命令名、注册版本和自定义快捷键 |
| `command.reload` | medium | 命令热重载与 UI 命令快捷键保存 |
| `sync.register` | **high** | 登记插件同步目录。按插件归属注销，监听随启停更新；重新启用后继续使用已保存的同步基准 |
| `team.read` | low | 团队成员、角色、运行状态与任务进度计数（只读） |
| `team.send` | medium | 向团队成员派发任务邮件（写对方邮箱） |
| `team.manage` | **high** | 管理团队与任务。成员工具审批由执行上下文提供当前 Leader 的身份，每个请求只允许一次决定 |
| `team.member.open` | medium | UI 从当前会话进入同队成员，或核验原信与运行归属后进入跨团队、已离队的发件人会话 |
| `team.session` | **high** | 团队面板的状态查询、创建、返回和离开，以及历史会话恢复、归档和进入成员会话 |

`command.reload` 提供单项保存和批量改绑，两者都返回保存是否成功。单项 `save_shortcut(name, "")` 恢复默认键。批量 `save_shortcuts(changes)` 以命令名为键，空字符串显式禁用原绑定，`None` 恢复默认键。批量更改一次写入 `shortcuts.json`，读取失败时保留原文件。保存成功后调用 `reload()` 刷新命令。

自绘设置页可在清单顶层声明 `"config_keys": ["provider", "state"]`。这些键不生成自动配置卡。`write(key, value)` 与 `write({"provider": "one", "state": {}})` 都会先校验全部键，再合并保存一次，成功后逐键发布 `plugin.config.changed`。`read(key, default)` 读取单项，`read()` 可同时读取表单生效值和已保存的自管键。读写仍需分别声明对应的配置能力。

`caps["plugin.control"]()` 的 `suppress_watcher(duration=180.0)` 接受有限的非负秒数。安装流程应在 `finally` 里配对调用 `resume_watcher()`。每次恢复只释放当前插件实例的一次暂停，不能结束其它插件的安装或宿主配置同步。实例释放时宿主清理其持有的暂停，监听器也会检查超时和撤权。

### 存储

| ID | level | 说明 |
|---|---|---|
| `storage.data_dir` | low | 插件持久化数据根目录 `<app_data>`（插件自拼 `plugin_data/<name>/` 自用） |
| `secret.read` | medium | 读本插件自己的凭据（系统密钥库，account 自动带 `plugin:<name>:` 前缀）；`fallback_config_key` 可兼容旧明文配置并懒迁移 |
| `secret.write` | medium | 写本插件自己的凭据（空串 = 删除；密钥库不可用时返回 False，不落明文盘） |

> **大部分插件不需要直接用这两条**：`config_schema` 里 `"type": "password"` 的字段由
> `PluginConfigStore` 统一管理，明文存本插件 `config.json`（用户决策不使用系统密钥库；
> 钥匙串时代的旧值首次读取时自动迁回明文并清理）。`secret.*` 只给「凭据不属于任何
> config 字段」的场景用。
| `storage.db` | **high** | 通用数据库执行权限（受限代理：表名须 `plugin_<name>_` 前缀，禁 ATTACH/PRAGMA/VACUUM） |

只给根目录：CapabilityPool 的 provider 全局共享、调用不传插件名，per-plugin
目录隔离没有现成机制。目录约定与 E1 配置契约（`plugin_data/<name>/config.json`）
一致。

`storage.db` 给的是**受限代理**（`PluginDBProxy`）而不是 `DatabaseManager` 句柄：
插件表与主程序表共用一个库，直接给句柄等于把 `sessions` / `messages` 等业务表
一并交出去。代理做了两道约束：

1. 语句白名单：只允许 SELECT / INSERT / UPDATE / DELETE / REPLACE / CREATE / DROP /
   ALTER / WITH 开头的单段语句；ATTACH / DETACH / PRAGMA / VACUUM / LOAD_EXTENSION
   一律拒绝（这几个能绕过表名前缀约束，甚至读写文件）。
2. 表名前缀：语句里出现的表名必须带 `plugin_<name>_` 前缀，`sqlite_*` 系统表拒绝。

```python
db = caps["storage.db"]          # PluginDBProxy
db.execute(f"CREATE TABLE IF NOT EXISTS {db.table('task')} (id TEXT, body TEXT)", ())
db.query(f"SELECT * FROM {db.table('task')} WHERE id=?", ("t1",))
```

定位是**防手滑**而非防恶意：插件在本机是可信代码，真要绕过的人可以直接 import
sqlite3 自己开库（这也正是把它标 high 的原因）。

### 基础（恒放行）

| ID | level | 说明 |
|---|---|---|
| `state.kv` | none | 窗口级 KV 存储（插件自己的沙箱，不触达宿主状态） |
| `plugin.log` | none | 带 `plugin=<name>` 前缀的 logger（日志可归因） |

这两个不参与声明裁剪。

### 进程级 / 配置

| ID | level | 说明 |
|---|---|---|
| `cache.purge` | low | 清理主程序进程内 LRU 缓存（HTML 渲染 / token 估算 / grep 编译） |
| `config.read` | medium | 按 key 读主程序配置项（非敏感标量） |
| `config.write` | medium | 按 key 写主程序配置项（仅已声明项；密钥类字段一律拒绝） |
| `process.policy` | **medium** | 为插件自己的 PTY 准备命令与沙箱参数（`prepare(command, cwd, workspace)`），按宿主配额创建进程组（`create_job()`）。支持 UI 和工具两侧。 |
| `process.start` | **high** | 启动后台进程（argv 数组、无 shell；宿主退出即全杀） |

`process.start` 启动的进程**绑定宿主存续期**（2026-10 定稿）：每个进程入专属
kill-on-close Job（Windows），宿主退出 / 崩溃 / 被杀时内核自动树杀，不会残留
孤儿进程；插件被禁用或卸载时，主程序立即回收该插件名下全部进程（禁用/卸载前
杀，防插件目录文件占用）。管控面：

- **首启确认**：每插件会话内首次启动弹窗（展示插件名与命令），用户同意后本
  会话内不再询问；拒绝后本会话内该插件一律拒绝（防骚扰式重试），重启主程序
  可重置授权。无 GUI（headless/测试）跳过确认；
- **限额**：单插件最多 8 个后台进程，全局最多 32 个，超限直接拒绝；
- **env 白名单**：子进程只继承宿主环境的白名单子集（PATH/TEMP/系统路径等，
  见 `process_registry.ENV_WHITELIST`）+ 插件 `env` 参数显式增量；宿主密钥类
  环境变量（API key 等）不泄漏给插件启动的进程。

只收 argv 数组（字符串直接 TypeError，杜绝 shell 注入面）；stdout/stderr 丢弃。
要输出回传与审批的一次性命令走工具插件的 command 工具，别用这个：

```python
from drifox_zero.sdk import caps_for

start = caps_for("process.start")
info = start(["magpie", "web", "--no-open"],
             env={"MAGPIE_WEB_KEY": "some-key"}, name="magpie-web")
# info == {"pid": 12345, "name": "magpie-web"}
```

`config.read` 刻意**不**返回整个 `Settings` 对象——那等于把 `model.config` 才该给的
明文密钥一起交出去。按 key 取，且密钥类字段（key / token / secret / password /
credential）一律拒绝并记 warning：

```python
from drifox_zero.sdk import caps_for

read = caps_for("config.read")
hosts = read("marketplace_allowed_git_hosts", default=[])
assert read("api_key", default="X") == "X"  # 密钥类字段被拒，回落 default
```

### 逃生舱

| ID | level | 说明 |
|---|---|---|
| `host.raw` | **high** | 裸 `main_widget` / `backend` 对象引用 |

理论上没有插件需要它。若实施中发现某插件必须声明 `host.raw`，说明池的能力建模有缺口，应补能力而不是走后门。

---

## 5. 给服务插件增加能力

普通扩展使用自己的 `service.<插件名>:<操作名>`，发布与消费双方都要声明准确的 ID。参考[服务示例](#plugin-services)。

分发插件发布跨入口的通用能力时，需要在自己的清单和入口完成以下步骤。

1. 在 `system_services.provides` 登记能力等级、说明和使用入口。以 UI 读取操作为例。

```json
{
  "mycap.read": {
    "level": "low",
    "summary": "读取当前展示名称",
    "surfaces": ["ui"],
    "flags": ["guard", "factory"]
  }
}
```

2. 在本插件的 `services/__init__.py` 的 `register_system` 中注册对应的 provider。provider 会收到调用方的 host，可选第二个参数为本次能力上下文。只返回具体操作或只读快照。

```python
def _read_title(host, ctx):
    def read():
        return host.windowTitle() if host is not None else ""

    return read


def register_system(services):
    if services.surface == "ui":
        services.register("mycap.read", _read_title)
```

3. 在消费插件的 `capabilities` 里声明 `mycap.read`，通过能力池读取。注册表拒绝其他插件替换这个 ID。对带副作用的动作，在发布端完成校验、执行和必要的状态同步。
4. 补充边界测试，覆盖未授权、停用、替换和异常清理。运行 `pytest tests/plugins/test_capability_provider_contract.py tests/plugins/test_zero_boundaries.py`。更新文档与离线开发包。

## 5b. 发布 SDK 符号

需要导入时即可使用的类型、枚举、常量、纯函数或可继承基类时，在所属插件的 `services/api.py` 里用 `exports` 列出成员，用 `services.interface` 发布。将 `system_services.sdk` 的公开名称映射到 `接口名.成员名`。引擎只索引这些声明，不保存任何应用类名。含窗口、会话或工具执行状态的操作仍从能力池取得。

| 级别 | 约定 |
| --- | --- |
| `stable` | 发布者在 `system_services.stable` 中明确列出。变更签名或语义时同步记录迁移说明 |
| `provisional` | 临时公开的接口。使用前核对当前版本的实现和签名 |

使用 `drifox_zero.sdk.sdk_stability(name)` 查询级别。运行 `python tools/check_sdk_imports.py` 检查导入，`pytest tests/plugins/test_sdk_stability_contract.py` 验证实际解析，再运行 `python plugins/system-skills/skills/plugin-creator/scripts/sync_offline_testkit.py` 同步开发资料。

---

## 6. 排障

**`CapabilityDenied`**
按消息提示在 `plugin.json` 的 `capabilities` 里加 ID 后重载插件。

**声明了但拿不到**
检查加载期日志：typo（如 `session.Read`）、已删除能力或不存在的组通配会在插件加载时直接产出 `[CapabilityManifest] 未知能力 ID` warning（manifest_warnings，随 PluginInfo 可见），无需等运行期。也可用 `caps.names()` 打印实际放行的清单对照。

**兼容期怎么退出**
把插件的 `api_version` 提到 2 并补清单。宿主侧将来若想把默认版本从 1 提到 2，只需改一处默认值，无需逐插件改。

**审计日志**
每次某能力首次被访问记一行：

```
[CapabilityAudit] plugin=my-plugin cap=session.read level=medium
```

`high` 级记 WARNING。用来发现"声明了没用"或"悄悄用了没声明"。

---

## 7. 没有 ctx 的时候：caps_for

后台线程、工具 impl、hook 里拿不到卡片 context，但仍要取能力。统一用 sdk 的
`caps_for`，**不要**再自己 `ensure_registered` + `build_pool(host=None)`：

```python
from drifox_zero.sdk import caps_for

writer = caps_for("input.write")          # 未授权 / 未注册 → None
if writer is not None:
    writer("/persona-creator")

# 要多个能力或想判 in，用 pool_for
from drifox_zero.sdk import pool_for

pool = pool_for()
if pool is not None and "session.read" in pool:
    snap = pool["session.read"]()
```

**host 由宿主解析**（`plugins/extension_host/capabilities/resolve.py`）：插件绑定的窗口
（卡片 ctx 建立时登记）→ 活跃窗口。所以后台线程里 `window.current` /
`session.read` / `input.read` 这类吃 host 的能力能拿到真实窗口，不再恒为 None。

授权口径与 `ctx["capabilities"]` 完全相同（同一条 `resolve_declared`）：走
`caps_for` 拿不到声明外的能力。参数可显式传 `plugin=` / `surface=`，缺省从
调用方文件路径推断（`plugins/<name>/tools/` 与 `hooks/` → tool surface，
其余 → ui）。

**hook 里的 surface 口径**：hook 跑在引擎事件上下文，无窗口，host 语义与
tool 池（host=None）一致，因此 `hooks/` 调用点推断为 tool surface，
`mcp.call` / `lsp.query` / `net.upload` / `subagent.run` 这类 tool-only
能力在 hook 内可直接 `caps_for` 取到。代价：ui-only 能力（`ui.notify` /
`input.write` 等）在 hook 内拿不到——hook 确实需要它们时显式传
`caps_for("ui.notify", surface="ui")`。

排查用：`declared_for()` 返回该插件已解析的能力清单。

## 8. 检查工具

```bash
# 报告插件越界 import（默认只告警）
python tools/plugin_import_guard.py

# CI：有违规即失败
python tools/plugin_import_guard.py --strict

# 审计差集报告：实际使用 vs 声明（兼容期插件给出建议清单）
python tools/capability_report.py
python tools/capability_report.py --since 2026-10-23   # 只看指定日期后，排除升级前历史
python tools/capability_report.py --json              # 机器可读
```

报告四类差集：兼容期插件的建议声明清单（实际使用 - 恒放行项，可直接照抄进
plugin.json）、已声明但从未使用（可从清单删）、用到声明外能力（异常，出现
即说明存在绕过路径）、本地未安装但日志有使用的孤儿。日志跨插件升级前后时
务必加 `--since`：兼容期（全量放行）时期的使用记录会污染差集判定。

普通扩展可以使用 `drifox_zero.sdk`、当前入口的注册 API 和声明过的能力。插件内实现采用相对导入。

## 前端插槽（ui.slots）

在清单 `capabilities` 中声明 `"ui.slots"`。这是 UI 入口的高权限能力。前端决定提供哪些槽位、如何显示和回收控件。插件在 `register_ui` 中获取能力，按本次查询结果挂载。SDK 的 `caps_for("ui.slots", surface="ui")` 也解析到同一能力。

```python
def register_ui(registry):
    slots = registry["ui.slots"]
    available = {row["id"]: row for row in slots("list")}
    if "footer:stat" in available:
        slots("register", slot="footer:stat", entry_id="my-plugin:status",
              provider=lambda ctx: {"text": "生成中"} if ctx.get("streaming") else None)
```

- `list` 返回各槽位的 `id`、`kind`、`description`、必填参数 `required` 和选填参数 `optional`。不返回其他插件的回调和控件。不同前端提供的集合可以不同。
- `register` 接受槽位、条目 ID 和该槽位声明的参数。身份来自能力池，不能传 `plugin_name`。同一槽位中已占用的条目不可抢占。同一插件可用更高优先级的设置卡替换自动配置卡，撤销后恢复。菜单的目标位置和设置卡的分区由槽位确定。
- `slots("unregister", slot="footer:stat", entry_id="my-plugin:status")` 仅撤销同一作用域的注册，撤销成功返回真。卸载、重新加载、子作用域关闭时自动清理。新建视图会使用最新注册，已构建的设置页等静态视图在下次构建时更新。
- Qt 要求在主线程注册和撤销。入口不会提供旧的逐控件注册方法。使用 Python 回调和控件工厂的插槽适用于原生 UI 插件，不直接暴露给网页脚本。

| Qt 槽位 | 主要参数 |
| --- | --- |
| `sidebar`、`toolbar:input` | 侧栏用 `label`，按钮可指定 `tooltip`、`position`。交互回调用 `on_click` |
| `toolbar:composer_tray`、`drawer:composer` | `payload` 分别为控件工厂、抽屉控制器工厂 |
| `menu:message_card`、`menu:tab`、`menu:input_area` | `label`、`action_func` |
| `settings:plugins`、`settings:llm`、`settings:common`、`settings:appearance`、`settings:update`、`settings-tab` | `title`、`widget_class` |
| `workbench:tab` | 徽标内容 `payload` 和目标页签 `metadata["tab_id"]` |
| `welcome:tab`、`welcome:action` | 标签用 `label`、`render_func`，动作用 `handler` |
| `message:content`、`message:inline`、`input:mention` | 分别用 `render_func`、`widget_class`、`list_func` |
| `footer:stat`、`footer:action` | 统计用 `provider`，操作可传 `on_click` 和 `role` |
| `workspace:page`、`titlebar:widget` | 页面用 `title`、`widget_class`，标题栏用 `widget_factory` |
| `window`、`card:floating` | `widget_class` 创建内容，浮动卡还需要 `container`。可通过卡片的 `metadata.primary_entry` 派生侧栏或标题栏入口 |
| `workbench:page` | `label`、`widget_class` 创建工作台页面。已有标签的徽标用 `workbench:tab` |
| `titlebar:tab`、`titlebar:list` | 常驻页签和配套列表，可关联卡片 |
| `message:tag`、`message:fence`、`message:factory` | 内联标签、代码块和消息控件工厂 |
| `identity:name`、`identity:avatar` | 消息显示名和头像 |
| `command`、`module`、`message:output`、`file:opener` | 命令、界面模块、输出模式和文件打开方式。文件接管还需要 `file.open` |

`slots("update", slot="card:floating", entry_id=card_id, metadata=metadata)` 原地替换卡片元数据，可用于更新角标。保留原来的 `primary_entry`，避免改变入口。其他槽位需要重建时先撤销原条目。

前端可通过 `declare_region` 增加通用区域并消费 `get_region_entries`。插件通过同一个入口传入 `payload`。界面注册由作用域统一回收，服务发布仍走服务契约。旧宿主需要重启以加载新能力目录。

## 可绑定的后端服务

| 服务 | 负责的操作 |
| --- | --- |
| `service.runtime_service:agent_runtimes` | 运行时枚举、会话选择与继承 |
| `service.model_service:model_selection` | 配置解析、服务商和模型匹配、历史模型定位 |
| `service.permission_service:approval_review` | 审核任务、来源、风险和影响预览。交互决定由 `session.interaction` 提交 |
| `service.tool_service:security_settings` | 执行模式、审批策略、快照统计与清理 |
| `service.session_storage:project_transfer` | 项目下载、恢复位置选择和文件恢复 |

前端负责展示、收集用户输入和安排界面刷新。替换前端时可以沿用这些服务，按使用范围在清单中精确声明。

## 跨窗口桌面会话（UI）

`conversation.activity` 提供 `subscribe(callback)`、`snapshot(limit)`、`sessions()`、`states()` 和 `subscribe_states(callback)`。最近 200 个活动只存在进程内。活动携带 event_id、window_id、session_id、title、timestamp、event_type、summary、call_id。按窗口和会话聚合，按 event_id 去重。sessions 返回当前存活的来源及等待中的请求 ID；states 返回活动表的 `session_id → 运行状态`（streaming/question/error，含切走后仍在后台运行的会话），subscribe_states 在活动表状态变化时通知 `{session_id, state}`。订阅随插件卸载断开。

`session.focus(window_id, session_id)` 校验身份后激活原标签。显式传入 `reopen=True` 时会按会话 ID 查找其现有窗口，或在新标签中打开已保存的会话。UI 版 `session.send(text, window_id=..., expected_session_id=..., attachments=[...])` 在入队及消费时核对会话，附件使用宿主原有的文件及图片处理链。`session.new` 和 `session.interrupt` 接受同一对定向参数。定向停止会立即触发用户停止操作。

`session.interaction` 是由 `session_service` 提供的高权限能力。已获授权的前端可以按客户端和会话读取提问与人工审批，无需显示原生卡片或切换桌面。参数 `window_id` 沿用已有名称，表示承载目标会话的客户端作用域。

```python
control = pool["session.interaction"]
target = {"window_id": scope, "session_id": sid}
pending = control("pending", **target)
# 在用户操作时保留当时展示的两个标识，不要套用新一轮的标识重试。
if pending.get("type") == "question_requested":
    text = ask_user(pending["questions"])
    result = control("respond", **target, request_id=pending["request_id"],
                     call_id=pending["call_id"], decision="answer", text=text)
elif pending.get("type") == "permission_requested":
    decision = ask_for_permission(pending["tool_name"], pending["arguments"], pending["workdir"])
    if decision in ("allow", "deny"):
        result = control("respond", **target, request_id=pending["request_id"],
                         call_id=pending["call_id"], decision=decision)
```

示例中的两个询问函数由前端实现。只有 `accepted` 为真才代表已接收决定。未找到挂起请求时返回空对象。`handled_by=review` 表示正在审核，此时只显示审核状态。转交人工后显示 `review_note` 和决策按钮。`handled_by=host` 兼容由旧宿主接管的审核。前端不能替用户自动放行或把过期决定重发给下一轮。独立客户端自己打开的会话仍可使用 `session.command` 的 `answer` 和 `permission` 操作。

`question.control.subscribe(callback)` 按会话广播提问生命周期（`asked` / `page` / `closed` / `focus`，payload 带 `session_id` 与提问发生时刻的 `asked_at`），后台会话（未弹提问卡）同样通知；`focus` 的 `active`（bool）表示用户焦点进入/离开当前提问卡（宿主自动聚焦不计，插件可据此暂停/恢复倒计时）；`snapshot(session_id=...)` 读取该会话挂起提问，`answer(text, window_id=..., session_id=..., call_id=...)` 按会话提交答案（后台会话需 `call_id` 与服务挂起载荷一致）；`countdown(seconds, session_id=...)` 只驱动当前窗口正在显示该会话的提问卡倒计时。`permission.control` 是高权限 UI 能力，`snapshot(window_id, session_id, call_id)` 返回当前人工请求，`answer(window_id, session_id, call_id, decision)` 提交一次 allow 或 deny。原审批卡与伙伴共用同一决策入口。

自动配置表单或 `plugin.config.write` 保存成功后在 `ui.events` 发布 `plugin.config.changed`，载荷为 plugin_name 和 key，可用 `plugin.config.read` 读取自己的生效值。
