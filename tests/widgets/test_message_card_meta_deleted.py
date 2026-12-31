# -*- coding: utf-8 -*-
"""回归测试：MessageCard 元信息访问在 label 被 C++ 销毁后不抛异常。

根因
----
用户选择模型时触发未处理异常：
    message_card.py set_meta_info → self._footer_tokens_label.setText(text)
    RuntimeError: wrapped C/C++ object of type QLabel has been deleted

链路：send 失败回滚分支 `assistant_card.deleteLater()` 后未清
`_current_assistant_card`；deleteLater 是延迟删除（下一轮事件循环 C++ 对象
才销毁），期间 `_refresh_context_usage_indicator` 等仍取到该卡片并调用
`set_meta_info` → 访问已删除 QLabel → RuntimeError。

修复分三层：
  A. `main_widget` send 失败回滚补 `_current_assistant_card = None`（根因）
  B. `main_widget._refresh_context_usage_indicator` 加 `_is_sip_deleted` 检查（主防线）
  C. `message_card.set_meta_info` / `_refresh_footer_separators` 内部
     label 访问包 try/except RuntimeError（兜底）

本测试覆盖 C 层：label 被 `deleteLater()` + `processEvents()` 强制销毁后，
`set_meta_info` / `_refresh_footer_stats` / `_refresh_footer_separators` 必须静默不抛异常。

注：页脚所有数据均由插件 stat（footer_stat 槽位）提供，原 tokens/speed label
已移除；销毁场景用 stat label（`_footer_stat_labels` 成员）等价替代。
"""

import sys

import pytest

from PyQt5.QtWidgets import QApplication, QLabel

from plugins.qt_frontend.widgets.message_card import MessageCard


def _ensure_qapp():
    return QApplication.instance() or QApplication(sys.argv)


pytestmark = pytest.mark.usefixtures("runtime_footer")


def _make_card() -> MessageCard:
    """先写入耗时，确保被销毁的是实际使用过的标签。"""
    _ensure_qapp()
    card = MessageCard(role="assistant")
    card.set_meta_info(elapsed=1.0)
    return card


def _install_stat_label(card: MessageCard, stat_id: str = "test:stat") -> QLabel:
    """向卡片塞一个插件 stat label（模拟 footer_stat 槽位已注册并完成构建）。"""
    label = QLabel("", card)
    card._footer_stat_labels[stat_id] = label
    card._footer_left_items.append((None, label))
    return label


def _destroy_label(card: MessageCard, attr: str):
    """deleteLater + processEvents 强制 C++ 侧销毁指定 footer label。"""
    label = card._footer_stat_labels[attr]
    assert label is not None, f"{attr} 应为 None（前置不满足）"
    label.deleteLater()
    QApplication.processEvents()


def _destroy_stat_label(card: MessageCard):
    """deleteLater + processEvents 强制 C++ 侧销毁塞入的 stat label（存于 dict）。"""
    assert card._footer_stat_labels, "应已先 _install_stat_label"
    label = card._footer_stat_labels["test:stat"]
    label.deleteLater()
    QApplication.processEvents()


def test_set_meta_info_stat_survives_deleted_label():
    """stat label 被销毁后 set_meta_info(token_usage=...) 不抛异常。

    token 总量展示已移除，token_usage 现在只透传给 footer_stat provider 刷新链路；
    修复前：_refresh_footer_stats 访问已删 label → RuntimeError；修复后静默通过。
    """
    card = _make_card()
    _install_stat_label(card)
    _destroy_stat_label(card)
    card.set_meta_info(token_usage={"total": 1000})
    assert True


def test_set_meta_info_elapsed_survives_deleted_label():
    """elapsed label 被销毁后 set_meta_info(elapsed=...) 不抛异常。"""
    card = _make_card()
    _destroy_label(card, "runtime-elapsed")
    card.set_meta_info(elapsed=3.0)
    assert True


def test_refresh_footer_separators_survives_deleted_labels():
    """elapsed + stat label 均被销毁后 _refresh_footer_separators 不抛异常。"""
    card = _make_card()
    _install_stat_label(card)
    _destroy_stat_label(card)
    _destroy_label(card, "runtime-elapsed")
    card._refresh_footer_separators()
    assert True


def test_set_meta_info_both_survives_deleted_labels():
    """elapsed + token_usage 同时传入且 elapsed/stat label 均已销毁 → 不抛异常。"""
    card = _make_card()
    _install_stat_label(card)
    _destroy_stat_label(card)
    _destroy_label(card, "runtime-elapsed")
    card.set_meta_info(elapsed=3.0, token_usage={"total": 1000})
    assert True


def test_context_usage_indicator_guards_sip_deleted(qapp):
    """AST：快照应用路径的 set_meta_info 调用前必须含 isdeleted 检查。

    对应修复 B 层（主防线）：即使 A 层漏清引用，此处也能拦截已销毁卡片。
    快照计算后台化（A 优化）后，set_meta_info 已随应用逻辑迁入
    `_on_ctx_usage_ready` 槽（信号桥接回主线程），防线断言同步迁移。
    """
    import ast
    from types import SimpleNamespace
    from unittest.mock import Mock

    from PyQt5 import sip

    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow
    from tests.main_window_source import method_node

    method = method_node("_on_ctx_usage_ready")
    calls = {
        node.func.attr: node.lineno
        for node in ast.walk(method)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    }
    assert calls["_is_sip_deleted"] < calls["set_meta_info"]

    # 同一轮快照：卡片已销毁时圆环仍更新，换回存活卡片时页脚也应收到数据。
    class Host(SimpleNamespace):
        _on_ctx_usage_ready = OpenAIChatToolWindow._on_ctx_usage_ready

    session = SimpleNamespace(session_id="test")
    host = Host(
        session_manager=SimpleNamespace(get_current_session=lambda: session),
        _ctx_usage_revision=1,
        _context_usage_revision=Mock(return_value=1),
        _ctx_usage_gen=1,
        context_usage_ring=Mock(),
        _refresh_cache_stats=Mock(),
    )
    for deleted in (True, False):
        card = _make_card()
        update = card.set_meta_info = Mock()
        host._current_assistant_card = card
        if deleted:
            sip.delete(card)
        host._on_ctx_usage_ready(1, "test", {"used_tokens": 25, "budget_tokens": 100}, "")
        if deleted:
            update.assert_not_called()
        else:
            update.assert_called_once_with(token_usage={"total": 25, "live_limit": 100})
    assert host.context_usage_ring.set_usage.call_count == 2


def test_send_fail_rollback_clears_current_card():
    """AST：send_message_to_engine 失败回滚分支必须补 `_current_assistant_card = None`。

    对应修复 A 层（根因）：对照 L13885-13886 规范写法。
    """
    import ast

    from tests.main_window_source import method_node

    finish = method_node("_finish_deferred_send")
    # 发送后可能先遇到取消或失去会话所有权的分支，只有当前请求失败才回滚当前卡片。
    rollback = next(n for n in ast.walk(finish) if isinstance(n, ast.If) and ast.unparse(n.test) == "not sent")
    body = ast.unparse(rollback.body)
    assert "deleteLater()" in body, "回滚分支必须 deleteLater 助手卡片"
    assert "_current_assistant_card = None" in body, (
        "回滚分支必须补 `_current_assistant_card = None`（根因修复，防已删卡片被继续访问）"
    )
