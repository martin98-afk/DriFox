---
description: SDK 稳定符号 API 参考——可导入符号的签名与用途，按场景分组，由源码 docstring 自动生成
---

# SDK 稳定符号 API 参考

`from app.plugins.sdk import <符号名>`。本表为稳定接口快照。原生 UI、WebView 等另查 [临时 SDK 清单](sdk-provisional.md)。

需要运行时状态时查 `manifest.md` 能力目录。禁止用内部导入绕过能力池。

## 数据契约与结果类型

跨进程/跨插件序列化依赖的结构体。传数据、返结果都用它们。

| 符号 | 签名 | 用途 |
|---|---|---|
| `ToolResult` | `(success: bool, content: Any = None, error: str | None = None, diff: str | None …` | 工具执行结果（工具插件 return 这个，宿主据此渲染与落库）。 |
| `PARAM_SCHEMA` | — | dict 常量/单例。dict() -> new empty dictionary |
| `ContainerType` | `(*values)` | 卡片容器类型（全项目唯一权威定义） |
| `TurnSnapshots` | `(cwd)` | 按「对话回合」给 Git 工作树打快照，用于回合结束后回滚文件改动。 |
| `WorktreeInfo` | `(path: str, branch: str, is_main: bool, is_current: bool, is_bare: bool = False,…` | Worktree 信息 |
| `GitWorktreeDetector` | `()` | Git/Worktree 检测器（带内存缓存，避免重复调 git 拖慢 UI） |

## IM 网关平台

写网关插件（接微信/飞书/Telegram 等）必须用。适配器继承 `BasePlatformAdapter`。

| 符号 | 签名 | 用途 |
|---|---|---|
| `BasePlatformAdapter` | `() -> 'None'` | 平台适配器抽象基类 |
| `MessageEvent` | `(text: 'str' = '', message_type: 'MessageType' = <MessageType.TEXT: 'text'>, mes…` | 标准化的消息事件 |
| `MessageType` | `(*values)` | 消息类型 |
| `SendResult` | `(success: 'bool', message_id: 'Optional[str]' = None, error: 'Optional[str]' = N…` | 发送结果 |
| `ChatInfo` | `(name: 'str' = '', type: 'str' = 'dm', chat_id: 'str' = '', user_id: 'str' = '',…` | 聊天信息 |
| `MessageHandler` | `(*args, **kwargs)` | 消息处理回调类型别名：``Callable[[MessageEvent], Any]``。网关适配器收到消息后调用它。 |
| `get_gateway_data_dir` | `() -> 'Path'` | 网关数据目录（``<app_data>/gateway``）。 |
| `get_cache_dir` | `(name: 'str') -> 'Path'` | 获取缓存目录 |
| `get_gateway_service` | `() -> 'Optional[Any]'` | 取插件持有的 GatewayService（未加载返回 None）。 |
| `get_platform_manager` | `() -> 'Optional[Any]'` | 取插件持有的 PlatformManager（服务未启动返回 None）。 |
| `shutdown_gateway_service` | `() -> 'None'` | 退出清理：停连接 + 关闭事件循环线程 + 释放引擎（幂等）。 |
| `get_group_history_store` | `() -> 'GroupHistoryStore'` | 全局存档单例（插件与宿主共用）。 |

## token 与模型能力

算 token、查模型上下文窗口、判服务商家族。写适配器与上下文策略用。

