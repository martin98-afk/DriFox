"""仅在本轮核对已执行的操作和结果，不选工具、不补问、不重放。"""

from __future__ import annotations

import re
from dataclasses import dataclass

import orjson

from .capability_acceptance import is_test_command as is_test_command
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
    r"|启动|运行|跑.{0,12}测试|进行.{0,12}测试|复测|连接|登录|登陆|打开|关闭|部署|预订|预约|同步|发布|实际操作"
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
    # 只把明确的操作声明当作完成证据要求，不能用“已知”“成功的项目”等词否定正文。
    r"(?:已(?:经)?(?:成功)?|成功)(?:完成|连接|调用|执行|查询|获取|读取|发送|提交|保存|写入|修改|创建|更新|删除|修复|部署|运行|启动|打开|关闭|发布|上传|下载|导出)"
    r"|完成了|搞定|办好了|操作完毕|(?:^|任务|操作)完成[。！!.\s]*$"
    r"|\b(?:I|we) (?:have )?(?:successfully )?(?:completed|connected|saved|sent|created|executed|deployed|confirmed)\b",
    re.I,
)
_BLOCKED = re.compile(
    r"无法|未能|未完成|尚未|未执行|未调用|没有(?:执行|调用|权限|成功)|失败|被拒|拒绝|缺少|缺乏|不支持|不具备"
    r"|请(?:先|提供|确认|指定|选择|授权|补充)|需要(?:您|你|确认|提供|授权)|[?？]\s*$"
    r"|\b(?:cannot|can't|couldn't|unable|failed|denied|not (?:yet|available|executed|completed)|please (?:provide|confirm))\b",
    re.I,
)
_HARD_BLOCK = re.compile(
    r"权限|拒绝|授权|批准|审批|密钥|登录|认证|禁用|禁止|取消|超时|未连接|断开|网络|离线|缺少凭据"
    r"|请(?:先|提供|确认|指定|选择|补充)|需要(?:您|你|确认|提供)|未配置|配置错误|连接失败|受限|未启用|[?？]\s*$"
    r"|\b(?:permission|denied|credentials?|forbidden|disabled|offline|authentication|cancelled|unauthorized"
    r"|login|log in|please (?:provide|confirm|specify))\b",
    re.I,
)
_FIELD = re.compile(
    r"(?:返回|输出|给出|return)\s*(?:JSON\s*字段|JSON\s+field|字段)\s*[\x60\"“]?([a-zA-Z_][a-zA-Z_0-9]{0,63})\b",
    re.I | re.ASCII,
)
_ACK = re.compile(
    r"(?:ok|done|已(?:经)?(?:查询|执行|操作)?(?:完成|成功)|已查询成功|任务完成|完成|已修改|已修复|成功)[。.!！]?", re.I
)
_UNVERIFIED = "没有取得所需步骤的成功返回，无法确认任务完成。"

# 仅对明确委托的测试步骤进行核对，不把普通日志/记忆写入失败当成测试失败。
_TEST_REQUEST = re.compile(
    r"(?:运行|执行|跑|进行|完成|做).{0,16}(?:测试|pytest|unittest)|复测|重跑.{0,12}测试"
    r"|\b(?:run|execute|rerun)\b.{0,30}\b(?:tests?|pytest|unittest)\b", re.I
)
_TEST_POSITIVE = re.compile(
    r"(?:测试|pytest|unittest).{0,12}(?:通过|成功|全绿)|(?:通过|成功运行|成功执行).{0,18}(?:测试|pytest|unittest)"
    r"|\b(?:tests?|pytest|unittest)\b.{0,24}\b(?:passed|succeeded|successful|green)\b"
    r"|\b(?:passed|successfully ran)\b.{0,20}\btests?\b", re.I
)
_TEST_CAUTION = re.compile(
    r"(?:测试|复测|pytest|unittest).{0,16}(?:未通过|没通过|失败|未执行|未运行|未确认|尚未|未完成|无法|未能通过)"
    r"|(?:未通过|未能通过|没有通过|未运行|未执行|没有运行|没有执行|无法运行|无法执行).{0,12}(?:测试|pytest|unittest)"
    r"|\b(?:tests?|pytest|unittest)\b.{0,24}\b(?:failed|not run|not passed|not verified)\b"
    r"|\b(?:did not run|could not run|failed to run)\b.{0,20}\btests?\b", re.I
)


def test_gap_answer(answer, note, *, report_gap):
    """有明确未结清的测试时，保留非矛盾摘要；拒绝把失败写成成功。"""
    text = answer.strip()
    # 按句检查，避免一句诚实的失败说明掩护另一句无依据的成功声明。
    for part in re.split(r"[。！？;；，,\n]|(?<=[.!?])\s+|但是?|然而|不过|\b(?:but|however)\b", text, flags=re.I):
        if _TEST_POSITIVE.search(part) and not _TEST_CAUTION.search(part):
            return note + "。其他步骤请以实际工具返回为准。"
    if _TEST_CAUTION.search(text) or not report_gap:
        return answer
    if not text or _ACK.fullmatch(text):
        return note + "。"
    return answer.rstrip() + "\n\n" + note + "。"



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


