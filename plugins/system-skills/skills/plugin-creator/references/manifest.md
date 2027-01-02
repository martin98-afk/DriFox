---
description: plugin.json 字段定义、校验规则、E1 配置契约（config_schema）与完整示例
---

# Plugin Manifest 参考

> `plugin.json` 是插件的「身份证」，DriFox 识别与加载插件的唯一入口。

---

## 位置与命名

```
<plugin-name>/.drifox-plugin/plugin.json
```

路径**必须**是 `<plugin-name>/.drifox-plugin/plugin.json`，不能换名。

---

## 清单检查

安装版用 plugin_workspace 的 check 检查草稿结构。外部市场有单独的发布规范，仅发布时参考 publishing.md。

源码版可执行 `python cli.py plugin check DIR --strict`。对可信的纯服务插件再执行 `python cli.py plugin test DIR --json`，可重复传 `--with-plugin 同级目录` 验证前置插件换代。仅显式启用的独立服务可在 `service_process` 中设置 `lazy`、`idle_timeout_ms` 和 `restart_limit`，默认均关闭。有状态服务休眠前须配齐 `dump_live` 和 `restore_live`。`sandbox` 的实验值 `scoped` 只支持 macOS 源码版纯计算。`wasi` 用于只读快照内的纯 Python 同步服务，需要宿主预先配置独立运行时 `DRIFOX_WASI_RUNTIME`，可用 `--template wasi` 创建，缺失时拒绝加载。不要假定整个安装流程或其他组件均受隔离。原生和 Web 卡片可在源码版使用 `python cli.py plugin preview DIR --out 输出目录` 检查两种宽度。

## 字段总表

### 必填字段

| 字段 | 类型 | 说明 |
|------|------|------|
| `name` | string | 插件名，必须与目录名一致，小写 kebab-case `^[a-z][a-z0-9-]{1,63}$` |
| `description` | string | 一句话说明（≤200 字） |
| `version` | string | SemVer 2.0，如 `"1.0.0"` |
| `components` | object | 启用的组件清单（至少启用一个） |

### 选填字段

| 字段 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| `author` | string \| object | 无 | 作者，string 或 `{"name":"x","email":"x@y.z","url":"..."}` |
| `homepage` | string (URI) | 无 | 插件主页 |
| `repository` | string (URI) | 无 | 源码仓库 |
| `license` | string | 无强制默认 | SPDX 标识符（现有用户插件 GPL-3.0-or-later 与 MIT 均有） |
| `type` | enum | `"user"` | `"user"`（用户插件）\| `"system"`（系统级，需签名） |
| `keywords` | string[] | 无 | 检索关键词 |
| `display_name` | object | 无 | 语言码 → 展示名，如 `{"zh": "上下文洞察"}`。市场卡片名称取它，缺了英文 slug 直接顶到用户面前 |
| `platforms` | string[] | 无 | 平台白名单 `"windows"` / `"linux"` / `"darwin"`。**不声明 = 全平台**；声明后不匹配的平台装不上（市场置灰 + 加载期拒载） |
| `min_host_version` | string | 无 | 宿主最低版本（SemVer）。**不声明 = 恒兼容**；声明后低于该版本的宿主市场置灰、加载拒载 |
| `drifox` | object | 无 | DriFox 兼容性声明 |
| `dependencies` | object | 无 | 插件间依赖 + 第三方 pip 依赖声明（见下节） |
| `icon` | object | 无 | `{"light": "icon.svg", "dark": "icon_dark.svg"}` |
| `config_schema` | object | 无 | E1 配置契约，见下节 |
| `config_keys` | string[] | 无 | 自绘设置页的自管配置键，使用非空名称，不生成自动表单 |
| `api_version` | int | `1` | 插件 API 契约版本。`>= 2` 时 `capabilities` 缺失按空清单处理（从严） |
| `capabilities` | string[] | 无 | 能力池声明，见下节 |
| `task_limits` | object | 宿主上限 | 各通道按插件收紧并发 `max_concurrency`、未交付总数 `max_outstanding`、时限 `timeout_ms`（最多一天）和计算输入输出 `max_compute_bytes`，均为正整数 |
| `ptc_parallel` | bool | 未声明 | 宿主识别此清单字段，但当前加载器未自动继承。仅对可并行的安全工具显式传 `metadata={"ptc_parallel": True}`，以实际注册结果为准。 |
| `module_prefixes` | string[] | 无（默认用目录名） | 热重载/卸载时要摘除的模块前缀。插件自己往 `sys.modules` 塞过与目录名不同名的一级包时才需声明 |
| `reload_paths` | object | 无 | 把插件根下共享 Python 源码的相对路径映射到需重载的组件列表，例如 `{"shared": ["ui", "tools"]}`。按最长路径匹配，不能包含通配符、上级目录或覆盖标准组件路由 |
| `tool_reload` | string | 完整注册 | 2 到 64 个平铺工具入口各自独立注册和释放时可设为 `"independent"`。需显式声明 `capabilities` 数组并配置下方入口表，或使用无配置的 `capabilities: []` 模式。监听保存可保留未改动的注册项，手动重载仍完整注册 |
| `tool_entry_capabilities` | object | 插件级池 | 按工具文件名去掉后缀逐个列出能力 ID 数组，如 `{"task_tools":["state.kv"]}`。必须覆盖全部入口，公开能力也要列出。仅收窄宿主注入的能力，不扩大插件授权。可独立于 `tool_reload` 使用 |
| `independent_providers` | bool | false | 仅当各服务商入口互不依赖时开启。只改独立入口可保留其它服务商实例。清单、辅助文件或文件集合变化时完整重载本插件的服务商 |

