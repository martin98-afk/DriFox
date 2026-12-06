# -*- coding: utf-8 -*-
"""assistant_hub UI 入口。

注册组件：

1. **full 容器浮动卡**（``register_floating_card``）
   - card_id = ``assistant_hub``
   - container = ``full``
   - widget_class = ``AssistantCardWidget``（左列表 + 右 Tab 编辑器）
   - metadata.primary_entry = {"kind": "titlebar", "label": "助手", "priority": 10}
     → 框架自动派生标题栏 tab（已可见忽略、否则唤出，一处注册多处分发）

2. **Gitee 同步内容注册**（``register_sync_content_provider``）
   - provider_id = ``assistant_hub``
   - 同步整个 <app_data>/assistant_hub/ 目录（助手信息 + 记忆），跨设备同步。

热重载兼容：清理 ``ui_plugin_assistant_hub.*`` 旧子模块。
"""

from __future__ import annotations

import base64
import importlib.util
import mimetypes
import sys
import zlib
from html import escape
from pathlib import Path
from typing import Dict, List, Optional

from loguru import logger

CARD_ID = "assistant_hub"

# ── 共享 manager 模块 ──────────────────────────────────────────
# ui 子模块与 hooks/inject_assistant.py 都通过 importlib 按文件路径加载
# assistant_manager.py（模块名固定 assistant_hub_manager 缓存到 sys.modules）。
# 保证两处拿到同一个 AssistantManager 类 → 单例一致，不会出现 UI 建助手、
# hook 读不到的双实例问题。
_SHARED_MANAGER_MODULE = "assistant_hub_manager"


def _ensure_shared_manager_module() -> None:
    root = Path(__file__).resolve().parent.parent
    source = root / "assistant_manager.py"
    try:
        mtime = source.stat().st_mtime
    except OSError:
        mtime = 0.0
    mod = sys.modules.get(_SHARED_MANAGER_MODULE)
    if mod is not None and getattr(mod, "_source_mtime", -1.0) >= mtime:
        return
    spec = importlib.util.spec_from_file_location(
        _SHARED_MANAGER_MODULE,
        str(source),
    )
    if spec is None or spec.loader is None:
        logger.error("[assistant_hub] 无法创建 shared manager spec")
        return
    module = importlib.util.module_from_spec(spec)
    sys.modules[_SHARED_MANAGER_MODULE] = module
    try:
        spec.loader.exec_module(module)
        # 热重载指纹：assistant_hub_manager 是固定全局模块名（ui+hooks 共享单例），
        # 不在主程序 UI 重载的 ui_plugin_* 清理前缀内 → 靠 mtime 自检自愈：
        # 文件更新后下次进入本函数即重新 exec 替换，UI/hook 谁先发现谁刷新。
        module._source_mtime = mtime
        logger.debug("[assistant_hub] shared assistant_hub_manager 已加载")
    except Exception as e:
        logger.error(f"[assistant_hub] shared manager 加载失败: {e}")


_ensure_shared_manager_module()


def _plugin_icons_dir() -> str:
    here = Path(__file__).resolve().parent
    return str(here.parent / "icons")


# ── @ 卡片智能体区（mention provider）────────────────────────

_MENTION_PROVIDER_ID = "assistant_hub"


def _mention_list_func() -> List[dict]:
    """@ 卡片顶部智能体条目（内存读取，无 I/O）"""
    try:
        from assistant_hub_manager import AssistantManager

        mgr = AssistantManager.get_instance()
        active = mgr.active_id()
        items = []
        for a in mgr.list_assistants_sorted_by_stable():
            avatar = mgr.assistant_avatar_path(a.id)
            items.append(
                {
                    "key": a.id,
                    "name": a.name or a.id,
                    "description": (a.public_description or "").strip()[:40],
                    "icon_path": str(avatar) if avatar else "",
                    "color": a.color,
                    "active": a.id == active,
                }
            )
        return items
    except Exception as e:
        logger.debug(f"[assistant_hub] mention 条目拉取失败: {e}")
        return []


