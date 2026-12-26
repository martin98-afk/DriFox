# agent_trace — 智能体轨迹查看器（v2）

从标题栏打开「轨迹」。点左侧消息，右侧按类型显示正文、思考、工具入参、结果或统计。点「字段」可逐层展开该条会话消息，选中叶节点可查看和复制完整值。纯工具调用默认打开字段树。

## 检查模型输入

顶栏「最近模型输入」展示当前会话最后一次采集到的请求输入。左侧按顺序列出消息和工具，右侧打开正文或调用字段，可直接复制。新请求到达时，目录自动更新。阅读中的消息或工具仍在请求里时，继续显示同一项，保留展开的字段、滚动位置和文字选区。若该项被裁剪或内容被替换，目录暂时保留一个「历史选中项」，点选其他项后移除。展开 OpenAI Chat 的 `messages`、Responses 的 `input` / `instructions`、Anthropic 的 `messages` / `system`，或查看同次提交的 `tools`。采集发生在协议转换后、调用 SDK 或 HTTP 客户端前，重试会更新快照。点击「消息轨迹」返回消息列表。

每个窗口采集器只保留当前会话最新的一份输入；阅读器可暂留最新请求中已移除的选中项，切换会话或离开「最近模型输入」时释放。历史会话仍可检查已保存的消息字段。采集器订阅前的请求无法回溯。认证头不进入快照，内嵌图片数据以类型和长度代替。大数组按每批 100 项展开。

## 功能

- **三泳道甘特图**：`Input` / `Model` / `Tools` 三条泳道，hover 显示 tooltip、
  点击选中记录。顶栏两个互斥开关切换宽度语义：
  - 「按耗时」：条带宽度 ∝ 真实耗时；
  - 「按 Token」：条带宽度 ∝ token 占比（顺序仍是时间序），顶部刻度换画**累积 token**。
  
  两个都不开 = 等宽铺满（默认）。三者共用同一条时间视口：滚轮以鼠标所在
  时刻为锚点缩放，等宽 / Token 下只铺视口内记录并在窗内重新归一化。
  Token 模式带像素级下限 + water-filling 分配，小条目（30 tok 对 8k tok）
  也保证可见可点。
- **类型过滤 + 搜索**：列表顶部 chips（全部/系统/用户/钩子/助手/工具）一键
  隐藏 hook 刷屏；有失败时额外出现「失败 N」chip，点切只看失败。
  顶栏搜索框全文匹配（label/preview/raw），命中片段在行内高亮，回车跳到首条。
- **turn 分组**：真实 USER 消息行标注 `T{n}` 可点徽章；点它 = 只看该轮，
  同时泳道图自动放大到该轮的实际时间跨度（点同一徽章取消）。
  ⚠️ 轮次归属对齐主程序 `get_user_round_ranges`：user 之前的 hook
  （PreUserMessage 等）归入**紧随其后**那一轮，`SessionStart` 属会话级不归任何轮。
- **完整内容**：工具入参与结果独立展示；历史工具消息缺少参数时按调用 ID 查找先前的工具调用。估算 token 带 `≈` 前缀。
- **右键菜单**：列表右键可复制名称 / 摘要 / 入参 / 结果 / 完整内容，
  **从这里分支**（以**选中的那一条消息**为界复制成新会话）、跳该轮、只看失败。
  分支会自动修补工具调用配对（丢弃孤立 tool 结果、剥掉结果落在截断点之后的
  `tool_calls`），不会产生 API 拒绝的悬空调用。SYSTEM 是合成行，无此入口。
- **键盘**：`Ctrl+F` 聚焦搜索（卡片内任意位置）、`Esc` 清筛选（无筛选时收起详情）。
- **底部统计栏**：`N 条 · M 轮 | LLM 总时长 · 工具总时长 | 上下文 tok · 占比`，
  有失败时右侧额外显示可点的「N 失败」。

## 架构（数据正确性三原则）

| 原则 | 实现 |
|---|---|
| messages 唯一事实源 | `TraceCollector` 把 `session.messages` 1:1 投影成 records，实时信号**不再**另建记录 → 无重复、无错位 |
| 实时信号写 timing + 补投影 | `tool_call_started/result` → `_timing[tool_call_id]` 并触发节流增量同步；`stream_started/first chunk` 同步 PreSend 已写入的 user/hook 并生成流式尾巴 |
| 增量 diff 信号 | 尾部增量投影后比对变更字段，只发 `recordsReset` / `recordsAppended(start,count)` / `recordsUpdated(start,count)`；UI 不再无脑全量刷新 → 滚动/选中稳定 |