**工具按需加载无需额外声明。** 保持普通 `register(registry)`，直接将同模块的同步函数传给 `registry.register(..., impl=handler, danger=...)`。仅执行时需要的大型依赖可放在函数内导入。宿主按可识别的定义自动拆分和回收实现。无需为了按需加载而填写 `tool_reload` 或 `tool_entry_capabilities`，原有授权和危险等级要求保持不变。

### `components` 子字段

```json
"components": {
  "commands": true,
  "agents": true,
  "skills": true,
  "themes": true,
  "hooks": true,
  "mcp": true,
  "lsp": true,
  "ui": true,
  "tools": true,
  "providers": true,
  "team_templates": true,
  "model_adapters": true,
  "hook_policies": true,
  "loop_policies": true,
  "engines": true,
  "storages": true,
  "serializers": true,
  "gateways": true,
  "transports": true,
  "stream_sinks": true,
  "context_tiers": true,
  "budget_resolvers": true,
  "startup_animation": true
}
```

宿主按目录和入口文件实际探测组件，覆盖清单中的 `components`。每个 `true` 的 flag 必须有对应目录/文件（否则 `validate_plugins.py` 报错）。

`context_tiers` 与 `budget_resolvers` 对应的目录是 `context_tiers/` 和 `budget_resolvers/`，由 `ContextPolicyRegistry` 消费（`register_tier` / `register_budget_resolver`），不走 `ui/`。

### `drifox` 兼容性

```json
"drifox": {
  "min_version": "0.5.0",
  "max_version": "1.x",
  "events": ["SessionStart", "PostToolUse"]
}
```

> `drifox.min_version` 是历史字段：宿主**不读**它，真正生效的是下面的 `min_host_version`。新插件别写 `drifox` 块。

### `min_host_version` 该写多少

判据是「**这个插件用到的最晚引入的那条宿主能力，从哪个版本开始有**」，不是「我开发时的宿主版本」，也不是「随手填个保守值」。填高了白丢用户，填低了装完静默缺能力。

按目标版本公开的能力表和已验证的最低版本填写。无法验证版本时明确说明兼容范围未核实，不推测版本号。

### `platforms` 与 pip 平台键是两套

`platforms` 是**插件整体**能不能装（声明 darwin-only 会让 Windows 用户看不到它）；`dependencies.pip` 里的 `win32`/`linux`/`darwin` 是**依赖按平台分发**。两者独立，声明了 `platforms: ["darwin"]` 就不必再写其他平台的 pip 依赖。

### `dependencies` 依赖

一层放插件间依赖（键=插件名，值=SemVer 范围）；第三方 pip 依赖放 `pip` 子键。

#### 插件间依赖

```json
"dependencies": {
  "evolver": ">=1.0.0",
  "code-review": "^2.1.0"
}
```

#### 第三方 pip 依赖

```json
"dependencies": {
  "pip": {
    "default": ["httpx>=0.27", "cryptography>=42"],
    "win32": ["pywin32>=306; sys_platform == 'win32'"],
    "darwin": []
  }
}
```

- 平台键取 `sys.platform` 值：`win32` / `linux` / `darwin`（`win`/`mac`/`macos` 归一到 win32/darwin）；生效集合 = `default` 与当前平台键合并去重
- spec 必须 PEP 508 白名单形态：包名 + 可选 extras + 版本约束；`git+`、`file://`、`-r`、`--flag` 一律拒收（warning + 忽略，防注入）
- 版本约束必须写：裸包名拒绝

**分发约定（2026-11 起）**：插件仓库里不放 `deps/` 目录，只声明 manifest。市场 CI 打包时按 `dependencies.pip` 从 PyPI 现场构建，把依赖打进按平台分发的单插件 tarball（GitHub Release 直链 + sha256），安装端优先走 tarball 通道。本地开发要把依赖装进插件 `deps/<platform>/` 自测可以，但不要提交进市场 PR。

**运行环境二进制走另一条通道（`deps.prepare`）**：pip 通道只能装 Python 包；
若要分发可执行文件（解释器、命令行工具、动态库闭包，如随包 git / Python），
在 manifest 里按平台声明准备脚本：

```json
"deps": {
  "prepare": {
    "win32":  { "script": "opsprep/win_minigit.py" },
    "linux":  { "script": "opsprep/unix_system.py" },
    "darwin": { "script": "opsprep/unix_system.py" }
  }
}
```

CI 会以 `--platform <plat> --dest <plugin>/deps/<plat> [--check]` 调用脚本，
产物同样不入库。运行期由插件自己的 `tools/*.py` 在 `register()` 里把该目录
注入 `os.environ["PATH"]`，宿主子进程自动继承。

三条硬约定：系统已有该运行时不覆盖；只有系统完全没有时才前置，仅缺配套工具
（如已有 python 但没 uv）必须追加到末尾；注入要幂等（热重载会重复调用）。

Windows 准备脚本三个坑：stdout 是 cp1252（入口必须 reconfigure utf-8）、
workflow 默认 PowerShell 不认反斜杠续行、`api-ms-win-*`/`ext-ms-win-*` 是
API Set 虚拟名须当系统库排除。