def _on_mention_selected(entry: dict, ctx: dict) -> None:
    """@ 卡片选中助手 → 会话级临时切换（立即刷新该会话 system prompt）"""
    aid = str(entry.get("key", ""))
    sid = str(ctx.get("session_id", ""))
    if not aid or not sid:
        return
    try:
        from assistant_hub_manager import AssistantManager

        mgr = AssistantManager.get_instance()
        changed = mgr.set_session_override(sid, aid)
        # 选中即失效缓存：即使 override 数值未变，缓存也可能被上下文统计等
        # 旁路重建为主助手身份（本轮发送将复用旧 prompt）。
        mgr._invalidate_session_prompt(sid)
        if changed:
            a = mgr.get(aid)
            logger.info(f"[assistant_hub] 会话 {sid[:8]} 临时切换助手: {a.name if a else aid}")
    except Exception as e:
        logger.warning(f"[assistant_hub] 会话临时切换助手失败: {e}")


def _register_mention_provider(registry) -> None:
    try:
        registry.register_mention_provider(
            plugin_name="assistant_hub",
            provider_id=_MENTION_PROVIDER_ID,
            list_func=_mention_list_func,
            on_selected=_on_mention_selected,
        )
        logger.debug("[assistant_hub] 已注册 @ 卡片 mention provider")
    except Exception as e:
        logger.warning(f"[assistant_hub] 注册 mention provider 失败: {e}")


# ── 消息身份覆盖（助手 / 用户两条通道）────────────────────────────

_IDENTITY_PROVIDER_ID = "assistant_hub"


def _resolve_active_aid(ctx: dict) -> str:
    """当前上下文生效的助手 id：会话级临时助手（@提及）优先 → 全局主助手。"""
    from assistant_hub_manager import AssistantManager

    mgr = AssistantManager.get_instance()
    sid = str((ctx or {}).get("session_id") or "")
    aid = mgr.get_session_override(sid) if sid else ""
    if not aid:
        aid = mgr.active_id()
    return aid if aid and mgr.has(aid) else ""


def _identity_name(ctx: dict) -> str:
    """身份显示名：助手消息取助手名；用户消息取「助手对用户的称呼」→ 系统用户名。"""
    try:
        from assistant_hub_manager import AssistantManager

        mgr = AssistantManager.get_instance()
        if str((ctx or {}).get("role") or "") == "user":
            aid = _resolve_active_aid(ctx)
            a = mgr.get(aid) if aid else None
            addressing = (getattr(a, "user_addressing", "") or "").strip() if a else ""
            if addressing:
                return addressing
            from persona import resolve_user_name

            return resolve_user_name()
        aid = _resolve_active_aid(ctx)
        a = mgr.get(aid) if aid else None
        return (getattr(a, "name", "") or "").strip()
    except Exception as e:
        logger.debug(f"[assistant_hub] identity name 解析失败: {e}")
        return ""


def _identity_avatar(ctx: dict) -> str:
    """身份头像引用：助手消息取助手头像；用户消息取该助手配置的用户头像。"""
    try:
        from assistant_hub_manager import AssistantManager

        mgr = AssistantManager.get_instance()
        aid = _resolve_active_aid(ctx)
        if not aid:
            return ""
        if str((ctx or {}).get("role") or "") == "user":
            # 显示链：自设头像 → gitee 账户头像回落（只读本地缓存，不触发网络）
            user_avatar = mgr.display_user_avatar_path(aid)
            return str(user_avatar) if user_avatar else ""
        path = mgr.assistant_avatar_path(aid)
        return str(path) if path else ""
    except Exception as e:
        logger.debug(f"[assistant_hub] identity avatar 解析失败: {e}")
        return ""


def _register_identity_providers(registry) -> None:
    try:
        registry.register_identity_name_provider(
            plugin_name="assistant_hub",
            provider_id=_IDENTITY_PROVIDER_ID,
            resolve_func=_identity_name,
            priority=100,
        )
        registry.register_identity_avatar_provider(
            plugin_name="assistant_hub",
            provider_id=_IDENTITY_PROVIDER_ID,
            resolve_func=_identity_avatar,
            priority=100,
        )
        logger.debug("[assistant_hub] 已注册消息身份 provider")
    except Exception as e:
        logger.warning(f"[assistant_hub] 注册消息身份 provider 失败: {e}")


# ── 欢迎卡片「助手」tab ──────────────────────────────────────────

_WELCOME_TAB_MODE = "assistants"