| 符号 | 签名 | 用途 |
|---|---|---|
| `estimate_tokens` | `(text: str, model: str = 'gpt-4') -> int` | 估算文本的 token 数量 |
| `count_messages_tokens` | `(messages: List[Dict], model: str = 'gpt-4', tools: List[Dict] | None = None, ra…` | 计算消息列表的总 token 数 |
| `get_model_capabilities` | `(model_name: str, provider: str = '') -> Dict[str, Any]` | 按模型名查表，返回能力 dict；查不到返回空 dict。 |
| `resolve_model_capabilities` | `(llm_config: Dict[str, Any], provider_name: str = '', sources: Dict[str, str] | …` | 模型能力的统一解析入口：声明层优先，自动链兜底（P1-9）。 |
| `normalize_reasoning_effort` | `(effort, values=None) -> str` | 校验思考等级：不在模型支持的 values 中时回退到中间值。 |
| `get_provider_profile` | `(llm_config: Dict[str, Any]) -> Dict[str, Any]` | 按 llm_config 推断服务商档案（family / 显示名 / 特性标记）。 |
| `detect_provider_family` | `(llm_config: Dict[str, Any]) -> str` | 按 llm_config 判定服务商家族标识（如 openai / anthropic / gemini / deepseek）。 |
| `resolve_context_limit` | `(llm_config: Dict[str, Any], default: int = 128000) -> int` | 统一查找上下文窗口（tokens）。 |
| `resolve_max_output_tokens` | `(llm_config: Dict[str, Any], default: int = 4096) -> int` | 统一查找「最大输出 tokens」。 |

## 工具注册与参数

工具插件声明参数、报进度、算危险等级、生成摘要用。

| 符号 | 签名 | 用途 |
|---|---|---|
| `tool_registry_api` | `(kind: 'str' = 'read', registry: 'Any' = None, module_globals: 'Optional[dict]' = None)` | 取工具注册表只读面 / 注入面。 |
| `RegistryProxy` | `(reg: 'Any', kind: 'str' = 'read') -> 'None'` | registry 实例的惰性只读代理（缺方法时该键返回 None）。 |
| `normalize_tool_name` | `(name: 'str') -> 'str'` | 将插件收到的工具名归一化为注册表中的原生名称。 |
| `classify_tool_danger` | `(tool_name: 'str') -> 'str'` | 判断工具危险级别（registry 驱动） |
| `DANGER_SAFE` | — | str 常量/单例。str(object='') -> str |
| `make_summarize_from_preview` | `(preview_fn)` | 通用压缩摘要工厂：复用 preview 闭包生成「[工具名] 预览 (N chars)」 |
| `LINE_ESTIMATE_STEP` | — | int 常量/单例。int([x]) -> integer |
| `build_progress_payload` | `(tool_name: str, buffer_text: str, args_len: int, path: str = '', prev_lines: Tu…` | 构造 progress 事件参数，并返回本次行数估计（供调用方保存以实现「只增不减」）。 |
| `extract_partial_path` | `(buffer_text: str) -> str` | 从半截 JSON 缓冲里提取文件路径（**容忍未闭合字符串**，返回已接收部分）。 |
| `should_emit_progress` | `(prev_len: int, args_len: int, last_ts_ms: float, now_ms: float, min_chars: int …` | 是否推送一次工具参数进度（兼顾界面动效与 IPC 频率）。 |

## 能力池入口

无 ctx 场景（后台线程/独立弹窗/工具）取能力用。

| 符号 | 签名 | 用途 |
|---|---|---|
| `caps_for` | `(cap_id: 'str', plugin: 'str' = '', surface: 'str' = '') -> 'Any'` | 取某个能力的可调用对象（按调用方 manifest 声明裁剪）。 |
| `pool_for` | `(plugin: 'str' = '', surface: 'str' = '', host: 'Any' = None) -> 'Optional[Any]'` | 取整个能力池视图（需要多个能力 / 要判 ``in`` 时用这个）。 |
| `declared_for` | `(plugin: 'str' = '') -> 'Optional[FrozenSet[str]]'` | 该插件的已解析能力清单（None = 兼容期全量放行）。排查用。 |

## 设计 token 与样式

插件 UI 跟随宿主主题/字号/圆角/阴影时用。**不要硬编码颜色和字号。**