完整约定与故障定位见 drifox-plugins 仓库 `docs/runtime-plugins.md`；
参考实现 `plugins/git-runtime/`、`plugins/python-runtime/`。

---

## 能力声明（capabilities + api_version）

新插件一律写 `"api_version": 2` 并显式声明清单，运行时经 `ctx["capabilities"]` 取用；无 ctx 的场景（模块级初始化 / 浮动卡壳 / 桥 / 后台线程等）统一走 `from drifox_zero.sdk import caps_for`，并显式传 `plugin=PLUGIN_NAME, surface="ui"`（缺省按调用栈文件名推断，包装函数/线程入口会推断失败），不要直连主程序内部模块。

```json
{
  "api_version": 2,
  "capabilities": ["session.read", "input.read", "ui.notify", "state.kv", "config.read"]
}
```

**宿主门槛硬闸**：manifest 的 `api_version` 高于宿主支持的 **`HOST_PLUGIN_API_VERSION`（当前 2）** → 整个插件拒载（load_blocked，工具/UI/hooks 全不加载），日志一行 `[VersionGate] 插件 'x' api_version=N 高于宿主支持的 M，拒载`。宿主升版前别抢先声明更高值——你无法从装机环境提前得知新值，只能等发行说明。

裁剪规则：

| 状态 | 行为 |
|---|---|
| `capabilities` 为数组 | 按清单裁剪，宿主能力支持 `"tool.*"` 与 `"*"` |
| 字段值为 `null` 或其他非数组值 | 宿主按空清单处理，离线测试直接报错 |
| `"capabilities": []` | 只剩 `state.kv` / `plugin.log` |
| 无该字段且 `api_version <= 1` | 放行当前入口的宿主能力，排除跨插件服务并记录警告 |
| 无该字段且 `api_version >= 2` | 等同 `[]` |

⚠ **静默失效陷阱**：`api_version >= 2` 但漏写某项能力 → 该能力直接消失，无
报错、无 warning（只有「未声明则全量放行」那一条 warning 会消失）。**每次往
manifest 加 `api_version: 2`，必须同时把用到的能力全部列上。** 排查手法：
`plugins.log` 搜 `[CapabilityAudit] plugin=<name>`，看是「全量注入」还是按清单。

**加载期校验**会把未识别的 ID 写入 `PluginInfo.manifest_warnings`。对照下方公开目录逐项核实宿主能力，只保留实际需要的声明。

### 插件间共享服务

双方须显式声明同一个 `service.<提供方清单名>:<操作名>`，例如 `service.data-store:read`。操作名以小写字母开头，只含小写字母、数字和下划线，最多 64 个字符。服务按高风险操作审核。`*`、`service.*` 及旧版兼容清单均不授予服务。UI 和工具入口各自独立。

- 提供方通过 `drifox_zero.sdk.pool_for()` 取得能力池，在自己的命名空间调用 `caps.provide(id, fn)` 发布函数。返回值可提前撤销服务，重复调用安全。只返回使用方所需的数据。
- 使用方调用 `handle = caps.inject(id, setup)`。`setup(ready)` 中的 `ready[id]` 是当前函数。每轮资源用 `ready.on_dispose(close)` 登记。组合服务用 `ready.provide(id, fn)` 在初始化成功后一起发布。
- `handle.snapshot()` 显示当前状态及缺少的必需项。`handle.retry()` 只重试失败的绑定，`handle()` 停止本次登记。服务撤销后请勿复用旧函数。
- 离线测试可把服务函数放进 `make_context(..., values={id: fn})`，也可以从 `plugin_testkit` 导入 `CapabilityRegistry`，将同一个实例通过 `registry=` 传给两个插件的 `make_context`，验证晚加载、撤销和恢复。

### 能力目录全集

下表列出宿主的静态能力目录 `CATALOG`。跨插件服务按精确 ID 动态解析。快照
随技能分发，新增能力以目标版本公开目录为准。会话操作见 [会话生命周期](session-lifecycle.md)。

> **能替代直连的三条优先用**：读自己的配置走 `plugin.config.read`（别 import
> `PluginConfigStore`）、要一段模型输出走 `model.complete`（别自建 openai
> client）、发 HTTP 走 `net.http`（别自己拉 httpx）。直连宿主内部模块的插件
> 会在宿主重构时静默碎掉，且不进能力审计。

