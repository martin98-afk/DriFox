# -*- coding: utf-8 -*-
"""inject_assistant.py — assistant_hub hooks（身份+记忆注入 + @提及）

BuildSystemPrompt 只提供静态说明。SessionStart 注入人工提示与记忆快照，
PreUserMessage 在处理 @ 提及后按本轮问题补充相关记录，Stop 保存会话归属。

实现说明：
- HookWorker 经 spec_from_file_location 独立加载本文件（无 package 上下文），
  禁止相对导入；assistant_manager 模块按路径加载并缓存 sys.modules。
"""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path
from typing import Any, Dict

from loguru import logger

_PLUGIN_ROOT = Path(__file__).resolve().parent.parent
_MANAGER_MODULE_NAME = "assistant_hub_manager"


def _ensure_manager_module():
    """按文件路径加载 assistant_manager.py（进程内单例语义一致）。

    mtime 自检：manager 模块名固定（ui+hooks 共享），不在主程序 UI 热重载
    清理前缀内；文件更新后此处重新 exec 替换，与 ui 侧同款自愈逻辑。
    """
    source = _PLUGIN_ROOT / "assistant_manager.py"
    try:
        mtime = source.stat().st_mtime
    except OSError:
        mtime = 0.0
    mod = sys.modules.get(_MANAGER_MODULE_NAME)
    if mod is not None and getattr(mod, "_source_mtime", -1.0) >= mtime:
        return mod
    spec = importlib.util.spec_from_file_location(
        _MANAGER_MODULE_NAME,
        str(source),
    )
    if spec is None or spec.loader is None:
        return None
    module = importlib.util.module_from_spec(spec)
    # 显式指定的助手目录也属于会话边界，热重载不能悄悄切回默认用户数据。
    previous = getattr(getattr(mod, "AssistantManager", None), "_instance", None)
    if previous is not None and getattr(previous, "_explicit_root", False):
        setattr(module, "_inherited_data_root", str(previous.root.resolve()))
    sys.modules[_MANAGER_MODULE_NAME] = module
    try:
        spec.loader.exec_module(module)
        setattr(module, "_source_mtime", mtime)
    except Exception as e:
        logger.error(f"[assistant_hub.hooks] 加载 assistant_manager 失败: {e}")
        return None
    return module


def _get_manager():
    module = _ensure_manager_module()
    if module is None:
        return None
    return module.AssistantManager.get_instance()


def _resolve_aid(mgr, context: Dict[str, Any]) -> str:
    """会话生效助手：会话级临时助手（@提及）优先，否则主助手；无则空串。"""
    sid = str((context or {}).get("session_id") or "")
    aid = mgr.get_session_override(sid) if sid else ""
    if not aid:
        aid = mgr.active_id()
    return aid if aid and mgr.has(aid) else ""


def hook(event: str, context: Dict[str, Any]) -> str:
    """BuildSystemPrompt hook：身份块 + 记忆说明书（进系统提示词）。

    **系统提示词会话内必须恒定**：这里只放身份/人格与静态纪律。
    记忆内容与分区清单/配额全部不进系统提示词——它们会变，一变就让服务端
    前缀 KV 缓存整段作废。记忆内容走 SessionStart（on_session_start）注入
    会话消息，分区清单走 memory_read(scope=sections) 按需拉取。
    会话级临时助手（@提及）优先于全局 active_id。
    """
    if (context or {}).get("current_role") != "primary":
        return ""
    try:
        mgr = _get_manager()
        if mgr is None:
            return ""
        aid = _resolve_aid(mgr, context or {})
        if not aid:
            return ""
        parts = [f"<assistant_identity>\n{mgr.identity_block(aid)}\n</assistant_identity>"]
        workdir = str((context or {}).get("project_root") or "")
        parts.append(mgr.memory_system_block(aid, workdir))
        block = "\n\n".join(p for p in parts if p)
        if not block:
            return ""
        return block
    except Exception as e:
        logger.warning(f"[assistant_hub.hooks] BuildSystemPrompt 处理失败: {e}")
        return ""


