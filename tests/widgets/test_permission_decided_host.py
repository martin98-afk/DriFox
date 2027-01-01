# -*- coding: utf-8 -*-
"""审批卡宿主接线：结构化决策落点 + 来源分类 + 风险分级 + 僵尸卡修复

不构造完整主窗口（重依赖 + WebEngine 环境崩溃），用 `__new__` + 最小桩
绑定被测方法，聚焦宿主逻辑本身：
- `_on_permission_decided` 的 id 自持与投递反馈（要求 1/2）
- `_classify_permission_source` / `_grade_permission_risk` 判定
- `_dismiss_pending_overlay_cards` 幂等性与三路径接入（缺陷 3）
- 异常路径恢复输入区（缺陷 1）
"""

import sys
from pathlib import Path

import pytest
from PyQt5.QtWidgets import QApplication

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))


@pytest.fixture(scope="session")
def _app_keepalive():
    return QApplication.instance() or QApplication(sys.argv)


@pytest.fixture(autouse=True)
def _qapp(_app_keepalive):
    yield


# ── 最小宿主桩 ──


class _FakeBackend:
    """记录决策调用；decide 返回值可控（模拟 engine 就绪/未就绪）"""

    def __init__(self, delivered=True, raise_exc=False):
        self.calls = []
        self._delivered = delivered
        self._raise = raise_exc
        self.chat_engine = object() if delivered else None

    def decide_tool_permission(self, tool_call_id, decision, remember="", reason=""):
        if self._raise:
            raise RuntimeError("boom")
        self.calls.append((tool_call_id, decision, remember, reason))
        return self._delivered

    def deny_tool_permission(self, tool_call_id, reason=""):
        self.calls.append((tool_call_id, "deny", "", reason))
        return self._delivered


class _FakeCardManager:
    def __init__(self):
        self.hidden = []

    def hide_card(self, card_id, window_id):
        self.hidden.append(card_id)


class _FakeWidget:
    """假浮动卡：记录 clear 调用与显隐状态"""

    def __init__(self):
        self.cleared = 0
        self._hidden = False
        self.shown = False
        self.countdown_started = []
        self.countdown_stopped = 0

    def clear(self):
        self.cleared += 1
        self._hidden = True

    def start_countdown(self, sec):
        self.countdown_started.append(sec)

    def stop_countdown(self):
        self.countdown_stopped += 1

    def isVisible(self):
        return not self._hidden

    def setVisible(self, v):
        self._hidden = not v

    def show(self):
        self.shown = True
        self._hidden = False


class _FakeTimer:
    """假 QTimer：记录 start/stop（真实 QTimer 在 __new__ 桩上会触发
    PyQt「super-class __init__ never called」RuntimeError）"""

    def __init__(self):
        self.started = []
        self.stopped = 0

    def start(self, *a):
        self.started.append(a)

    def stop(self):
        self.stopped += 1


def _make_host(*, delivered=True, raise_exc=False):
    """构造只带被测方法所需属性的宿主（不跑 __init__）"""
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    host = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    host._is_destroyed = False
    host._window_id = "w1"
    host.backend = _FakeBackend(delivered=delivered, raise_exc=raise_exc)
    host._card_manager = _FakeCardManager()
    host._pending_permission_id = None
    host._pending_permission_tool = None
    host._permission_timeout_timer = _FakeTimer()
    host._permission_floating_widget = None
    host._question_floating_widget = None
    host._question_tool_call_id = None
    # 记录 UI 收尾动作
    host.input_visible_log = []
    host._set_bottom_input_visible = lambda v: host.input_visible_log.append(v)
    host.ai_state_log = []
    host._set_ai_state = lambda s: host.ai_state_log.append(s)
    host._restore_after_question_close = lambda: None
    host._focus_input_if_active = lambda *a, **k: None
    host.notify_log = []
    host._notify_if_inactive = lambda t, m: host.notify_log.append((t, m))
    host.infobar_log = []
    # InfoBar 静态方法在测试环境无窗口，替换为记录
    return host


def _patch_infobar(monkeypatch, host):
    from tests.main_window_source import method_module

    class _FakeInfoBar:
        @staticmethod
        def warning(title, content, **kwargs):
            host.infobar_log.append((title, content))

    monkeypatch.setattr(method_module("_notify_permission_decision_lost"), "InfoBar", _FakeInfoBar)


# ── 一、决策回传（要求 1：id 自持）──