| 能力 ID | 说明 | surfaces |
|---|---|---|
| `runtime.register` | runtime_service 在 agent_runtimes 入口提供的临时注册方法 | runtime |
| `context.budget.register` | context_service 在 budget_resolvers 入口提供的临时注册方法 | runtime |
| `context.tier.register` | context_service 在 context_tiers 入口提供的临时注册方法 | runtime |
| `session.engine.register` | session_service 在 engines 入口提供的临时注册方法 | runtime |
| `gateway.register` | integrations 在 gateways 入口提供的临时注册方法 | runtime |
| `session.implementation.register` | session_service 仅向声明对应实现契约的系统插件临时开放 | runtime |
| `runtime.implementation.register` | runtime_service 仅向声明对应实现契约的系统插件临时开放 | runtime |
| `model.implementation.register` | model_service 仅向声明对应实现契约的系统插件临时开放 | runtime |
| `tool.implementation.register` | tool_service 仅向声明对应实现契约的系统插件临时开放 | runtime |
| `hook.implementation.register` | hook_service 仅向声明对应实现契约的系统插件临时开放 | runtime |
| `context.implementation.register` | context_service 仅向声明对应实现契约的系统插件临时开放 | runtime |
| `event.implementation.register` | event_service 仅向声明对应实现契约的系统插件临时开放 | runtime |
| `permission.implementation.register` | permission_service 仅向声明对应实现契约的系统插件临时开放 | runtime |
| `storage.implementation.register` | session_storage 仅向声明对应实现契约的系统插件临时开放 | runtime |
| `hook.policy.register` | hook_service 在 hook_policies 入口提供的临时注册方法 | runtime |
| `runtime.policy.register` | runtime_service 在 loop_policies 入口提供的临时注册方法 | runtime |
| `model.adapter.register` | model_service 在 model_adapters 入口提供的临时注册方法 | runtime |
| `model.provider.register` | model_service 在 providers 入口提供的临时注册方法 | runtime |
| `model.serializer.register` | model_service 在 serializers 入口提供的临时注册方法 | runtime |
| `storage.register` | session_storage 在 storages 入口提供的临时注册方法 | runtime |
| `model.stream.register` | model_service 在 stream_sinks 入口提供的临时注册方法 | runtime |
| `tool.provider.register` | tool_service 在 tools 入口提供的临时注册方法 | runtime |
| `model.transport.register` | model_service 在 transports 入口提供的临时注册方法 | runtime |
| `model.metadata` | 当前模型 provider/名称/上下文/能力元数据 | ui, tool |
| `model.schema` | 指定 agent 视角的工具 schema | ui, tool |
| `model.config` | **完整模型配置（含已解密明文 API key）** | ui, tool |
| `model.config_for` / `model.set` | 按 query 解析可执行配置（含明文 key）/ 设置窗口服务商与模型（只改窗口实例态，`window_id` 可定向） | ui, tool / **ui** |
| `model.complete` | 用当前/指定模型做**一次性补全**（不带工具与历史上下文，消耗 token），返回完整文本；`prompt` 可为纯文本或 content blocks 列表（多模态看图）；请求头由宿主统一组装 | ui, tool |
| `provider.list` / `model.enumerate` | 服务商清单（**不含密钥与 URL**）/ 服务商可选模型列表（含视觉/思考标记） | ui, tool |
| `model.directory` | 服务商及模型目录单次快照，不含密钥与 URL | ui |
| `session.read` / `session.write` | 会话读写（write 写库 + 刷 UI + 发事件；两者 `window_id` 可定向到指定窗口） | ui, tool |
| `session.list` | 窗口内存会话列表（`host.session_manager.sessions`） | ui |
| `session.history` / `session.history.write` | **持久化**历史会话只读面 / 改写（置顶·移动·归档·恢复·删除·导入） | ui |
| `session.manage` / `session.invalidate` | 切换·新建当前会话 / 失效 system_prompt 缓存 | ui |
| `session.interrupt` / `session.new` / `session.send` | 停流 / 新建会话 / 发消息驱动一轮对话（均入队语义；send 支持 mode=queue/skip/hook、ephemeral、`window_id` 与 `expected_session_id` 定向） | ui, tool |
| `session.lifecycle` | 会话状态、所属窗口、后台事件与移除通知 | ui |
| `session.handoff` | 在原请求成功结束后将文档与继续指令交给新会话 | tool |
| `session.library` | 在首次打开前调用以接入当前用户普通对话，其他插件和 IM 的专属会话仍然隔离 | ui |
| `session.approval` | 自绘当前人工审批和提问，按会话、请求和调用标识提交决定 | ui |
| `session.active` | 单独授权接续桌面当前会话、草稿、运行中正文和事件 | ui |
| `session.command` | 按客户端和会话 ID 管理对话、控制生成、回答问题和审批 | ui |
| `session.state` | 查询协议、可选配置、所属会话列表及当前快照 | ui |
| `session.events` | 订阅所属会话的增量事件并在卸载时自动退订 | ui |
| `session.background` | 按插件和通道路由创建、恢复、配置、发送和停止后台会话，复用主程序会话调度 | ui |
| `session.thread` | 值式接口字典。创建后台普通会话，按发起会话授权读取目标状态、可见正文和订阅状态变化 | tool |
| `session.persist` | 把会话快照落库，不依赖窗口（headless 会话用） | ui |
| `session.title.commit` | 带守卫地提交会话标题（落库 + 首存团队元数据 + 跨窗口 UI 刷新） | ui |
| `session.focus` | 激活指定窗口并切换到指定 `session_id` | ui |
| `input.read` | 输入框文本与附件列表 | **ui** |
| `input.subscribe` | 订阅输入框编辑和补全事件 | **ui** |
| `input.suggest` | 在空输入框提供可采纳的续写建议 | **ui** |
| `input.write` | 写入输入框文本 | **ui** |
| `input.attach` | 向绑定窗口草稿添加已有本地文件，不发送消息 | ui |
| `agent.read` | 直接使用查询对象，例如 `pool["agent.read"].list_agents()`。查询返回角色定义的副本 | ui, tool |
| `subagent.run` | 派生子智能体 | tool |
| `runtime.executor.register` | 在自定义子代理执行器入口登记本插件实现（仅入口有效） | runtime |
| `runtime.turn.metrics` | 按会话 ID 和轮次 ID 读取脱敏统计快照，找不到时返回 `None` | ui |
| `runtime.turn.describe` | 按会话 ID 和轮次 ID 查询运行时标识、名称和轮次状态 | ui |
| `runtime.turn.subscribe` | 订阅单轮统计变化并返回退订函数。收到终态或插件卸载时自动退订 | ui |
| `runtime.session.metrics` | 按会话 ID 汇总轮次、请求、输出量、工具调用和权限检查次数 | ui |
| `interaction.entry.register` | 受信随包装配时登记当前插件启动入口（仅入口事务有效） | runtime |
| `workdir.read` / `workdir.write` | 工作目录读 / 切换 | ui（read 含 tool） |
| `project.read` / `project.write` | 项目读（当前/清单/元数据/根目录）/ 写（切换·新建·归档·导入导出·拖拽） | ui |
| `project.roots` | 读取已打开窗口的项目根路径，优先当前窗口 | ui |
| `project.workspace_dialog` | 打开当前项目的工作区设置，由用户选择并确认路径。临时对话和非当前项目不可用 | ui |
| `project.workdir` | **写库式**切换项目工作目录（关键文档登记 + 持久化 + 根目录标记恢复）；与 `workdir.write`（会话内）互补 | ui |
| `branch.refresh` | 失效分支检测缓存并刷新标题栏分支标签 | ui |
| `theme.read` | 主题 id/名称/配色/字体/字号 | ui |
| `tool.read` | 工具元信息 | ui, tool |
| `tool.register` / `tool.unregister` | **运行时**注册/注销插件工具（`source` 强制 `plugin:<name>`、`danger` 必填；卸载/重载时宿主按 source 兜底清理） | ui, tool |
| `tool.inject` | 为本插件登记或移除工具 schema 过滤器，owner 应与清单名相同 | ui / tool |
| `file.history` | 为当前文件工具提交登记可校验的修改前后版本 | tool |
| `file.open` | 打开本地文件与查询接管顺序，接管项通过 ui.slots 的 file:opener 注册。`value_style=value` | ui |
| `browser.open` / `browser.register` | 请求网页和本地 HTML / 在 UI 作用域登记处理函数（分别高权限授权，撤权后失效） | ui, tool / ui |
| `document.preview` / `document.preview.register` | 请求只读文档预览 / 在 UI 作用域登记预览处理函数（分别高权限授权） | ui |
| `capability.manage` | 经用户授权管理常用工具、技能和钩子，高权限 | tool |
| `session.interaction` | 按会话读取提问和审批，按请求与调用标识提交答复 | ui |
| `speech.local` | 使用系统已安装语言模型转写插件提供的录音 | ui |
| `ui.surfaces` | 原窗口按语义定位、绘制、更新和统计，随作用域卸载 | ui |
| `ui.slots` | 查询前端插槽与参数，按插件作用域注册、撤销界面条目 | ui |
| `ui.panels` | 查询设置与插件面板，新建独立视图嵌入前端容器 | ui |
| `ui.diff.review` | UI 线程取得准备函数，后台准备补丁，回 UI 线程展示。会话失效取消 | ui |
| `ui.session_preview` | 传入页面对象创建会话预览卡，随页面销毁，可锚定到列表行 | ui |
| `ui.post` | 将当前插件的回调投递到 Qt 主线程 | ui |
| `ui.provider.connect_local` | 为本插件注册的本机服务商同步聊天模型，保留手动连接和已有选择 | ui |
| `ui.welcome.refresh` | 请求刷新本插件当前显示的欢迎页 | ui |
| `ui.tray.notify` | 通过系统托盘发送通知 | ui |
| `ui.icons` | 主题图标集，原生控件也可用 SDK 的 `AppIcon` | ui |
| `ui.widgets.edge_navigator` | 在插件视口创建带预览和书签的刻度导航控件 | ui |
| `engine.session` / `engine.stack` | 创建引擎会话（消耗 token）/ 执行栈工厂 | ui |
| `engine.session.resume` | 按 session_id 恢复已有会话的对话引擎（IM 等 headless 会话续用） | ui |
| `platform.send` / `platform.read` | 通讯平台收发 | ui |
| `platform.status` | 读取本插件注册的网关连接状态 | ui |
| `platform.control` | 启停 IM 网关服务或单个平台连接（含重连、启用状态切换） | ui |
| `mcp.call` / `mcp.register` / `lsp.query` | MCP 调用 / 注册进程内 MCP server（gateway，接入方式见 components/mcp.md）/ LSP 查询 | tool / **ui** |
| `log.routes` | 读取宿主日志分流的子系统名，不含日志内容 | tool |
| `net.http` | 通用 HTTP(S) 请求（数据外发）：宿主统一超时 / 重定向 / 系统证书链，仅 `http(s)`，响应体限 10MB；自带代理或镜像重试的请求不要用它 | ui, tool |
| `ui.notify` `ui.card.show` `ui.card.hide` | 弹 InfoBar / 显示浮动卡 / 隐藏浮动卡 | ui |
| `ui.clipboard.write` | 写入系统剪贴板文本 | ui |
| `ui.url.open` | 用系统浏览器打开 HTTP 或 HTTPS 链接 | ui |
| `ui.settings.open` `ui.settings.close` | 打开本插件设置或关闭当前显示的本插件设置 | ui |
| `ui.artifacts.show` | 向消息卡片成果栏推成果条目（image/video/html/text/file）；工具侧常规通道是 `ToolResult.artifacts` 免声明字段 | ui, tool |
| `ui.exclusive` `ui.dialog` `ui.events` | 独占 UI 模式 / 文件与确认对话框 / UI 事件总线；`ui.events` 含全局对话报错 `conversation_error` 事件（payload: window_id/session_id/provider/model/message/error_type/timestamp），全局监听插件用它收所有窗口的事件 | ui |
| `conversation.activity` | 跨窗口对话活动通知栈，提供 `subscribe(callback)` 与 `snapshot(limit)`，以及 `states()`、`subscribe_states(callback)`，事件包含流、工具、提问、授权、完成、错误和会话切换 | ui |
| `permission.control` | 读取并提交指定窗口当前工具授权决定 | ui |
| `question.control` | 提问卡控制：订阅提问生命周期 / 读当前题目与已答 / 驱动倒计时 / 代用户提交答案 | ui |
| `stream.subscribe` | 订阅对话流事件（工具/流/错误/上下文/会话切换） | ui |
| `stream.errors` | 订阅**宿主窗口**对话报错（结构化：window_id/服务商/模型/error_type）；全局监听全部窗口走 `ui.events` 的 `conversation_error` | ui |
| `window.active` `window.current` `window.host` | 活跃窗口 / 窗口语义快照 / 宿主顶层窗口 | ui |
| `window.list` `window.events` `window.workbench` | 窗口 id 集 / tab 切换事件 / 右侧工作台页（`open_tab/close_tab/update_tab` 只管理本插件动态页签） | ui |
| `window.focus_main` | 恢复主程序窗口并请求前台焦点 | ui |
| `plugin.trial` | 插件扩展专用的 UI 试制与确认安装 | ui |
| `plugin.read` / `plugin.control` | 已安装插件列表 / 重载启停其他插件 | ui |
| `plugin.preferences` | 独立设置页管理插件公开配置表单，不含隐藏和凭据字段 | ui |
| `plugin.entries` | 侧栏分组、激活、方位与固定状态 | ui |
| `plugin.enable` | 启停其他插件并刷新界面，高权限，拒绝禁用自身 | ui |
| `plugin.reload_components` | 插件启停后的全组件补载/补卸载（含 plugin_changed 广播，宿主侧封装） | ui |
| `plugin.config.read` / `plugin.config.write` | 读写**本插件自己**的配置项（取值链 env → 存储值 → schema 默认由宿主实现；write 限 `config_schema` 字段或 `config_keys` 声明的自管键） | ui, tool / **ui** |
| `plugin.config.reset` | 重置当前插件自己的配置 | ui |
| `plugin.tools.manage` | 查询或切换当前插件自己的工具组件及指定工具 | ui |
| `plugin.deps` | 查询本插件依赖安装状态（缺失清单 / 环境问题）；装依赖仍由市场流程负责 | ui, tool |
| `command.read` / `command.reload` | 命令列表 / 命令热重载 | ui |
| `sync.register` | 注册本地目录进入云同步监控（目录内容打包备份到云端，数据外发） | ui |
| `team.member.open` | 从当前成员会话切换到同一团队的指定成员会话 | ui |
| `team.dispatch` | 从当前发起会话向现任团队 Leader 投递任务，高权限 | ui |
| `team.read` / `team.send` | 团队成员与运行状态 / 派发任务邮件（send 仅 tool）；已取得的只读或写入方法随作用域撤销 | ui, tool / **tool** |
| `team.manage` / `team.spawn` / `action.queue` | 建队退出加人踢人群发 / 为团队拉起成员窗口 / 窗口动作队列只读（peek，旧句柄随作用域撤销） | **tool** / ui, tool / **tool** |
| `team.session` | 团队历史会话恢复 / 归档 / 进入成员会话（跨窗口开标签页） | ui |
| `cache.purge` | 清理主程序进程内 LRU 缓存 | ui |
| `process.start` | 启动后台进程（argv 数组、无 shell，独立于宿主生命周期） | ui, tool |
| `process.policy` | 按宿主策略准备命令、沙箱和进程配额。`value_style=value` | ui, tool |
| `app.restart` | 重启宿主程序（拉起新进程并退出当前实例；**销毁性，会丢弃未保存的界面状态**） | ui |
| `task.compute` | 共享进程独立解释器（打包版用工作线程），纯 Python 无闭包同步函数，入参和返回均为最多 4 MiB 的 bytes，不传窗口和宿主对象 | ui, tool |
| `task.background` | 宿主线程池跑插件后台任务，返回句柄（`cancelled()` / `progress()` / `cancel()`）；`on_done` / `on_error` 由宿主派回主线程 | ui, tool |
| `storage.data_dir` / `storage.db` | 插件数据根目录 / 通用数据库执行（受限代理：表名须 `plugin_<name>_` 前缀，禁 ATTACH/PRAGMA） | ui, tool |
| `secret.read` / `secret.write` | 本插件凭据读写（系统密钥库；account 自动带 `plugin:<name>:` 前缀，跨插件不可读；write 传空串 = 删除，密钥库不可用时返回空/False，不落明文盘） | ui, tool |
| `config.read` / `config.write` | 按 key 读写主程序配置项（**不含密钥**，密钥走 `model.config`；write 仅已声明项） | ui |
| `host.raw` | 裸 `main_widget` / `backend` 对象引用（逃生舱） | ui |
| `plugin.log` / `state.kv` | 带前缀的 logger / 窗口级 KV（**恒放行，无需声明**） | - |

