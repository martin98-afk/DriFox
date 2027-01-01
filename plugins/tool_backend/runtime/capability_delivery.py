"""绑定本轮工具防重记录与明确的只读操作范围，不处理助手答复。"""

from __future__ import annotations

import re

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
# 仅对明确委托的测试步骤进行核对，不把普通日志/记忆写入失败当成测试失败。
_TEST_REQUEST = re.compile(
    r"(?:运行|执行|跑|进行|完成|做).{0,16}(?:测试|pytest|unittest)|复测|重跑.{0,12}测试"
    r"|\b(?:run|execute|rerun)\b.{0,30}\b(?:tests?|pytest|unittest)\b", re.I
)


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


def bind_receipts(events, worker):
    """插话、子代理及受限会话不继承旧目标。"""
    if events.child or events.closed or not events.sid or events.allowed_tools is not None or not worker.tool_resources:
        events.readback_only, events.evidence = False, None
        return
    active = getattr(worker, "_live_session_messages", None) or getattr(worker, "session_messages", None) or []
    message = next((m for m in reversed(active) if engine_messages.user_turn_id(m)), None)
    turn = engine_messages.user_turn_id(message)
    if getattr(events, "_receipt_turn", None) == turn:
        return
    events._receipt_turn = turn
    events.readback_only, events.evidence = False, None
    if not message or not turn or message.get("_hook_injected") or message.get("_hook_event"):
        return
    from .delivery_evidence import TurnEvidence

    text = engine_messages.content_to_text(message["content"], include_image_placeholder=False).strip()
    events.evidence = TurnEvidence(requested_tests=bool(action_request(text) and _TEST_REQUEST.search(text)))
    if not can_defer(ToolNameMapper.to_native(t["function"]["name"]) for t in worker.tools):
        return
    events.readback_only = len(text) <= 512 and bool(_READBACK.fullmatch(text))