| 符号 | 签名 | 用途 |
|---|---|---|
| `Colors` | `()` | 颜色 Token - 动态从 ThemeManager 读取 |
| `qcolor_from_token` | `(value: str) -> 'QColor'` | 将 rgba(r,g,b,a) / rgb(r,g,b) / #rrggbb 字符串转为 QColor。 |
| `readable_text_on` | `(bg_spec: str, preferred: str | None = None, min_ratio: float = 3.0) -> str` | 按底色实际亮度选前景文字色，用于「主题色实心底 + 文字」的按钮/选中项。 |
| `font_size_css` | `(size: int) -> str` | 返回可拼进样式表的 font-size 片段（已按用户字号缩放）。 |
| `scale_font_size` | `(size: int) -> int` | 按用户字号设置缩放字体尺寸（最小 8px）。 |
| `scale_icon_size` | `(size: int) -> int` | 图标大小随系统字体缩放 |
| `get_ui_font_size` | `() -> int` | 获取当前配置的基础字体大小（未缩放） |
| `refresh_field_styles` | `(root)` | 换主题后刷新容器下的输入框、文本框、数值框和下拉框样式，包括同为深色或浅色的主题互切 |
| `apply_font_size_to_widget` | `(widget, base_size: int = 14)` | 递归设置 widget 及其所有子控件的字体像素大小 |
| `global_font_family` | `() -> str` | 当前界面字体族名（用户设置优先，缺省用系统字体）。 |
| `Animations` | `()` | 动画时间与缓动 Token — 克制使用，仅关键处动效 |
| `Shadows` | `()` | 阴影 Token — 通过 QGraphicsDropShadowEffect 实现 |
| `BorderRadius` | `()` | 圆角 Token |
| `get_unified_scrollbar_style` | `(width: int = 6) -> str` | 全局统一的滚动条样式 — 现代简约、薄而精致、主题感知 |
| `make_card_content_opaque` | `(content, container_alpha: int = 246) -> bool` | 给浮动卡内的滚动 content 刷等价实底（启用 Qt 滚动 blit） |
| `card_container_surface_color` | `(container_alpha: int = 246) -> 'QColor'` | 浮动卡 content 层的等价实底色（三层合成） |
| `bind_theme_qss` | `(widget: Any, factory: Callable[..., str]) -> Any` | 登记控件的主题 QSS 工厂，并立即应用一次 |
| `replay_theme_qss` | `(root: Any) -> int` | 遍历 ``root`` 及其全部后代，重放已登记的主题 QSS |
| `retarget` | `(anim: 'QVariantAnimation', current: 'float', target: 'float', *, duration: 'Opt…` | 把动画重定向到新目标：**从当前实测值起步**，全程只用一个动画对象 |

## 主题与窗口

订阅主题变化、取 Dialog 父窗口、遍历存活窗口。

| 符号 | 签名 | 用途 |
|---|---|---|
| `theme_manager` | — | ThemeManager 常量/单例。主题管理器 - 单例，纯文件驱动 |
| `TabManagerWindow` | `(parent=None)` | Tab 管理器宿主窗口（单例） |
| `alive_window_instances` | `() -> "List['OpenAIChatToolWindow']"` | 返回当前存活窗口实例列表（剔除并压实已回收的弱引用）。 |
| `UIEventBus` | `()` | UI 事件总线（单例）。**publish 同步直调**：订阅回调在调用线程执行，只能在 GUI 线程 publish；worker 线程经 queued signal 回主线程再发 |
| `EV_WELCOME_TAB_REFRESHED` | — | str 常量/单例。str(object='') -> str |
| `EV_PROJECT_CHANGED` | — | str 常量/单例。str(object='') -> str |
| `EV_PLUGIN_ENTRIES_CHANGED` | — | 插件入口变更事件。 |
| `EV_THEME_CHANGED` | — | str 常量/单例。str(object='') -> str |

## 渲染与文本

工具/卡片自定义渲染时用。HTML 必须转义。

