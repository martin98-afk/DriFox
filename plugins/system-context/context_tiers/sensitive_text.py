"""只处理消息文本，认证配置、调用 ID 和媒体数据不参与。"""

import re

from app.plugins.contracts.context_policy import CACHE_PRESERVE, STAGE_SEND, STAGE_UI, TierOutcome

_FIELD = r"(?:api[_-]?key|access[_-]?token|client[_-]?secret|password|secret[_-]?key|token)"
_PATTERN = re.compile(
    rf"""(?P<prefix>(?:\b|(?<=_)){_FIELD}["']?[ \t]*[:=][ \t]*["']?|\bBearer[ \t]+)"""
    r"""(?P<value>[^\s"'，。；,;{}\[\]<>]{8,})"""
    r"|\b(?:sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9_]{20,}|AKIA[A-Z0-9]{16})\b"
    r"|-----BEGIN (?P<kind>[A-Z ]*PRIVATE KEY)-----[\s\S]*?-----END (?P=kind)-----",
    re.I,
)


def mask(text):
    def replace(match):
        value = match["value"]
        if value and value.lower() in {"your_api_key", "your_api_key_here", "placeholder", "undefined", "changeme"}:
            return match[0]
        return (match["prefix"] or "") + "[已遮蔽]"

    return _PATTERN.sub(replace, text)


def _clean(value):
    if isinstance(value, str):
        return mask(value)
    if isinstance(value, list):
        return [_clean(part) for part in value]
    if isinstance(value, tuple):
        return tuple(_clean(part) for part in value)
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            if key in {"image_url", "audio_url", "image_ref", "input_audio"} or (
                key == "data" and value.get("type") in ("image", "audio", "input_audio")
            ):
                result[key] = item
            elif isinstance(item, str) and re.fullmatch(_FIELD, str(key), re.I) and len(item) >= 8:
                result[key] = "[已遮蔽]"
            else:
                result[key] = _clean(item)
        return result
    return value


class SensitiveTier:
    id = "sensitive_text"
    label = "敏感信息发送前检查"
    description = (
        "发送副本中遮蔽常见密钥、口令和令牌。桌面输入命中时先查看遮蔽结果，可取消修改。原始会话和本地文件仍保留原文。"
    )
    order = 25
    pipeline_phase = -1
    stages = frozenset({STAGE_SEND, STAGE_UI})
    cache_impact = CACHE_PRESERVE
    per_message = True
    default_enabled = False
    preview_safe = True
    on_request = True
    review_input = staticmethod(mask)
    required_filter = True

    @staticmethod
    def preview_sample(stage):
        return {"messages": [{"role": "user", "content": "请检查这段配置\nAPI_KEY=DEMO_only_12345678\nmode=debug"}]}

    def should_apply(self, view):
        return bool(view.messages)

    def apply(self, view):
        result = []
        count = 0
        for msg in view.messages:
            updates = {
                key: _clean(msg[key]) for key in ("content", "params", "reasoning_content", "arguments") if key in msg
            }
            if msg.get("tool_calls"):
                calls = []
                for call in msg["tool_calls"]:
                    fn = call.get("function") if isinstance(call, dict) else None
                    if isinstance(fn, dict) and "arguments" in fn:
                        call = {**call, "function": {**fn, "arguments": _clean(fn["arguments"])}}
                    calls.append(call)
                updates["tool_calls"] = calls
            if any(value != msg[key] for key, value in updates.items()):
                msg = {**msg, **updates}
                count += 1
            result.append(msg)
        return TierOutcome(result, note=f"已遮蔽 {count} 条消息中的疑似敏感信息") if count else TierOutcome.skip()


def register(registry):
    registry.register(SensitiveTier())
