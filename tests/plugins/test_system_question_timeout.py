# -*- coding: utf-8 -*-
"""system-question 超时控制器测试：策略读取 / 跳过与 AI 代答文本 / 计时重置 / 事件驱动

不启真实 QTimer 与网络：控制器实例直接用 __new__ 构造绕过 __init__ 的 Qt 依赖，
_tick 语义靠手调 _on_tick / _on_question_event 验证。
"""

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
_MODULE_NAME = "ui_plugin_system_question.timeout"
_TIMEOUT_PATH = _REPO_ROOT / "plugins" / "system-question" / "ui" / "timeout.py"


def _load_timeout_module():
    """按 ui loader 同款方式加载 timeout.py（无相对导入，可独立加载）"""
    for name in list(sys.modules):
        if name == _MODULE_NAME or name.startswith(_MODULE_NAME + "."):
            del sys.modules[name]
    spec = importlib.util.spec_from_file_location(_MODULE_NAME, _TIMEOUT_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[_MODULE_NAME] = mod
    spec.loader.exec_module(mod)
    return mod


class _FakeAPI:
    """question.control 能力替身：记录调用"""

    def __init__(self, snapshot: dict):
        self.calls: list = []
        self._snapshot = dict(snapshot)

    def __getitem__(self, name):
        def _fn(*args, **kwargs):
            self.calls.append((name, args, kwargs))
            if name == "snapshot":
                return dict(self._snapshot)
            return True

        return _fn

    def __contains__(self, name):
        return True


class _FakePool:
    def __init__(self, api):
        self._api = api

    def __getitem__(self, cap_id):
        assert cap_id == "question.control"
        return self._api

    def __contains__(self, cap_id):
        return cap_id == "question.control"


class _Controller:
    """把真实控制器的方法绑定到最小状态（不跑 QTimer）"""

    def __init__(self, mod, action: str, sec: int = 30, model: str = ""):
        self.mod = mod
        self.ctrl = mod.QuestionTimeoutController.__new__(mod.QuestionTimeoutController)
        self.ctrl._sessions = {}
        self.ctrl._ai_pending = set()
        self.ctrl._aiResult = type("Sig", (), {"emit": lambda self, *a: None, "connect": lambda self, *a: None})()
        self.action = action
        self.sec = sec
        self.model = model
        # 测试不跑真实窗口扫描：_on_tick 里的 _ensure_subscriptions 会把
        # 没有对应主窗口的 session 当作已关窗口清理掉
        mod.QuestionTimeoutController._ensure_subscriptions = lambda self: None
        mod.QuestionTimeoutController._read_policy = staticmethod(
            lambda pool=None: {"action": self.action, "sec": self.sec, "model": self.model}
        )

    def open_question(self, window_id="w1", snapshot=None, pool=None):
        api = _FakeAPI(snapshot or {"tool_call_id": "q1", "questions": [{"question": "选哪个"}], "answers": {}})
        pool = pool or _FakePool(api)
        session = self.mod._WindowSession(window_id, pool)
        self.ctrl._sessions[window_id] = session
        return session, api


def test_skip_text_marks_unanswered_questions():
    mod = _load_timeout_module()
    snap = {
        "questions": [{"question": "城市"}, {"question": "预算"}],
        "answers": {0: "北京"},
        "index": 1,
        "total": 2,
    }
    text = mod.QuestionTimeoutController._build_skip_text(snap, 120)
    assert "问题「城市」的回答：\n北京" in text
    assert "问题「预算」的回答：\n（用户未在 120 秒内回答，已跳过）" in text


def test_ai_text_prefers_user_answer_then_ai_then_skip():
    mod = _load_timeout_module()
    snap = {
        "questions": [{"question": "a"}, {"question": "b"}, {"question": "c"}],
        "answers": {0: "用户答案"},
    }
    raw = '{"answers": [{"index": 1, "answer": "AI 答案"}]}'
    text = mod.QuestionTimeoutController._build_ai_text(snap, raw, 60)
    assert "问题「a」的回答：\n用户答案" in text
    assert "问题「b」的回答：\n[AI 代答] AI 答案" in text
    assert "问题「c」的回答：\n（用户未在 60 秒内回答，已跳过）" in text


def test_ai_text_invalid_json_falls_back_to_skip():
    mod = _load_timeout_module()
    snap = {"questions": [{"question": "a"}], "answers": {}}
    text = mod.QuestionTimeoutController._build_ai_text(snap, "不是 JSON", 30)
    assert "（用户未在 30 秒内回答，已跳过）" in text


def test_action_none_arms_nothing():
    mod = _load_timeout_module()
    ctx = _Controller(mod, action="none")
    session, api = ctx.open_question()
    ctx.ctrl._on_question_event("w1", "asked", {"tool_call_id": "q1"})
    assert session.deadline is None
    assert not any(name == "countdown" for name, _args, _kw in api.calls)


def test_asked_arms_deadline_and_countdown():
    mod = _load_timeout_module()
    ctx = _Controller(mod, action="skip", sec=45)
    session, api = ctx.open_question()
    ctx.ctrl._on_question_event("w1", "asked", {"tool_call_id": "q1"})
    assert session.deadline is not None
    assert any(name == "countdown" and args and args[0] == 45 for name, args, _kw in api.calls)


def test_asked_uses_asked_at_and_skips_resumed_reset():
    """后台会话按 asked_at 起算；切回重复 asked 不重置、只按剩余刷新倒计时。"""
    import time

    mod = _load_timeout_module()
    ctx = _Controller(mod, action="skip", sec=45)
    session, api = ctx.open_question()
    # 提问已过去 20 秒：剩余按 asked_at 计算，不是从切回时刻重算 45 秒
    ctx.ctrl._on_question_event(
        "w1", "asked", {"session_id": "w1", "tool_call_id": "q1", "asked_at": time.monotonic() - 20}
    )
    first_deadline = session.deadline
    assert first_deadline is not None
    remaining = first_deadline - time.monotonic()
    assert 20 <= remaining <= 28

    # 切回前台重建卡：同一 tool_call_id 再发 asked → deadline 不变、只刷倒计时
    api.calls.clear()
    ctx.ctrl._on_question_event(
        "w1", "asked", {"session_id": "w1", "tool_call_id": "q1", "asked_at": time.monotonic() - 20}
    )
    assert session.deadline == first_deadline
    counted = [args[0] for name, args, _kw in api.calls if name == "countdown"]
    assert counted and 20 <= counted[0] <= 28


def test_page_event_resets_deadline():
    mod = _load_timeout_module()
    ctx = _Controller(mod, action="skip", sec=45)
    session, api = ctx.open_question()
    ctx.ctrl._on_question_event("w1", "asked", {"tool_call_id": "q1"})
    first = session.deadline
    ctx.ctrl._on_question_event("w1", "page", {"index": 1, "total": 2})
    assert session.deadline is not None and session.deadline >= first
    assert sum(1 for name, _args, _kw in api.calls if name == "countdown") == 2


def test_closed_stops_countdown_and_clears_deadline():
    mod = _load_timeout_module()
    ctx = _Controller(mod, action="skip", sec=45)
    session, api = ctx.open_question()
    ctx.ctrl._on_question_event("w1", "asked", {"tool_call_id": "q1"})
    ctx.ctrl._on_question_event("w1", "closed", {"reason": "answered"})
    assert session.deadline is None
    assert session.tool_call_id == ""
    assert any(name == "stop_countdown" for name, _args, _kw in api.calls)


def test_timeout_fires_skip_answer():
    mod = _load_timeout_module()
    ctx = _Controller(mod, action="skip", sec=10)
    session, api = ctx.open_question(
        snapshot={"tool_call_id": "q1", "questions": [{"question": "选哪个"}], "answers": {}}
    )
    session.tool_call_id = "q1"
    session.deadline = 0  # 立即到期
    ctx.ctrl._on_tick()
    answers = [args[0] for name, args, _kw in api.calls if name == "answer"]
    assert answers and "已跳过" in answers[0]
    sent = [kw for name, _args, kw in api.calls if name == "answer"][0]
    assert sent.get("session_id") == "w1"


def test_timeout_skips_when_question_already_closed():
    mod = _load_timeout_module()
    ctx = _Controller(mod, action="skip", sec=10)
    session, api = ctx.open_question(snapshot={"questions": [], "answers": {}})
    session.deadline = 0
    ctx.ctrl._on_tick()
    assert not any(name == "answer" for name, _args, _kw in api.calls)


def test_ai_failure_submits_skip_text(monkeypatch):
    mod = _load_timeout_module()
    ctx = _Controller(mod, action="ai", sec=30)
    session, api = ctx.open_question(
        snapshot={"tool_call_id": "q1", "questions": [{"question": "选哪个"}], "answers": {}}
    )
    session.tool_call_id = "q1"
    session.deadline = 0
    # 让后台线程的模型调用直接返回空（模拟失败）
    monkeypatch.setattr(mod.QuestionTimeoutController, "_ask_model", staticmethod(lambda *a, **k: ""))
    # 同步跑：直接调用结果落点，绕过线程调度
    ctx.ctrl._on_ai_result(("w1", None, "q1", None), "")
    answers = [args[0] for name, args, _kw in api.calls if name == "answer"]
    assert answers and "已跳过" in answers[0]

def test_question_unsubscribe_releases_only_its_window():
    import weakref
    from plugins.qt_frontend.capabilities.ui_core import _question_control
    from drifox_zero.capabilities.registry import CapabilityRegistry

    class Host:
        def __init__(self):
            self.listeners = set()

        def question_control_subscribe(self, cb):
            self.listeners.add(cb)
            return True

        def question_control_unsubscribe(self, cb):
            self.listeners.remove(cb)
            return True

    registry = CapabilityRegistry()
    ctx = SimpleNamespace(plugin="system-question", registry=registry)
    a, b = Host(), Host()
    cb = lambda *_: None
    api = _question_control(a, ctx)
    api["subscribe"](cb)
    _question_control(b, ctx)["subscribe"](cb)
    assert api["unsubscribe"](cb)
    ref = weakref.ref(a)
    del a, api
    assert ref() is None
    assert cb in b.listeners
    assert registry.release_plugin(ctx.plugin) == 1
    assert not b.listeners

def test_ensure_subscriptions_skips_host_without_question_control(monkeypatch):
    """回归：__global__ 全局卡片宿主无 question.control 能力，每秒扫描时
    不应被发起订阅，否则 provider 抛 RuntimeError、WARNING 每秒刷屏。
    """
    mod = _load_timeout_module()
    from plugins.qt_frontend.capabilities.ui_core import _question_control

    ctx = SimpleNamespace(
        plugin="system-question",
        registry=SimpleNamespace(track_subscription=lambda *a: None),
    )
    # 无能力宿主壳（TabManagerWindow 全局容器）与真实对话窗口
    shell = SimpleNamespace(_window_id="__global__")
    real = SimpleNamespace(_window_id="w1", question_control_subscribe=lambda cb: True)

    attempted = []
    warnings = []

    def fake_build_pool(widget):
        api = dict(_question_control(widget, ctx))
        orig_subscribe = api["subscribe"]

        def traced(cb):
            attempted.append(getattr(widget, "_window_id", "?"))
            return orig_subscribe(cb)

        api["subscribe"] = traced
        return {"question.control": api}

    monkeypatch.setattr(
        mod.QuestionTimeoutController, "_windows",
        lambda self: {"__global__": shell, "w1": real},
    )
    monkeypatch.setattr(
        mod.QuestionTimeoutController, "_build_pool", staticmethod(fake_build_pool),
    )
    monkeypatch.setattr(
        mod, "logger",
        SimpleNamespace(
            warning=lambda *a: warnings.append(" ".join(map(str, a))),
            debug=lambda *a: None,
            info=lambda *a: None,
        ),
    )

    ctrl = mod.QuestionTimeoutController.__new__(mod.QuestionTimeoutController)
    ctrl._sessions = {}
    ctrl._subscribed_windows = {}
    ctrl._ensure_subscriptions()

    # 无能力宿主既不触发订阅尝试，也不产生失败告警，不登记订阅
    assert "__global__" not in attempted
    assert "__global__" not in ctrl._subscribed_windows
    assert not any("订阅提问事件失败" in w for w in warnings)
    # 真实对话窗口仍正常订阅
    assert attempted == ["w1"]
    assert "w1" in ctrl._subscribed_windows


def test_read_policy_uses_capability_pool():
    """配置读取走 plugin.config.read，本地只做归一化（sec 钳制 / action 白名单）。"""
    mod = _load_timeout_module()
    values = {
        "question_timeout_action": "ai",
        "question_timeout_sec": "8",
        "question_timeout_model": " glm-5 ",
    }

    policy = mod.QuestionTimeoutController._read_policy(
        {"plugin.config.read": lambda key, default=None: values.get(key, default)}
    )

    assert policy == {"action": "ai", "sec": 10, "model": "glm-5"}


def test_read_policy_without_capability_disables_timeout():
    mod = _load_timeout_module()

    assert mod.QuestionTimeoutController._read_policy({}) == {"action": "none", "sec": 120, "model": ""}


def test_rebuild_card_first_page_keeps_background_deadline():
    """切回会话重建提问卡：首题渲染（page index=0）与重复 asked 都不得重置后台计时。"""
    import time

    mod = _load_timeout_module()
    ctx = _Controller(mod, action="skip", sec=45)
    api = _FakeAPI({"tool_call_id": "q1", "questions": [{"question": "选哪个"}], "answers": {}})
    pool = _FakePool(api)
    ctx.ctrl._active_pool = pool
    ctx.ctrl._subscribed_windows = {"w1": {"pool": pool, "api": api, "callback": lambda *a: None}}

    # 后台会话提问：起点为服务侧 asked_at
    asked_at = time.monotonic() - 20
    ctx.ctrl._on_question_event(
        "w1",
        "asked",
        {"session_id": "sess-bg", "tool_call_id": "q1", "asked_at": asked_at},
    )
    session = ctx.ctrl._sessions["sess-bg"]
    first_deadline = session.deadline
    assert first_deadline is not None
    remaining = first_deadline - time.monotonic()
    assert 20 <= remaining <= 28

    # 切回重建卡：show_question 首题渲染 → page(index=0) 不是翻页，不重置
    api.calls.clear()
    ctx.ctrl._on_question_event("w1", "page", {"session_id": "sess-bg", "index": 0, "total": 2})
    assert session.deadline == first_deadline
    assert not [c for c in api.calls if c[0] == "countdown"]

    # 重建卡重复 asked：只按剩余秒数刷倒计时（不是从整秒重新开始）
    ctx.ctrl._on_question_event(
        "w1",
        "asked",
        {"session_id": "sess-bg", "tool_call_id": "q1", "asked_at": asked_at},
    )
    assert session.deadline == first_deadline
    counted = [args[0] for name, args, _kw in api.calls if name == "countdown"]
    assert counted and 20 <= counted[-1] <= 28

    # 真正翻页（index 变化）才重置该会话计时
    ctx.ctrl._on_question_event("w1", "page", {"session_id": "sess-bg", "index": 1, "total": 2})
    assert session.deadline > first_deadline
    counted = [args[0] for name, args, _kw in api.calls if name == "countdown"]
    assert counted[-1] == 45


def test_focus_pauses_countdown_and_resumes_with_remaining():
    """用户焦点进入提问卡 → 冻结剩余秒数、摘掉 deadline、停徽标；失焦按剩余续跑。"""
    import time

    mod = _load_timeout_module()
    ctx = _Controller(mod, action="skip", sec=45)
    session, api = ctx.open_question()
    ctx.ctrl._on_question_event("w1", "asked", {"tool_call_id": "q1"})
    assert session.deadline is not None
    api.calls.clear()

    ctx.ctrl._on_question_event("w1", "focus", {"active": True})
    assert session.deadline is None
    assert session.paused_left is not None and 40 <= session.paused_left <= 46
    assert any(name == "stop_countdown" for name, _a, _k in api.calls)

    # 暂停中 tick 不触发超时
    ctx.ctrl._on_tick()
    assert not any(name == "answer" for name, _a, _k in api.calls)

    # 失焦 → 按剩余秒数续跑（不是整秒重算）
    api.calls.clear()
    frozen = session.paused_left
    ctx.ctrl._on_question_event("w1", "focus", {"active": False})
    assert session.paused_left is None
    assert session.deadline is not None
    remaining = session.deadline - time.monotonic()
    assert frozen - 2 <= remaining <= frozen + 1
    counted = [args[0] for name, args, _kw in api.calls if name == "countdown"]
    assert counted and counted[0] == int(frozen + 0.999)


def test_focus_on_expired_deadline_does_not_freeze_timeout():
    """已到期（等下一拍 tick）时收到 focus：不冻结，tick 照常超时。"""
    mod = _load_timeout_module()
    ctx = _Controller(mod, action="skip", sec=10)
    session, api = ctx.open_question()
    ctx.ctrl._on_question_event("w1", "asked", {"tool_call_id": "q1"})
    session.deadline = 0
    ctx.ctrl._on_question_event("w1", "focus", {"active": True})
    assert session.deadline == 0
    assert session.paused_left is None
    ctx.ctrl._on_tick()
    assert any(name == "answer" for name, _a, _k in api.calls)


def test_page_during_pause_restarts_and_clears_frozen_left():
    import time

    mod = _load_timeout_module()
    ctx = _Controller(mod, action="skip", sec=45)
    session, api = ctx.open_question()
    ctx.ctrl._on_question_event("w1", "asked", {"tool_call_id": "q1"})
    ctx.ctrl._on_question_event("w1", "focus", {"active": True})
    assert session.paused_left is not None
    api.calls.clear()

    ctx.ctrl._on_question_event("w1", "page", {"index": 1, "total": 2})
    assert session.paused_left is None
    assert session.deadline is not None
    remaining = session.deadline - time.monotonic()
    assert 40 <= remaining <= 46
    counted = [args[0] for name, args, _kw in api.calls if name == "countdown"]
    assert counted and counted[-1] == 45


def test_closed_during_pause_clears_state():
    mod = _load_timeout_module()
    ctx = _Controller(mod, action="skip", sec=45)
    session, api = ctx.open_question()
    ctx.ctrl._on_question_event("w1", "asked", {"tool_call_id": "q1"})
    ctx.ctrl._on_question_event("w1", "focus", {"active": True})
    ctx.ctrl._on_question_event("w1", "closed", {"reason": "answered"})
    assert session.paused_left is None
    assert "w1" not in ctx.ctrl._sessions


def test_duplicate_asked_during_pause_keeps_frozen_remaining():
    mod = _load_timeout_module()
    ctx = _Controller(mod, action="skip", sec=45)
    session, api = ctx.open_question()
    ctx.ctrl._on_question_event("w1", "asked", {"tool_call_id": "q1"})
    ctx.ctrl._on_question_event("w1", "focus", {"active": True})
    frozen = session.paused_left
    assert frozen is not None
    api.calls.clear()

    ctx.ctrl._on_question_event("w1", "asked", {"tool_call_id": "q1"})
    assert session.deadline is None
    assert session.paused_left == frozen
    assert not any(name == "countdown" for name, _a, _k in api.calls)


def test_late_answer_does_not_target_reused_question():
    ctx = _Controller(_load_timeout_module(), action="ai")
    session, api = ctx.open_question(snapshot=dict(tool_call_id="q", request_id="new", interaction_seq=7))
    session.tool_call_id = "q"
    for old in (("w1", "old", "q", 7), ("w1", "new", "q", 6)):
        ctx.ctrl._on_ai_result(old, "过期")
    assert not any(name == "answer" for name, *_ in api.calls)
