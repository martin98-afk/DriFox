---
description: Transports / Stream Sinks / Context Tiers / Budget Resolvers 开发指南——协议传输、流事件消费、上下文降级层与预算解析
---

# 协议层与上下文层组件

这四类组件都不做 UI、不带 config_schema，是「往宿主管线里插一段实现」的纯代码扩展点。共同点：目录 + `register(registry)` + 注册表按 id 解析。

```
your-plugin/
├── .drifox-plugin/plugin.json
├── transports/*.py          ← components.transports: true
├── stream_sinks/*.py        ← components.stream_sinks: true
├── context_tiers/*.py       ← components.context_tiers: true
└── budget_resolvers/*.py    ← components.budget_resolvers: true
```

注册入口统一由 `runtime_component_loader.scan_roots` 扫描调用：

```python
def register(registry):
    registry.register(MyImplementation())
```

---

## 1. Transports（协议传输器）

**管什么**：请求怎么发、响应怎么归一。决定了「这个协议的一次请求长什么样」。

```python
class ProtocolTransport(Protocol):
    id: str
    supports_streaming: bool          # False → worker 不带 stream 参数（如 o1/o3 的 chat/completions）
    def create_stream(
        self,
        llm_config: Dict[str, Any],
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]] = None,
        auth_headers: Optional[Dict[str, str]] = None,
        api_messages: Optional[List[Dict[str, Any]]] = None,
        client: Any = None,
        cap_max_tokens: Any = None,
    ) -> Iterator[StreamEvent]: ...
```

**分派机制**：`ModelAdapter.protocol_flags().extra["transport"]` 携带实现时，worker 把请求发出完全委托给它；没有 adapter 声明时回退 `TransportRegistry` 默认实现（`system-transports` 的 `openai_chat`）。

**硬约束（不遵守会串端点）**：实现必须无状态。`registry.register` 返回的是进程级共享实例，把 `client` / `cap_max_tokens` 这类 per-request 资源写进实例属性，多 worker 会互相覆盖。实测症状是「模型名打到别家端点」的 400。

worker 侧用签名探测区分新旧实现：`create_stream` 接受 `client` 入参 → 走首选路径；只暴露 `set_client_factory` 的旧实现 → worker 浅拷贝实例再注入，属过渡兼容。

**可选能力**（worker 经 `hasattr` 探测）：
- `supports_input_capture` → `create_stream` 可接收 `request_observer(body)`，每次实际发送前报告协议输入
- `sink_id` → 配套 sink 的 id，缺省回退 `StreamSinkRegistry` 默认实现

**注册表行为**：按 id 解析，无该 id 回退 `"openai_chat"`；registry 不自带 fallback 实例，全无时 `resolve` 返回 `None` 由调用方决定降级。

**参考**：契约 `app/plugins/contracts/protocol_transport.py`；实现 `plugins/system-transports/transports/{openai_chat,openai_responses,anthropic_messages}.py`。

---

## 2. Stream Sinks（流事件消费器）

**管什么**：把 transport 吐出的归一化 `StreamEvent` 消费成 worker 状态机的驱动。

```python
class StreamEventSink(Protocol):
    def consume(self, event: StreamEvent, ...) -> ...: ...
```

**分派机制**：`StreamSinkRegistry` 按 id 解析，无该 id 回退 `"openai_chat"`；默认实现 `plugins/system-stream-sinks/stream_sinks/openai_chat.py`。

**分工边界**（四者不可混）：

| 层 | 决定什么 |
|---|---|
| ModelAdapter | 走哪个协议（protocol + transport 声明） |
| Serializer | 消息长什么样 |
| Transport | 请求怎么发、响应怎么归一 |
| StreamSink | 事件如何驱动状态机 |

新增协议 = 新插件（transport + 可选 sink），主程序 worker/backend 零改动。

**参考**：契约 `app/plugins/contracts/stream_sink.py`；注册表 `app/plugins/registries/stream_sink_registry.py`。

---

## 3. Context Tiers（上下文降级层）

**管什么**：给「上下文瘦身管线」（tier cascade）插一层降级策略。管线由轻到重跑，每层跑完重新度量，达标即停。

```python
class ContextTier(Protocol):
    id: str                            # 覆盖键；插件注册同 id 覆盖内置
    label: str
    order: int                         # 10 起步步长 10；同 order 后注册者覆盖先注册者
    stages: FrozenSet[str]             # {"ingest", "send", "ui"} 的子集
    cache_impact: str                  # "none" / "preserve" / "invalidate"
    def should_apply(self, view) -> bool: ...
    def apply(self, view) -> TierOutcome: ...
```

**stage 语义**（同一 cascade 三入口共用）：
- `ingest` 工具结果入库前，**允许副作用**（落盘写文件）
- `send` 组装发给 LLM 的上下文，**禁副作用**
- `ui` UI 用量估算，**禁副作用**

**四条硬约束**（违反会让 cascade 行为不可预测）：
1. 只读输入：不得修改 `view.llm_config` / `budget` / `target_tokens` / `stage`
2. 异常隔离：抛错由 pipeline 捕获并跳过，本层不吞异常
3. 幂等：同一 view 重复 apply 应产出 `saved_tokens == 0`
4. 阈值外置：不得硬编码阈值，一律走 config（`app.core.context.config`）

**cache_impact 门控**：`invalidate` 层常态不跑，仅在 `used_tokens > budget` 真的超预算时才放行。优先保 prompt cache，只在压不下去就发不出去时牺牲前缀。

**反抖动**：连续 `TIER_FAILURE_LIMIT = 2` 次无收益即熔断该层。