def _welcome_panel_module():
    """懒加载 welcome_panel（失败返回 None，欢迎卡片降级为空）。"""
    try:
        from . import welcome_panel

        return welcome_panel
    except Exception as e:
        logger.warning(f"[assistant_hub] 欢迎卡片面板模块加载失败: {e}")
        return None


def _render_assistants_welcome(ctx: Optional[dict] = None) -> str:
    """欢迎卡片「助手」tab：上记忆/经验预览，下助手条（实现见 welcome_panel）。"""
    mod = _welcome_panel_module()
    if mod is None:
        return ""
    try:
        return mod.render_welcome_panel(ctx)
    except Exception as e:
        logger.warning(f"[assistant_hub] 欢迎卡片渲染失败: {e}")
        return ""


def _notify_welcome_refresh() -> None:
    """让欢迎卡片重渲染当前 mode（选中态/开关变更后回显）。

    延迟到下一轮事件循环：点击回调处在 WebEngine 的 context-tag 分发栈里，
    栈内直接 innerHTML 替换欢迎卡片会重入同一张 WebEngine 视图。
    """

    def _emit() -> None:
        try:
            from app.plugins.sdk import EV_WELCOME_TAB_REFRESHED, UIEventBus

            UIEventBus.get_instance().publish(EV_WELCOME_TAB_REFRESHED, mode_key=_WELCOME_TAB_MODE)
        except Exception as e:
            logger.debug(f"[assistant_hub] 欢迎卡片刷新事件发送失败: {e}")

    try:
        from PySide6.QtCore import QTimer

        QTimer.singleShot(0, _emit)
    except Exception:
        _emit()


def _split_content(content: str) -> tuple:
    """「aid|kind」→ (aid, kind)；无分隔符时 kind 为空串。"""
    raw = (content or "").strip()
    if "|" in raw:
        aid, _, kind = raw.rpartition("|")
        return aid.strip(), kind.strip()
    return raw, ""


def _with_manager():
    from assistant_hub_manager import AssistantManager

    return AssistantManager.get_instance()


def _on_welcome_select(content: str, ctx: dict) -> None:
    """单击助手卡：记住选中并重渲卡片（只切配置，不填输入框）。"""
    mod = _welcome_panel_module()
    aid, _ = _split_content(content)
    if mod is None or not aid:
        return
    try:
        mgr = _with_manager()
        if not mgr.has(aid):
            return
        mod.remember_selection(str((ctx or {}).get("window_id") or ""), aid)
        _notify_welcome_refresh()
    except Exception as e:
        logger.warning(f"[assistant_hub] 欢迎卡片切换助手失败: {e}")


_NEW_ASSISTANT_PROMPT = (
    "/assistant-creator{root_arg}\n"
    "帮我新建一个助手。先问我 2~3 个问题把需求问清楚，再按技能流程落盘，不要自行假设。"
    "创建完告诉我 id，并说明是否建议设为主助手。"
)


def _on_welcome_new(content: str, ctx: dict) -> None:
    """新建助手：把 /assistant-creator 技能提示词填进输入框（不自动发送）。"""
    mw = (ctx or {}).get("main_widget")
    if mw is None or not hasattr(mw, "input_area"):
        return
    try:
        # 落盘目录随提示词传给技能：打包版 bash 里的 python 可能 import 不到 app，
        # 技能自己算路径会算错；这里拿到的 root 恒为绝对路径。
        try:
            root_arg = f" 落盘目录：{_with_manager().root}"
        except Exception:
            root_arg = ""
        mw.input_area.setPlainText(_NEW_ASSISTANT_PROMPT.format(root_arg=root_arg))
        try:
            mw.input_area.setFocus()
        except Exception:
            pass
    except Exception as e:
        logger.warning(f"[assistant_hub] 欢迎卡片填入新建助手提示词失败: {e}")


def _on_welcome_tab(content: str, ctx: dict) -> None:
    """记忆分段切换：只记状态供重渲复用（radio 的即时切换由 CSS 完成）。"""
    mod = _welcome_panel_module()
    if mod is None:
        return
    mod.remember_tab(str((ctx or {}).get("window_id") or ""), (content or "").strip())


