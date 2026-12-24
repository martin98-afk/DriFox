# 子代理预设、模型分级与 ACP 接入

## 为内置子代理选择模型

在设置中打开「子代理」插件的「子代理模型」配置。默认关闭「按任务难度分级」，新派发的内置任务使用「统一模型」。统一模型留空或已无法解析时，使用当前会话模型。

开启模型档案后，可以在子代理设置卡中增删档案并为每档选择模型，例如 `coding`、`frontend`。主代理通过工具参数 `model_profile` 选档，预设也可设置默认档案，每次派发可以覆盖。内置 `top`、`high`、`medium`、`basic` 档案兼容旧版 `model_tier` 配置。

| 档位 | 工具参数 | 适用任务举例 |
| --- | --- | --- |
| 顶级 | `top` | 跨系统设计，权衡多个相互制约的方案 |
| 高级 | `high` | 跨模块故障诊断，复杂代码审查 |
| 中级 | `medium` | 常规功能实现，分析和测试 |
| 基础 | `basic` | 提取字段、摘要和格式整理 |

新派发按以下顺序选择：单次任务的模型档案、旧版单次任务档位、单次任务明确模型、预设模型档案、预设档位、预设模型、统一模型。对应档位模型留空时继续回退。团队工具 `team_manage(action="create")` 的成员对象和 `team_manage(action="add")` 都可以传 `model_profile`，新成员窗口会应用该档案指定的模型。团队成员未指定档案时沿用发起窗口的模型。

模型档案设置卡和解析逻辑归 `system-subagent` 插件。档案内容通过 `plugin.config.read/write` 能力池存取，宿主按插件数据约定保存到应用数据目录的 `plugin_data/system-subagent/config.json`。主程序只在团队成员窗口创建边界读取档案并应用模型，因为窗口和当前模型状态由宿主管理。

## 查找预设和控制线程

知道预设的 ID 或显示名时，用 `subagent_list(query="故障审阅员")` 搜索完整目录。也可以查职责中的关键词。精确名称优先，结果中的 `id` 可直接传给 `subagent`。浏览时默认每页六条，上限 20 条（超出自动截断），`total` 表示全部匹配数。沿用原查询，把 `next_offset` 传为下一次的 `offset`，直到返回空值。长职责只展示摘要，匹配使用完整职责。

派发后用 `subagent_thread(action="send", thread_id=…, message=…)` 给运行中的任务补充说明或追问已完成的任务，用 `action="close"` 关闭实例。只读的批量查询仍用 `subagent_status`。

子代理空闲看门狗按最近活动时间判断静默。持续流式输出即使仍处于同一可见阶段，也会刷新活动时间；阶段与文案未变化时不会重复发送 UI 状态更新。

插件注册 5 个工具。默认主对话使用 `subagent_list`、`subagent`、`subagent_status` 和 `subagent_thread`。子代理使用 `send_parent`（联系主智能体）汇报进展或向父会话提问。设置页分别显示注册数量和默认主对话数量。

父会话不在当前前台时，进展和提问仍按任务所属会话投递。通知先写入该会话的可靠收件箱，再由对应会话 runner 启动回复，不切换当前显示的会话；保存失败时事件保持待投递，并由后续心跳重试。

## 创建和管理预设

打开「助手中心 → 子代理」，点击「新建」，填写名字和对外描述。描述应写清职责和适用场景，供主代理决定何时派发。可指定人格、执行器、任务档位、模型、最大轮数、权限和头像。保存后即可派发。任务运行卡和会话日志显示派发时的预设名字；旧任务按仍可找到的预设补全名字。点击「选择头像…」可使用本地 PNG、JPEG、WebP 或 SVG，默认头像使用预设名字的首字和底色。列表里的「编辑」可以调整预设；两个编辑窗口先后保存同一预设时，后保存的窗口会提示刷新。「删除」经确认后会移除预设及其头像。

在聊天中可用 `/subagents --create=代码审查员` 描述需求。主代理也可用以下工具参数创建预设，再用返回的预设 ID 派发。例如，长期承担常规审查的预设，可以临时接手更复杂的审查任务。

```text
subagent_create(name="代码审查员", description="检查代码改动并指出可验证的问题", model_tier="medium", permission="readonly")
subagent(agent="<创建返回的预设 ID>", task="检查跨模块事务的一致性", model_tier="high")
```

## 外部执行器与 ACP

DriFox 主程序只开放通用执行器接口。ACP SDK、版本约束、CLI 和其他运行依赖由具体插件声明、安装和升级。协议协商、鉴权、权限请求、外部会话、取消和进程清理也归插件管理。主程序与其他子代理均可在没有安装 ACP 的环境下运行。

在插件清单中声明 `components.ui`，在 `ui/__init__.py` 中导出 `register_ui(registry)`。通过 `registry.register_subagent_executor(插件名, kind, 工厂)` 注册唯一的小写执行器标识。宿主在插件卸载时清除其注册。需要随插件提供预设时，同时声明 `components.agents`，在 `agents/*.md` 的 YAML 头中配置：

```yaml
mode: subagent
description: 调用外部 ACP 代理
executor:
  kind: acp-echo
```

也可以在助手中心创建预设时选择已启用的执行器，按插件定义填写 JSON 参数。外部代理使用插件支持的模型 ID，鉴权和模型选择由适配器处理。内置模型分级只作用于使用内置执行器的任务。

插件可从 `app.plugins.sdk` 导入 `ExternalSubAgentExecutor`（provisional），实现 `execute_turn(self, messages, model) -> str`，并注册执行器类。该方法运行在工作线程中，收到本回合的消息历史及模型标识，通过 `self.executor_spec` 读取插件参数，返回最终文本或抛出协议错误。宿主负责 DriFox 子线程、收件箱、历史检查点及终态记录。

ACP 适配器负责协议版本协商、外部会话的创建或恢复、凭据、权限请求和流式事件处理。长时间等待外部响应时，应处理 `self.cancelled`，将取消送达外部会话，并在超时、异常及退出时回收子进程。适配器需要将外部工具的授权请求映射到自己的权限处理流程。每次重建外部会话的适配器还需根据传入历史恢复上下文。

[本地回显测试插件](../../tests/plugins/e2e/acp-echo) 展示了注册、stdio 握手、新建会话、流式回复和结果归档。以下命令仅在临时测试环境提供 ACP SDK，运行回显样例，无需供应商账户：

```bash
uv run --with agent-client-protocol==1.1.0 python -m pytest -q tests/plugins/test_subagent_threads.py::test_acp_stdio_echo_from_plugin
```

该样例使用独立的本机回显进程。对接具体供应商时，需要对应的 ACP 适配器及该供应商的 CLI 或服务。