@pytest.mark.parametrize("next_kind", ["permission", "question"])
def test_late_permission_event_preserves_next_card(next_kind):
    host = _make_host()
    host._current_session_id = "a"
    if next_kind == "permission":
        host._pending_permission_id = "new"
        host._permission_floating_widget = _FakeWidget()
    else:
        host._question_tool_call_id = "new"
        host._question_floating_widget = _FakeWidget()
    host._on_ui_service_event("a", {"type": "permission_decided", "call_id": "old"})
    assert (host._pending_permission_id or host._question_tool_call_id) == "new"
    assert not host.input_visible_log


@pytest.mark.parametrize("cancel", [True, False])
def test_next_card_opened_inside_permission_callback_stays_visible(cancel, monkeypatch):
    host = _make_host()
    host._pending_permission_id = "first"

    def decide(*_args):
        host._pending_permission_id = "next"
        host._permission_floating_widget = _FakeWidget()
        return True

    monkeypatch.setattr(host.backend, "decide_tool_permission", decide)
    if cancel:
        host._on_permission_cancelled()
    else:
        host._on_permission_decided("deny", "", "")
    assert not host.input_visible_log and not host.ai_state_log
    assert host._pending_permission_id == "next"


def test_older_receipt_for_reused_call_id_does_not_close_current_card(monkeypatch):
    host = _make_host()
    host._current_session_id = "a"
    host._pending_permission_id = "shared"
    host._permission_floating_widget = _FakeWidget()
    snapshot = {"pending": {"call_id": "shared", "seq": 7}}
    monkeypatch.setattr(host.backend, "session_snapshot", lambda sid: snapshot, raising=False)
    host._on_ui_service_event("a", {"type": "permission_decided", "call_id": "shared", "seq": 6})
    assert host._pending_permission_id == "shared"
    snapshot = {"pending": None}
    host._on_ui_service_event("a", {"type": "permission_decided", "call_id": "shared", "seq": 8})
    assert host._pending_permission_id is None and host.input_visible_log == [True]


@pytest.mark.parametrize("kind", ["permission", "question"])
def test_question_answer_reenters_another_interaction(kind, monkeypatch):
    host = _make_host()
    host._question_session_id = lambda: "a"
    host._question_tool_call_id = "same"
    host._question_owner = ("a", "same")
    monkeypatch.setattr(host, "_notify_question_event", lambda *args: None)

    def advance(answer, *, session_id, call_id):
        if kind == "permission":
            host._pending_permission_id = "second"
        else:
            host._question_owner = (session_id, call_id)
        return True

    monkeypatch.setattr(host.backend, "provide_question_answer", advance, raising=False)
    assert host._on_question_answered("继续")
    assert not host.input_visible_log and not host.ai_state_log
    if kind == "question":
        assert host._question_tool_call_id == "same"
    else:
        assert host._question_tool_call_id is None and host._pending_permission_id == "second"


def test_decided_allow_calls_backend(monkeypatch):
    """allow 携带全部字段回传，并消费掉待决 id"""
    host = _make_host()
    _patch_infobar(monkeypatch, host)
    host._pending_permission_id = "call_1"
    host._on_permission_decided("allow", "", "")
    assert host.backend.calls == [("call_1", "allow", "", "")]
    assert host._pending_permission_id is None, "id 必须读完即清（防重放）"


def test_decided_allow_round_passes_auto_allow(monkeypatch):
    """remember=round 必须出现在第 3 位（round↔session 串位不报错，必须锁位置）"""
    host = _make_host()
    _patch_infobar(monkeypatch, host)
    host._pending_permission_id = "call_2"
    host._on_permission_decided("allow", "round", "")
    assert host.backend.calls == [("call_2", "allow", "round", "")]


def test_decided_allow_session_passes_session_allow(monkeypatch):
    host = _make_host()
    _patch_infobar(monkeypatch, host)
    host._pending_permission_id = "call_3"
    host._on_permission_decided("allow", "session", "")
    assert host.backend.calls == [("call_3", "allow", "session", "")]


def test_decided_deny_passes_reason(monkeypatch):
    host = _make_host()
    _patch_infobar(monkeypatch, host)
    host._pending_permission_id = "call_4"
    host._on_permission_decided("deny", "", "别删这个目录")
    assert host.backend.calls == [("call_4", "deny", "", "别删这个目录")]


