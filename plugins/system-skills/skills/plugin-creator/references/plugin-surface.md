---
description: 插件可用面权威清单——装机环境下能 import 什么、稳定 SDK 符号、能力 ID、何时不能用主程序内部路径
---

# 插件可用面（装机环境下唯一可信的边界）

**这一篇回答一个问题：用户装的是编译后的软件，插件代码能依赖什么？**

答案很硬：**优先依赖下列公开接口**。其余路径在装机环境里根本不存在。

仅在测试进程使用随技能分发的能力目录、注册表和能力池源码。如何为公开能力传入替身、校验声明与调用形态，见 [脱离宿主测试](testing.md#脱离宿主)。

## 一、插件边界

运行时由 `drifox-zero` 引擎加载。配置、存储、会话、工具、IM 和 Qt 都有各自的发布者。开发者通过 `drifox_zero.sdk` 导入公开契约，通过宿主传入的注册入口声明组件，通过能力池调用其他插件的操作。即使在源码分发版能看到其他插件的 Python 文件，也不能跨插件导入这些实现。

插件可以用相对导入组织自己的代码。系统插件和用户插件都要遵循服务边界。配置读写对应 `plugin.config.read`、`plugin.config.write`。可调用的入口、发布服务的写法与依赖释放流程见 [服务组件](components/services.md)。

## 二、SDK 类型和函数

[稳定 SDK 清单](sdk-api.md) 列出长期支持的名称。下列分组包含可用的辅助接口，使用时用 `sdk_stability(name)` 核对目标版本的稳定状态。

### 数据契约（跨进程/跨插件序列化依赖）

`ToolResult` `PARAM_SCHEMA` `ContainerType`

### token 与模型能力

`estimate_tokens` `count_messages_tokens` `get_model_capabilities` `resolve_model_capabilities` `normalize_reasoning_effort` `get_provider_profile` `detect_provider_family` `resolve_context_limit` `resolve_max_output_tokens`

### 工具参数与进度

`LINE_ESTIMATE_STEP` `build_progress_payload` `extract_partial_path` `should_emit_progress` `normalize_tool_name` `classify_tool_danger` `DANGER_SAFE` `make_summarize_from_preview`

### 工具注册表门面

`tool_registry_api` `RegistryProxy`

### 能力池入口

`caps_for` `pool_for` `declared_for`

### 设计 token（UI 一致性）

`Colors` `qcolor_from_token` `readable_text_on` `font_size_css` `scale_font_size` `scale_icon_size` `get_ui_font_size` `apply_font_size_to_widget` `Animations` `Shadows` `BorderRadius`

### 主题与样式

`bind_theme_qss` `replay_theme_qss` `retarget` `get_unified_scrollbar_style` `make_card_content_opaque` `card_container_surface_color` `global_font_family` `alpha_tint`

### 路径 / 时间 / 项目元数据

`get_app_data_dir` `get_project_color` `format_relative_time` `extract_project_initials`

### 渲染辅助

`html_escape` `unescape_newlines` `summarize_diff` `render_diff_preview` `get_message_preview`

### 上下文阈值与技能查询

`cfg_ratio` `cfg_int` `offload_skip_tools` `prune_skip_tools` `prune_tool_result` `resolve_tool_result_max_len` `load_skill` `get_local_skills` `get_skill_by_name`

### 命令与进程

`check_restricted_write` `classify_command` `needs_shell` `run_safe` `run_with_shell`

### 其他

`create_agent_manager` `GitWorktreeDetector` `TurnSnapshots` `WorktreeInfo` `append_text_block` `extract_reasoning_delta` `messages_to_responses_input` `tools_to_responses` `clear_cache` `provider_quota_exclude_keys`

### IM 网关平台（写网关插件必须用）

`BasePlatformAdapter` `MessageEvent` `MessageType` `SendResult` `ChatInfo` `MessageHandler` `get_gateway_data_dir` `get_cache_dir` `get_gateway_service` `get_platform_manager` `shutdown_gateway_service` `get_group_history_store`

`BasePlatformAdapter` 是抽象基类（`ABC`），网关适配器**必须继承**它。`MessageEvent` / `MessageType` / `SendResult` / `ChatInfo` 是收发消息的数据载体，`get_cache_dir(platform)` 用于入站媒体缓存。详见 `components/gateways.md`。

### 主题 / 事件总线 / 主窗口

`theme_manager` `alive_window_instances` `UIEventBus` `EV_WELCOME_TAB_REFRESHED` `EV_PLUGIN_ENTRIES_CHANGED` `EV_PROJECT_CHANGED` `EV_THEME_CHANGED` `TabManagerWindow`

`theme_manager` 是单例，常用方法：`is_light_theme()` / `get_current_theme_id()` / `register_refresh_target()` / `unregister_refresh_target()`。订阅主题变化、取 Dialog 父窗口、遍历存活窗口都走这里。`UIEventBus.publish` 是**同步直调**（订阅回调在调用线程执行），只能在 GUI 线程调用；worker 线程先经 queued signal 回主线程。

### 团队与命令

`TemplateManager` `FunctionCommandHandlers`

团队状态由执行进程持有。旧的 `TeamManager` 单例类不再属于 SDK：插件应声明 `team.read`（UI / tool）获取只读视图，发送任务使用 `team.send`（tool），管理操作使用 `team.manage`（tool）。不要直接实例化内部管理器或绕过授权。

`FunctionCommandHandlers.register(name, handler)` 注册 `function` 类型斜杠命令的实现（命令定义在 `.md`，执行逻辑在插件里）。

### 插件与平台杂项

`plugin_roots` `post_to_main` `resolve_extra_headers` `normalize_artifact_items` `get_gateway` `get_family` `restart_application`

- `plugin_roots()` → `List[Path]`，返回系统根 + 用户根（绝对路径，已过滤不存在的）。定位自己安装位置、遍历其他插件时用，**别 import 私有的 `_plugin_roots`**
- `post_to_main(fn)` → 后台线程安全地把调用投递到主线程
- `resolve_extra_headers(...)` → 服务商动态请求头。自建 transport/adapter 时必须用，否则缺头 400
- `get_gateway()` → 本地 MCP 网关（进程内 MCP server）

### 怎么用

```python
from drifox_zero.sdk import estimate_tokens, Colors, caps_for, ToolResult
```

**按需加载**：sdk 用 PEP 562 模块级 `__getattr__` 延迟取符号。只用到纯函数的插件不会被迫拉起 Qt 栈（实测 `import drifox_zero.sdk` 只 +1 个模块）。

**查稳定性**：

```python
from drifox_zero.sdk import sdk_stability
print(sdk_stability("ToolResult"))   # 'stable'
```

不在 `_STABLE` 里的符号标为 **provisional（临时）**：签名可能随主程序内部实现调整，能用但别写进长期逻辑。

---

## 三、能力 ID（`ctx["capabilities"]` / `caps_for`）

需要宿主运行时状态、有副作用的动作，全走能力池。清单见 `references/manifest.md` 的「能力目录全集」。

两类取法：

| 场景 | 入口 |
|---|---|
| 有 `ctx`（浮动卡 / 工作台页 / 输入按钮回调 / 工作区页面） | `ctx["capabilities"][cap_id]` |
| 无 ctx（独立弹窗 / 后台线程 / 模块级） | `from drifox_zero.sdk import caps_for; caps_for(cap_id)` |

```python
from drifox_zero.sdk import caps_for

notify = caps_for("ui.notify", surface="ui")
if notify:
    notify("插件已加载")
```

能力池的价值不只是「能用」：声明在 manifest 里的能力会被审计，用不到的可以删，用到未声明的会报异常。**这层有账**。

---

## 四、服务与依赖

动态服务 ID 采用 `service.<插件名>:<操作名>`。发布者和消费者分别在自己的清单里列出准确 ID。`*` 不会授予动态服务。原来的 `ctx["services"]` 只用于已存在的兼容映射，新增操作请用 `ctx["capabilities"]`、`pool.inject` 或 `apply(ctx)`。

## 五、契约与注册表

`drifox_zero.sdk` 由已发布的契约组成。例如序列化器可以导入 `SerializeContext` 和 `SerializeResult`。注册组件时使用加载器传给 `register(registry)` 的对象。缺少公开入口时，先查目标版本的能力声明。不能导入私有实现、绕过授权或依赖进程内全局对象。

## 六、自查你的插件

```bash
python tools/plugin_import_guard.py --strict
```

会列出 `plugins/**/*.py` 里所有超出允许面的 import。

**装机用户没法跑这个**（没有 `tools/`）。所以这条只适用于你自己开发时。用户侧的自查手段是：插件加载失败时看 `%USERPROFILE%\.drifox\logs\`，见 `drifox-help` 技能的 `troubleshooting.md`。

---

## 七、写插件时的判断顺序

遇到「我需要 X」时，按这个顺序找：

1. 纯函数和类型查 [稳定 SDK](sdk-api.md) 与 [临时 SDK](sdk-provisional.md)，组件签名查对应公开契约。
2. 宿主操作查 `manifest.md` 的能力目录，核对调用面、权限与值类型。
3. 未收录时核实目标版本。无法确认就报告缺少的接口，不通过私有模块、全局单例或自行建池绕行。

---

## 八、旧插件迁移

已安装扩展可在自身的加载作用域内使用部分旧 SDK 符号。迁移时逐项换成上文的公开契约和能力 ID，并在停用、重新加载、服务恢复三个阶段检查资源交接。旧模块路径仅用于识别待迁移代码。
