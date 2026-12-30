# -*- coding: utf-8 -*-
"""回归测试：/team --load 不得冒出"幽灵窗口"（独立 ToolPopupDialog）。

核心断言：
1. 团队成员使用后台会话，新建和分支走唯一对话视图。
2. 个人信息卡片与 LLM 设置卡片中用于切换至多窗口模式的开关回调已被移除，
   从源头消除状态不一致。
"""

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent


def _method_body(src: str, method_name: str) -> str:
    """按缩进提取方法体（不解析整个模块，规避无关语法错误）。"""
    lines = src.splitlines()
    start = None
    indent = None
    for i, line in enumerate(lines):
        m = re.match(rf"^(\s*)def {method_name}\(", line)
        if m:
            start = i
            indent = len(m.group(1))
            break
    if start is None:
        raise AssertionError(f"未找到方法 {method_name}")

    body = []
    for j in range(start, len(lines)):
        if j == start:
            body.append(lines[j])
            continue
        cur = lines[j]
        if cur.strip() == "":
            body.append(cur)
            continue
        cur_indent = len(cur) - len(cur.lstrip())
        if cur_indent <= indent and re.match(r"^\s*(def |class )", cur):
            break
        body.append(cur)
    return "\n".join(body)


def test_team_members_use_detached_sessions():
    src = (REPO_ROOT / "plugins" / "qt_frontend" / "main_widget.py").read_text(encoding="utf-8")
    body = _method_body(src, "_create_team_member_session")
    assert "create_team_member(" in body and "create_detached_session(" not in body
    backend = REPO_ROOT / "plugins" / "session_backend" / "core" / "conversation" / "team_member.py"
    assert "backend.create_detached_session(" in _method_body(backend.read_text(encoding="utf-8"), "create_team_member")
    assert "OpenAIChatToolWindow(" not in body and "ToolPopupDialog(" not in body
    assert "def _create_fresh_window(" not in src


def test_duplicate_window_routes_to_tab_manager():
    """_duplicate_window 同样必须加入 TabManagerWindow。"""
    src = (REPO_ROOT / "plugins" / "qt_frontend" / "main_widget.py").read_text(encoding="utf-8")
    body = _method_body(src, "_duplicate_window")
    assert "ToolPopupDialog(" not in body, (
        "幽灵窗口源未消除：_duplicate_window 仍会创建独立 ToolPopupDialog"
    )
    assert "TabManagerWindow" in body
    assert "spawn_tab" in body


def test_personal_account_row_tab_toggle_removed():
    """个人信息卡片中切换多窗口模式的回调应已移除（多窗口模式已下线）。"""
    src = (REPO_ROOT / "plugins" / "qt_frontend" / "widgets" / "cards" / "settings" / "personal_account_row.py").read_text(
        encoding="utf-8"
    )
    assert "def _on_tab_toggled" not in src, "个人信息卡片仍存在 _on_tab_toggled，多窗口切换未被下线"
    assert "def _do_tab_toggle" not in src, "个人信息卡片仍存在 _do_tab_toggle，多窗口切换未被下线"


def test_llm_settings_card_tab_toggle_removed():
    """LLM 设置卡片中切换多窗口模式的回调应已移除。"""
    src = (
        REPO_ROOT / "plugins" / "qt_frontend" / "widgets" / "cards" / "settings" / "llm_settings_card.py"
    ).read_text(encoding="utf-8")
    assert "def _on_tab_manager_toggled" not in src, (
        "LLM 设置卡片仍存在 _on_tab_manager_toggled，多窗口切换未被下线"
    )