def _on_welcome_toggle(content: str, ctx: dict) -> None:
    """开关记忆/经验：只改注入开关，预览照常（改完重渲回显状态）。"""
    aid, kind = _split_content(content)
    if not aid or kind not in ("memory", "experience"):
        return
    try:
        mgr = _with_manager()
        a = mgr.get(aid)
        if a is None:
            return
        if kind == "memory":
            a.memory_enabled = not bool(a.memory_enabled)
        else:
            a.experience_enabled = not bool(a.experience_enabled)
        mgr.update(a)
        # 重渲后的新 DOM 没有旧状态可过渡，transition 不播；标记一次让
        # 下次渲染给该开关打 .anim 补出滑动过程。
        mod = _welcome_panel_module()
        if mod is not None:
            mod.mark_toggle(str((ctx or {}).get("window_id") or ""), aid, kind)
        _notify_welcome_refresh()
    except Exception as e:
        logger.warning(f"[assistant_hub] 欢迎卡片切换 {kind} 开关失败: {e}")


def _on_welcome_organize(content: str, ctx: dict) -> None:
    """整理记忆/经验：把提示词写进输入框（不自动发送）。"""
    _aid, kind = _split_content(content)
    mw = (ctx or {}).get("main_widget")
    if mw is None or not hasattr(mw, "input_area"):
        return
    try:
        from .assistant_card import AssistantCardWidget

        prompt = AssistantCardWidget._ORGANIZE_PROMPT if kind == "memory" else AssistantCardWidget._CONSOLIDATE_PROMPT
        mw.input_area.setPlainText(prompt)
        try:
            mw.input_area.setFocus()
        except Exception:
            pass
    except Exception as e:
        logger.warning(f"[assistant_hub] 欢迎卡片填入整理提示词失败: {e}")


def _on_welcome_open(content: str, ctx: dict) -> None:
    """唤出助手中心并定位到该助手的编辑页。

    走 ``reveal_floating_card``（单向唤出）：原先用 ``w.isVisible()`` 判可见再
    toggle，widget 可见性与 CardManager 记账不一致时会判成不可见、toggle 反而
    把卡片关掉，用户视角就是「点了没反应」。

    卡片内部有「助手 / 子代理」两个页签，上次停在子代理时直接 _reload_all 会
    把编辑区绑在看不见的那一页上——同样表现为点了没反应，所以显式切回助手页。
    """
    aid, _kind = _split_content(content)
    mw = (ctx or {}).get("main_widget")
    logger.debug(f"[assistant_hub] 编辑助手点击：aid={aid!r} registry={_ui_registry is not None}")
    try:
        if _ui_registry is None:
            logger.warning("[assistant_hub] 编辑助手点击时 _ui_registry 为空（插件未注册 UI？）")
            return
        _ui_registry.reveal_floating_card(CARD_ID, main_widget=mw)
        w = _ui_registry.get_floating_card_widget(CARD_ID, main_widget=mw)
        logger.debug(f"[assistant_hub] 编辑助手唤出后 widget={w!r} visible={getattr(w, 'isVisible', lambda: None)() if w is not None else None}")
        if w is None or not aid:
            logger.warning(f"[assistant_hub] 编辑助手定位中止：widget={w is not None} aid={aid!r}")
            return
        try:
            w._switch_page("assistant")
        except Exception:
            pass
        try:
            w._reload_all(select_aid=aid)
        except Exception:
            pass
    except Exception as e:
        logger.warning(f"[assistant_hub] 打开助手中心失败: {e}")

def _on_welcome_primary(content: str, ctx: dict) -> None:
    """欢迎卡片上直接设主助手：改完重渲（主助手徽章 + 星标跟着变）。"""
    aid = (content or "").strip()
    if not aid:
        return
    try:
        mgr = _with_manager()
        if not mgr.has(aid):
            return
        mgr.set_primary(aid)
        _notify_welcome_refresh()
    except Exception as e:
        logger.warning(f"[assistant_hub] 欢迎卡片设主助手失败: {e}")


def _on_welcome_insert_action(content: str, ctx: dict) -> None:
    """欢迎卡片点击助手 → 输入区填助手胶囊（只填文本，不切换）"""
    name = (content or "").strip()
    if not name:
        return
    mw = ctx.get("main_widget")
    if mw is None or not hasattr(mw, "input_area"):
        return
    try:
        from assistant_hub_manager import AssistantManager

        color = ""
        for a in AssistantManager.get_instance().list_assistants_sorted_by_stable():
            if (a.name or a.id) == name:
                color = a.color
                break
        mw.input_area.insert_assistant_mention(name, color)
    except Exception as e:
        logger.warning(f"[assistant_hub] 欢迎卡片填入 @助手名 失败: {e}")


