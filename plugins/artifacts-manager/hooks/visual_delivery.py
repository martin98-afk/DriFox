"""在工具返回视觉成品线索时提醒主助手，工具输出本身不进入提示。"""

import re
from threading import Lock

_MEDIA = re.compile(r"\.(?:png|jpe?g|gif|webp|svg|bmp|mp4|mov|webm|m4v|mkv|avi|ogv)(?![a-z0-9_.])", re.I)
_OUTPUT = re.compile(
    r"产出|导出|交付|成品|验收|已生成|已保存|已完成|已验证|截图|录屏|rendered|exported|saved|generated", re.I
)
# Playwright 脚本常只打印断言结果。调用只能作为线索，不能据此认定文件存在或直接提取路径。
_CAPTURE = re.compile(
    r"^[ \t]*(?:await[ \t]+)?[\w.]+(?:\.locator\([^\n)]{1,256}\))?\.screenshot\(\s*(?:\{\s*)?path\s*[=:]"
    r"|^[ \t]*(?:(?:const|let|var)\s+)?\w+\s*=\s*(?:await\s+)?[\w.]+\.(?:new_context|newContext)\("
    r"[^)]{0,1024}\b(?:record_video_dir\s*=|recordVideo\s*:)",
    re.M,
)
_SKIP = re.compile(
    r"纯文[字本]|只用文字|只[要需].{0,6}文字|不[要用]?(?:附|展示|放|加|带|插入|输出)(?:图|链接|文件|视频)"
    r"|(?:禁止|不要|不用|请勿|无需)(?:截图|录屏)|(?:只|仅|严格|格式).{0,16}json"
    r"|(?:text only|plain text|no images|no screenshots|no recording|json only)",
    re.I,
)
# 两个事件共用同一入口，按会话记录本轮是否已提示。丢弃久未使用的标记，不保存路径或消息。
_notified: dict[str, None] = {}
_lock = Lock()


def hook(event: str, context: dict) -> str:
    session = str(context.get("session_id") or "")
    if event == "PreUserMessage":
        with _lock:
            _notified.pop(session, None)
        return ""
    if event != "PostToolUse" or context.get("current_role") != "primary" or context.get("is_subagent_call"):
        return ""
    result = context.get("tool_result") or {}
    if not result.get("success"):
        return ""
    tool = context.get("tool_name_native")
    if tool in ("write", "edit"):
        if not _MEDIA.search(str(context.get("file") or "")):
            return ""
    else:
        content = (result.get("content") or "")[:4096]
        reported = _MEDIA.search(content) and (tool in ("show_artifacts", "screenshot") or _OUTPUT.search(content))
        if not reported:
            if tool not in ("bash", "programmatic"):
                return ""
            args = context.get("args") or {}
            script = args.get("command" if tool == "bash" else "code")
            if not isinstance(script, str) or not _CAPTURE.search(script, 0, 32768):
                return ""
    if _SKIP.search(context.get("message") or ""):
        return ""
    if session:
        with _lock:
            if session in _notified:
                return ""
            _notified[session] = None
            if len(_notified) > 1024:
                _notified.pop(next(iter(_notified)))
    return (
        "本轮有视觉成果线索。先确认成品可打开且适合分享，在清理临时文件前保留一份预览。"
        "下一条进展和最终回复都在正文中展示它。仅提成果栏或文件名无法在正文预览。"
        "用项目根目录补全绝对路径。图片独占一行写 ![效果说明](绝对路径)，视频写 [观看演示](绝对路径)。"
        "沿用已有引用，无需重复登记。用户指定格式优先，不引用未确认、无关或敏感文件。"
    )