时长语义（修 v1「持续时长一直增长」）：

- 消息写入是瞬时事件；时间线按相邻时间戳绘制间距，已保存的执行耗时单独显示；
- TOOL 使用执行信号或持久化的分阶段耗时，ASSISTANT 使用消息记录的 `elapsed_ms`；
- 已完成记录的 `duration_ms` 是**固定值**（不再回退 `time.time()`）；
- in-flight（流式生成中（滚动显示最近 140 字符）/ 工具执行中）在列表尾部单独展示，落盘后自动被正式记录取代。

## 设计要点

| 项 | 说明 |
|---|---|
| 字体 | 检查器采用平台界面字体（Windows 为 Microsoft YaHei UI）；代码/JSON/数字列用 `Cascadia Mono, Consolas, Menlo, monospace`（DevTools 观感） |
| 配色 | 全部经 `ctx["colors"]` 注入；透明度一律 `with_alpha(QColor(hex), a)` 派生。**禁止** `QColor("rgba(...)")` 字符串 —— Qt 解析失败静默返回黑色（v1 黑块根因） |
| 工具行摘要 | `tool_arg_summary` 从入参 JSON 里挑可读主参数（`bash cd /d ...`、`read x.py:420-470`、`grep _eq_order in plugins/`），不再直接甩原始 JSON |
| 列表实现 | `QListWidget` + `QStyledItemDelegate` 自绘；过滤/搜索走「可见索引映射」（`Qt.UserRole+1` 存 record 索引） |
| 选中态 | record 索引制：过滤、追加、回填都不丢选中 |
| 心跳 | 1s QTimer，仅存在 in-flight 记录时重绘（时长走动） |
| 侧边栏 | `metadata.sidebar_group="custom"`，入口在左侧栏「插件扩展」区，不派生标题栏常驻 tab |

## 数据范围

仅当前会话。切换或新建会话会清空请求快照。页脚和面板共用进程级常驻采集器 hub（跨卡片重建/插件热重载不中断采集）。

更新触发源（保证及时与不漏消息的多重冗余）：

1. **流与落盘信号**：`messages_updated` / `_hook_messages_updated` / `stream_finished` / `tool_result_received` / `context_updated` 触发 100 ms 合并投影。
2. **流起始与开头 chunk 主动补投影**：PreSend 写入的用户消息和前置 hook 不会自动触发 messages_updated，现在 `stream_started`、首次 `stream_chunk` 及 `tool_call_started` 都会触发增量同步（只重算尾部消息），肉眼可见「发出即入列」，不等第一轮工具跑完。
3. **统一会话服务事件与 session_bound**：`ui_session_event` 里的 `run_stopped` 立即停掉 pending 尾巴并同步；`session_bound` 事件与 `session_changed` 信号即刻切换当前会话投影。
4. **轻量版本兜底轮询（500ms）**：手动点「停止」把中断回复 merge 回 session、或撤销/截断走 `set_messages` 时后端不发消息信号，靠 O(1) 元组比较 `_messages_version` / 长度 / 尾指针检测差异后调度 100ms 合并同步；期间尾部临时行保留到被正式记录取代为止。
5. **历史剥离字段懒读补齐**：轻量会话里 TOOL 的 `arguments` 与 ASSISTANT 的 `reasoning_content` 可能存放在 message_extras（`content` 不剥离、入参剥离），字段检查器通过 `session.read(session_id=...)` 的 extras 批量回填工具入参。

## 已知约束

- 入口用 `metadata.sidebar_group = "custom"` 收进左侧栏「插件扩展」区；
  点开卡片时由 full 卡显隐事件挂可关闭的临时 tab，不注册常驻 tab。
  若要直接从代码唤出，必须用 `UIPluginRegistry.toggle_floating_card(card_id)`，
  **不能**用 `card_manager.show_card` —— 后者不创建实例，首次点击会静默失败。
- `TraceCardWidget.closed` 必须是 `pyqtSignal`（registry 会对它 `connect`）；
  v1 写成 `None` 导致首次创建中断、点击 tab 无反应。
- 标题栏 tab 图标无主题感知（`CustomTabButton` 单一路径），若以后再加带图标的 tab，浅色主题需自查。

## 依赖

- PyQt5、app.plugins.sdk、loguru
- 主程序 `app.core.backend.ChatBackend`、`app.plugins.registries.ui_plugin_registry`

## 手工验证

```bash
uv run pytest tests/plugins/test_agent_trace_inspector.py tests/plugins/test_agent_trace_refresh_latency.py
```