def _register_welcome_tab(reg) -> None:
    """注册「助手」tab 与全部点击动作（选中 / 开关 / 整理 / 打开 / 填胶囊）。"""
    mod = _welcome_panel_module()
    if mod is None:
        logger.warning("[assistant_hub] 欢迎卡片面板模块不可用，跳过 tab 注册")
        return
    try:
        reg.register_welcome_tab(
            plugin_name="assistant_hub",
            mode_key=_WELCOME_TAB_MODE,
            label="🤖 助手",
            render_func=_render_assistants_welcome,
            priority=10,
        )
        actions = (
            (mod.ACTION_INSERT, _on_welcome_insert_action),
            (mod.ACTION_SELECT, _on_welcome_select),
            (mod.ACTION_TOGGLE, _on_welcome_toggle),
            (mod.ACTION_TAB, _on_welcome_tab),
            (mod.ACTION_NEW, _on_welcome_new),
            (mod.ACTION_ORGANIZE, _on_welcome_organize),
            (mod.ACTION_OPEN, _on_welcome_open),
            (mod.ACTION_PRIMARY, _on_welcome_primary),
        )
        for action, handler in actions:
            reg.register_welcome_action(
                plugin_name="assistant_hub",
                action=action,
                handler=handler,
            )
        logger.debug(
            "[assistant_hub] 已注册欢迎卡片「助手」tab + 动作: "
            + ", ".join(a for a, _ in actions)
        )
    except Exception as e:
        logger.warning(f"[assistant_hub] 注册欢迎卡片 tab 失败: {e}")


def _register_sync_provider() -> None:
    """注册 Gitee 同步内容：助手信息 + 记忆跨设备同步。

    经能力池 ``sync.register`` 能力注册（按 manifest 声明授权裁剪），
    不再直接 import app.core.sync.config_sync：
    - 本地目录 = AssistantManager.root（<app_data>/assistant_hub）
    - 远端路径 = drifox/ext/assistant_hub.zip
    - 绑定 Gitee 后自动上传/下载；目录变更 watch 到自动上传。
    """
    try:
        from app.plugins.sdk import caps_for

        from assistant_hub_manager import AssistantManager

        mgr = AssistantManager.get_instance()
        register = caps_for("sync.register", surface="ui")
        if register is None:
            logger.warning("[assistant_hub] sync.register 能力不可用（未声明或未注册），跳过云同步注册")
            return
        ok = register(
            provider_id="assistant_hub",
            label="助手信息与记忆",
            local_dir=str(mgr.root),
            remote_path="drifox/ext/assistant_hub.zip",
            enabled=True,
        )
        if ok:
            logger.info(f"[assistant_hub] 已注册 Gitee 同步内容: {mgr.root}")
        else:
            logger.warning("[assistant_hub] 注册 Gitee 同步内容失败（能力调用返回 False）")
    except Exception as e:
        logger.warning(f"[assistant_hub] 注册 Gitee 同步内容失败: {e}")


def _promote_build_system_prompt_hook(_attempt: int = 0) -> None:
    """确保 assistant_hub 的 BuildSystemPrompt hook 先于系统 inject_agent_identity 执行。

    系统插件（plugins/system/hooks/hooks.json）里的 builtin_inject_agent_identity
    会读取 context["agent_identity_content"]。assistant_hub 的 hook 需要**先**改
    context 才能实现"替换注入"（否则系统 hook 先输出原智能体提示词，我们的
    修改只变成追加）。注册顺序 = 执行顺序，把我们的 rule 提前到列表头部。

    HookManager 无单例入口（实例状态全部指向类属性 _shared_hooks，实例 _hooks
    即同一对象）。插件扫描时系统插件先注册 → 本插件 rule 天然在列表尾部，
    提升必要。时机：UI 注册早于 backend 初始化的 AgentManager hooks 加载
    （首窗口必然扑空），热重载时 hooks 也可能尚未重注册 → 找不到 rule 时延迟重试。
    """
    from PySide6.QtCore import QTimer

    try:
        from app.core.hooks.hook_manager import HookManager

        rules = HookManager._shared_hooks.get("BuildSystemPrompt") or []
        target = next((r for r in rules if getattr(r, "skill_name", "") == "assistant_hub"), None)
        if target is None:
            # hooks 尚未注册（首窗口：UI 注册先于 backend 初始化），延迟重试
            if _attempt < 20:
                QTimer.singleShot(500, lambda: _promote_build_system_prompt_hook(_attempt + 1))
            else:
                logger.warning(f"[assistant_hub] BuildSystemPrompt hook 未注册，放弃顺序提升（已重试 {_attempt} 次）")
            return
        i = rules.index(target)
        if i > 0:
            rules.insert(0, rules.pop(i))
            logger.info("[assistant_hub] BuildSystemPrompt hook 已提升到最前（先于系统身份注入）")
        else:
            logger.debug("[assistant_hub] BuildSystemPrompt hook 已在最前，无需提升")
    except Exception as e:
        logger.warning(f"[assistant_hub] 提升 hook 顺序失败: {e}")


