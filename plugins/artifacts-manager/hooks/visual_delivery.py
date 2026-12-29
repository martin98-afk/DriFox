"""在工具返回视觉成品线索时提醒主助手，工具输出本身不进入提示。"""

import re
from threading import Lock

_GUIDE = (
    "<visual_delivery>\n交付可视成果时主动分两步展示，用户指定的限制、纯文字、JSON 等格式优先。"
    "普通问答、代码库内部逻辑、敏感页面不采集。只预览本任务允许分享的成品，不录桌面。\n"
    "1. 首版界面一旦能运行，先生成预览，再做其余检查。项目内 HTML 首选 capture_preview，"
    "动画、游戏和动态模拟用 mode=video，静态页、表单或只有入场动效的工具用 image。"
    "它生成真实截图并在视频模式录下页面。工具不可用时可在已授权的 Playwright 验证中用 "
    "record_video_dir 或 recordVideo 录制 5–8 秒，关闭浏览器上下文后保留视频和截图；"
    "不绕过拒绝或用户限制。已有预览用 show_artifacts 登记一次。\n"
    "2. 拿到预览后的下一轮，先在进展正文展示实际图片和视频，再调用工具继续验证或修正。"
    "不要只说“已截图”或只在成果栏登记。最终回复在结论旁再次引用最有用的预览。"
    "原样复用已确认存在的 Markdown，绝对路径写 ![效果](/路径/预览.png) 和 [播放录屏](/路径/演示.mp4)。"
    "保留要分享的文件，不引用临时稿或未成功录制的文件。\n</visual_delivery>"
)
_TEXT_FIRST = """<visual_delivery>
进度和最终回复优先使用简洁文字，通常不主动制作或附加截图、录屏和图表。
用户要求图片、视频、图表等成果时照常完成并展示。确实需要视觉证据才能说明问题时，只引用必要的预览。
遵守用户的输出格式，不采集敏感内容或系统桌面。
</visual_delivery>"""


def _visual_preference() -> bool:
    from drifox_zero.sdk import caps_for

    read = caps_for("config.read", surface="ui")
    return bool(read("llm_visual_preference", True)) if callable(read) else True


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
# 按会话记录本轮提示阶段。丢弃久未使用的标记，不保存路径或消息。
_notified: dict[str, str] = {}
_lock = Lock()


def _first_notice(session: str, stage: str) -> bool:
    if not session:
        return True
    with _lock:
        previous = _notified.get(session)
        if previous == "ready" or previous == stage:
            return False
        _notified[session] = stage
        if len(_notified) > 1024:
            _notified.pop(next(iter(_notified)))
        return True


def hook(event: str, context: dict) -> str:
    session = str(context.get("session_id") or "")
    if event == "PreUserMessage":
        with _lock:
            _notified.pop(session, None)
        return ""
    if context.get("current_role") != "primary" or context.get("is_subagent_call"):
        return ""
    if event == "BuildSystemPrompt":
        return _GUIDE if _visual_preference() else _TEXT_FIRST
    if event != "PostToolUse":
        return ""
    result = context.get("tool_result") or {}
    if not result.get("success"):
        return ""
    if _SKIP.search(context.get("message") or ""):
        return ""
    tool = context.get("tool_name_native")
    if tool in ("write", "edit"):
        target = str(context.get("file") or "")
        if tool == "write" and target.lower().endswith((".htm", ".html")):
            if not _visual_preference() or not _first_notice(session, "html"):
                return ""
            return (
                "如果这是本轮交付的本地网页，首版可运行时就用 capture_preview 生成进度预览，持续运动用 video，普通表单用 image。"
                "拿到图片后先在进展正文贴出，再继续检查。已有预览无需重复。"
            )
        if not _MEDIA.search(target):
            return ""
    else:
        body = result.get("content")
        content = body[:4096] if isinstance(body, str) else ""
        reported = _MEDIA.search(content) and (
            tool in ("capture_preview", "show_artifacts", "screenshot") or _OUTPUT.search(content)
        )
        if not reported:
            if tool not in ("bash", "programmatic"):
                return ""
            args = context.get("args") or {}
            script = args.get("command" if tool == "bash" else "code")
            if not isinstance(script, str) or not _CAPTURE.search(script, 0, 32768):
                return ""
    if not _visual_preference() or not _first_notice(session, "ready"):
        return ""
    return (
        "本轮有视觉成果线索。先确认成品可打开且适合分享，在清理临时文件前保留一份预览。"
        "即使工具已登记，下一轮工具调用前也请先在进展正文贴出图片和视频，再继续验证。最终回复同样引用。"
        "用项目根目录补全绝对路径。图片独占一行写 ![效果说明](绝对路径)，视频写 [观看演示](绝对路径)。"
        "沿用已有引用，无需重复登记。用户指定格式优先，不引用未确认、无关或敏感文件。"
    )
