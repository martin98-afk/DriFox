---
description: 插件可用面权威清单——装机环境下能 import 什么、106 个稳定 SDK 符号、101 个能力 ID、何时不能用主程序内部路径
---

# 插件可用面（装机环境下唯一可信的边界）

**这一篇回答一个问题：用户装的是编译后的软件，插件代码能依赖什么？**

答案很硬：**只能依赖下面列出的四类面**。其余路径在装机环境里根本不存在。

仅在测试进程使用随技能分发的能力目录、注册表和能力池源码。如何为公开能力传入替身、校验声明与调用形态，见 [脱离宿主测试](testing.md#脱离宿主)。

### 为什么必须读这篇

开发时你在源码仓库里，任何模块都打得开、跳得过去。但你交付的用户装的是 `Drifox.exe` + `_internal/`：

```
DriFox/
├── Drifox.exe
└── _internal/
    ├── app/
    │   └── resources/          ← 只有 web 资源，没有任何 .py
    ├── plugins/                ← 41 个插件，含全部技能文档
    └── *.pyd                   ← 编译后的主程序
```

实测：`_internal/app/` 下只有 `resources/` 一个子目录，**零 `.py` 文件**。主程序全部编译进 `.pyd`。

所以在技能文档里写主程序内部路径做参考，等于给用户一串查不到的路径。这不是「文档不够详细」，是**指路指到不存在的门**。

---

## 一、合法 import 面（6 个前缀）

来源：宿主 `plugin_import_guard` 的 `ALLOWED_PREFIXES`，与 `app.plugins.sdk` 的 docstring 一致。这 6 个前缀就是插件全部合法 import 面：

| 前缀 | 里面有什么 |
|---|---|
| `app.plugins.sdk` | **106 个稳定符号**，见下节。这是主力面 |
| `app.plugins.contracts` | 全部 Protocol / dataclass 契约（23 个文件） |
| `app.plugins.registries` | 注册表单例（`get_instance()`） |
| `app.plugins.capabilities` | 能力目录 `CATALOG`、建池、`caps_for` |
| `app.plugins.managers.plugin_manager` | 插件清单查询（marketplace / installer 类需要） |
| `app.plugins.managers.plugin_config_store` | 自己的配置存储 |
| `app.plugins.deps_loader` | 依赖安装器 |
| `app.core.sync.config_sync` | 云同步注册型扩展点 |

除此之外的 `app.*` 一律非法。`plugin_import_guard.py` 会扫出来。

**注意 `system` 插件例外**：`plugins/system-*` 是主程序内部契约的插件化实现，它们 deep import 主程序是设计如此，不计入违规。你写的是用户插件，没有这个豁免。

---

## 二、106 个稳定 SDK 符号（`app.plugins.sdk`）

这是**唯一保证跨版本不破的面**。sdk 的 docstring 写得很明确：

> 收录符号默认**稳定**：主程序保证它存在于本模块、签名与语义不变；要改就得先改这里并在 CHANGELOG 记破坏性变更。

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

`theme_manager` `alive_window_instances` `UIEventBus` `EV_WELCOME_TAB_REFRESHED` `EV_PROJECT_CHANGED` `EV_THEME_CHANGED` `TabManagerWindow`

`theme_manager` 是单例，常用方法：`is_light_theme()` / `get_current_theme_id()` / `register_refresh_target()` / `unregister_refresh_target()`。订阅主题变化、取 Dialog 父窗口、遍历存活窗口都走这里。`UIEventBus.publish` 是**同步直调**（订阅回调在调用线程执行），只能在 GUI 线程调用；worker 线程先经 queued signal 回主线程。

### 团队与命令

`TeamManager` `TemplateManager` `FunctionCommandHandlers`

`FunctionCommandHandlers.register(name, handler)` 注册 `function` 类型斜杠命令的实现（命令定义在 `.md`，执行逻辑在插件里）。

### 插件与平台杂项

`plugin_roots` `post_to_main` `resolve_extra_headers` `normalize_artifact_items` `get_gateway` `get_family` `restart_application`

- `plugin_roots()` → `List[Path]`，返回系统根 + 用户根（绝对路径，已过滤不存在的）。定位自己安装位置、遍历其他插件时用，**别 import 私有的 `_plugin_roots`**
- `post_to_main(fn)` → 后台线程安全地把调用投递到主线程
- `resolve_extra_headers(...)` → 服务商动态请求头。自建 transport/adapter 时必须用，否则缺头 400
- `get_gateway()` → 本地 MCP 网关（进程内 MCP server）

### 怎么用

```python
from app.plugins.sdk import estimate_tokens, Colors, caps_for, ToolResult
```

**按需加载**：sdk 用 PEP 562 模块级 `__getattr__` 延迟取符号。只用到纯函数的插件不会被迫拉起 Qt 栈（实测 `import app.plugins.sdk` 只 +1 个模块）。

**查稳定性**：

```python
from app.plugins.sdk import sdk_stability
print(sdk_stability("ToolResult"))   # 'stable'
```

不在 `_STABLE` 里的符号标为 **provisional（临时）**：签名可能随主程序内部实现调整，能用但别写进长期逻辑。

---

## 三、101 个能力 ID（`ctx["capabilities"]` / `caps_for`）

需要宿主运行时状态、有副作用的动作，全走能力池。清单见 `references/manifest.md` 的「能力目录全集」。

两类取法：

| 场景 | 入口 |
|---|---|
| 有 `ctx`（浮动卡 / 工作台页 / 输入按钮回调 / 工作区页面） | `ctx["capabilities"][cap_id]` |
| 无 ctx（独立弹窗 / 后台线程 / 模块级） | `from app.plugins.sdk import caps_for; caps_for(cap_id)` |

```python
from app.plugins.sdk import caps_for

notify = caps_for("ui.notify")
if notify:
    notify("插件已加载")
```

能力池的价值不只是「能用」：声明在 manifest 里的能力会被审计，用不到的可以删，用到未声明的会报异常。**这层有账**。

---

## 四、`ctx["services"]` 的 19 个服务（补充面）

有 ctx 时还能拿到 `services`，这是更贴近内部实现的通道：

`get_model_config` `get_provider_config` `get_tool_executor` `get_agent_manager` `get_agent_prompt` `get_tools_schema` `set_workdir` `get_workdir` `sync_working_directory` `conversation_stack` `create_engine_session` `save_messages_to_session` `enter_exclusive_ui_mode` `exit_exclusive_ui_mode` `hide_card` `notify` `send_to_platform` `list_platform_sessions` `list_platforms`

完整说明见 `components/ui-modules.md` 的 EngineHost 一节。

**优先用 capabilities，不够再用 services**。后者不裁剪、不进审计，更贴内部实现。

---

## 五、那契约文件呢？能不能读

**能**。`app/plugins/contracts/` 是合法的，`from app.plugins.contracts.storage import SessionStorageEngine` 在装机环境里正常工作——因为 `.pyd` 里包含了这些模块，Python 的 `import` 走的是编译后的模块加载器，不是文件系统路径。

**但你不能「读」它的源码**。装机环境里没有 `.py` 文件，只有编译后的模块。所以「字段定义在某个 .py 里」这种写法对用户是死引用，字段必须抄进正文。

**正确做法**：文档把契约内容**抄进正文**（字段表、方法签名、语义），路径只作为「主程序内部有对应实现」的注记，不作为「你去打开它」的指引。

---

## 六、自查你的插件

```bash
python tools/plugin_import_guard.py --strict
```

会列出 `plugins/**/*.py` 里所有超出允许面的 import。

**装机用户没法跑这个**（没有 `tools/`）。所以这条只适用于你自己开发时。用户侧的自查手段是：插件加载失败时看 `%USERPROFILE%\.drifox\logs\`，见 `drifox-help` 技能的 `troubleshooting.md`。

---

## 七、写插件时的判断顺序

遇到「我需要 X」时，按这个顺序找：

1. **SDK 有吗**？`from app.plugins.sdk import X` —— 106 个符号，优先
2. **能力池有吗**？对照 `manifest.md` 的 101 个能力 ID
3. **契约里有吗**？`app.plugins.contracts` 的 Protocol/dataclass
4. **注册表能拿吗**？`app.plugins.registries` 的单例
5. **`ctx["services"]` 有吗**？19 个服务
6. **都没有** → 这个能力不存在或不开放。**报告用户，不要造 workaround**

第 6 条是硬停止。deep import `app.core.xxx` 写出来的插件，用户升级主程序后大概率静默碎掉，而且碎在运行时某个不常走的分支。

---

## 八、已经在文档里的死引用怎么办

本技能包的文档里仍有指向 `app/core/...` 的路径。区分两种用法：

| 用法 | 该不该保留 |
|---|---|
| 「字段定义在 `xxx.py:83`」——让读者去打开 | ❌ 对装机环境无意义，应改为把内容抄进正文 |
| 「主程序侧对应实现在 `xxx.py`」——说明对应关系 | 🟡 可保留，但要标清「仅源码仓库可见」 |

看到这类路径时，按上表判断。**你需要的所有信息都应该在文档正文里，不该依赖打开源码**。