def _included(response, value):
    """核对原值。防止将 42 与 142、-42、42.5 或编号片段混为一谈。"""
    if isinstance(value, (int, float)):
        return re.search(r"(?<![\d.\-−])(?<!\d,)" + re.escape(str(value)) + r"(?!\d|[.,]\d)", response) is not None
    return re.search(r"(?<![A-Za-z0-9_])" + re.escape(value) + r"(?![A-Za-z0-9_])", response) is not None


def _public_field(content, field):
    # 只读模型也能看到的公开返回，不能把隐藏数据当成公开结果。
    if isinstance(content, str):
        if len(content) > 1_000_000:
            return None
        try:
            content = orjson.loads(content)
        except ValueError:
            return None
    if not isinstance(content, dict):
        return None
    value = content.get(field)
    if type(value) in (str, int, float) and str(value).strip() and len(str(value)) <= 160:
        return value
    return None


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
    attempted: bool = False
    successful: bool = False
    failed: bool = False
    denied: bool = False
    # 只读预取不能当作写入成功。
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
                if result.get("success") is not True:
                    failed = True
                continue
            self.attempted = True
            if result.get("success") is not True or not name:
                failed = True
                continue
            completed = True
            if self.field:
                value = _public_field(result.get("content"), self.field)
                if value is not None:
                    self.value = value
            elif self.raw:
                content = result.get("content")
                if isinstance(content, str) and 0 < len(content) <= 160:
                    atom = content.strip()
                    if re.fullmatch(r"[\w.@:/+%-]+", atom) and atom not in ("None", "null"):
                        self.value = atom
        self.successful |= completed
        if failed or completed:
            self.failed = failed

    def needs_proof(self):
        return bool(
            self.pre_edit
            or self.failed
            or self.denied
            or self.field
            or self.value is not None
            or not self.successful
            or self.require_data
        )

    def check(self, answer):
        """验收失败时直接说明缺口，不改写下一次请求。"""
        text = answer.strip()
        unavailable = re.search(r"没有(?:找到|可用|相关)|找不到|无法访问工具|no (?:available )?tools?", text, re.I)
        if not text:
            return answer
        if _BLOCKED.search(text) or (_HARD_BLOCK.search(text) and not _CLAIM.search(text)):
            return answer
        acknowledgement = _ACK.fullmatch(text)
        if self.pre_edit and acknowledgement:
            return _UNVERIFIED
        if self.value is not None:
            # 仅清除完整包裹已核实原值的展示标记，不能从句子截取子串或替换模型给出的错值。
            if (
                self.raw
                and isinstance(self.value, str)
                and any(text == left + self.value + right for left, right in _RAW_WRAPPERS)
            ):
                answer = text = self.value
            matched = text == str(self.value) if self.raw else _included(answer, self.value)
            if not matched:
                return "工具已经返回结果，但回复未通过所要求的原值核验，无法确认交付。"
        elif self.field and self.attempted and self.successful and not unavailable:
            return "本轮未能从工具返回中核实指定字段，无法确认其原值。"
        if self.successful:
            # 失败明细保留在工具记录中。仅核对裸确认，不给模型正文追加通用警告。
            if acknowledgement:
                if self.denied:
                    return "工具调用被拒绝，无法确认任务完成。"
                if self.failed:
                    return _UNVERIFIED
                if self.require_data and self.value is None:
                    return "工具已经执行，但答复中没有给出请求的结果，无法确认具体内容。"
            return answer
        claim = bool(_CLAIM.search(text))
        # 没有业务回执时，目录查询本身也可能就是目标。保留说明性回答，
        # 只拦截明确的成功声明、裸确认以及缺少来源的指定原值或实时数值。
        missing_value = self.raw or self.field or (self.strong and re.fullmatch(r"[+-]?\d+(?:\.\d+)?%?", text))
        if not (claim or acknowledgement or missing_value) or (unavailable and not claim):
            return answer
        if self.attempted or self.failed:
            if self.denied:
                return "工具调用被拒绝，无法确认任务完成。"
            return "本轮工具调用没有成功，无法确认任务完成。"
        return _UNVERIFIED


def bind_review(events, worker):
    """插话、子代理及受限会话不继承旧目标。"""
    if events.child or events.closed or not events.sid or events.allowed_tools is not None or not worker.tool_resources:
        events.review = events.evidence = None
        return
    active = getattr(worker, "_live_session_messages", None) or getattr(worker, "session_messages", None) or []
    message = next((m for m in reversed(active) if engine_messages.user_turn_id(m)), None)
    turn = engine_messages.user_turn_id(message)
    if getattr(events, "_review_turn", None) == turn:
        return
    events._review_turn = turn
    events.review = events.evidence = None
    if not message or not turn or message.get("_hook_injected") or message.get("_hook_event"):
        return
    from .delivery_evidence import TurnEvidence

    text = engine_messages.content_to_text(message["content"], include_image_placeholder=False).strip()
    events.evidence = TurnEvidence(requested_tests=bool(action_request(text) and _TEST_REQUEST.search(text)))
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