支持 `"tool.*"` 与 `"*"` 通配；`state.kv`、`plugin.log` 是 UNGATED，不声明也有。

### 按依赖启停功能

`caps = ctx["capabilities"]`。可通过 `caps.inject(["session.read", "session.lifecycle"], setup)` 在两项实现都可用时启动局部功能。`setup` 接收以能力 ID 为键的字典，可返回无参清理函数。实现被替换时先清理再启动。卸载、撤权或主动调用返回的停止函数后，旧订阅不会复活。UI 功能须在主线程登记。

### 取能力的两条路

| 场景 | 入口 |
|---|---|
| 有 `ctx`（浮动卡 / 工作台页 / 输入按钮回调） | `ctx["capabilities"][cap_id]`，或 `ctx["services"][legacy_key]` |
| **无 ctx（独立弹窗 / 浮动卡壳 / 桥 / 后台线程 / 模块级）** | `from drifox_zero.sdk import caps_for; caps_for(cap_id, plugin=PLUGIN_NAME, surface="ui")` |

⚠ **独立弹窗（`window`）拿不到 `ctx["services"]`**：`PluginWindow` 只
注入 `context_provider`，不注入 `services` / `capabilities`。弹窗内一律走
`caps_for(cap_id, plugin=PLUGIN_NAME, surface="ui")`（显式传参，别依赖调用栈推断；
host 由宿主解析：插件绑定窗口 → 活跃窗口）。实测 `caps_for("input.write")` 在弹窗内可取到。
取回 `None` 先查日志 `[caps_for] plugin=… cap=… 不可用（declared=…, catalog=…）`。