def _kv_sections(content: str) -> List[tuple]:
    """解析标签块「键：值」行 → [(key, value)]；无键行 key 为空串。

    mood（感受/联想/反思/意志）与 plan（目标/路径/风险/取舍）同构。
    """
    sections: List[tuple] = []
    for raw in content.strip().splitlines():
        line = raw.strip()
        if not line:
            continue
        if "：" in line:
            key, _, val = line.partition("：")
            sections.append((key.strip(), val.strip()))
        elif ":" in line:
            key, _, val = line.partition(":")
            sections.append((key.strip(), val.strip()))
        else:
            sections.append(("", line))
    return sections


# 人格标签卡皮肤：title（标签名）/ subtitle（副题）/ icon（HTML entity）/ accent（点缀色，
# 固定色明暗主题均可读；文字主色继承消息卡片主题色）
_TAG_SKINS = {
    "mood": {"title": "MOOD", "subtitle": "内心独白", "icon": "&#9829;", "accent": "#c9767e"},
    "plan": {"title": "PLAN", "subtitle": "行动推演", "icon": "&#9678;", "accent": "#6c8ebf"},
    "snap": {"title": "SNAP", "subtitle": "毒舌快攻", "icon": "&#9889;", "accent": "#db2777"},
}
# 匿名 tag 兜底皮肤：按 tag 名 CRC32 从调色板 + 图标池取色，同 tag 恒定、
# 异 tag 基本不同色（固定色明暗主题均可读；具名皮肤优先于此表）
_TAG_PALETTE = [
    "#7a9e7e",  # 鼠尾草绿
    "#b08d57",  # 琥珀驼金
    "#8f7ab8",  # 紫藤
    "#5fa5a0",  # 青
    "#c98a4b",  # 暖橙
    "#b56576",  # 玫瑰木
    "#8ea04e",  # 橄榄
    "#4e9db5",  # 湖蓝
    "#a8766b",  # 陶土
    "#7e8aa8",  # 灰蓝紫
]
_TAG_ICONS = [
    "&#9824;",  # ♠
    "&#9827;",  # ♣
    "&#9830;",  # ♦
    "&#9790;",  # ☾
    "&#10022;",  # ✦
    "&#10048;",  # ❀
    "&#10010;",  # ✚
    "&#10047;",  # ✿
]

# 副标题兜底灰（不透明度写法 QTextDocument 不支持，用固定灰）
_MUTED = "#9aa0a8"

# 空值判定集合：值命中此集合的键不单独占行，合并为末尾一行小灰字
_EMPTY_VALUES = {"", "无", "（无）", "(无)"}


def _tag_skin(tag: str) -> dict:
    skin = dict(_TAG_SKINS.get(tag) or {})
    if not skin:
        h = zlib.crc32(tag.encode("utf-8"))
        skin = {
            "title": "",
            "subtitle": "",
            "icon": _TAG_ICONS[(h >> 8) % len(_TAG_ICONS)],
            "accent": _TAG_PALETTE[h % len(_TAG_PALETTE)],
        }
    if not skin["title"]:
        skin["title"] = tag.upper()
    return skin