def test_decided_without_id_is_not_allow(qapp, monkeypatch):
    """无待决 id：不得回传 allow（安全默认），且不得抛异常"""
    host = _make_host()
    _patch_infobar(monkeypatch, host)
    host._on_permission_decided("allow", "", "")
    assert host.backend.calls == [], "无 id 时不得投递允许"
    assert host.input_visible_log == [True], "仍应收尾恢复输入区"


def test_decided_destroyed_window_noop(monkeypatch):
    """要求 4：窗口已销毁时新槽直接返回"""
    host = _make_host()
    _patch_infobar(monkeypatch, host)
    host._is_destroyed = True
    host._pending_permission_id = "call_5"
    host._on_permission_decided("allow", "", "")
    assert host.backend.calls == []


# ── 二、投递反馈（要求 2 / S6）──


def test_undelivered_decision_shows_infobar(monkeypatch):
    """engine 未就绪（门面返回 False）→ InfoBar 警告 + 仍收尾，不留僵尸卡"""
    host = _make_host(delivered=False)
    _patch_infobar(monkeypatch, host)
    host._pending_permission_id = "call_6"
    host._on_permission_decided("allow", "", "")
    assert host.infobar_log, "未送达必须有可见反馈"
    assert "未送达" in host.infobar_log[0][0]
    assert host.input_visible_log == [True]


def test_delivered_decision_no_infobar(monkeypatch):
    """正常投递不打扰用户"""
    host = _make_host(delivered=True)
    _patch_infobar(monkeypatch, host)
    host._pending_permission_id = "call_7"
    host._on_permission_decided("allow", "", "")
    assert host.infobar_log == []


def test_backend_exception_does_not_hang_ui(monkeypatch):
    """回传抛异常：提示 + 收尾，UI 不得卡住"""
    host = _make_host(raise_exc=True)
    _patch_infobar(monkeypatch, host)
    host._pending_permission_id = "call_8"
    host._on_permission_decided("allow", "", "")
    assert host.infobar_log, "异常应有可见反馈"
    assert host.input_visible_log == [True]


def test_cancelled_denies(monkeypatch):
    """卡片关闭 → 按 deny 处理（安全默认）"""
    host = _make_host()
    _patch_infobar(monkeypatch, host)
    host._pending_permission_id = "call_9"
    host._on_permission_cancelled()
    assert host.backend.calls == [("call_9", "deny", "", "")]
    assert host._pending_permission_id is None


# ── 三、来源分类与风险分级 ──


def test_source_classification_sandbox(monkeypatch):
    """命中沙箱 → sandbox 来源（文案含「安全中心」）"""
    import plugins.tool_backend.toolkit.sandbox as sandbox_mod

    monkeypatch.setattr(sandbox_mod, "sandbox_check_tool", lambda *a, **k: "confirm")
    monkeypatch.setattr(sandbox_mod, "is_delete_command", lambda c: False)
    host = _make_host()
    source, text = host._classify_permission_source("bash", {"command": "curl http://x"})
    assert source == "sandbox"
    assert "安全中心" in text


def test_source_classification_delete(monkeypatch):
    """沙箱放行但为删除命令 → delete 来源"""
    import plugins.tool_backend.toolkit.sandbox as sandbox_mod

    monkeypatch.setattr(sandbox_mod, "sandbox_check_tool", lambda *a, **k: "allow")
    monkeypatch.setattr(sandbox_mod, "is_delete_command", lambda c: c.startswith("rm"))
    host = _make_host()
    source, text = host._classify_permission_source("bash", {"command": "rm x.txt"})
    assert source == "delete"
    assert "删除审批" in text


def test_source_classification_policy(monkeypatch):
    """既非沙箱也非删除 → policy 来源"""
    import plugins.tool_backend.toolkit.sandbox as sandbox_mod

    monkeypatch.setattr(sandbox_mod, "sandbox_check_tool", lambda *a, **k: "allow")
    monkeypatch.setattr(sandbox_mod, "is_delete_command", lambda c: False)
    host = _make_host()
    source, text = host._classify_permission_source("write", {"path": "D:/x"})
    assert source == "policy"
    assert "权限策略" in text


def test_risk_grading_delete_is_danger(monkeypatch):
    """删除类 → danger（红色 + 500ms 防护）"""
    import plugins.tool_backend.toolkit.sandbox as sandbox_mod
    from plugins.tool_backend.toolkit import registry as registry_mod

    monkeypatch.setattr(sandbox_mod, "is_delete_command", lambda c: True)
    monkeypatch.setattr(registry_mod.ToolRegistry, "get_instance", staticmethod(lambda: _FakeRegistry("safe")))
    host = _make_host()
    assert host._grade_permission_risk("bash", {"command": "rm x"}, "delete") == "danger"


