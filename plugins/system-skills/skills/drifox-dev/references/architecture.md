# DriFox 架构参考

## 一、先找服务发布者

从 `main.py` 或 `cli.py` 的入口名出发，查 `plugins/*/.drifox-plugin/plugin.json` 中的 `system_services.entries`。完整说明位于 `docs/plugins/drifox-zero.md`。应用专有代码都在 `plugins/`，引擎可以用 `python -I -S` 单独运行。

## 二、按功能定位

| 需求 | 常用入口 |
| --- | --- |
| 对话、会话、工具调用循环 | `plugins/conversation_engine/core/conversation/` |
| 上下文和工作线程 | `plugins/conversation_engine/core/context/`、`core/workers/` |
| 配置和全局状态 | `plugins/foundation/utils/`、`infra/` |
| 数据持久化 | `plugins/session_storage/store/` |
| 网关和认证 | `plugins/system-im/services/`、`plugins/integrations/` |
| UI 变更 | `plugins/qt_frontend/main_widget.py`、`widgets/`、`live_ui.py` |
| 组件发现与文件变更分派 | `plugins/extension_host/managers/plugin_manager.py`、`host.py` |

## 三、插件引擎

`drifox-zero/drifox_zero/` 处理作用域、插件依赖、事件、服务发布和撤销。应用插件在清单定义契约，通过 `services/__init__.py` 注册。普通插件声明准确的能力 ID，从能力池取操作，从 `drifox_zero.sdk` 取公开类型。避免跨插件导入实现。更新后运行 `tools/plugin_import_guard.py --strict`。

## 四、工具执行

`plugins/tool_runtime/` 下的 `toolkit/` 包含工具注册、名称映射和可复用接口，`execution/` 负责执行，`runtime/` 提供运行时服务。具体工具实现位于各插件的 `tools/` 目录。工具 schema、别名和风险等级仍在注册时统一提供。

## 五、`plugins/qt_frontend/widgets/`（UI 层）

| 文件 | 职责 |
|------|------|
| `message_card.py` | 消息卡片 + `CodeWebViewer`（骨架屏 / 流式注入 / 打字机 / FLIP / 图表），**最热文件** |
| `main_widget.py` | 主窗口（21K+ 行）：发送、滚动锚定、卡片配额回收、事件总线接线 |
| `tab_manager_window.py` | 多窗口 / 多标签：`_ContentStack` 叠放、`ResizeOrchestrator`、工作台 |
| `webview_pool.py` | `WebViewPool` WebEngine 实例池 |
| `height_commit_batch.py` | `HeightCommitBatch` 批量高度提交 + 锚点保持 |
| `resize_orchestrator.py` | resize 期协调，避免抖动 |
| `workbench_panel.py` | 右侧工作台（插件页槽位） |
| `bottom_input_area.py` | 输入区 |
| `cards/` `modules/` | 卡片组件 / 主窗口拆分模块 |

## 六、`plugins/` 中的部分插件

| 插件 | 提供组件 |
|------|---------|
| `system-interact` | `tools/` |
| `system-title-generator` | `ui/`（订阅 title.request 事件，调 model.complete 生成会话标题，模型可在插件设置选） |
| `artifacts-manager` | `ui/`（卡片成果栏，`register_card_inline_panel` 通道）+ `tools/`（`show_artifacts`） |
| `system-hooks` | `hooks/` |
| `system-hook-policies` | `hook_policies/` |
| `system-commands` | `commands/` |
| `system-agents` | `agents/` |
| `system-skills` | `skills/` |
| `system-themes` | `themes/` |
| `system-model-adapters` | `model_adapters/` |
| `system-loop-policies` | `loop_policies/` |
| `system-serializers` | `serializers/` |
| `system-storages` | `storages/` |
| `system-providers` | `providers/` |
| `system-team-templates` | `team_templates/` |
| `system-mcp` | `.mcp.json` |
| `system-cleaner` | `ui/`（缓存清理） |

> 标题面能力 `session.title.commit` 的 provider 在 `plugins/conversation_engine/capabilities/title_core.py`；`title.request` 事件由宿主 `_publish_title_request()` 发布。
| `assistant_hub` | 人格 / 记忆 / Dream 编译（独立大插件） |
| `agent_trace` `context-usage-stats` `file-tree` `plugin-marketplace` `share-history` `shortcut-manager` `welcome_changelog` | 功能插件 |

用户级插件：`~/.drifox/plugins/`（watchfiles 热扫描，用户根覆盖 system 根）。

## 七、关键信号链（后端 → 前端）

- 会话：`session_created(str)` / `message_received(dict)`
- 流式：`stream_started()` / `stream_chunk(str)` / `stream_finished(dict)`
- 工具：`tool_call_started(...)` / `tool_result_received(...)` / `permission_requested(...)`
- 其它：`context_updated(token_count, limit)` / `error_occurred(str)`

> 改后端信号必须确认前端有对应槽连接；UI 侧横切事件优先走 `plugins/foundation/infra/ui_event_bus.py`。

## 八、不要做的三件事

1. 不要在 `main_widget.py` / `chat_worker.py` / `hook_manager.py` 继续堆逻辑——先看 `modules/` 或 `core/` 有没有更合适的落点。
2. 不要在主程序写平台 / 模型 / 存储类型的 if——走 registry。
3. 不要手抄行数、版本号、最近的 commit——读 `state.json.auto_snapshot`。