| 符号 | 签名 | 用途 |
|---|---|---|
| `html_escape` | `(s, quote=True)` | Replace special characters "&", "<" and ">" to HTML-safe sequences. |
| `unescape_newlines` | `(result: str) -> str` | 将 \\n 字面量还原为真实换行符（逆向 _render_tool_block_content 的转义） |
| `summarize_diff` | `(diff_text: str) -> dict` | Return lightweight stats for inline diff badges and headers. |
| `render_diff_preview` | `(diff_text: str) -> str` | 将 unified diff 渲染为带语法高亮、段落级差异的 HTML。 |
| `get_message_preview` | `(messages: List[Dict], max_len: int = 50) -> str` | 从消息列表中提取预览文本（取最后一条真实 user 消息） |
| `append_text_block` | `(content: Any, text: Any) -> List[Dict[str, Any]]` | 向 content 追加一段文本块，返回新的 block 列表。 |
| `extract_reasoning_delta` | `(obj: Any) -> str` | 从流式 delta / message 对象里提取思考增量，兼容各厂商字段名。 |
| `messages_to_responses_input` | `(messages: List[Dict[str, Any]], supports_vision: bool = True, flags: Any = None…` | 将内部消息列表转换为 Responses API 请求参数（薄壳：委托默认序列化器）。 |
| `tools_to_responses` | `(tools: List[Dict[str, Any]]) -> List[Dict[str, Any]]` | chat/completions 工具格式 → Responses API 扁平格式（纯函数）。 |
| `normalize_artifact_items` | `(raw: Any) -> List[Dict[str, Any]]` | 工具成果条目白名单归一化（落库与历史恢复共用） |

## 路径与项目元数据

取插件数据目录、项目颜色、相对时间。

| 符号 | 签名 | 用途 |
|---|---|---|
| `get_app_data_dir` | `() -> 'Path'` | 获取应用数据目录（跨平台兼容） |
| `plugin_roots` | `() -> 'List[Path]'` | 插件扫描根（公开 API，等价 ``_plugin_roots()``）。 |
| `get_project_color` | `(name: str, alpha: int = 255) -> str` | 根据项目名计算固定颜色（HSL 全空间哈希 + 主题感知明度） |
| `extract_project_initials` | `(name: str) -> str` | 从项目名提取最多 2 个字符的缩写 |
| `format_relative_time` | `(time_str: str) -> str` | 将时间字符串（``%Y-%m-%d %H:%M:%S``）转换为相对时间显示 |
| `alpha_tint` | `(rgba: str, ratio: float, fallback: str = 'transparent') -> str` | 把 ``rgba(r, g, b, a)`` 色按比例压成淡染底色（保持同色系关联） |

## 技能查询

插件管理/展示技能时用，不触发技能正文加载。

| 符号 | 签名 | 用途 |
|---|---|---|
| `get_local_skills` | `(project_dir: str | None = None) -> list` | 获取本地技能列表，支持多个搜索路径 |
| `load_skill` | `(name: str, project_dir: str | None = None) -> tuple[bool, str, str]` | 加载指定技能，返回 (成功, 内容, 工作目录) |
| `get_skill_by_name` | `(name: str, project_dir: str | None = None) -> dict | None` | 根据名称获取技能信息（project_dir 非空时含贡献动态技能源） |

## 上下文阈值配置

写上下文 tier 时读配置。**阈值必须外置，不能硬编码。**

| 符号 | 签名 | 用途 |
|---|---|---|
| `cfg_ratio` | `(key: 'str', default: 'float') -> 'float'` | 比例配置：整数百分比（84）→ 0.84；也接受 0.xx 写法（<=1 时视为已归一化）。 |
| `cfg_int` | `(key: 'str', default: 'int') -> 'int'` | 读上下文相关配置的整数值（插件配置优先，缺省用内置默认）。 |
| `offload_skip_tools` | `() -> 'frozenset'` | 免落盘工具兜底名单（工具 metadata 未声明时生效）。 |
| `prune_skip_tools` | `() -> 'frozenset'` | 免截断工具兜底名单（工具 metadata 未声明时生效）。 |
| `prune_tool_result` | `(content: 'str', max_len: 'Optional[int]' = None, head_keep: 'Optional[int]' = N…` | 截断超长工具结果，按结果类型分层保留可操作信息。 |
| `resolve_tool_result_max_len` | `(llm_config: 'Optional[Dict]' = None) -> 'int'` | 动态工具结果截断阈值：按模型上下文容量缩放。 |

