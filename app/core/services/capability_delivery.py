"""按轮检查执行依据。只暂存状态、候选名及待核对的短值，不回放调用。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from types import SimpleNamespace

from app.core.conversation.message_content import content_to_text, user_turn_id
from app.tools.tool_loading import can_defer
from app.tools.tool_name_mapper import ToolNameMapper

_SKIP = re.compile(
    r"不要|不用|禁止|别(?:动|连|调用|执行|操作)|无需|不允许|不必|不能|只(?:需)?(?:想|解释|分析|说明|讨论|给|模拟)"
    r"|怎么|如何|为什么|是什么|能否|是否可以|假设|例如|举例|示例|模拟|翻译|改写|润色|教程|\x60{3}"
    r"|(?:解释|介绍|说说|描述|讲解|分析).{0,32}(?:原理|含义|用法|机制|流程|区别|概念)|(?:是什么|吗|能么)[\s?？]*$"
    r"|\bwrite (?:me )?(?:a |an )?(?:poem|story|essay|draft|song|letter|paragraph|summary|function)\b"
    r"|\b(?:avoid|without|don't|do not|explain|example|simulate|how to|how do|what is|why|translate|rewrite)\b",
    re.I,
)
_REQUEST = re.compile(
    r"调用|执行|查询|查一下|查下|检索|获取|读取|列出|下载|上传|导出|发送|提交|保存|写入|修改|创建|新建|更新|删除"
    r"|启动|运行|连接|登录|登陆|打开|关闭|部署|预订|预约|同步|发布|实际操作"
    r"|\b(?:invoke|execute|query|look up|fetch|retrieve|read|list|download|upload|export|send|submit|save"
    r"|write|create|update|delete|start|run|connect|open|deploy|book|publish)\b",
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
_RETRY = (
    "本轮没有实际执行结果。先核对用户要求和授权，必要时用 tool_search(mode=discover) 换关键词查找，"
    "单查参数后用 tool_execute 执行。仅补缺失步骤，勿重放有副作用的操作。"
    "按真实返回答复，受限或不明确时说明阻塞或询问用户。"
)
_FIELD = re.compile(
    r"(?:返回|输出|给出|return)\s*(?:JSON\s*字段|JSON\s+field|字段)\s*[\x60\"“]?([a-zA-Z_][a-zA-Z_0-9]{0,63})\b",
    re.I | re.ASCII,
)
_UNVERIFIED = "本轮没有足够的工具执行证据，无法确认任务已完成。请以实际工具返回为准。"


def action_request(text):
    return bool(text and len(text) <= 1024 and _REQUEST.search(text) and not _SKIP.search(text))


@dataclass
class DeliveryReview:
    turn: str
    strong: bool = False
    field: str = ""
    raw: bool = False
    value: str | int | float | None = None
    rewrite: bool = False
    corrected: bool = False
    attempted: bool = False
    successful: bool = False
    searched: bool = False
    failed: bool = False
    expected: tuple[str, ...] = ()
    observed: frozenset[str] = frozenset()

    def observe(self, results):
        # 读取宿主展开后的真实目标，缺少成功标志的权限拒绝/参数错误也计为失败。
        from app.tools.registry import ToolRegistry

        registry = ToolRegistry.get_instance()
        failed = completed = False
        for result in results:
            if not isinstance(result, dict) or not result.get("tool_call_id"):
                continue
            name = ToolNameMapper.to_native(result.get("name") or "")
            entry = registry.get(name) if name else None
            meta = (entry.metadata or {}) if entry else {}
            if meta.get("discovery_only") or meta.get("resolve_call") or meta.get("interactive"):
                self.searched = True
                if result.get("success") is not True:
                    failed = True
                continue
            self.attempted = True
            if result.get("success") is not True or not name:
                failed = True
                continue
            completed = True
            if self.field and (not self.expected or name in self.expected):
                # 只读取本轮公开返回中的用户指定字段。值不进提示、不落盘。
                from app.core.services.capability_quality import evaluate

                answers = []
                public = SimpleNamespace(success=True, content=result.get("content"))
                evaluate(("answer", "/" + self.field, None), ("tool", name), public, answers)
                self.value = answers[0] if answers else None
            elif self.raw and (not self.expected or name in self.expected):
                content = result.get("content")
                if isinstance(content, str) and 0 < len(content) <= 160:
                    atom = content.strip()
                    if re.fullmatch(r"[\w.@:/+%-]+", atom) and atom not in ("None", "null"):
                        self.value = atom
            if name in self.expected:
                self.observed |= {name}
        self.successful |= completed
        if failed or completed:
            self.failed = failed

    def needs_proof(self, events):
        if (
            self.failed
            or self.field
            or self.value is not None
            or not self.successful
            or not self.observed.issuperset(self.expected)
        ):
            return True
        run = getattr(events, "_quality_latest", None)
        return bool(run and (getattr(run, "unresolved", False) or run.answers))

    def check(self, events, answer):
        """返回 None 表示丢弃草稿并补问一轮。已尝试过业务调用时绝不要求重放。"""
        text = answer.strip()
        unavailable = re.search(r"没有(?:找到|可用|相关)|找不到|无法访问工具|no (?:available )?tools?", text, re.I)
        if not text or _BLOCKED.search(text):
            return answer
        run = getattr(events, "_quality_latest", None)
        values = run.answers if run and run.answers and len(run.completed) == len(run.vectors) else ()
        if self.value is not None:
            values = (self.value,)
        if values:
            from app.core.services.capability_quality import _included

            matched = (
                text == str(self.value)
                if self.raw and self.value is not None
                else all(_included(answer, value) for value in values)
            )
            if not matched:
                if not self.corrected:
                    self.rewrite = True
                    return self._retry(
                        events, "回复与已返回的字段原值不符。只核对现有结果并更正答复，不得调用工具或重放操作。"
                    )
                return "工具已经返回结果，但回复未通过所要求的原值核验，无法确认交付。"
        elif self.field and self.attempted and self.successful and not unavailable:
            return "本轮未能从工具返回中核实指定字段，无法确认其原值。"
        claim = bool(_CLAIM.search(text))
        if self.attempted or self.failed:
            unsupported = self.failed or not self.successful or not self.observed.issuperset(self.expected)
            if (claim or self.strong) and not unavailable and (unsupported or getattr(run, "unresolved", False)):
                return _UNVERIFIED
            return answer
        if not (claim or self.strong or self.searched):
            return answer
        if self.corrected:
            return answer if unavailable and not claim else _UNVERIFIED
        return self._retry(events, _RETRY)

    def _retry(self, events, note):
        from app.plugins.session_events import context_messages

        self.corrected = True
        events.steering.extend(context_messages("capability-delivery", note))
        return None


def bind_review(events, worker):
    """不依赖经验学习开关；插话、子代理及受限会话不继承旧目标。"""
    if events.child or events.closed or not events.sid or events.allowed_tools is not None or not worker.tool_executor:
        events.review = None
        return
    active = getattr(worker, "_live_session_messages", None) or getattr(worker, "session_messages", None) or []
    message = next((m for m in reversed(active) if user_turn_id(m)), None)
    turn = user_turn_id(message)
    if getattr(events, "_review_turn", None) == turn:
        return
    events._review_turn = turn
    events.review = None
    if not turn or message.get("_hook_injected") or message.get("_hook_event"):
        return
    if not can_defer(ToolNameMapper.to_native(t["function"]["name"]) for t in worker.tools):
        return
    text = content_to_text(message["content"], include_image_placeholder=False).strip()
    if action_request(text):
        field = _FIELD.search(text)
        raw = not field and bool(
            re.search(r"只(?:回复|返回|输出).{0,16}原值|return only (?:the )?raw value", text, re.I)
        )
        events.review = DeliveryReview(
            turn,
            strong=bool(field or raw or re.search("实时|最新|实际调用|调用工具", text)),
            field=field[1] if field else "",
            raw=raw,
        )
