"""按轮检查执行依据。只暂存状态、候选名及待核对的短值，不回放调用。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from types import SimpleNamespace

from ..dependencies import engine_messages
from ..toolkit.tool_loading import can_defer
from ..toolkit.tool_name_mapper import ToolNameMapper

_SKIP = re.compile(
    r"不要|不用|禁止|别(?:动|连|查|发|调用|执行|操作)|暂不(?:查|执行|调用|操作)|无需|不允许|不必|(?<!能)不能|只(?:需)?(?:想|解释|分析|说明|讨论|给(?![^，。]{0,12}原值)|模拟)"
    r"|怎么|如何|为什么|是什么|假设|例如|举例|示例|模拟|翻译|改写|润色|教程|\x60{3}"
    r"|(?:解释|介绍|说说|描述|讲解|分析).{0,32}(?:原理|含义|用法|机制|流程|区别|概念)"
    r"|\bwrite (?:me )?(?:a |an )?(?:poem|story|essay|draft|song|letter|paragraph|summary|function)\b"
    r"|\b(?:avoid|without|don't|do not|explain|example|simulate|how to|how do|what is|why|translate|rewrite)\b",
    re.I,
)
_REQUEST = re.compile(
    r"调用|执行|查询|查一下|查下|查查|检索|获取|读取|列出|下载|上传|导出|发送|提交|保存|写入|修改|创建|新建|更新|删除"
    r"|启动|运行|连接|登录|登陆|打开|关闭|部署|预订|预约|同步|发布|实际操作"
    r"|(?:我想|帮我|给我|请|麻烦).{0,12}(?:看看|看一?下|查看)|(?:把|将).{1,40}给我看"
    r"|(?:现在|当前|实时).{0,14}(?:有多少|还剩|余量|库存|余额)|查看|(?:生成|制作).{0,16}(?:报表|表格|文件|Excel|xlsx)"
    r"|\b(?:check|invoke|execute|query|look up|fetch|retrieve|read|list|download|upload|export|send|submit|save"
    r"|write|create|update|delete|start|run|connect|open|deploy|book|publish)\b",
    re.I,
)
# “能查吗”可能只是询问能力。“能帮我查一下吗”则有明确的委托对象。
_QUESTION = re.compile(
    r"能否|能不能|可不可以|是否可以|(?:吗|么|可以不)[?？。!！\s]*$"
    r"|\b(?:can|could|would) (?:you|it|this|the)\b|\bdo you support\b",
    re.I,
)
_DELEGATE = re.compile(
    r"帮(?:我|忙|我们)|替我|麻烦|请你|给我|查一下|查查"
    r"|\b(?:could|would) you\b|\b(?:please|for me|for us)\b",
    re.I,
)
_CAPABILITY = re.compile(
    r"(?:有无|是否有|有没有|具备|支持).{0,30}(?:能力|功能|工具|吗|么)|(?:会|要)(?:收费|花钱|影响|导致)"
    r"|(?:我想|帮我)看看.{0,6}(?:能不能|能否|是否可以|支持)|\b(?:how to|ability to|able to)\b",
    re.I,
)
_CLAIM = re.compile(
    r"已[\u3400-\u9fff]|成功|完成了|搞定|办好了|操作完毕|(?:^|任务|操作)完成[。！!.\s]*$"
    r"|\b(?:successfully|completed|done|connected|saved|sent|created|executed|deployed|confirmed)\b",
    re.I,
)
_BLOCKED = re.compile(
    r"无法|未能|未完成|尚未|未执行|未调用|没有(?:执行|调用|权限|成功)|失败|被拒|拒绝|缺少|缺乏|不支持|不具备"
    r"|请(?:先|提供|确认|指定|选择|授权|补充)|需要(?:您|你|确认|提供|授权)|[?？]\s*$"
    r"|\b(?:cannot|can't|couldn't|unable|failed|denied|not (?:yet|available|executed|completed)|please (?:provide|confirm))\b",
    re.I,
)
_NO_TOOL = re.compile(
    r"(?:没有|缺少|找不到|未找到|无法|不具备|未提供|无可用).{0,24}(?:工具|接口|能力|插件)"
    r"|(?:工具|接口|插件).{0,12}(?:不可用|不存在|不支持)|(?:环境|系统|平台|当前|暂).{0,8}不支持"
    r"|(?:无法|不能|不支持)(?:直接|自行|为你|为您)?(?:访问|查询|获取|读取|调用)"
    r"|\b(?:no|lack|don't have|do not have|can't|cannot|unable|without)\b.{0,36}\b(?:tools?|api|access)\b"
    r"|\btools?\b.{0,16}\b(?:unavailable|missing|not available)\b",
    re.I,
)
_HARD_BLOCK = re.compile(
    r"权限|拒绝|授权|批准|审批|密钥|登录|认证|禁用|禁止|取消|超时|未连接|断开|网络|离线|缺少凭据"
    r"|请(?:先|提供|确认|指定|选择|补充)|需要(?:您|你|确认|提供)|未配置|配置错误|连接失败|受限|未启用|[?？]\s*$"
    r"|\b(?:permission|denied|credentials?|forbidden|disabled|offline|authentication|cancelled|unauthorized"
    r"|login|log in|please (?:provide|confirm|specify))\b",
    re.I,
)
_RETRY = (
    "本轮没有实际执行结果。先核对用户要求和授权，必要时用 tool_search(mode=discover) 换关键词查找，"
    "单查参数后用 tool_execute 执行。仅补缺失步骤，勿重放有副作用的操作。"
    "按真实返回答复，受限或不明确时说明阻塞或询问用户。"
)
_FIELD = re.compile(
    r"(?:返回|输出|给出|return)\s*(?:JSON\s*字段|JSON\s+field|字段)\s*[\x60\"“]?([a-zA-Z_][a-zA-Z_0-9]{0,63})\b",
    re.I | re.ASCII,
)
_ACK = re.compile(
    r"(?:ok|done|已(?:经)?(?:查询|执行|操作)?(?:完成|成功)|任务完成|完成|已修改|已修复|成功)[。.!！]?", re.I
)
_UNVERIFIED = "没有取得所需步骤的成功返回，无法确认任务完成。"


# 明确的单项回读。仅允许可选的答复格式要求，额外操作或不确定意图走正常审批。
_READBACK = re.compile(
    r"(?:请|麻烦|帮我|再|重新|仅|只|核对|回读|一下|\s)*"
    r"(?:(?:读取|查看|列出|查询|回读|检查)(?:一下|下)?(?:当前|现有|我的|本次|会话|本轮|这个|的|\s)*待办(?:事项|列表|清单)?"
    r"|(?:读取|查看|回读)\s*[\w./-]+\.[a-z0-9]{1,10}"
    r"|(?:read|list|show) (?:the )?(?:current )?todos?)"
    r"(?:[，,。\s]+(?:按实际内容|按实际结果|按要求)?(?:仅|只)(?:返回|输出|回复|给出)[\w .-]{0,20}原值)?"
    r"[。.!！\s]*",
    re.I,
)


_RAW_WRAPPERS = (
    ("**", "**"),
    ("`", "`"),
    ('"', '"'),
    ("“", "”"),
    ("```\n", "\n```"),
    ("```text\n", "\n```"),
)


# 只对失败的工具看拒绝原因。文件正文和命令的正常输出即使包含相同字样也不触发。
_DENIAL = re.compile(
    r"permission denied by user|blocked by security center|is disabled \(set tool_toggles|"
    r"当前角色或助手档位不允许|权限被拒|用户拒绝|禁止(?:执行|运行|调用|访问|外部操作)|"
    r"not permitted by policy|denied by policy",
    re.I,
)


def _denied(item):
    text = item.get("content")
    return item.get("success") is not True and isinstance(text, str) and bool(_DENIAL.search(text[:256]))


def tool_feedback(results, batch):
    """提示下轮使用已有证据，绝不插入原始工具输出、自动声明成功或替用户授权。"""
    if not results:
        return ""
    if any(_denied(item) for item in results):
        return (
            "上一步被拒绝。禁止重试该操作或换方式绕过。已完成的改动不要重做。"
            "按已有证据交付，遵守用户的答复格式。若影响交付须说明阻塞，未验证的内容不得声称通过。"
        )
    if (
        not batch
        or len(results) != len(batch.calls)
        or {item.get("tool_call_id") for item in results if item.get("success") is True} != batch.calls.keys()
    ):
        return ""
    # grep 已给出检索范围、匹配数与截断信息，无需另附一轮提示。
    if batch.entry.name == "read":
        if any(args.get("mode") == "symbols" for args, _ in batch.calls.values()):
            return (
                "read 已按限定名定位唯一的 Python 定义，返回范围内的原文可直接用于 edit。"
                "只改该定义时无需再确认位置，按原文精确替换并保留缩进。跨定义依赖缺失时再定点补查。"
            )
        return (
            "上面是本次请求已取得的原文。信息足够就直接回答，若需修改则直接调用编辑工具。"
            "只有缺少必要上下文才补查，勿重复读取。"
        )
    return ""


def non_action(text):
    return bool(
        _SKIP.search(text) or _CAPABILITY.search(text) or (_QUESTION.search(text) and not _DELEGATE.search(text))
    )


def action_request(text):
    if not text or len(text) > 1024:
        return False
    # “不调用工具”本身不是执行要求。仅移除否定短语，仍核对同轮其它明确操作。
    text = re.sub(r"(?:^|(?<=[\s，。！？；、,;!?]))请?不调用(?:任何)?工具", "", text)
    return bool(_REQUEST.search(text) and not non_action(text))


@dataclass
class DeliveryReview:
    turn: str
    strong: bool = False
    require_data: bool = False
    field: str = ""
    raw: bool = False
    readback: bool = False
    value: str | int | float | None = None
    rewrite: bool = False
    corrected: bool = False
    attempted: bool = False
    successful: bool = False
    searched: bool = False
    failed: bool = False
    denied: bool = False
    # 推荐路径只帮助识别已开始的连续步骤，不能证明其他执行路径无效。
    expected: tuple[str, ...] = ()
    observed: frozenset[str] = frozenset()

    # 仅在明确的多步任务提前结束后使用。记录目标和剩余次数，不保存调用参数或返回正文。
    catalog_version: int | None = None
    resume: bool = False
    resume_searches: int = 0
    unsafe_retry: bool = False
    # 仅适用于明确修改任务的自动预读。见到任何其他工具后不再引导执行，避免重放写入。
    pre_edit: bool = False

    def observe(self, results):
        # 读取宿主展开后的真实目标，缺少成功标志的权限拒绝/参数错误也计为失败。
        from ..toolkit.registry import ToolRegistry

        registry = ToolRegistry.get_instance()
        failed = completed = False
        for result in results:
            if not isinstance(result, dict) or not result.get("tool_call_id"):
                failed = True
                continue
            if _denied(result):
                self.denied = True
            name = ToolNameMapper.to_native(result.get("name") or "")
            if self.pre_edit and result.get("success") is True and name not in ("read", "grep", "glob", "list"):
                self.pre_edit = False
            entry = registry.get(name) if name else None
            meta = (entry.metadata or {}) if entry else {}
            if meta.get("discovery_only") or meta.get("resolve_call") or meta.get("interactive"):
                self.searched = True
                if result.get("success") is not True:
                    failed = True
                continue
            self.attempted = True
            if len(self.expected) > 1 and (
                len(self.observed) == len(self.expected) or name != self.expected[len(self.observed)]
            ):
                self.unsafe_retry = True
            if result.get("success") is not True or not name:
                failed = True
                continue
            completed = True
            # 只在确实按推荐链执行时跳过中间回执。单项推荐不能限定原值的来源。
            final = len(self.expected) <= 1 or self.unsafe_retry or name == self.expected[-1]
            if self.field and final:
                # 只读取本轮公开返回中的用户指定字段。值不进提示、不落盘。
                from .capability_quality import evaluate

                answers = []
                public = SimpleNamespace(success=True, content=result.get("content"))
                evaluate(("answer", "/" + self.field, None), ("tool", name), public, answers)
                # 后续辅助调用（如写日志）没有该字段，不抹掉已取得的回执。
                if answers:
                    self.value = answers[0]
            elif self.raw and final:
                content = result.get("content")
                if isinstance(content, str) and 0 < len(content) <= 160:
                    atom = content.strip()
                    if re.fullmatch(r"[\w.@:/+%-]+", atom) and atom not in ("None", "null"):
                        self.value = atom
            if name in self.expected:
                self.observed |= {name}
        self.successful |= completed
        self.unsafe_retry |= failed
        if failed or completed:
            self.failed = failed

    def _partial_path(self):
        # 至少完成了第一步，且实际操作完全沿用推荐顺序，才允许考虑补步。
        return not self.unsafe_retry and 0 < len(self.observed) < len(self.expected)

    def needs_proof(self, events):
        if (
            self.pre_edit
            or self.failed
            or self.denied
            or self.field
            or self.value is not None
            or not self.successful
            or self.require_data
            or (self.resume and self.unsafe_retry)
            or self._partial_path()
        ):
            return True
        run = getattr(events, "_quality_latest", None)
        return bool(run and (getattr(run, "unresolved", False) or run.answers))

    def _missing(self):
        return tuple(name for name in self.expected if name not in self.observed)

    def _resume_steps(self, events):
        from ..toolkit.registry import ToolRegistry

        missing = self._missing()
        if (
            self.corrected
            or self.unsafe_retry
            or self.failed
            or not self.observed
            or not missing
            or self.expected[len(self.observed) :] != missing
        ):
            return _UNVERIFIED
        registry = ToolRegistry.get_instance()
        if self.catalog_version != registry.version() or not all(_resumable(registry.get(name)) for name in missing):
            return _UNVERIFIED
        self.resume = True
        self.resume_searches = len(missing) + 1
        return self._retry(
            events,
            "前面的步骤已成功，不要重做。仅按顺序补齐 "
            + " → ".join(missing)
            + "。先核对已有参数定义，缺少时用 tool_search 单查。逐步使用真实返回，受限时停止并说明。",
        )

    def allow_resume(self, name, registry):
        """补步时每轮最多一个调用，仅允许查定义或执行下一个安全目标。"""
        entry = registry.get(name)
        missing = self._missing()
        if self.catalog_version != registry.version() or self.unsafe_retry or not missing or not entry:
            return False
        if (
            name == "tool_search"
            and entry.source == "plugin:assistant_hub"
            and entry.metadata.get("discovery_only")
            and self.resume_searches
        ):
            self.resume_searches -= 1
            return True
        return name == missing[0] and _resumable(entry)

    def check(self, events, answer):
        """返回 None 表示丢弃草稿并补问一轮。已完成的步骤不得重放。"""
        text = answer.strip()
        unavailable = re.search(r"没有(?:找到|可用|相关)|找不到|无法访问工具|no (?:available )?tools?", text, re.I)
        if not text:
            return answer
        if _NO_TOOL.search(text):
            if self.attempted or self.searched or self.failed or _HARD_BLOCK.search(text):
                return answer
            if self.corrected:
                return _UNVERIFIED
            if self.strong or self.expected:
                return self._retry(
                    events, "尚未检索。只用一次 tool_search 核对已提示的候选名或用途，匹配后按权限调用，受限则说明。"
                )
        if _BLOCKED.search(text) or (_HARD_BLOCK.search(text) and not _CLAIM.search(text)):
            return answer
        acknowledgement = _ACK.fullmatch(text)
        if self.pre_edit and acknowledgement:
            if self.corrected or self.unsafe_retry or not self.successful:
                return _UNVERIFIED
            return self._retry(
                events,
                "上一条完成确认未通过核验，本轮只读取了文件。完成前不要再次输出确认。"
                "若原任务仍需修改且有权限，请直接调用 edit，给出 path、oldString 和 newString，省略 ref。"
                "若目标已满足、需要新建文件或存在限制，请按用户原要求处理，不能完成时说明原因。",
            )
        if self.resume and self.unsafe_retry:
            return _UNVERIFIED
        if self._partial_path() and (acknowledgement or self.field or self.raw):
            return self._resume_steps(events)
        run = getattr(events, "_quality_latest", None)
        values = run.answers if run and run.answers and len(run.completed) == len(run.vectors) else ()
        if self.value is not None:
            # 仅清除完整包裹已核实原值的展示标记，不能从句子截取子串或替换模型给出的错值。
            if (
                self.raw
                and isinstance(self.value, str)
                and any(text == left + self.value + right for left, right in _RAW_WRAPPERS)
            ):
                answer = text = self.value
            values = (self.value,)
        if values:
            from .capability_quality import _included

            matched = (
                text == str(self.value)
                if self.raw and self.value is not None
                else all(_included(answer, value) for value in values)
            )
            if not matched:
                if not self.corrected:
                    self.rewrite = True
                    note = (
                        "只输出已返回的原值本身。不要添加标签、解释、引号或 Markdown，保留原始大小写和符号。"
                        if self.raw and self.value is not None
                        else "回复与已返回的字段原值不符。只核对现有结果并更正答复。"
                    )
                    return self._retry(events, note + "不得调用工具或重放操作。")
                return "工具已经返回结果，但回复未通过所要求的原值核验，无法确认交付。"
        elif self.field and self.attempted and self.successful and not unavailable:
            return "本轮未能从工具返回中核实指定字段，无法确认其原值。"
        claim = bool(_CLAIM.search(text))
        if self.successful:
            # 真实成功结果优先于推荐。部分失败保留已完成的内容，不重新派发工具。
            if (claim or acknowledgement or self.strong) and not unavailable:
                if self.denied or self.failed or getattr(run, "unresolved", False):
                    if self.denied:
                        reason = "本轮有操作被拒绝"
                    else:
                        reason = "最近一批工具调用中有失败项" if self.failed else "仍有验收条件未通过"
                    warning = f"{reason}，无法确认全部步骤都已完成。"
                    return warning if acknowledgement or self.raw else f"{answer.rstrip()}\n\n> {warning}"
                if self.require_data and acknowledgement and not values:
                    return "工具已经执行，但答复中没有给出请求的结果，无法确认具体内容。"
            return answer
        if self.attempted or self.failed:
            if (claim or self.strong or acknowledgement) and not unavailable:
                if self.denied:
                    return "工具调用被拒绝，无法确认任务完成。"
                return "本轮工具调用没有成功，无法确认任务完成。"
            return answer
        if not (claim or acknowledgement or self.strong or self.searched):
            return answer
        if self.corrected:
            return answer if unavailable and not claim else _UNVERIFIED
        return self._retry(events, _RETRY)

    def _retry(self, events, note):
        from ..dependencies import engine_session_events

        self.corrected = True
        events.steering.extend(engine_session_events.context_messages("capability-delivery", note))
        return None


def _resumable(entry):
    return bool(
        entry
        and entry.danger == "safe"
        and not entry.team_only
        and not any(entry.metadata.get(k) for k in ("interactive", "resolve_call", "nested_tools", "discovery_only"))
    )


def bind_review(events, worker):
    """不依赖经验学习开关；插话、子代理及受限会话不继承旧目标。"""
    if events.child or events.closed or not events.sid or events.allowed_tools is not None or not worker.tool_executor:
        events.review = events.evidence = None
        return
    active = getattr(worker, "_live_session_messages", None) or getattr(worker, "session_messages", None) or []
    message = next((m for m in reversed(active) if engine_messages.user_turn_id(m)), None)
    turn = engine_messages.user_turn_id(message)
    if getattr(events, "_review_turn", None) == turn:
        return
    if getattr(events, "_review_turn", None) and hasattr(events, "_hint_key"):
        from .capability_hint import discard

        discard(events)
        del events._hint_key
        events._hint_sent = False
    events._review_turn = turn
    events.review = events.evidence = None
    if not message or not turn or message.get("_hook_injected") or message.get("_hook_event"):
        return
    from .delivery_evidence import TurnEvidence

    text = engine_messages.content_to_text(message["content"], include_image_placeholder=False).strip()
    events.evidence = TurnEvidence(text)
    if not can_defer(ToolNameMapper.to_native(t["function"]["name"]) for t in worker.tools):
        return
    readback = len(text) <= 512 and bool(_READBACK.fullmatch(text))
    if readback or action_request(text):
        field = _FIELD.search(text)
        raw = not field and bool(
            re.search(r"(?:只|仅)(?:回复|返回|输出|给出?).{0,16}原值|return only (?:the )?raw value", text, re.I)
        )
        events.review = DeliveryReview(
            turn,
            strong=bool(field or raw or re.search("实时|最新|实际调用|调用工具", text)),
            require_data=bool(
                re.search("实时|最新", text)
                and re.search("查询|获取|查看|读取|多少", text)
                and not re.search("只(?:需)?(?:回复|回答|输出|返回)", text)
            ),
            field=field[1] if field else "",
            raw=raw,
            readback=readback,
        )