def on_session_start(event: str, context: Dict[str, Any]) -> str:
    """SessionStart hook：人工提示 + 记忆快照，注入会话消息列表（会话内一次性）。

    记忆内容走这里而不是 system prompt：system prompt 必须会话内恒定，
    否则每次记忆变化都要重建，服务端前缀缓存整段作废。
    快照只在 startup/clear/compact 时生成，会话中记忆怎么变都不影响已建好的前缀；
    会话内新写入的内容由 memory_write 的返回值回显。
    """
    try:
        mgr = _get_manager()
        if mgr is None:
            return ""
        aid = _resolve_aid(mgr, context or {})
        if not aid:
            return ""
        workdir = str((context or {}).get("project_root") or "")
        sid = str(context.get("session_id") or "")
        options = {"session_id": sid} if hasattr(mgr, "recall_memory") else {}
        parts = [mgr.pinned_block(aid), mgr.memory_snapshot_block(aid, workdir, **options)]
        return "\n\n".join(p for p in parts if p)
    except Exception as e:
        logger.warning(f"[assistant_hub.hooks] SessionStart 处理失败: {e}")
        return ""


# @提及助手检测：按助手名单在消息里定位「@名字」。
# 边界口径与输入框胶囊还原（bottom_input_area._find_assistant_mention_spans）
# 一致：前边界只挡 ASCII 字母数字与 @ _（邮箱/路径里的 @），中文紧邻放行；
# 后边界要求串尾/空白/占位符起始/常见中文标点。旧实现要求 @ 前必为串首或
# 空白，导致「你好@毒蛇妹」能插入胶囊却切不了助手。
_AT_AFTER_CHARS = '，。！？；：、)）】」》"\''
_AT_BEFORE_BLOCK = frozenset("@_")

def _mention_bounds_ok(message: str, start: int, end: int) -> bool:
    """@名字 前后边界是否符合胶囊还原口径。"""
    if start > 0:
        prev = message[start - 1]
        if prev.isascii() and (prev.isalnum() or prev in _AT_BEFORE_BLOCK):
            return False
    if end < len(message):
        nxt = message[end]
        if not (nxt.isspace() or nxt == "[" or nxt in _AT_AFTER_CHARS):
            return False
    return True

def _find_assistant_mention(mgr, message: str) -> str:
    """在消息中定位 @助手名，返回 aid；无匹配返回空串（长名优先，防前缀误匹配）。"""
    if not message or "@" not in message:
        return ""
    labels = []
    for a in mgr.list_assistants_sorted_by_stable():
        for label in (a.name, a.id):
            label = (label or "").strip()
            if label:
                labels.append((label, a.id))
    for label, aid in sorted(labels, key=lambda x: len(x[0]), reverse=True):
        for m in re.finditer("@" + re.escape(label), message):
            if _mention_bounds_ok(message, m.start(), m.end()):
                return aid
    return ""

def on_pre_user(event: str, context: Dict[str, Any]) -> str:
    """先处理 @ 切换，再由当前助手补充相关记忆。"""
    try:
        if (context or {}).get("current_role") != "primary":
            return ""
        message = str((context or {}).get("message") or "")
        sid = str((context or {}).get("session_id") or "")
        if not message or not sid:
            return ""
        mgr = _get_manager()
        if mgr is None:
            return ""
        mentioned = _find_assistant_mention(mgr, message)
        if mentioned:
            changed = mgr.set_session_override(sid, mentioned)
            mgr._invalidate_session_prompt(sid)
            if changed:
                logger.info(f"[assistant_hub] 会话 {sid[:8]} 临时切换助手: {mentioned}")
        aid = _resolve_aid(mgr, context)
        if aid and hasattr(mgr, "recall_memory"):
            return mgr.recall_memory(aid, str(context.get("project_root") or ""), message, session_id=sid)
    except Exception as e:
        logger.debug(f"[assistant_hub.hooks] 本轮记忆处理失败: {e}")
    return ""


def on_stop(event: str, context: Dict[str, Any]) -> str:
    """Stop hook：记录 sid→aid 归属映射（供记忆工具按会话解析助手归属）。

    归属：会话级临时助手优先（override），否则主助手。恒返回空串。
    """
    try:
        if (context or {}).get("current_role") != "primary":
            return ""
        mgr = _get_manager()
        if mgr is None:
            return ""
        sid = str((context or {}).get("session_id") or "")
        aid = _resolve_aid(mgr, context or {})
        if sid and aid:
            mgr.record_session_aid(sid, aid)
            if hasattr(mgr, "finish_memory_turn"):
                mgr.finish_memory_turn(
                    aid,
                    str(context.get("project_root") or ""),
                    sid,
                    str(context.get("last_assistant_message") or ""),
                    str(context.get("reason") or "completed"),
                )
    except Exception as e:
        logger.debug(f"[assistant_hub.hooks] Stop 归属记录失败: {e}")
    return ""
