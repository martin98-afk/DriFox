"""在工具返回视觉成品线索时提醒主助手，工具输出本身不进入提示。"""

import re
from threading import Lock

_GUIDE = (
    "<visual_delivery>\n用户指定的交付方式、纯文字、JSON 等格式优先。需要看效果时按任务选择：\n"
    "简单 UI 改进、局部布局、方案对比和短动效：主动按 visualization 技能直接在消息里行内展示。"
    "布局和 CSS 动效用 html 围栏，交互用 widget，图形用 svg。不要为此另写 HTML 文件、截图或录屏，"
    "也不用重复展示。要求改项目时仍须改源码并验证，行内示意不能当作实测。\n"
    "复杂独立成品或明确要求文件、实拍时再做文件预览。项目内完整网页可用 capture_preview，"
    "静态页和仅入场动效用 image，需演示持续运动的游戏、动画或模拟用 video，优先 H.264 MP4。"
    "已有预览可用 show_artifacts 登记一次。只分享已确认的成品，不录桌面、不采集敏感页面、不绕过拒绝。\n"
    "有真实截图或录屏时，在进展正文展示，最终回复在结论旁引用最有用的预览。"
    "复用已确认的 Markdown，绝对路径写 ![效果](/路径/预览.png) 和 [播放录屏](/路径/演示.mp4)。\n</visual_delivery>"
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
    r"产出|导出|交付|成品|验收|已生成|已保存|已完成|已验证|rendered|exported|saved|generated", re.I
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
    r"|(?:禁止|不要|不用|请勿|无需)(?:截图|录屏|落盘|生成文件)|(?:只|仅|严格|格式).{0,16}json"
    r"|(?:行内|内联)(?:输出|展示|预览|显示|渲染|给出)"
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
                "只在交付复杂独立网页或用户要求实拍时考虑 capture_preview，静态页用 image，持续运动用 video。"
                "简单 UI 方案按 visualization 行内展示即可，不必截图或录屏。已有预览无需重复。"
            )
        if not _MEDIA.search(target):
            return ""
    else:
        body = result.get("content")
        content = body[:4096] if isinstance(body, str) else ""
        # 批量读源码也可能同时命中“已生成”和示例路径，不能因此要求发布。
        args = context.get("args") or {}
        if tool == "programmatic":
            reported = _MEDIA.search(content) and re.search(
                r"\b(?:show_artifacts|capture_preview|artifact|bash)\b", str(args.get("code", ""))
            ) and _OUTPUT.search(content)
        elif tool == "read" and str(context.get("file") or "").lower().endswith((".py", ".js", ".md", ".html")):
            return ""
        else:
            reported = _MEDIA.search(content) and (
                tool in ("capture_preview", "show_artifacts", "screenshot") or _OUTPUT.search(content)
            )
        if not reported:
            if tool not in ("bash", "programmatic"):
                return ""
            script = args.get("command" if tool == "bash" else "code")
            if not isinstance(script, str) or not _CAPTURE.search(script, 0, 32768):
                return ""
    if not _visual_preference() or not _first_notice(session, "ready"):
        return ""
    return (
        "若这是本轮交付的真实预览，确认可打开且适合分享后，在进展正文展示已有成果，最终回复引用有用的预览。"
        "简单 UI 行内示意、内部检查或示例路径无需附文件，不必为此补截图或录屏。"
        "用项目根目录补全绝对路径。图片独占一行写 ![效果说明](绝对路径)，视频写 [观看演示](绝对路径)。"
        "沿用已有引用，无需重复登记。用户指定格式优先，不引用未确认、无关或敏感文件。"
    )