def _render_kv_tag_card(content: str, ctx: dict, skin: dict) -> str:
    """人格标签块通用键值卡渲染核心。

    纯函数：可在后台渲染线程调用，禁止触碰 Qt widget。结构为单格
    <table class="layout-table">（主程序全局表格样式与滚动包裹均排除
    layout-table，避免命中斑马纹/边框/圆角外框），td 内 <br> 分行，
    双端兼容 QLabel 富文本（QTextDocument）与 QWebEngineView。

    空值键（值为空/无）不单独占行，收集后合并为末尾一行小灰字
    「风险 / 取舍：无」，压掉零信息行的高度噪音。

    ctx: {tag, completed, compact}；流式未闭合（completed=False）渲染
    单行占位，避免逐 chunk 闪大卡。
    """
    import html as _html

    from app.plugins.sdk import scale_font_size

    accent = skin["accent"]
    title_esc = _html.escape(skin["title"])
    subtitle_esc = _html.escape(skin["subtitle"])
    # 字号跟随系统 UI 字号缩放：正文较消息卡正文（14）稍小一档
    body_sz = scale_font_size(13)
    key_sz = scale_font_size(12)
    title_sz = scale_font_size(12)
    sub_sz = scale_font_size(11)
    if not bool(ctx.get("completed", True)):
        verb = "推演中" if subtitle_esc == "行动推演" else "解析中"
        return (
            '<table class="layout-table" border="0" cellspacing="0" cellpadding="0" width="100%" '
            'style="margin:6px 0; border:none; background:transparent;">'
            '<tr><td style="border:none; border-left:2px solid '
            f'{accent}; padding:3px 0 3px 12px; line-height:1.6;">'
            f'<span style="color:{accent}; font-size:{title_sz}px; font-weight:bold;">{skin["icon"]} {title_esc}</span>'
            f'<span style="color:{_MUTED}; font-size:{sub_sz}px;"> &#183; {verb}&#8230;</span>'
            "</td></tr></table>"
        )

    # 标题 + 副题同一行（不换行），键值行以 <br> 分隔
    header = (
        f'<span style="color:{accent}; font-size:{title_sz}px; font-weight:bold;">{skin["icon"]} {title_esc}</span>'
    )
    if subtitle_esc:
        header += f'<span style="color:{_MUTED}; font-size:{sub_sz}px;"> &#183; {subtitle_esc}</span>'
    body: List[str] = []
    empty_keys: List[str] = []
    for key, val in _kv_sections(content):
        if key and val in _EMPTY_VALUES:
            empty_keys.append(key)
            continue
        key_esc = _html.escape(key)
        val_esc = _html.escape(val)
        if key:
            body.append(
                f'<span style="color:{accent}; font-size:{key_sz}px;">{key_esc}</span>'
                f'<span style="font-size:{body_sz}px;">&nbsp;&nbsp;{val_esc}</span>'
            )
        else:
            body.append(f'<span style="font-size:{body_sz}px;">{val_esc}</span>')
    if empty_keys:
        merged_esc = _html.escape(" / ".join(empty_keys))
        body.append(f'<span style="color:{_MUTED}; font-size:{sub_sz}px;">{merged_esc}：无</span>')
    inner = "<br>".join([header] + body)
    return (
        '<table class="layout-table" border="0" cellspacing="0" cellpadding="0" width="100%" '
        'style="margin:6px 0; border:none; background:transparent;">'
        '<tr><td style="border:none; border-left:2px solid '
        f'{accent}; padding:3px 0 3px 12px; line-height:1.6;">{inner}</td></tr></table>'
    )


def _make_tag_renderer(tag: str):
    """为指定 tag 生成渲染闭包（persona tag → 皮肤映射）。"""
    skin = _tag_skin(tag)

    def _render(content: str, ctx: dict) -> str:
        return _render_kv_tag_card(content, ctx, skin)

    return _render


def _persona_block_tags() -> List[str]:
    """收集全部人格 frontmatter 声明的块标签（去重小写排序）。

    读 PersonaRegistry 失败时回退内置 mood/plan（v2 人格的两个预置 tag）。
    """
    try:
        from assistant_hub_manager import AssistantManager

        reg = AssistantManager.get_instance().persona_registry()
        tags = sorted({p.tag.strip().lower() for p in reg.list_all() if p.tag and p.tag.strip()})
        if tags:
            return tags
    except Exception as e:
        logger.debug(f"[assistant_hub] 读取 persona tag 失败，回退内置列表: {e}")
    return ["mood", "plan"]


