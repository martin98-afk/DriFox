# DriFox 如何接入 drifox-zero

## 从哪里开始

独立开发从 [Zero 命令行](../../drifox-zero/README.md#用-zero-开发一个产品) 开始。安装 `drifox-zero` 后即可创建 Python、JavaScript、TypeScript、Swift 和网页前端插件。入口、依赖和前端可以分开替换。运行示例见 [ServiceProject 和 Pulse](../../drifox-zero/README.md#从一个入口运行多语言项目)。

`python cli.py plugin` 属于 DriFox 的 `plugins/cli`。服务模板、组合、检查、试载、回归用例、类型生成和调用均复用 `drifox_zero.dev`。DriFox 提供分发能力、SDK 导入约束、用户目录保护、Qt、工具、MCP 和安装链接。独立的 `zero inspect DIR` 查询项目服务，DriFox 的 `plugin inspect ID` 查询分发能力。`frontend` 提供标准网页资源和服务请求，DriFox 原生卡片仍使用 UI 扩展点。

跨语言界面可以从 [TypeScript、JavaScript 与 Swift 原生界面示例](managed-extensions.md#用目标语言直接开发界面) 开始。独立引擎负责 stdio 协议，宿主前端负责控件和可信原生视图的生命周期。

`main.py` 与 `cli.py` 负责指定分发根和选择入口。桌面进程在加载插件前还处理 macOS 分配器、日志隐私设置和多进程引导。`drifox_zero.application.launch` 按分发声明找到直接入口或交互管理插件，启动 `desktop`、`zero-desktop`、`cli` 或 `ui-preview`。运行时只依赖标准库的引擎可以单独安装，见[独立运行示例](../../drifox-zero/README.md)。

| 位置 | 负责的工作 |
| --- | --- |
| `drifox-zero/drifox_zero/` | 发现、依赖排序、能力池、作用域、事件、撤销、更新事务 |
| `plugins/foundation/` | 配置、应用路径、日志、状态、线程和事件调度 |
| `plugins/extension_host/` | 应用插件目录、配置和授权、组件加载器、文件监听、已安装扩展兼容 |
| `plugins/session_service/`、`plugins/event_service/`、`plugins/permission_service/` | 全局会话、统一事件、权限与审批 |
| `plugins/runtime_service/`、`plugins/model_service/`、`plugins/context_service/`、`plugins/hook_service/` | 运行时选择、统一模型、上下文与 Hook 管理 |
| `plugins/session_storage/` | 存储契约、引擎选择和数据库授权，历史与落盘由 `storage_backend` 等实现插件提交 |
| `plugins/tool_service/` | 工具登记、发现、资源生命周期和单次调用绑定，编排由智能体运行时负责 |
| `plugins/integrations/` | 外部平台契约、认证、同步和集成 |
| `plugins/qt_frontend/` | Qt 进程入口、单实例、事件循环适配、窗口与控件、主题、页面、布局、前端服务和现场刷新 |
| `plugins/interaction_service/` | 收集前端启动入口，路由浏览器和文档预览请求 |
| `plugins/cli/` | 命令行入口、单次执行和无窗口服务进程 |
| `plugins/frontend-gateway/` | 会话协议的标准输入输出和本机 HTTP 传输、客户端库 |
| `plugins/system-im/` | 取用会话能力，管理网关实例，向具体平台插件提供服务 |

高频 Python 操作可在插件激活时取出受保护的服务句柄。独立宿主支持 `ServiceProject.bind`。对不需要调用者身份的可信同步服务，见 [可撤销的直接绑定](../../drifox-zero/README.md#可撤销的直接绑定)。Node 宿主若要让受信的纯函数和宿主同进程运行，须单独授权具体调用链与源码版本。见 [高频调用](../../drifox-zero/README.md#高频调用)。DriFox 默认的跨语言授权只适用于独立进程。

### 谁可以调用什么

- 普通插件把 `capabilities` 写进 `.drifox-plugin/plugin.json`。在回调中取 `ctx["capabilities"]`，或在 `services/__init__.py` 用 `apply(ctx)`、`register_services(pool)` 声明服务。服务身份绑定到本次加载的插件。
- SDK 公开类型和静态函数由各发布者在 `system_services.sdk` 逐项列出，再通过 `drifox_zero.sdk` 惰性解析。内部运行时接口必须由发布者提供，调用方清单要声明准确的服务 ID。跨插件引用不得从对方的 Python 实现模块取类或全局单例。
- 同一插件内部可以用相对导入拆分模块。运行时长期依赖由 `dependencies.py` 保存惰性服务引用，调用时按有效的作用域解析。旧实例卸载后，其能力池和旧回调失效。
- 随包扩展通过 `drifox_zero.sdk.use("service.<提供方>:<操作>")` 绑定运行时服务。带加载实例标记的工具、运行时组件和 UI 包会在取得引用时绑定当前权限。提供方换代后，仍在运行的调用方可以继续使用该引用。调用方卸载、试载失败或撤权后，旧引用即使从未调用过也会失效。重新授权后需要重新取用。
- UI 注册失败时，加载器可显式恢复原模块并重新登记。仅模块名相同的新包无法继承旧引用。未安装的试用页面不能通过这条路径取得正式服务。没有组件加载标记的普通 Python 导入沿用原有插件级绑定。
- 只有启动时指定的分发根下通过路径校验的插件能发布系统接口。第三方插件写入同名清单不会获得这项权限。已安装扩展的旧 SDK 映射由 `extension_host/loaders/legacy_sdk.py` 在该扩展的模块内提供，范围仅限支持的符号。全局解释器不安装旧包或旧路径别名。使用旧日志接口的已安装插件可读 `LOG_ROUTES` 的不可变副本。它由 `extension_host` 通过清单声明的 `service.foundation:log_routes` 获取，不授予初始化宿主日志的权限。
- `drifox_zero` 中不登记任何应用的具体业务名称。服务、组件类型、入口、能力目录以及各入口的主线程要求都由清单提供。能力池限制接口的使用范围，无法隔离具有进程内执行权限的恶意代码。

### 随包插件按需发布模块成员

随包插件在 `services/api.py` 中逐项选出要公开的模块成员。下面节选了 `approval_backend` 通过权限管理插件提交的两个接口。实际登记时必须提交清单中声明的全部实现，重复或遗漏都会使本次登记失败。

```python
def register(services):
    publish_module = services.local_interfaces(register)
    publish_module("broker_api", "..interaction.broker", "ApprovalBroker")
    publish_module(
        "session_interaction_api",
        "..interaction.session",
        "SessionInteraction",
        internal_build_deny_message="_build_deny_message",
    )
```

模块路径必须写成字符串字面量。`.helpers` 指当前插件的 `services/helpers.py`，`..interaction.broker` 从当前插件根查找。引擎根据本次登记事务和已加载的入口核对插件身份，拒绝绝对模块名和超出插件的相对路径。登记函数只能在本次同步回调的线程使用。跨插件依赖仍要在清单中声明并经过能力池。

首次读取时才导入实现。每次读取按白名单查询当前属性，关键字左侧是公开名，右侧是实现成员名。需要创建实例、按平台选择实现或动态读取 `__all__` 时，继续用 `services.interface(action, factory)`。修改接口后，热更新会重新登记当前插件。登记失败时保留原批次，停用插件后旧调用也会失效。

### 目录事务和异步挂载

同批更新时，目录入口若声明了已经就绪的服务依赖，加载器会在候选表中先执行依赖回调。提交前会重新检查源码、清单、依赖实例和授权。入口抛错时继续提供旧服务，已登记的候选清理动作会执行。应使用 `ctx.effect` 推迟外部动作。尚未就绪的依赖和底层 `pool.inject` 仍按提交后的通知启动。

独立宿主可以使用 [异步目录接口](../../drifox-zero/README.md#从目录加载异步插件)。同一批同步和异步服务共用能力池与候选表，入口通过后再发布。用 `await manager.start_async()` 启动，`await manager.reload_changed_async(names)` 定向更新，退出时用 `await manager.aclose()` 等待清理。直接异步挂载的配置重启也保留旧实例至候选提交。独立进程可用 `drifox_zero.run(main())`，已有循环直接等待异步接口。Qt 和现有同步目录入口保持原有调用方式。

独立引擎在清单及启停状态不变时复用依赖顺序。相同目录的单文件快照在提交前仍检查原始内容。候选若必须先申请外部资源，可用 [`ctx.on_rollback` 登记补偿动作](../../drifox-zero/README.md#试载失败时补偿外部操作)。仅撤销该次试载取得的资源，避免覆盖其他实例的改动。

最新结果见[原生 asyncio 与磁盘换代实测](../../benchmarks/zero-speed.md)。此前的复测步骤、失败恢复及适用范围见[异步目录和重启对照](../../benchmarks/zero-next.md)及[上一轮 Cordis 4 对照](../../benchmarks/zero-cordis.md)。

插件挂载、试载和退役时，受管任务不能等待自身更新、重新绑定或卸载。调用前会抛出 RuntimeError，避免等待自身退出。由宿主发起这些操作，插件可通过取消信号完成收尾。普通绑定方法由界面事件总线弱引用。对于不支持弱引用的槽对象，使用插件名登记并随插件卸载退订，或者显式调用 unsubscribe。

### DriFox 桌面实际使用的能力

桌面插件监听器将服务变更交给 `extension_host.builtin_reloaders._reload_services`，由 Zero 的 `reload_services` 试载、核验契约和提交。候选未通过时保留仍获授权的旧服务。能力池负责定向撤权和依赖重绑。独立 Qt 视图和原生 Qt 搭配后台进程的模式共用进程监管器，具体绘制、输入和窗口生命周期由 [Qt 前端](plugin-reload.md) 负责。

前端网关已经使用 [Python 上下文管理器](../../drifox-zero/README.md#用-python-上下文管理器管理资源)。`frontend-gateway` 在 `pool.inject` 的当前绑定上调用 `ready.enter_context(open_transport(...))`，在该绑定结束时关闭监听器、连接和后台线程。手动调用返回的 `close` 仍有效。回归测试 `tests/plugins/test_scoped_python_resources.py` 使用随机分配的回环端口检查重载前后能否连接。

独立宿主的 `PluginManager` 异步目录接口、事件循环选择和依赖排序缓存只影响使用这些路径的调用。桌面仍由 Qt 分派界面事件，普通聊天、模型请求及旧插件不会自动改成这些执行方式。`ctx.on_rollback` 适用于仍在试载的上下文。提交后运行的底层 `pool.inject` 通知不能撤销整批提交。

### 定向撤权与重试

定向重扫会比较插件来源、启停和加载门禁、能力清单及 `system_services.uses` 请求的契约集合。移除契约时，已取得的相应操作同步失效。重新声明后需要重新取值。只调整契约顺序、重复列出同一契约或修改无关元数据不会触发这次授权重算。服务实现换代仍按组件规则单独处理。

按插件名查询、撤权和卸载时，注册表通过弱引用索引找到该插件的常驻、试载、运行时和分支作用域。跨入口取值仍由发起方负责释放。运行 `pytest -s tests/perf/test_scope_lookup.py` 可以对比没有其它插件和另有 4096 个插件、分支及随包清单时的开销。

若同批源码有一份未通过检查，修复后只需保存问题文件。监听器在文件数和字节预算内优先处理本次保存，再处理同批待重试文件。提交前会重新读取内容并核对基线。预检发现已加载模块的结构不兼容时，回执会带有 `reason=incompatible_structure`、`reason_detail`（如 `import_changed` / `initialization_changed`）、相对文件名和行号。模块顶层 `from ... import` 与已加载模块的普通 `import` 可按绑定增量更新，不会执行新的导入。旧实例继续工作，尚未导入的模块保留惰性加载。

### 服务重载时如何处理旧调用

普通插件的每次 `services` 加载都拥有私有包。加载器记录本代入口、命名空间和实际导入的子模块，包括首次调用时才导入的文件。试载失败只清理候选包，旧服务继续可用。卸载按记录逆序释放，跳过已被替换的模块。服务源码检查和执行使用同一份按 Python 编码声明解码的文本。

通过能力池取得受保护的异步命令后，如果在第一次 `await` 之前发生撤权、换代或卸载，调用会抛出 `CapabilityDenied`。同步函数返回的尚未启动的原生协程也遵循这条规则。声明了 `factory` 的能力在交付命令字典或只读接口时复核授权，保存下来的命令仍绑定原来的作用域。重新授权后请从新池取值。

首次按清单建池时，引擎先在注册表锁外获取插件管理器，让并行启动的服务可以完成发布。随后在同一把锁内检查运行时版本、读取清单和创建能力池。如果等待期间注册表已重置或运行时服务已换代，引擎重新查询管理器。跨入口建池与撤权同样遵循这个顺序。可运行 `pytest tests/plugins/test_capability_declared.py` 验证。

普通进程内服务可以在任务开始时调用 `release = pool.hold_reload()`，在任务收尾和交付完成后调用 `release()`。DriFox 宿主合并同一目录、同一清单下的服务源码保存，等最后一个任务释放后重新读取磁盘并复核权限。释放函数可重复调用，分支关闭时自动释放。其他服务、界面组件、清单变化、停用和卸载都无需等待。

已经开始的操作和外部 `Task`、`Future` 仍由创建方负责取消。插件可在启动时取得专用的取消或解绑函数，交给 `pool.on_dispose` 或 `ready.on_dispose`。清理阶段再调用已失效的能力可能失败。

可用 `pytest drifox-zero/tests/test_service_modules.py tests/plugins/test_capability_deferred_actions.py` 验证换代与延迟调用，用 `pytest -s tests/perf/test_service_module_retirement.py` 比较不同宿主模块数下的单服务重载耗时。

### 替换前端

入口在首次发现插件前调用 `configure(root, mode=...)`。Qt 插件的 `system_services.modes` 包含 `desktop`、`zero-desktop` 和 `ui-preview`。`zero-desktop` 通过两个 Zero 契约装配原生 Qt 与扩展宿主，见[独立预览与验证](zero-desktop.md)。命令行以 `cli` 模式启动，即使分发目录保留了 Qt 源码，也不加载该前端。服务声明中的 `ui` 表示能力池的调用范围，后台运行时也可以访问其中的会话和事件服务。

`foundation` 提供线程、定时器及事件派发。Qt 入口负责安装事件循环适配器，由 `qt_frontend/session_client.py` 将会话事件转为 Qt 信号。无窗口入口依靠同一调度接口等待任务。需要更换客户端时，先看[前端协议和可选角色](frontend.md)。只处理会话的客户端通过 `session.command`、`session.state` 和 `session.events` 即可接入。

### 会话如何到达 IM

1. `session_service/services/__init__.py` 发布 `session.background`。窗口切换、聚焦和 `session.lifecycle` 由 `qt_frontend` 提供。后台会话可以独立于所有窗口运行。
2. `system-im/services/__init__.py` 用 `pool.inject` 等待 `session.background`、`ui.events` 和 `plugin.config.read`，就绪后由网关管理平台连接。设置卡的重新挂载不需要重建连接。
3. 平台插件声明所需的 `service.system-im:register_platform` 或 `service.system-im:send` 等具体操作。只有实际使用的操作才需要出现在清单里。
4. 上游停用时，下游绑定先释放。依赖恢复后使用新一代服务。仅修改 Qt 外观时不重新发布会话和 IM 服务。

例如，一个读取平台名称的普通插件可以提供自己的只读查询服务。清单须同时声明要调用和要发布的服务。下面的两个文件放在 `plugins/example-status/` 或用户插件目录的 `example-status/` 内。

```json
{
  "name": "example-status",
  "version": "1.0.0",
  "api_version": 2,
  "components": {"services": true},
  "capabilities": ["service.system-im:platform_labels", "service.example-status:names"]
}
```

```python
# services/__init__.py
inject = ["service.system-im:platform_labels"]


def apply(ctx):
    labels = ctx["system-im:platform_labels"]
    ctx.provide("names", lambda: [label for _, label in labels()])
```

其他插件可以声明和取用 `service.example-status:names`。不要把一个不受限制的注册表对象转发给调用方。

### 社区插件接入 0.8.0

新插件从 `drifox_zero.sdk` 导入公开类型，直接使用当前回调注入的 `ctx["capabilities"]`。没有回调上下文时，使用 `caps_for` 或 `pool_for` 指明调用入口。能力池中的 `agent.read` 是智能体管理器。使用 `engine.stack` 创建会话时由宿主绑定工具资源，插件不接触执行器。

| 能力 | 入口 | 约束 |
| --- | --- | --- |
| `plugin.config.reset` | UI | 仅清除本插件保存的配置并广播变更。批量写入使用 `plugin.config.write(dict)`，每个变更事件附本次的 `keys` |
| `plugin.tools.manage` | UI | 高权限。查询本插件的工具是否注册，传入 `enabled` 切换本插件工具组件。启用失败时恢复原选择 |
| `log.routes` | tool | 返回日志分流名，不读取日志内容 |
| `platform.status` | UI | 仅返回本插件注册平台的运行和连接状态，未注册或 IM 不可用时返回空值 |
| `ui.post`、`ui.tray.notify` | UI | 投递到 Qt 主线程或发送系统托盘通知。已撤权的排队回调不再执行 |
| `project.roots`、`ui.welcome.refresh` | UI | 按活动窗口优先返回去重的项目根路径。只能刷新本插件正在显示的欢迎页 |

`ui.card.show(id, reveal=True, payload=data)` 可从 UI 或工具展开本插件的浮动卡片，卡片通过 `on_card_revealed(data)` 接收参数。工具线程得到 `{"submitted": true}` 只表示请求已排队，实际交付前再核验窗口和授权。UI 单参数调用保持切换显隐的行为。`ui.card.hide(id, global_scope=True)` 限制在本插件的卡片。

网关把平台定义放在 `services/`，注入 `service.system-im:register_platform` 并向引擎返回注销函数。需要保存群消息时可选注入 `service.system-im:capture_group`，仅传递消息字段。重新加载设置卡不影响连接。定时任务分别声明 `service.system-im:sessions`、`service.system-im:platforms` 和 `service.system-im:send`。平台凭据通过本插件的配置能力一次写入，IM 按批次重建一次适配器。

### 窗口组件如何发布服务

窗口相关的操作随 `ui` 入口注册和撤销。历史面板发布 `service.history-manager:history`，工作树发布 `service.worktree-manager:worktree`，子代理发布 `service.system-subagent:subagent_session`。发布者和使用者都要在各自清单的 `capabilities` 里写出完整 ID。

发布者在 `register_ui` 内调用 `registry.publish_service(cap_id, pool_for(surface="ui"), instance, methods=(...), properties=(...))`。`methods` 列出可调用的方法，`properties` 列出可查询的属性。调用方可用 `caps_for("service.history-manager:history", surface="ui")` 获取操作入口，先检查是否可用，再调用 `history("refresh")`。组件卸载后旧入口失效，长期使用时用 `pool.inject` 订阅或在操作前重新取值。旧版 `register_service` 仅用于兼容没有迁移的 UI 扩展。

## 桌面跨进程能力池

桌面启动时，`backend_host` 通过 `system_services.launch_scopes` 注册生命周期。主进程的 Zero 从随包清单生成一份部署表，用 `socketpair` 将它交给 `--backend-worker`。在打包模式下复用当前可执行文件。两端各有本地注册表和调度器，部署表决定哪些实现对另一端可见。双方先接通调用，再启动后端插件。窗口关闭只撤销所属客户端，桌面进程退出时结束执行进程。

桌面主进程负责加载、迁移和保存 `app.config`，并提交 `cache/app_state.json` 的修改。执行进程在启动插件之前通过 `service.foundation:preference_owner` 获取配置快照，再接收增量。执行进程的 `Settings.save()` 只提交改过的配置项和各项版本，主进程拒绝过期的同项修改，并返回当前值。模型选择等 LLM 配置变更会在保存前通知执行进程。同步元数据、账号绑定和凭据存储策略留在主进程。

临时状态按键提交，读取时检查文件是否已替换。`save=False` 暂存的键在下一次保存时一起提交。独立 CLI 没有桌面连接，写入时与桌面共用文件锁，在锁内合并不同配置项，再原子替换文件。云同步合并、同步元数据落盘和本地备份恢复也使用同一配置文件锁。

### 桌面存储归属

桌面主进程在启动执行进程之前绑定客户端角色。只有执行进程可以打开会话库、迁移旧安装数据、维护 WAL 和写入正常退出标记。主进程通过 `service.session_storage:prepare` 确认就绪，通过 `queries` 和 `history` 获取按值传递的记录。断线后请求失败，客户端不会打开本地库。独立 CLI 和单进程嵌入场景由当前进程持有存储。

常规桌面执行进程在 Qt 单实例检查通过后启动，重复启动仍只通知已有窗口；只有旧安装首次迁移需要在读取配置前完成。单实例开关关闭时保留多个桌面并行模式。各执行进程在数据目录旁登记由操作系统自动释放的租约，在同一短期文件锁下串行迁移和退出标记决策。前端最后一次提交仅负责刷盘，不写正常退出标记；最后一个正常结束且没有异常租约的执行进程才能写标记。异常退出留下租约，下一次无活跃执行进程的启动会清理旧租约并执行完整性检查。退出保留单实例锁直至执行进程收尾。此租约协调仅针对桌面执行进程，不改变独立 CLI 接入方式。

历史、标题、置顶、项目、归档和导入导出操作在后端按会话 ID 或项目名执行。每条桌面连接订阅一次历史版本，窗口收到新版本后刷新投影。手动改名与用户编辑标记一起提交，迟到的自动标题不能覆盖手动标题。项目归档和导出读取完整成员列表，清理时在同一事务核对成员并删除关联记录。成员已变化或查询失败时保留项目，界面按后端返回的结果更新。

插件的 `storage.db` 沿用原有授权和表名前缀检查。后端再次验证操作，前端无法取得连接或仓库对象。内置浏览器通过 `service.system-browser:library` 在后端维护独立的 `browser.db`，仅接受浏览器自己的书签、历史、下载、密码公开索引及路径请求。密码本体仍由系统钥匙串管理。

运行 `QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -q tests/plugins/test_storage_process.py` 验证桌面和执行进程。测试使用临时用户目录、两个窗口客户端和两次独立启动，检查前端 Python SQLite 连接、数据库文件访问、后端写入进程、版本通知、断线与重启后的数据。

扩展宿主通过 service.foundation:file_transaction 合并插件配置。锁覆盖读取、合并和原子替换。不同进程修改不同键时，两边都能保留。配置迁移保留关闭的开关、零和空集合。损坏文件分别保留，写入失败时原文件保持不变。调用方修改读取结果后仍需显式提交。应用临时状态在读取失败时保留待写入项，下一次保存时重试。

### 会话同步

每个前端进程只转发一次 `session:turn_ended`。同进程运行时直接使用共享的总线和窗口动作队列。双进程回归运行 `QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -q tests/plugins/test_process_consistency.py`，测试使用临时用户目录、桌面进程和实际的 `--backend-worker`。

业务插件继续使用 `pool[能力名]` 或已声明的 `link`。调用可以嵌套，返回值可以含可撤销的操作。调用方和提供方都检查权限。数据按值传递，回调按引用传递。无需返回值的通知可用 `drifox_zero.application.notification` 标识。关闭分支会释放对端的作用域，提供者被替换后旧引用不能继续调用。断线时撤销远端注册，等待中的调用失败。当前桌面支持一个后端执行进程，连接丢失后需要重启桌面。

重新扫描插件时，执行进程也会复核只在桌面加载的系统入口。已有连接只能保留启动清单与当前可信清单共同声明的能力。入口被禁用、清单无法读取或声明被撤回时，相应授权失效。团队状态上报失败时，桌面仍会继续停止和保存回复。

会话存储的操作清单使用由字符串字面量构成的 `frozenset`，便于热加载器安全核对新旧声明。已打开的窗口在获取操作时检查当前清单，执行端在分派前再次检查。子代理过期任务的清理由存储所属进程调度。由旧版字符串分割声明切换到该格式时，需完整重启一次。

本机 Qt 的会话成员查询使用仅包含 ID 的内部状态，不会为查询列表恢复已释放的历史，也不会把完整会话传入前端；仅当旧代后端尚不认识此操作时回退到原有列表。会话增量保留未发生变化的本地消息前缀，只复制新尾部；存在本地冲突时仍完整回填后端权威消息。版本跳跃继续请求全量快照。

同一前端作用域的 `session.command`、`session.state` 和 `session.events` 共享已打开的会话。跨进程资源按连接、插件、界面和两端作用域代次区分。不同 `branch` 独立，撤权和释放仍按能力检查。连接关闭后禁止使用旧句柄。

桌面与本地 API 通过 `session_service:connect` 连接同一个会话后端。请求明确区分 `command` 和 `state`。渲染对象不能在下一条无关命令中回写。通过 `edit_session` 提交具体操作，消息替换带客户端已确认的版本，只发送变化的尾部。遇到忙碌、会话切换或消息版本冲突时取回权威快照并拒绝本次修改。旧调用格式拒绝非空字段补丁。历史恢复按 ID 在工作进程读取，在途消息优先保留，模型和运行时选择采用历史记录。

本地 API 重复启动时，同一地址和端口复用当前服务。更换地址或端口会先通知旧服务退出，再由后台线程等待并重新监听。打开文档时最多等待当前服务启动 3 秒，重复点击会合并。等待期间停止服务或切换端口会取消本次打开请求。内置路由只使用 HTTP 和 SSE，挂载其他协议的路由后仍由服务器自动选择支持的协议。

本地 HTTP API 显式建会话允许空消息落库；普通空快照保存仍被拒绝。HTTP 流尚未绑定时的停止或客户端断开会取消待执行请求，主线程未认领的超时操作不再迟到执行；已开始的流按明确的请求 ID 停止、过滤事件并释放，终态后的迟到片段不修改最终正文。已经被其他前端接管或正在执行的会话拒绝本地 API 重新接管；本地 API 单轮运行期间也拒绝其他前端替换 runner 或提交不同请求，同一会话可在该轮真正结束后继续操作。不同会话仍按全局并行槽位独立执行。SSE 的 complete 帧包含 ok 与 outcome，停止或失败不视为成功。删除和停止接口只有取得对应结果才返回成功。

连接通过 `context_usage_by_id` 和 `delta_replay` 协商优化。后端保留最多 8 个连续增量，每个 JSON 包最多 64 KiB。前端先校验整条回放链的版本、会话与尾部偏移，忽略迟到的重复通知。缺包时只请求一次全量恢复。此处的版本属于窗口投影，与公开事件游标 `seq`、存储日志版本互相独立。

消息日志追加的是版本变更，事件含替换位置、移除数量和新增消息引用。它支持显式删除、撤销、截断与归并，不能用作永久审计日志。普通桌面保存只指定当前会话和工作区信息，正文取自工作进程。旧存储端口拒绝用较短的快照覆盖较长的历史。排队的后台保存使用按会话发放的票据，新的保存、清空和删除使旧票据失效。执行端在用户消息加入时先提交提问，将流式片段追加到对应的版本，最终消息提交后清理已覆盖的片段。

握手完成后，桌面以异步方式启动后端插件，同时准备窗口。需要回执的操作可用 `drifox_zero.application.submit(operation, done, *args, **kwargs)` 提交。远端操作按同一连接的发送顺序排队，完成或失败后由本地调度器将 Future 交给 `done`。本地实现可能立即完成。提交成功只代表已经发出，收到超时也不能据此自动重发。

引擎调试时可用 `ProcessPool.channel.metrics()` 对比操作前后的累计计数。同步调用数和等待秒数为 `calls`、`wait_seconds`，其中所属主线程等待为 `owner_wait_seconds`。异步次数和耗时为 `async_calls`、`async_seconds`。发送量用 `frames` 和 `bytes` 统计，不记录消息正文。

分发维护者将需要跨进程的契约放在所属管理插件的 `system_services.process_pool` 中。例如工具管理插件可以在 `exports.worker.runtime` 中列出 `service.tool_service:workspace`。由主进程提供的交互能力列在 `exports.host` 的对应调用面。返回服务对象的工厂还要在 `interfaces` 中声明允许调用的方法、信号或子接口。调用方无需登记对端地址，也不能通过任意属性名访问对象。

随包扩展可用 `service_placement.location` 选择服务的执行位置，并在 `service_placement.exports` 中声明自己的服务接口，参见 `system-subagent`。用户目录中的清单不能扩大这个范围。未列入部署表的能力继续使用本地注册规则。独立语言插件的 `service_process`、网关的 HTTP 和 stdio 协议各自保留原有入口。

## 如何调用下游插件的能力

例如在终端工具中打开网页。终端使用 `tool_ctx["capabilities"]` 中的 `browser.open`，Qt 点击链接也请求 `browser.open`。交互管理插件只向当前有效的一个处理函数投递地址，并从调用上下文取得来源。浏览器按配置决定是否接管，只返回是否处理。调用方保留原来的系统打开方式，明确要求系统浏览器和独立认证的流程直接使用系统入口。文件树预览普通文件使用 `file.open` 和 `file:opener` 插槽，展示会话引用使用 `document.preview`，打开网页或 HTML 使用 `browser.open`。

| 请求能力 | 提供方通过能力池取得的注册方法 | 请求来源 |
| --- | --- | --- |
| `browser.open` | `browser.register` | UI、工具 |
| `document.preview` | `document.preview.register` | UI |

提供方在其 UI 作用域内调用 `pool.inject(["browser.register"], lambda ready: ready["browser.register"](open_url))`。注册操作与使用操作分别授权，调用者无需知道提供方的插件名。卸载、撤权后旧处理函数失效，释放旧登记不会误删新登记。管理插件清单中的 `provides` 声明可审查的操作和允许的调用面。增加另一种浏览器只需取得同一个注册能力。增加全新的公共操作时，由负责该领域的管理插件定义操作契约，避免让一个通用转发方法代理所有权限。

### 只读预览的数据契约

`document.preview` 接受一个由字符串字段组成的对象。提供方在自己的界面中创建和释放文档，调用者不传控件、文档实例、窗口或回调。以下示例先显示占位文字，再用同一能力句柄提交一次正文。

```python
from uuid import uuid4

preview = pool["document.preview"]
key = uuid4().hex
accepted = preview({
    "op": "open", "id": key, "title": "会话摘录", "content_type": "text/plain",
    "session_id": sid, "status": "当前摘录", "content": "正在读取…",
})
if accepted:
    preview({"op": "update", "id": key, "content": text})
```

已有完整正文时可直接在 `open` 中提交。每次打开生成新 ID。`session_id` 和 `status` 可省略。延迟更新只能交给接受该请求的同一代提供者。文件树切换到其他文档后会丢弃旧更新。只有用户点击“打开原会话”时，文件树才通过 `session.focus(session_id=sid, reopen=True)` 请求当前前端导航。缺少该能力时仍可阅读文档。独立进程使用[会话协议](frontend.md#前端与后端的进程边界)取数据，自行渲染。

### 启动入口

主程序启动时，随包前端在自己的清单声明 `implements` 中的 `interaction.entries`、`interaction.entry.register` 权限和入口所需的启动模式。前端在注册回调里调用 `pool["interaction.entry.register"](mode, launch)`。管理插件通过 `contribute_all` 收集当次可用入口，重名报错，回调结束后写权限失效。独立 Zero 分发也可声明自己的直接启动入口。

## 在用户目录开发插件

需要同时生成服务和 UI、试跑一批数据或接入其他语言时，从[用一个函数接上服务和卡片](managed-extensions.md#用一个函数接上服务和卡片)开始。

在仓库根目录执行 `python cli.py plugin --help`。打包的命令行使用 `drifox plugin`。以下命令会新建一个带健康检查的普通服务插件。它发布 `service.echo-demo:ping`，调用返回 `"pong"`。

```bash
python cli.py plugin init ~/work/echo-demo
python cli.py plugin check ~/work/echo-demo --strict
python cli.py plugin test ~/work/echo-demo --json
python cli.py plugin link ~/work/echo-demo
python cli.py plugin inspect service.echo-demo:ping
python cli.py plugin unlink ~/work/echo-demo
```

- `init` 只创建新目录，拒绝在分发包的 `plugins/` 下创建插件。清单最后写入，避免宿主读到未完成的入口。
- `link` 按宿主的数据目录解析规则在用户插件目录创建符号链接。源码运行默认使用当前工作目录下的 `.drifox/plugins/`，设置 `DRIFOX_DATA_DIR` 后使用其下的 `plugins/`。链接可能触发运行中宿主的文件监听。与系统插件重名或目标被占用时会拒绝操作。Windows 需要有创建符号链接的权限。
- `unlink` 传入原始源码目录，只移除指向该目录的链接，保留源码和配置。
- `check` 读取清单，校验宿主与 API 版本、能力名、组件和 Python 源码。检查 UI 和服务入口时还会检查同步注册函数。静态检查不会导入待测插件，也不验证外部依赖、设备环境或真实运行授权。默认有错误时返回非零退出码，`--strict` 同时将警告视为失败。
- `test` 会在新的注册表中实际执行指定普通服务插件，检查首次加载、再次发布、注入依赖、声明的服务和资源释放。只对可信源码执行。独立服务会实际启动并检查换代。用 `--with-plugin DIR` 明确指定同级服务依赖，或在可信项目中用 `--with-deps` 解析清单的必需服务。`check` 和 `run` 也支持这两种选择。默认不扫描其他插件，也不自动提供真实的宿主能力。UI 插件可用 `preview` 离屏预览。参见[开发验证](managed-extensions.md#不安装插件也能验证)。

### 查能力和生成类型

```bash
python cli.py plugin capabilities session --surface ui
python cli.py plugin capabilities --owner session_service --json
python cli.py plugin inspect session.command
python cli.py plugin inspect service.frontend-gateway:serve --json
python cli.py plugin types --lang python > plugin_types.py
python cli.py plugin types --lang typescript > plugin-types.d.ts
```

`capabilities` 和 `inspect` 按所有随包入口的静态声明查询。查询单个契约时会同时检查用户目录，批量列出用户契约可用 `capabilities --include-user`。桌面专属能力可在 CLI 中查到。通配授权和实际注入始终限于已装配的入口。模式 `*` 表示提供方没有限制启动入口。`declared_by` 包括系统与用户清单中匹配的声明。服务只接受精确 ID。已声明、已注册和已授权是三种不同状态，运行时用 `pool.status(id)` 查看当前能力池的判定。

能力提供方可在 `system_services.provides[id].contract` 写版本、调用签名、示例及动作列表。普通服务插件可在清单顶层的 `service_contracts` 描述自己已精确声明的服务。元数据不会注册或授予能力。命令行只把随包契约用于生成类型。输出包含 `CapabilityId`、`StableSdkSymbol` 及已描述的会话动作和查询名，供编辑器补全。自定义动态服务仍按实际清单和运行时约定调用。

### 测试依赖与热更新

先用 `drifox_zero.configure` 指定分发根与模式。提前导入或探测 SDK 不会锁住空目录。下面的测试只给网关提供注册所需的替身，验证它能发布服务，不会调用网络监听入口。

```python
from pathlib import Path
from drifox_zero import configure
from drifox_zero.testing import PluginTestRuntime

configure(Path.cwd(), mode="cli")
required = ["session.command", "session.state", "session.events"]
with PluginTestRuntime("plugins/frontend-gateway", values=dict.fromkeys(required, lambda: None)) as rt:
    assert rt.services == ["service.frontend-gateway:serve"]
    assert rt.bindings[0]["status"] == "active"
    assert rt.reload() == rt.services
assert not rt.services
```

`PluginTestRuntime` 默认采用分发包的主入口，独立引擎没有入口声明时使用 `default`。通过 `values` 提供的替身仍受插件清单和入口限制。需要直接测试工具或 UI 回调时，可使用 `drifox_zero.testing.make_context(plugin_dir, surface="tool", values=...)`。插件创建技能中的离线测试包复用这套实现。

随包插件的定义热更新若因回调签名或闭包变化失败，运行监视器会显示失败文件、符号和修改建议。已有回调仍指向上一代。修复后再次保存会同时重试该批尚未提交的文件。

### 社区插件与会话监听

社区插件从 `drifox_zero.sdk` 导入公开类型。桌面表单可直接导入 `PluginConfigForm`。需要连接工具线程与 Qt 时，UI 通过 `registry.publish_service` 和自己的 UI 能力池发布具名方法。工具在清单中声明同名服务，通过 `caps_for` 取得操作，卸载后旧句柄失效。跨线程更新界面仍需由 Qt 排队。浮动卡片可在隐藏时重新取上下文，通过 `tab_sync_in_progress` 区分切换标签页带来的临时隐藏和主动关闭。

会话引擎从注册工具的来源确定插件名，通过扩展宿主的 `session_listener_grants` 查询当前有效的 `session.read`、`session.send` 和 `session.interrupt`。缺少读取授权时忽略监听器。公开 SDK 的 `declared_for` 仍只允许插件查看自己的声明。

## 在原窗口里改 Qt

1. 在项目根执行 `uv sync --locked`，按[源码启动说明](../../README.md#从源码运行)准备原生宿主，再运行 `uv run python main.py`。
2. 打开一个会话，留下一段未发送的草稿。
3. 在 `plugins/qt_frontend/widgets/bottom_input_area.py` 中将 `self.send_btn.setToolTip("发送（Enter）")` 的文字改为新提示，或在 `widgets/modules/bottom_toolbar_module.py` 改工具栏布局的 `setSpacing`。保存后回到同一个窗口查看变化。还原源码并保存会再次刷新。
4. 首窗出现后即可保存。插件宿主提前在后台留存可刷新插件的源码，监听器接管后按内容补齐变化。启动阶段或同步期间会先合并文件通知。可在日志里查找 `qt_frontend / services`。开发时建议使用源码目录或可写的目录发行副本。不要直接改签名应用包里的文件，以免破坏代码签名。

### 缓存绘制结果的控件

控件若缓存了 `QPixmap`，只执行 `update()` 可能继续显示旧图。可参照 [SendStopButton.refresh_live](../../plugins/qt_frontend/widgets/stop_button.py)，先通过 `undo.callback` 登记旧图、缓存键和图标表的恢复动作，再换用空缓存。任一后续刷新失败时，事务会恢复先前的画面。用原窗口截图检查实际像素，单独调用取色方法无法确认缓存是否失效。

### 修改正在显示的发送按钮颜色

输入草稿后，打开 `plugins/qt_frontend/widgets/stop_button.py`。在 `SendStopButton._get_bg_colors` 中把最后的 `return start, end` 临时改为 `return QColor("#6a45de"), QColor("#6a45de")`，保存后发送按钮变成紫色。恢复原行再保存，按钮会回到当前主题。这个控件由 `paintEvent` 自绘，直接改绘制方法就能看到结果。

### 在运行中的工具栏加按钮

编辑 `plugins/qt_frontend/widgets/modules/bottom_toolbar_module.py`，把 `BottomToolbarModule.compose_toolbar` 改成下面的实现。保存后，模型选择器和插件按钮之间会多一个按钮，点击后输入框获得焦点。改回原方法并保存，这个按钮会消失。

```python
def compose_toolbar(self, host, row) -> None:
    from PyQt5.QtWidgets import QPushButton

    row.addWidget(host._model_btn_container)
    row.addStretch(1)
    focus = QPushButton("写消息", row.parentWidget())
    focus.setFixedSize(72, 26)
    focus.clicked.connect(lambda: host.input_area.setFocus())
    row.addWidget(focus)
    row.addWidget(host._toolbar_capsule)
```

`mount_row` 使用原生 `QBoxLayout`。只调整排列函数直接使用的模块常量、同文件辅助方法或这些方法引用的常量时，相关行也会重新排列。在排列方法里保留本行原有的固定控件。新控件直接以本行容器为父对象，放入同一行，信号连接放在新控件上。不要抢占其他区域的控件或给复用控件重复连接信号。任一窗口排列失败时，整批恢复上版布局和旧控件。提交成功后才回收旧版动态控件。

### 修改侧栏的“新建对话”

编辑 `plugins/qt_frontend/widgets/tab_panel.py` 中 `TabPanel._setup_ui` 下的 `_ElidedLabel("新建对话", self._new_chat_row)` 及对应的 `install_hover_tooltip`，分别改变显示名称和悬停提示。既有侧栏、按钮和提示过滤器会继续使用。省略标签用未截断的原文校对，正在高亮搜索和已由业务逻辑改写的文字会被保留。构建方法内直接赋值一次的字符串和整数也可以用于可回放的展示属性。

侧栏更多按钮已经连接到 `_show_new_chat_menu`。修改这个方法的函数体并保存，下一次点击就会走更新后的逻辑。控件仍然是原来的实例，信号也不需要重新连接。编辑时保持原有参数、闭包结构和装饰器。

### 修改打开的设置页

打开“设置 → 通用”，在顶部搜索框输入“通用”。编辑 `plugins/qt_frontend/widgets/cards/settings/llm_settings_card.py`，在 `_build_side_nav` 中修改“系统设置”标题或“返回对话”按钮文字，也可在 `_nav_search_style` 中调整搜索框的背景色。保存后，当前页面、搜索内容和聊天草稿都应保留。

如果其他控件也把构建和样式拆为多个方法，可在类中声明下面两个元组。`live_ui_builders` 只用于定位可以安全回放的展示属性，不会重新调用这些方法。`live_ui_styles` 逐项指定当前控件持有的子控件属性和无参样式方法。方法应只返回 QSS 字符串。一个回调出错时，这一批已修改的子控件样式和展示属性一起还原。

```python
live_ui_builders = ("_setup_content", "_build_side_nav")
live_ui_styles = (("_nav_search", "_nav_search_style"), ("_nav_frame", "_nav_frame_style"))
```

在两个已加载模块中一起保存新函数和引用它的 `from .helper import format_title` 时，引擎会先安装导出，再绑定导入。若本批新增导入互相依赖，事务会在修改定义前停止。运行监控显示 `import_cycle` 对应的文件、行号和符号。可以把共用定义移到不依赖调用方的已加载模块，或者先单独保存导出。

支持直接使用标准库的 `@contextmanager` 和 `@asynccontextmanager` 新增生成器函数或方法，也支持用有界整数、浮点数字面量的加减乘除和整除定义常量，例如 `BUFFER_LIMIT = 4 * 1024 * 1024`。同名但来自其他来源的装饰器不会被调用。默认参数可引用已导入的枚举成员。

### 多个文件一起保存时如何隔离失败

默认整个插件的待处理变更一起提交或回滚。随包插件可以在清单顶层用 `reload_groups` 声明经过核对的独立文件组，组名映射到插件内相对路径列表。`reload_paths` 仍决定哪些文件触发更新。当前 Qt 前端登记了隔离视图、上下文用量、输入区、侧栏和卡片拖拽五组。比如 `loaders/isolated_ui.py` 更换基类被拒绝后，单独保存 `widgets/context_usage_ring.py` 可以刷新旧窗口，隔离视图仍保留上次可用的定义。

- 同组文件一起提交。引擎沿已声明文件的旧版和候选版静态导入关系合并相关组，包括没有修改的中间文件。通过宿主属性、共享状态、注册表等方式关联的代码，需要维护者放进同一组。引擎无法从 Python 源码推断所有运行时依赖。
- 同次保存涉及未分组文件时整批处理。手动整包刷新、涉及清单、服务或包入口、缺少基线、声明冲突或超过检查预算时也不拆分。
- 若一组控件能在其他模块仍用旧版时独立运行，可把组名加入清单顶层的 `reload_independent_saves` 列表。之后单独保存该组时，其他组和未分组模块之前失败的改动可以继续等待。例如主窗口删除了已连接的方法，随后单独保存 `widgets/cards/card_dock_handle.py`，下一次拖拽就能使用新版预览，主窗口仍用原回调。
- `qt_frontend` 还开启了 `"reload_independent_modules": true`。单独保存一个已跟踪的未分组普通模块时，可以暂缓无关的失败批次。已分组的模块仍服从原组规则。其他插件默认关闭该选项。
- 上述独立保存要求新代码兼容旧调用方。引擎检查本组旧版和候选版经已声明成员到达的导入关系，不重新解析等待中的调用方。若本组依赖待修复的代码，发现星号导入、动态导入，或本组与其他文件上次在同一事务中失败，仍一起重试。
- 独立组失败后，只在该组或关联组再次保存时重试，整包刷新也会重试。一次保存中若有新失败，其他可独立提交的组仍会完成。用 `plugin_inspect` 查看 `qt_frontend` 的 `detail.reload`。部分成功时 `state` 为 `partial`，`applied` 和 `pending` 分别列出本次通过和仍待修复的路径。每个成功的事务单独推进 `generation`。

监听线程预先分析导入关系。引擎按包名与源码内容摘要复用最多 128 份静态导入名集合，不缓存语法树或模块对象。提交时仍核对磁盘内容。见[分组、桌面压力测试与 Cordis 4 对照](../../benchmarks/zero-qt-reload-windows.md)。

### 已打开窗口的字段和局部控件

修改 QWidget 的 `__init__` 时，前端会为已有实例补齐新增的、在构造器正文中直接且唯一赋值的字面量字段，例如 `self._cache_pending = False` 和 `self._hit_flash = None`。每个实例单独构造列表或字典，已有值、类属性和描述符保持不变。条件分支内的赋值、函数调用等复杂表达式不自动执行。所有受影响窗口先补齐字段，再进入刷新回调。失败时撤销这一轮新加的字段。已成功发布的实例状态不会因为删除一行源码而自动清空。

若控件没有自定义 `migrate_live` / `refresh_live`，Qt 适配器还能补装直接导入的 `self.clock = QElapsedTimer()` 和 `self.timer = QTimer(self)`，支持常量间隔、单次模式、计时精度和 `self.timer.timeout.connect(self.tick)`。不自动启动定时器。变更方法直接读取的新增构造字段未补齐时，回执返回 `missing_instance_field` 并撤销整批修改。

需要转换旧数据时可实现下面的控件方法。对既有值的修改要先登记撤销动作。迁移和校验方法都须同步返回 `True`，否则中止该组更新。

```python
def migrate_live(self, *, changes, undo):
    undo.callback(setattr, self, "_count", self._count)
    self._count = max(0, self._count)
    return True

def validate_live_update(self):
    return self._count >= 0
```

### 在已有布局中新增控件

定义新类只会让代码可以引用它。要让它出现在窗口里，和正常 Qt 开发一样，在布局中放入一个实例。例如在 `widgets/modules/bottom_toolbar_module.py` 顶部导入 `from PyQt5.QtWidgets import QPushButton`，然后在 `BottomToolbarModule.build` 中的 `capsule_layout.addWidget(host.attachment_btn)` 上方加两行。

```python
host.probe_button = QPushButton("试验", host._toolbar_capsule)
capsule_layout.addWidget(host.probe_button)
```

保存后，已打开窗口的附件按钮旁会出现新按钮，无需调用登记函数。把第二行改为 `capsule_layout.insertWidget(0, host.probe_button)` 可以移动同一个实例。撤回两行会移除本次热插入的按钮，保留原有控件。建议用明确的宿主字段和插入索引定位。

- [布局更新逻辑](../../plugins/qt_frontend/widgets/live_layout.py) 读取已挂载布局模块的 `build` 和 QWidget 的 `__init__`、`setup_ui` 等构建方法里的直接语句。它只装配新增部分，不重跑整个构建方法。已有水平或垂直布局须能从 `self` 或 `host` 定位，例如 `capsule_layout = QHBoxLayout(host._toolbar_capsule)`。支持 `addWidget` 或固定索引的 `insertWidget`、简单字面量参数、部分展示设置及按钮直接连接宿主方法。
- 可在同一个已加载文件中新增简单的 Qt 子类，例如 `class QuickProbe(QPushButton)`，再用 `host.probe_button = QuickProbe()` 创建。允许的直接基类由随包插件的 `system_services.live_type_bases` 指定。类体支持普通方法、文档字符串、`pass`、简单字面量及清单 `live_descriptors` 登记的信号声明，不接受任意装饰器、自定义元类或其他类体调用。构造器仍会执行，避免在其中启动任务、写文件或连接长期存活的外部服务。
- 单独新建文件、循环或条件分支生成控件、工厂函数和无法定位的布局不保证自动显示。需要运行排列逻辑时可用前文的 `mount_row`，需要业务状态交接时可用下文的迁移或重建协议。自动移除只处理本次运行中由布局更新创建的实例。

要加一个搜索框，先从 `PyQt5.QtWidgets` 导入 `QLineEdit`，再把以下代码加到能定位已有布局的构建方法中。示例中的 `self.search_now` 应为宿主方法。

```python
self.search = QLineEdit(self)
self.search.setPlaceholderText("查找")
self.search.returnPressed.connect(self.search_now)
layout.addWidget(self.search)
```

`QLineEdit`、`QPlainTextEdit` 和 `QTextEdit` 需要具名字段和空白初始内容。`QLineEdit` 支持将 `returnPressed`、`textEdited` 或 `editingFinished` 直接连接到宿主方法。保持构造、信号连接和所在布局不变时，修改提示或宽度、调整插入位置都会复用原对象，保留各窗口的草稿、选区和撤销记录。如果移除或重建会丢失任一窗口的非空草稿，这一批会回滚。

已有 `refresh_live` 自行迁移布局的页面可以在类上声明 `live_ui_managed_layouts = ("_build_ui",)`。Qt 仍会更新展示属性，跳过这个方法的通用布局装配。回调要用 `undo` 登记恢复操作，避免两次创建同一组控件。可参考[插件设置页](../../plugins/qt_frontend/widgets/cards/settings/plugin_settings_page.py)。

### 重建有状态的控件

[局部替换逻辑](../../plugins/qt_frontend/widgets/live_component.py) 沿 Qt 父链查找唯一持有该实例的字段。控件须是父控件布局的直接成员，可通过 `type(widget)(parent)` 创建，提供 `export_live_state()` 导出可深拷贝的业务数据，用 `restore_live_state(state)` 恢复并返回 `True`。符合条件时自动识别。上下文圆环、编码用量圆环和余额控件采用此方式。

对简单叶控件，添加、删除或修改直接声明的 `pyqtSignal()` 或 `pyqtSignal(str)` 等信号会自动触发换类，不在旧类型上直接写描述符。支持未被遮蔽的 `str/int/float/bool/bytes/object/list/dict/tuple` 参数；旧实例必须可以交接，不能安全替换时保留上一代。复杂类可显式升级 `LIVE_SCHEMA`，同样须满足控件交接协议。不要在模块外长期缓存旧类或旧控件引用。

构造器只有新增可迁移字段时保留旧实例，其他实质变化默认触发重建。需要维护子控件别名或额外信号时可显式绑定，例如思考强度按钮。

```python
from ..live_component import bind_live_widget

host._settings_effort_label = host.effort_btn.label
bind_live_widget(
    host,
    "effort_btn",
    connect=lambda owner, button: button.clicked.connect(owner._cycle_effort_level),
    aliases={"_settings_effort_label": "label"},
)
```

`connect` 只连接新控件拥有的信号。可用 `rebuild_on` 指定触发方法，用 `retire_live()` 断开外部订阅。旧实例在整组校验通过后释放，失败则恢复布局位置、宿主引用、别名和热新增控件的预览引用。

### AI 实时预览与前端重建

`system-diagnostics` 注册了两个需要授权的工具，通过 `service.qt_frontend:live_preview` 和 `service.qt_frontend:live_rebuild` 请求 Qt 主线程操作。仅限当前活动窗口的当前会话。已启动的旧版本需先重启一次才能加载新引擎和工具声明。

1. 调用 `qt_preview({"target":"frontend"})` 获取可用的 `targets`、源码版本 `revision.generation`、前端版本 `frontend_generation` 和最近的重载结果。整个前端只返回元数据。检查 `reload.pending` 和目标的 `revision.state` 区分待修复文件与已发布版本。源码哈希对照的是该文件的已发布基线和磁盘内容，无法单独证明屏幕已刷新。
2. 调用 `qt_preview({"target":"context_usage_ring"})` 查看可见控件的尺寸、像素哈希和局部 PNG。也可从 `targets` 选择当前会话里热插入的按钮或标签。图片可能包含控件展示的内容，例如余额。只查元数据时传 `"image": false`。工具不接受任意属性路径。
3. 调用 `qt_rebuild` 时传入 `target`、上一步的 `revision.generation` 作为 `generation`，以及 `frontend_generation`。可选 `frontend`、`context_usage_ring`、`coding_plan_ring`、`balance_display` 或 `effort_btn`。发送按钮和动态目标只支持预览。版本过期需重新预览，重建只使用已发布代码，不能跳过失败的源码检查。

[前端重建](../../plugins/qt_frontend/live_frontend.py) 在同一个系统窗口里重新构建根布局、侧栏框架、内容栈、分隔器和工作台外框，并替换支持状态交接的控件。原有会话视图、输入框、流式消息卡、历史页、工作台内容和已挂载的插件页迁入新布局。第三方列表持有原侧栏时保留该侧栏。后端服务和任务继续运行。校验未通过时恢复旧布局。启动、拖动、动画切换、模态弹窗或全屏设置页等期间会拒绝重建。

### 更新范围

`qt_frontend/.drifox-plugin/plugin.json` 的 `reload_paths` 把变化映射到 `services` 组件。`extension_host` 在后台监听并将变更交给 Qt 主线程。引擎先编译同一事务内的文件，核对已导入模块、闭包和调用方式，再原地替换函数实现及可安全更新的常量。已保存的绑定方法和已连接的 Qt 槽保留函数身份。尚未导入的模块在下次使用时读新源码。

`qt_frontend/live_ui.py` 处理现有窗口。它会回放可定位到原控件的展示属性变化，包括文字、提示、尺寸、间距、边距和直接赋值的样式。它只处理已挂载的实际布局模块，也会调用显式的刷新方法。原地刷新不会重跑旧控件的构造器、重复绑定信号、改写可编辑正文或替换会话。已连接的匿名函数、动态创建的子控件和改变布局结构的代码可能需要专门的刷新逻辑。

更新复杂界面时，可给控件写 `refresh_live(self, *, undo)`，给布局模块写 `refresh_live(self, host, *, undo)`。把会修改的状态提前登记到 `undo`，让后续步骤失败时能还原。用 `undo.after_commit` 登记只能在整批成功之后执行的资源清理。例如，一个已有 `self.badge` 的控件可以使用下面的方法。

```python
def refresh_live(self, *, undo):
    undo.callback(self.badge.setText, self.badge.text())
    self.badge.setText(self.current_label())
```

同一事务内有语法错误、回调报错或服务入口试载失败时，会还原引擎记录的定义和登记过的界面状态。修复问题文件后重新保存会重试关联变更。在文件顶部可以从已加载模块新增 `from … import …`，例如 `from PyQt5.QtWidgets import QPushButton`，在本次运行里新增的普通方法、函数、不可变字面量常量和此类导入，也可以通过还原源码撤回。如果程序已重新绑定该名称，热重载会保留运行中的绑定。引擎只读取现有模块字典，不调用动态属性。[私有声明、缓存和简单辅助类](plugin-reload.md#可以原位发布的常见改动)可在检查通过后原位更新。未受管的新导入、替换已有导入、删除原有公开方法、改变已有类的基类或不兼容的参数列表通常需要重新装载。涉及现有 Qt 对象时，需要适配器支持状态交接或重启。已经执行的任意外部副作用无法撤销。

类中重复定义同名方法时，清理已被覆盖且没有装饰器、默认值或中间引用的普通方法可以在线生效。若同时删掉启动时实际绑定的方法，回执会给出 `definition_removed`、原方法的限定名和**旧版**行号。恢复该定义后保存可以重试，确认要删除则重启应用。

## 验证

```bash
uv run python tools/plugin_import_guard.py --strict
uv run pytest drifox-zero/tests tests/plugins/test_zero_boundaries.py tests/plugins/test_installed_sdk.py
uv run python tools/verify_zero_reload.py --artifacts /tmp/drifox-reload
uv run python tools/verify_zero_reload.py --stream --artifacts /tmp/drifox-stream
uv run python tools/verify_zero_reload.py --context --artifacts /tmp/drifox-context
uv run python tools/verify_zero_reload.py --subagent --artifacts /tmp/drifox-subagent
uv run python tools/verify_zero_reload.py --mailbox --artifacts /tmp/drifox-mailbox
uv run python tools/verify_zero_reload.py --history --artifacts /tmp/drifox-history
uv run python tools/verify_zero_reload.py --stress --artifacts /tmp/drifox-stress
uv run python -m tools.verify_zero_workflow --artifacts /tmp/drifox-workflow
uv run pytest tests/ui/test_zero_development_workflow.py -m ui
uv run pytest tests/ui/test_zero_live_reload.py tests/ui/test_zero_live_components.py -m ui
QT_QPA_PLATFORM=offscreen uv run pytest tests/perf/test_zero_reload_focus.py -m perf -s
```

[连续开发验收](../../tools/verify_zero_workflow.py)在临时分发副本启动离屏桌面和独立输入窗口。桌面、IM 与后台会话通过本机 HTTP 模型接收不同回复。模型在第 8 和第 24 帧设置同步点，让编辑与故障发生在回合内。窗口、监听器、插件宿主、服务进程、工具执行器和会话存储均走应用的实际路径。

- 在已打开的主窗口新增槽，在同一批文件中添加工具栏搜索框、点击按钮、跨模块导入和实现。向独立视图和隔离服务同时注入故障，核对无关更新仍能生效且旧服务仍可调用。
- 修复后模拟健康检查失败，再连续原子替换输入模块 12 次，核对两个窗口的最终宽度、独立草稿、选区和撤销记录。尝试移除有内容的搜索框，清空后撤回整个功能，核对五个 Qt 文件的磁盘版本和发布版本一致。
- 可追加 `--showcase ../drifox-plugins2/plugins/showcase` 验证本机的成果展示社区插件，pytest 使用环境变量 `DRIFOX_TEST_SHOWCASE` 指定同一目录。仅复制该插件清单和工具入口到临时目录。A 版调用尚未结束时发布并调用 B 版，拒绝语法错误的 C 版，修复后再恢复原版。每次都校验工具实际返回的文件和类型。
- `result.json` 中 `stages` 记录每一步看到的最近一次 Qt 热更新回执，`max_gap_after_ms` 是从该阶段到下一阶段之间的最大心跳间隔。`heartbeat_ms` 由 10 ms 定时器采样，包含流式渲染、文件通知、截图等开销，不能直接当作重载耗时。`rendered` 为真时还核对了 Servo 正文首尾与会话归属。截图和日志随 `--artifacts` 输出。

单独运行 `test_zero_reload_focus.py` 可以测量一个能力提供者变更时对 4097 个池的影响，以及大文件重载时主线程提交耗时和 Qt 心跳间隔。大文件样本取自 `main_widget.py`，只更新临时模块末尾的探针常量，不执行原模块。端到端耗时从提交后台准备任务开始，不含文件监听。要测量保存到控件生效的时间，请看 `--stress` 生成的 `result.json` 中的 `input_reload`。

单独运行 `tests/ui/test_zero_live_components.py` 可在隔离副本中复现隔离视图先报错、圆环新增字段和变更绘制、定时器变更触发重建、发布前健康检查失败以及两组先后恢复。测试还会在运行中加入新按钮，通过工具预览、点击、移动并撤回，验证前端重建回滚、连续重建和单控件重建，核对 Qt 像素、布局、信号、草稿撤销与重做、会话和后端身份。用 `--stream` 检查重建期间桌面、IM 与后台会话的流式输出和落盘结果，用 `--history` 检查原历史页能否继续交互。

验证脚本只编辑临时分发副本。它从桌面入口启动离屏 Qt，等待真实文件事件，依次验证首窗保存、原始界面、只修改默认输入提示并还原、跨文件布局变化、新增辅助方法和按钮、只改常量后的按钮文案与点击、布局失败回滚、首次输入框更新、语法错误、修复重试、回调失败和还原。侧栏部分验证省略标签、提示、布局、样式与既有点击槽的更新，在按钮尺寸无效时检查回滚。脚本还模拟旧控件隐藏后继续抓取鼠标，在更新和回滚后从离屏顶层窗口点击侧栏与输入框，检查槽调用和输入焦点。设置页部分还会在输入搜索词后修改标题、导航按钮、搜索提示和样式，模拟样式回调出错，恢复源码并点返回按钮。输出包含各阶段截图和 `result.json`。脚本会直接读取窗口截图上的发送按钮像素，检查蓝色、橙色、紫色之间的变化和出错后的回滚。脚本同时检查窗口、输入控件、已挂载模块、后端、会话和 IM 作用域的身份，以及草稿、光标、撤销和信号行为。

排查热更新后页面无法点击时，可按进程号比对日志里的 `[ReloadInput]`。重载后和关闭到后台前会记录三栏容器、模态框、弹出菜单、鼠标抓取者，以及标题栏、侧栏和输入框的 Qt 命中结果。macOS 还记录对应的原生视图类型。日志不含输入内容和指针坐标。网页切换文档时清理旧页对话框，有锚点的单选和多选下拉都使用非模态弹层。

macOS 上若打开文件树时日志从 `shell=ready splitter=ready` 变成 `shell=native splitter=native`，应检查工作台子控件是否调用了 `QWidget.winId()`。这会让祖先和同级控件也创建原生视图，可能影响整个内容区的鼠标事件。文件树的菜单、树视图、搜索框和宿主共用一个事件过滤器，只有顶层 `QMenu` 显示后才通过已有的 `windowHandle()` 设置菜单底色。热更新不会撤销已创建的原生视图，验证修复时请从新进程开始。

如果灰色遮罩已经显示，确认按钮和输入框却都点不动，可检查 `MaskDialogBase` 是否因同级原生控件获得了 `QWindow`。内嵌弹窗由遮罩拦截背景点击，`exec_()` 仍会等待结果。对这种子控件启用窗口级模态会阻断宿主的输入。独立弹窗保留 Qt 的窗口级模态。回归测试见 `tests/widgets/test_native_ui.py`，从窗口句柄投递鼠标事件才能覆盖这条路径。

重载后两分钟内，窗口会核对点击和滚轮事件是否到达内容区控件。`delivered=False` 表示窗口收到了事件，但目标控件未收到。若五秒内两个不同的可用内容控件连续漏收鼠标按下，松开后会将三栏共同父控件隐藏并立即显示一次，保留主窗、会话和输入草稿。正常送达、单个按钮无响应或滚轮丢失不会触发恢复。恢复不会补点，也不会关闭模态框或抢走正在拖动的鼠标。

要在已经打开的窗口中修改默认输入提示，可以编辑 `SendableTextEdit._DEFAULT_INPUT_TIP`。保存时控件会按当前宽度重新计算显示内容。团队收件人提示和正在轮播的提示继续使用各自的内容，草稿和光标位置保持不变。

脚本还会装入一个只声明两个服务 ID 的普通插件。启动时它等待 Qt 提供查询入口。测试临时修改 `qt_frontend/services/__init__.py`，让普通插件通过 `apply(ctx)` 消费当前输入框高度并转发给另一个调用方。分别验证发布、候选入口报错、升级、撤回和再次发布。旧回调在服务被替换后必须失效，失败的候选不能中断已有调用。

加 `--stream` 时，脚本只在临时数据目录配置一个监听回环地址的测试模型和一个下游 IM 平台。脚本通过发送按钮开始对话，等收到第一段正文后，在回复期间修改输入区，并让 IM 同时收一条消息。它校验同一个消息卡继续接收内容、下一条草稿仍在、两个会话各自持久化提问、独立的轮次 ID、完整回复、所用模型和计时数据、下游平台未重建，最后还原临时副本。它不验证真实平台的凭据、外网连接或系统合成器。

`--stress` 先连续 20 次等长改写输入区的发送提示，观察同一按钮的实际属性，并用 2 ms 的 Qt 精确定时器测量事件循环。输出 `input_reload` 中的 `median_ms`、`p95_ms` 包含文件通知、预处理和轮询时间。`median_gap_ms`、`p95_gap_ms` 统计每次修改期间最大心跳间隔的分布，`max_gap_ms` 为整组最大值。该间隔可用于检查事件循环卡顿，无法换算成原生桌面的显示帧率。

随后在原窗口连续提交 50 次有效工具栏修改，其中穿插 10 次会失败的布局修改。逐次检查当前草稿、会话、IM 作用域和按钮点击次数，每 10 次采样控件数、已撤销按钮的弱引用和主进程 RSS。耗时从写入开始到主线程观察到新按钮为止，含文件监听和轮询间隔。该测试与 `--stream` 分开运行。

更详细的生命周期和普通组件重载规则见[插件热重载与资源回收](plugin-reload.md)。开发新插件时先查[能力池](capabilities.md)。