⚠ `legacy_key` 只覆盖部分能力（见 catalog 的 `LEGACY_MAP`）。`input.write`、
`theme.read`、`ui.dialog` 等**没有 legacy 键**，`ctx["services"]` 里查不到，
必须走 `capabilities` 或 `caps_for`。

⚠ 依赖 host 的能力（`input.*`、`session.*`、`window.*`）在无窗口上下文里会
失败（如 `theme.read` 报 `'NoneType' object has no attribute ...`）。取到
`None` 要有兜底，不能假设一定可用。

能力清单（含 `config.read`：按 key 读主程序非敏感配置，密钥类字段拒读回落 default）、SDK 稳定性分级契约（`drifox_zero.sdk` 是唯一稳定契约面，符号分 stable / provisional 两级；越界 import 自检 `python tools/check_sdk_imports.py`）、新增能力的四步流程见 [docs/plugins/capabilities.md](../../../../../docs/plugins/capabilities.md)。

---

## E1 配置契约（config_schema）

在 manifest 里声明 `config_schema`，主程序自动在「设置 → 插件」的插件详情页渲染配置表单；用户保存后值写入 `PluginConfigStore`，插件代码随时读取。没声明 `config_schema` 的插件同样会出现在插件列表里，可以在详情页查看权限与关于信息。