def refresh_persona_tag_renderers() -> None:
    """把当前全部人格 tag 幂等注册为块渲染器（含运行期新增人格的新 tag）。

    persona-creator 写盘新人格 → UI reload registry 后调用本函数，
    新 tag（如 SNAP）即刻获得渲染卡，无需重启。
    """
    try:
        reg = _ui_registry
        registered = set(reg.get_registered_tag_names())
        for tag in _persona_block_tags():
            if tag in registered:
                continue
            reg.register_tag_renderer(
                plugin_name="assistant_hub",
                tag_name=tag,
                render_func=_make_tag_renderer(tag),
                priority=10,
            )
            logger.info(f"[assistant_hub] 已补注册人格块渲染器: {tag}")
    except Exception as e:
        logger.warning(f"[assistant_hub] 补注册 tag renderer 失败: {e}")


_ui_registry = None


def _hide_assistant_card():
    if _ui_registry is not None:
        _ui_registry.hide_floating_card_globally(CARD_ID)


def register_ui(registry) -> None:
    """注册 assistant_hub 的 UI 组件。"""
    global _ui_registry
    _ui_registry = registry
    store, _ = sys.modules[_SHARED_MANAGER_MODULE].AssistantManager.get_instance().subagent_store()
    for profile in store.list():
        store.publish(profile)
    # 热重载兼容
    prefix = "ui_plugin_assistant_hub."
    stale = [k for k in sys.modules if k.startswith(prefix)]
    for k in stale:
        del sys.modules[k]

    # 延迟 import — 卡片依赖 qfluentwidgets / PySide6
    from .assistant_card import AssistantCardWidget

    icons_dir = _plugin_icons_dir()
    icon_dark = str(Path(icons_dir) / "icon.svg")
    icon_light = str(Path(icons_dir) / "icon_light.svg")

    # ── full 容器浮动卡 ──
    registry.register_floating_card(
        plugin_name="assistant_hub",
        card_id=CARD_ID,
        widget_class=AssistantCardWidget,
        container="full",
        title="助手中心",
        default_visible=False,
        metadata={
            "icon_dark": icon_dark,
            "icon_light": icon_light,
            "full_card": True,
            "hide_sidebar": True,
            # 主入口声明：框架自动派生「助手」标题栏 tab（已可见忽略、否则唤出），
            # 无需手写 on_click 绑定样板（旧版手写实现已由框架单点承载）
            "primary_entry": {"kind": "titlebar", "label": "助手", "priority": 10},
        },
    )

    # 子代理管理不再是独立页：作为「助手 / 子代理」页签内嵌在助手中心卡片里
    # （AssistantCardWidget 内部切换），避免额外占一个标题栏 tab。

    # ── 人格块标签卡（mood/plan/snap 等，按 persona frontmatter tag 动态注册）──
    refresh_persona_tag_renderers()

    # ── Gitee 同步内容：助手信息 + 记忆 ──
    _register_sync_provider()

    # ── gitee 头像预热：后台拉缓存（默认用户头像回落用，经 net.avatar 能力）──
    def _preheat_gitee_avatar() -> None:
        try:
            from app.plugins.sdk import caps_for

            avatar = caps_for("net.avatar", surface="ui")
            if avatar and callable(avatar.get("fetch")):
                avatar["fetch"]()
        except Exception as e:
            logger.debug(f"[assistant_hub] gitee 头像预热失败: {e}")

    import threading as _threading

    _threading.Thread(target=_preheat_gitee_avatar, daemon=True, name="ah-gitee-avatar-preheat").start()

    # ── @ 卡片智能体区（mention provider，选中后会话级临时切换）──
    _register_mention_provider(registry)

    # ── 消息身份覆盖（助手名/头像 + 用户侧称呼）──
    _register_identity_providers(registry)

    # ── 欢迎卡片「助手」tab + 点击填 @助手名 ──
    _register_welcome_tab(registry)

    logger.info(
        f"[assistant_hub] UI 组件已注册：floating_card(assistant_hub/full"
        f"+primary_entry=titlebar) + tag_renderer({_persona_block_tags()}) + gitee sync"
        f" + mention_provider + identity_provider + welcome_tab(助手)"
    )