**TierOutcome 语义**：`messages` 必须是新列表（不得原地修改）；`saved_tokens` 从 R6 起不再采信 tier 自报，pipeline 统一用前后 token 计数差值算，字段保留默认 0 仅作 dataclass 兼容。跳过用 `TierOutcome.skip()`（`applied=False`，pipeline 直接 continue，不写回 messages）。

### cascade 怎么调你的 tier

```python
for tier in self._chain(view.stage):          # 按 order 升序
    if target_reached and not getattr(tier, "per_message", False):
        continue                              # 达标后只放行 per_message 层
    if not self._allow(tier, view):
        continue                              # cache_impact=invalidate 且未超预算 → 跳过
    if not tier.should_apply(view):
        continue                              # trigger 不过
    outcome = tier.apply(view)                # 抛错 → 记 TierStat(skipped=True) 继续下一层
    if not outcome.applied or outcome.messages is None:
        continue
    view.replace_messages(outcome.messages)   # ★ 唯一写入口，内部增量维护 token 数组
    saved = max(0, before - view.used_tokens)
    ...
    if view.used_tokens <= view.target_tokens:
        target_reached = True                 # 达标即停，但 ingest stage 不 break
    if saved <= 0:
        if view.note_failure(tier.id) >= TIER_FAILURE_LIMIT:
            break                             # 连续 2 次无收益 → 熔断本轮
    else:
        view.clear_failure(tier.id)
```

**可选属性 `per_message`**：tier 声明 `per_message = True` 后，即使本轮已达 target 仍会继续跑。用于「必须逐条处理」的层（如落盘），不声明则达标即跳过。

**ingest stage 特例**：整批 token 达标不能跳过落盘，所以 ingest 分支只 `continue` 不 break，每层都会跑。

### view 对象有哪些字段

`ContextView` 是 dataclass，tier 只读，不改：

| 字段 | 类型 | 说明 |
|---|---|---|
| `messages` | `List[Dict]` | 当前消息列表。**只读**，改写必须走 `view.replace_messages(new)` |
| `budget` | `int` | 预算（由 BudgetResolver 算，或 fallback `ctx - 4096`） |
| `target_tokens` | `int` | cascade 达标线（fallback 为 `budget * 0.6`） |
| `hard_limit` | `int` | 模型窗口硬上限，0 表示未知。紧急层据此判断是否已到极限 |
| `llm_config` | `Dict` | 模型配置，**只读** |
| `stage` | `str` | `"ingest"` / `"send"` / `"ui"` |
| `stats` | `List[TierStat]` | 已跑层的记录，pipeline 写入，tier 不要改 |
| `compaction_state` | `Dict` | 跨轮压缩状态（send stage 由宿主注入） |
| `compaction_cache` | `Dict` | 压缩缓存（send stage 由宿主注入） |
| `failure_counts` | `Dict[str, int]` | 各层连续无收益计数 |
| `session_id` | `str` | 会话 id（ingest stage 注入） |
| `used_tokens` | `int`（property） | 当前 token 用量，惰性估算 + 增量维护 |

`used_tokens` 的实现要点：内部维护与 `messages` 平行的指纹数组和单条 token 数组，`replace_messages` 按「共同前缀 + 后缀」对齐，只重算被改条目。所以 tier 改了 3 条消息只付 3 条的编码成本。绕过 `replace_messages` 直接改 `view.messages` 会让数组失配，退化为全量重算（仍正确，但慢），而且下次 `replace_messages` 的对齐基准是错的。

`TierStat` 字段：`tier_id` / `label` / `before_tokens` / `after_tokens` / `saved_tokens` / `cache_impact` / `note` / `skipped`。

### BudgetResolver 选取

`get_budget_resolver()` 先取 `_active_resolver`（默认 `"builtin"`），取不到则取第一个已注册的。可用 `set_active_resolver(id)` 切换。解析器抛错或零注册时，pipeline 回退 `_fallback_budget`：`budget = max(500, ctx_limit - 4096)`，`target = budget * 0.6`。这个兜底刻意不复刻插件内的系统提示挤压策略——插件在时策略归插件，插件不在时够用即可。

**参考**：契约 `app/plugins/contracts/context_policy.py`（可 import）；注册表 `app/plugins/registries/context_policy_registry.py`（可 import）；内置实现 `plugins/system-context/`（**装机环境可见**）。

> 本文已把 `ContextView` 字段表、cascade 编排伪代码、`TierOutcome` 语义全部写进正文，不依赖打开主程序源码。

---

## 4. Budget Resolvers（预算解析器）

**管什么**：算 cascade 的输入预算。是输入而非步骤，不参与 cascade 顺序。

```python
class ContextBudgetResolver(Protocol):
    id: str
    def resolve(self, llm_config: Dict[str, Any], system_content: str = "") -> BudgetResult: ...
```

`BudgetResult(budget, target_tokens)`：`budget` 为可用预算，`target_tokens` 为 cascade 达标线。

**零注册语义**：`resolve_chain` 返回空链意味着「不做任何上下文管理」= 全量发送，不抛错（与 StorageRegistry 的 noop 兜底不同，这里只打 warning，不改写入语义）。

**参考**：实现 `plugins/system-context/budget_resolvers/builtin.py`（按模型上下文容量算历史消息可用 token）。

---

## 排障

| 症状 | 原因 |
|---|---|
| 模型名打到别家端点，400 | transport 把 per-request client 存进实例属性了，多 worker 串了 |
| 改了 tier 阈值不生效 | 阈值写在 tier 里硬编码了，须走 `app.core.context.config` |
| 插件 tier 不跑 | `should_apply` 恒 False，或 order 与内置层冲突被覆盖 |
| 上下文完全没瘦身 | tier 全部 no-op 或 budget resolver 零注册，查日志 warning |
| 新协议 transport 不生效 | ModelAdapter 的 `protocol_flags().extra["transport"]` 没指向该 id |