> 读值一律走能力 `plugin.config.read`（`caps_for("plugin.config.read")` 或
> `ctx["capabilities"]["plugin.config.read"]`）：env → 存储值 → schema 默认
> 三级链由宿主实现，插件不 import `PluginConfigStore`。工具执行时读配置同样
> 可用（该能力 ui / tool 两面都开）。

### 结构

```json
"config_schema": {
    "title": "配置卡片标题",
    "fields": [ { "...字段属性见下表...": "..." } ]
}
```

### 字段属性（15 个）

| 属性 | 必填 | 说明 |
|------|------|------|
| `key` | ✅ | 字段键，插件读配置的 key，插件内唯一 |
| `label` | ✅ | 设置页展示名 |
| `type` | ✅ | 8 种类型之一（见下表） |
| `default` | 建议 | 默认值（三级链兜底；≤8KB） |
| `env` | 可选 | 环境变量名，取值优先级最高 |
| `placeholder` | 可选 | 输入框占位文本 |
| `description` | 可选 | 字段说明（≤2KB，卡片内展示） |
| `options` | select 必配 | 下拉选项（三形态见下） |
| `min` / `max` | number 可选 | 数值范围 |
| `step` | number 可选 | 步长 |
| `rows` | textarea 可选 | 行数 |
| `url` | link 必配 | 链接地址 |
| `action` | action 必配 | 工具编排配置（见下） |
| `required` | 可选 | 必填标记（默认 `false`）。为 `true` 时表单字段名后显示星号，值为空即计入「待配置」：插件在设置列表置顶，详情页顶部提示待填项，搜索筛选项可只看待配置 |

### type 全集（9 种）

| type | 控件 | default 示例 |
|------|------|-------------|
| `text` | 单行文本 | `"wss://example.com/ws"` |
| `password` | 密文输入（不明文回显）。**值不落 `config.json`**：存储层自动写系统密钥库（macOS Keychain / Windows 凭据管理器），读取时也自动从密钥库取；密钥库不可用的平台回退明文 | `""` |
| `bool` | 开关 | `false` |
| `select` | 下拉选择，配 `options` | `"auto"` |
| `number` | 数字输入（别名 `int`/`integer` 自动归一为 `number`） | `30` |
| `textarea` | 多行文本 | `"line1\nline2"` |
| `link` | 链接（打开浏览器，不存值场景） | `"https://..."` |
| `action` | 动作按钮（编排插件注册的工具，点击即调用） | 无 |
| `model` | 服务商 + 模型两级下拉（首项「跟随当前会话模型」= 空值）。存储值 `服务商显示名:模型名`，与 `model.config_for` 同语义；需在 capabilities 声明 `provider.list` + `model.enumerate` | `""` |