def test_risk_grading_dangerous_tool_is_warn_not_danger(monkeypatch):
    """registry 标 dangerous 的工具**不再是** danger 档（回归锁定）

    `danger="dangerous"` 的语义是「工具有副作用」（写文件/执行命令/改待办/
    上传都能命中），bash、write、edit、read 等 10 个常规工具全是它。
    若直接映射为 danger 档，常规审批会全部走 500ms 防误触闸门并禁用
    「当前会话」作用域 —— 会话级豁免在这些工具上永久不可用。
    danger 档只认真正不可逆的条件（删除类命令）。
    """
    import plugins.tool_backend.toolkit.sandbox as sandbox_mod
    from plugins.tool_backend.toolkit import registry as registry_mod

    monkeypatch.setattr(sandbox_mod, "is_delete_command", lambda c: False)
    monkeypatch.setattr(registry_mod.ToolRegistry, "get_instance", staticmethod(lambda: _FakeRegistry("dangerous")))
    host = _make_host()
    assert host._grade_permission_risk("bash", {"command": "ls"}, "policy") == "info"
    assert host._grade_permission_risk("write", {"path": "D:/x"}, "policy") == "info"


def test_risk_grading_sandbox_is_warn(monkeypatch):
    """沙箱拦截（非危险工具/非删除）→ warn"""
    import plugins.tool_backend.toolkit.sandbox as sandbox_mod
    from plugins.tool_backend.toolkit import registry as registry_mod

    monkeypatch.setattr(sandbox_mod, "is_delete_command", lambda c: False)
    monkeypatch.setattr(registry_mod.ToolRegistry, "get_instance", staticmethod(lambda: _FakeRegistry("safe")))
    host = _make_host()
    assert host._grade_permission_risk("bash", {"command": "curl http://x"}, "sandbox") == "warn"


def test_risk_grading_delete_source_is_warn(monkeypatch):
    """delete 来源（删除保护拦截）→ warn

    delete 来源的 command 必然命中 is_delete_command（_classify_permission_source
    里二者同源），故实际上会被上面的删除分支先判为 danger；本用例用桩把
    is_delete_command 关掉，单独验证 source 分支本身不遗漏 delete。
    """
    import plugins.tool_backend.toolkit.sandbox as sandbox_mod
    from plugins.tool_backend.toolkit import registry as registry_mod

    monkeypatch.setattr(sandbox_mod, "is_delete_command", lambda c: False)
    monkeypatch.setattr(registry_mod.ToolRegistry, "get_instance", staticmethod(lambda: _FakeRegistry("safe")))
    host = _make_host()
    assert host._grade_permission_risk("bash", {"command": "x"}, "delete") == "warn"


def test_risk_grading_default_info(monkeypatch):
    import plugins.tool_backend.toolkit.sandbox as sandbox_mod
    from plugins.tool_backend.toolkit import registry as registry_mod

    monkeypatch.setattr(sandbox_mod, "is_delete_command", lambda c: False)
    monkeypatch.setattr(registry_mod.ToolRegistry, "get_instance", staticmethod(lambda: _FakeRegistry("safe")))
    host = _make_host()
    assert host._grade_permission_risk("write", {"path": "D:/x"}, "policy") == "info"


class _FakeRegistry:
    def __init__(self, danger):
        self._danger = danger

    def get_danger(self, name):
        return self._danger

    def tools_in_group(self, group):
        return frozenset()


# ── 四、影响范围 ──


def test_impact_delete_paths(monkeypatch):
    import plugins.tool_backend.toolkit.sandbox as sandbox_mod

    monkeypatch.setattr(sandbox_mod, "is_delete_command", lambda c: True)
    monkeypatch.setattr(
        sandbox_mod,
        # delete_targets 签名是 (command, workdir)：相对路径按 workdir 解析
        "delete_targets",
        lambda c, wd=None: {"existing": [Path("D:/a"), Path("D:/b")], "missing": ["D:/c"]},
    )
    host = _make_host()
    impact = host._build_permission_impact("bash", {"command": "rm D:/a D:/b D:/c"})
    assert impact["paths"] == ["D:\\a", "D:\\b"] or impact["paths"] == ["D:/a", "D:/b"]
    assert len(impact["missing"]) == 1