## 命令与进程安全

执行外部命令前做安全判定；跑子进程用安全封装。

| 符号 | 签名 | 用途 |
|---|---|---|
| `check_restricted_write` | `(workspace: 'Path | None', target: 'Path') -> 'Path'` | 内置文件工具的写入边界，以展开变量、链接后的实际目标为准。 |
| `classify_command` | `(command: str) -> str` | 分类命令: 'safe' | 'confirm' | 'block' |
| `needs_shell` | `(command: str) -> bool` | 检测命令是否需要 shell 解释器 |
| `run_safe` | `(command: str, job=None, *, workspace=None, **kwargs) -> 'subprocess.Popen'` | 无 shell 元字符的命令直接使用 argv。 |
| `run_with_shell` | `(command: str, job=None, *, workspace=None, **kwargs) -> 'subprocess.Popen'` | 重定向、管道等由沙箱内的 shell 解释。 |

## 团队与命令注册

读团队状态、注册 function 类型斜杠命令的实现。

| 符号 | 签名 | 用途 |
|---|---|---|
| `TeamManager` | `()` | 团队协作管理器（单例） |
| `TemplateManager` | `()` | 团队模板管理器（单例）。 |
| `FunctionCommandHandlers` | `()` | function 类型命令的处理器映射表 |

## 线程与宿主控制

后台线程发 UI、重启宿主、清缓存。

| 符号 | 签名 | 用途 |
|---|---|---|
| `post_to_main` | `(fn: Callable[[], NoneType]) -> bool` | 把 fn 投递到主线程执行；返回是否成功入队 |
| `restart_application` | `(extra_args: 'Sequence[str]' = (), drop_args: 'Sequence[str]' = ()) -> 'bool'` | 拉起新进程并退出当前实例。 |
| `clear_cache` | `() -> 'None'` | 清空身份缓存（助手切换 / 插件热重载后调用）。 |

## 服务商与平台杂项

服务商适配器补请求头、本地 MCP 网关、服务商 UI 元数据。

| 符号 | 签名 | 用途 |
|---|---|---|
| `resolve_extra_headers` | `(llm_config: Dict[str, Any] | None = None, session_id: str = '') -> Dict[str, str]` | 解析服务商插件声明的请求头（capabilities），两通道合并： |
| `get_gateway` | `() -> 'LocalMcpGateway'` | 取进程内 MCP 网关单例（插件调本地 MCP server 用）。首次调用时创建。 |
| `get_family` | `(provider_name: str) -> str` | 解析服务商能力族：插件声明 → ""（内置探测链由调用方兜底）。 |
| `provider_quota_exclude_keys` | `() -> 'frozenset[str]'` | 全部服务商用量查询额外字段 key（QUOTA_EXCLUDE_KEYS 委托）。 |

## 其他

| 符号 | 签名 | 用途 |
|---|---|---|
| `create_agent_manager` | `(agents_dir: str | None = None) -> app.core.conversation.agent.AgentManager` | 创建 AgentManager 实例（agents_dir 缺省用标准 agents 目录）。 |

---

目标版本可用 `sdk_stability(name)` 确认接口分级。

## 怎么选

1. **要传数据/返结果** → 数据契约组（`ToolResult` 等）
2. **要跟随主题配色字号** → 设计 token 组（`Colors` / `scale_font_size`）
3. **要读写内存状态** → 走能力池（`ctx["capabilities"]`），不是 SDK
4. **要跨线程碰 UI** → `post_to_main`
5. **要接 IM 平台** → IM 网关组（继承 `BasePlatformAdapter`）
6. **上面都没有** → 核对当前版本公开接口，无法确认时说明缺口，禁止越界导入