### select 的 options 三形态

```json
// 形态一：字符串数组（值=显示名）
"options": ["auto", "on", "off"]

// 形态二：对象数组（value/label 分离）
"options": [
    {"value": "auto", "label": "自动（推荐）"},
    {"value": "on",   "label": "强制开启"}
]

// 形态三：对象映射（key=value，label 为注释序）
"options": {"auto": "自动", "on": "开启", "off": "关闭"}
```

### action：工具编排

`type: "action"` 的字段在卡片上渲染为按钮，点击后调用插件注册的工具（tools 组件），用于「测试连接」「立即刷新」类动作：

```json
{
    "key": "test_connection",
    "label": "测试连接",
    "type": "action",
    "action": {
        "tool": "test_connection",
        "args": {"timeout": 10},
        "poll": {
            "interval_ms": 2000,
            "max_rounds": 30,
            "stop_when": {"data.status": ["done"]}
        },
        "image_width": 480
    }
}
```

约束：`poll.interval_ms` 必须 ≥1000；`stop_when` 是**对象**——键为结果寻址路径（如 `data.status`），值为命中集合（如 `["done"]`），写成字符串会被宽容解析丢弃，导致轮询永不提前终止；`ToolActionSpec` 无 `dialog_title/dialog_width/dialog_height` 字段，声明会被忽略。

### 取值三级链：env → 存储 → 默认

插件读取一个配置值时按此优先级：

```
① env 指定的环境变量（若非空）   ← 最高
② PluginConfigStore 存储值       ← 设置卡保存的用户值
③ config_schema 的 default       ← 兜底
```

### 存储路径与读取代码

存储位置：`<app_data>/plugin_data/<plugin>/config.json`（`<plugin>` = plugin.json 的 `name`；旧版散存位置由主程序自动迁移，无需手工处理）。

插件在清单中声明 `plugin.config.read` 后，可以在本插件的回调中读配置。写入还需要 `plugin.config.write`，可写键必须在 `config_schema` 或 `config_keys` 里声明。

```python
from drifox_zero.sdk import caps_for

read = caps_for("plugin.config.read")
if read is not None:
    endpoint = read("endpoint", "wss://example.com/ws")
    secret = read("api_secret", "")
```

在设置卡的保存回调里合并写入本插件的字段，并检查返回值。

```python
write = caps_for("plugin.config.write", surface="ui")
saved = write is not None and write({"endpoint": endpoint, "api_secret": secret})
```

### 什么时候不要用 E1 自动卡

需要可编辑下拉、运行时选项、字段联动、行尾外链或「测试连接」按钮时，写自绘卡并注册 `settings:<section> · ..., priority=1` 覆盖自动卡。布局口径、控件选型、折叠高度、连通性测试范式与审查清单见 [settings-card.md](settings-card.md)。

> 覆盖后 `config_schema` 里的 `link` / `action` 字段不再显示，自绘卡必须自己补回这些入口。

---

## 完整示例（含 config_schema）

```json
{
    "name": "my-plugin",
    "description": "一句话描述插件功能",
    "version": "0.1.0",
    "author": {
        "name": "Your Name",
        "email": "your@email.com"
    },
    "homepage": "https://github.com/your/repo",
    "license": "GPL-3.0-or-later",
    "type": "user",
    "icon": {"light": "icon.svg", "dark": "icon_dark.svg"},
    "keywords": ["drifox", "my-plugin", "example"],
    "components": {
        "commands": true,
        "providers": true,
        "team_templates": true,
        "ui": true,
        "tools": true
    },
    "config_schema": {
        "title": "我的插件配置",
        "fields": [
            {"key": "enabled", "label": "启用", "type": "bool", "default": false},
            {"key": "endpoint", "label": "接入点", "type": "text",
             "default": "wss://example.com/ws", "placeholder": "wss://..."},
            {"key": "api_secret", "label": "Secret", "type": "password", "default": ""},
            {"key": "interval", "label": "刷新间隔（秒）", "type": "number",
             "default": 30, "description": "0 表示不自动刷新"},
            {"key": "mode", "label": "模式", "type": "select", "default": "auto",
             "options": [
                 {"value": "auto", "label": "自动"},
                 {"value": "manual", "label": "手动"}
             ]}
        ]
    },
    "drifox": {
        "min_version": "0.5.0"
    }
}
```

---

## 校验规则速查

| 规则 | 说明 |
|------|------|
| `name` | 必须 `^[a-z][a-z0-9-]{1,63}$`，与目录名一致 |
| `version` | 必须符合 SemVer `^\d+\.\d+\.\d+(-[a-z0-9.-]+)?$`；每次修改后更新 |
| `components.*` 启用 | 对应目录/文件必须存在 |
| `dependencies.*` | 被引用的插件也必须存在 |
| `description` | ≤200 字 |
| `config_schema.fields[].key` | 插件内唯一；存储 key 与插件 `name` 绑定 |
| `config_schema.fields[].type` | 8 种之一；`int`/`integer` 别名归一为 `number` |
| `config_schema` 资源上限 | fields ≤50；单个 default ≤8KB；description ≤2KB |
| JSON Schema | 必须通过 `schemas/plugin.schema.json` |

---

## 版本演进策略

```jsonc
// 开发阶段：0.1.x
"version": "0.1.0"
// 首次发布：1.0.0
// 破坏性变更 → 升 major；新增功能 → 升 minor；Bug 修复 → 升 patch
```