def test_impact_extracts_domains(monkeypatch):
    import plugins.tool_backend.toolkit.sandbox as sandbox_mod

    monkeypatch.setattr(sandbox_mod, "is_delete_command", lambda c: False)
    host = _make_host()
    impact = host._build_permission_impact("bash", {"command": "curl https://evil.com/x https://ok.io/y"})
    assert "evil.com" in impact["domains"]
    assert "ok.io" in impact["domains"]


def test_impact_empty_for_plain_command(monkeypatch):
    import plugins.tool_backend.toolkit.sandbox as sandbox_mod

    monkeypatch.setattr(sandbox_mod, "is_delete_command", lambda c: False)
    host = _make_host()
    impact = host._build_permission_impact("bash", {"command": "git status"})
    assert impact["paths"] == [] and impact["domains"] == [] and impact["writes"] is False


# ── 五、缺陷 3：僵尸卡清理 ──


def test_dismiss_cards_noop_when_nothing_pending():
    """幂等：无卡无 id 时完全无操作（不得误恢复输入区）"""
    host = _make_host()
    host._dismiss_pending_overlay_cards()
    assert host._card_manager.hidden == []
    assert host.input_visible_log == []


def test_dismiss_permission_card_when_id_pending():
    """有待决审批 id → 收起审批卡 + 恢复输入区"""
    host = _make_host()
    host._pending_permission_id = "call_x"
    host._permission_floating_widget = _FakeWidget()
    host._dismiss_pending_overlay_cards()
    assert "permission" in host._card_manager.hidden
    assert host._permission_floating_widget.cleared == 1
    assert host._pending_permission_id is None
    assert host.input_visible_log == [True]


def test_dismiss_question_card_when_visible():
    """提问卡可见 → 一并收起（共性问题修复）"""
    host = _make_host()
    host._question_floating_widget = _FakeWidget()
    host._question_floating_widget.show()
    host._question_tool_call_id = "q_1"
    host._dismiss_pending_overlay_cards()
    assert "question" in host._card_manager.hidden
    assert host._question_floating_widget.cleared == 1
    assert host._question_tool_call_id is None


def test_dismiss_both_cards():
    host = _make_host()
    host._pending_permission_id = "p_1"
    host._permission_floating_widget = _FakeWidget()
    host._question_floating_widget = _FakeWidget()
    host._question_floating_widget.show()
    host._question_tool_call_id = "q_1"
    host._dismiss_pending_overlay_cards()
    assert set(host._card_manager.hidden) == {"question", "permission"}


def test_dismiss_destroyed_window_noop():
    host = _make_host()
    host._is_destroyed = True
    host._pending_permission_id = "p_1"
    host._dismiss_pending_overlay_cards()
    assert host._card_manager.hidden == []


# ── 六、契约与自检 ──


def test_pending_permission_auto_allow_removed():
    """死字段已删（全仓仅一处赋值、零读取）"""
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    assert not hasattr(OpenAIChatToolWindow, "_pending_permission_auto_allow")


def test_hide_all_cards_for_question_includes_permission():
    """提问卡隐藏清单必须含 permission（否则提问卡显示时审批卡不被隐藏）"""
    import inspect

    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    src = inspect.getsource(OpenAIChatToolWindow._hide_all_cards_for_question)
    assert '"permission"' in src


def test_no_text_label_parsing_in_main_widget():
    """权限路径不再产生/消费【label】文本（静默 deny 的根因已消除）"""
    from tests.main_window_source import method_path

    paths = {_REPO_ROOT / "plugins" / "qt_frontend" / "main_widget.py"}
    paths.update(
        method_path(name)
        for name in ("_on_permission_approval_requested", "_show_permission_card", "_on_permission_decided")
    )
    for path in paths:
        src = path.read_text(encoding="utf-8")
        assert "【允许】" not in src
        assert "【确认删除】" not in src
        assert "【本次会话允许】" not in src


def test_ai_state_question_contract_kept():
    """三合一契约：_set_ai_state("question") 必须保留（Tab 动画 + 并行会话计数）

    弹卡主体已抽到 `_show_permission_card`（人工/AI 回落复用），故断言入口
    与弹卡函数两处源码——只断言入口会在重构后假红（该句不在入口里）。
    """
    import inspect

    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    entry_src = inspect.getsource(OpenAIChatToolWindow._on_permission_approval_requested)
    assert "self._show_permission_card(" in entry_src  # 人工分支必须走弹卡
    card_src = inspect.getsource(OpenAIChatToolWindow._show_permission_card)
    assert '_set_ai_state("question")' in card_src
