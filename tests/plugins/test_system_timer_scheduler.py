# -*- coding: utf-8 -*-
"""system-timer 调度器测试：纯逻辑 tick / 窗口定位 / QTimer 壳 / provider 真链路 / drain 信号桥接

T2 实际 drain 修法为候选 b「入队信号桥接」（action_queue 入队观察者 +
MainWidget._action_enqueued 信号 + _on_action_enqueued 槽判忙守卫），
本文件组 5 测该槽而非直调 _drain_action_queue。
"""

import importlib.util
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from PyQt5.QtCore import QEventLoop, QObject, QTimer, pyqtSignal

pytest.importorskip("PyQt5.QtWidgets")

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_ROOT = Path(__file__).resolve().parents[2]
_UI_MODULE = "ui_plugin_system_timer"


def _drain(ms):
    """推进 Qt 事件循环 ms 毫秒（禁 app.exec_()，防离屏退出竞态 0xC0000409）"""
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec_()


def _load_ui_module():
    """按 ui loader 同款方式加载 ui/__init__.py（相对导入依赖 __init__ 包语义）"""
    p = _ROOT / "plugins" / "system-timer" / "ui" / "__init__.py"
    for name in list(sys.modules):
        if name == _UI_MODULE or name.startswith(_UI_MODULE + "."):
            del sys.modules[name]
    spec = importlib.util.spec_from_file_location(_UI_MODULE, p)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[_UI_MODULE] = mod
    spec.loader.exec_module(mod)
    return mod


def _scheduler_mod(timer_mod):
    """取 scheduler 子模块（TimerScheduler/_TICK_MS 都在子模块命名空间）。

    ui/__init__.py 顶层不 import scheduler（在 register_ui 内），故未调用过
    register_ui 时 sys.modules 无子模块：此处按文件路径补加载到同一模块名，
    保证与 register_ui 相对导入拿到的是同一个模块对象。
    """
    sub = sys.modules.get(_UI_MODULE + ".scheduler")
    if sub is None:
        p = _ROOT / "plugins" / "system-timer" / "ui" / "scheduler.py"
        spec = importlib.util.spec_from_file_location(_UI_MODULE + ".scheduler", p)
        assert spec is not None and spec.loader is not None
        sub = importlib.util.module_from_spec(spec)
        sys.modules[_UI_MODULE + ".scheduler"] = sub
        spec.loader.exec_module(sub)
    return sub


@pytest.fixture(scope="module")
def timer_mod(qapp):
    """加载 ui 组件模块（qapp 保证 Qt 可用），返回模块对象"""
    return _load_ui_module()


@pytest.fixture()
def fresh_scheduler(timer_mod):
    """每用例独立 TimerScheduler（不 start，纯逻辑用例不创建 QTimer）"""
    s = _scheduler_mod(timer_mod).TimerScheduler()
    yield s
    s.stop()  # 幂等兜底：清理可能被用例启动的 QTimer


# ═══════════════════════════════════════════════════════════════
# 组 1：纯逻辑 tick（now 注入，零 Qt 对象）
# ═══════════════════════════════════════════════════════════════


class _SendRecorder:
    """_send/_find_window 桩：记录调用并可控送达"""

    def __init__(self, delivered=True, on_send=None):
        self.calls = []
        self.delivered = delivered
        self.on_send = on_send

    def find_window(self, session_id, window_id=""):
        return "w-rec"

    def send(self, text, window_id, mode="queue", session_id=""):
        self.calls.append((window_id, text))
        if self.on_send is not None:
            self.on_send()
        return self.delivered


def _arm(s, recorder):
    """把桩挂到 scheduler 实例（绕开 UIPluginRegistry/CapabilityRegistry 依赖）"""
    s._find_window = recorder.find_window
    s._send = recorder.send


class TestPureLogic:
    def test_once_fires_and_leaves_table(self, fresh_scheduler):
        s = fresh_scheduler
        rec = _SendRecorder(delivered=True)
        _arm(s, rec)
        base = time.monotonic()
        task = s.add_task("s1", "提醒喝水", delay_seconds=10)
        s.tick(base)  # 未到期
        assert rec.calls == []
        assert len(s.list_tasks()) == 1
        s.tick(base + 11)  # 到期
        assert rec.calls == [("w-rec", "⏰ 定时任务触发：提醒喝水")]
        assert s.list_tasks() == [], "一次性任务触发后应出表"
        assert task["id"]

    def test_not_due_skipped(self, fresh_scheduler):
        s = fresh_scheduler
        rec = _SendRecorder(delivered=True)
        _arm(s, rec)
        base = time.monotonic()
        s.add_task("s1", "还早", delay_seconds=3600)
        s.tick(base)
        s.tick(base + 1)
        assert rec.calls == []
        assert len(s.list_tasks()) == 1

    def test_loop_reschedules_exact_interval(self, fresh_scheduler):
        """送达后 fire_at 精确 += interval（以 fire_at 自身为 tick 基准，零误差）"""
        s = fresh_scheduler
        rec = _SendRecorder(delivered=True)
        _arm(s, rec)
        task = s.add_task("s1", "整点汇报", interval_minutes=1)
        first_fire = s._tasks[task["id"]]["fire_at"]  # add_task 返回快照，内部值从表读
        s.tick(first_fire)  # 精确到期时刻（fire_at <= now）
        assert len(rec.calls) == 1
        assert s._tasks[task["id"]]["fire_at"] == pytest.approx(first_fire + 60.0), "循环任务应精确顺延一个 interval"
        second_fire = s._tasks[task["id"]]["fire_at"]
        s.tick(second_fire)
        assert len(rec.calls) == 2
        assert s._tasks[task["id"]]["fire_at"] == pytest.approx(second_fire + 60.0)

    def test_missed_once_terminates_loop_defers(self, fresh_scheduler):
        """未送达：一次性 missed 终结出表；循环跳过本轮顺延下轮"""
        s = fresh_scheduler
        rec = _SendRecorder(delivered=False)
        _arm(s, rec)
        base = time.monotonic()
        once = s.add_task("s1", "错过就没了", delay_seconds=5)
        loop = s.add_task("s1", "周期任务", interval_minutes=1)
        now = time.monotonic()
        s.tick(now + 10)
        assert once["id"] not in {t["id"] for t in s.list_tasks()}, "错过的一次性任务应终结"
        remaining = {t["id"]: t for t in s.list_tasks()}
        assert loop["id"] in remaining, "循环任务应保留"
        assert remaining[loop["id"]]["next_fire_seconds"] > 55.0, "循环任务应从现在起算下轮"

    def test_send_side_cancel_no_refire(self, fresh_scheduler):
        """send 桩内 cancel 同任务 / 重入 tick：触发中标记防重复触发"""
        s = fresh_scheduler
        rec = _SendRecorder(delivered=True)
        base = time.monotonic()
        task = s.add_task("s1", "只触发一次", delay_seconds=5)

        def _cancel_inside():
            s.cancel(task_id=task["id"])  # 模拟 send 处理期间任务被取消

        rec.on_send = _cancel_inside
        _arm(s, rec)
        s.tick(base + 10)
        assert len(rec.calls) == 1
        assert s.list_tasks() == []

        # firing 标记重入：send 桩内再 tick（模拟嵌套推进），firing=True 拦住同任务
        s2 = fresh_scheduler
        rec2 = _SendRecorder(delivered=True)
        s2.add_task("s1", "防重入", delay_seconds=5)

        def _retick():
            s2.tick(time.monotonic() + 100)  # 嵌套 tick，同任务处于 firing 中

        rec2.on_send = _retick
        _arm(s2, rec2)
        s2.tick(time.monotonic() + 100)
        assert len(rec2.calls) == 1, "firing 标记未拦住嵌套 tick 重复触发"

    def test_same_tick_multiple_tasks_fire_in_order(self, fresh_scheduler):
        """同 tick 到期的多任务按 fire_at 先后触发（非插入序）"""
        s = fresh_scheduler
        rec = _SendRecorder(delivered=True)
        _arm(s, rec)
        s.add_task("s1", "晚到期", delay_seconds=10)  # 先登记、晚到期
        s.add_task("s1", "早到期", delay_seconds=2)  # 后登记、早到期
        s.tick(time.monotonic() + 11)  # 以真实基准到期（add_task 内部取 monotonic）
        assert [text for _wid, text in rec.calls] == [
            "⏰ 定时任务触发：早到期",
            "⏰ 定时任务触发：晚到期",
        ], f"触发序错乱：{rec.calls}"

    def test_concurrent_add_thread_safety(self, fresh_scheduler):
        """worker 线程并发 add（工具 impl 线程纪律）：50 并发不丢不崩"""
        s = fresh_scheduler
        s._find_window = lambda sid, wid="": None
        s._send = lambda text, wid, mode="queue", session_id="": False

        def _adder():
            for _ in range(50):
                s.add_task("s-worker", "x", delay_seconds=3600)

        threads = [threading.Thread(target=_adder) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert len(s.list_tasks()) == 200

    def test_fire_exception_recovers_next_tick(self, fresh_scheduler):
        """_fire 锁外抛异常：except 分支复位 firing，下一 tick 该任务仍可触发

        锁 T4R 复审残留：无复位时任务滞留 firing=True 被后续 tick 静默跳过（单任务停摆）。
        """
        s = fresh_scheduler
        task = s.add_task("s1", "异常后恢复", delay_seconds=1)
        calls = []
        state = {"boom": True}

        def _send(text, window_id, mode="queue", session_id=""):
            calls.append(text)
            if state["boom"]:
                state["boom"] = False
                raise RuntimeError("send 桩首调炸")
            return True

        s._find_window = lambda sid, wid="": "w-rec"
        s._send = _send
        s.tick(time.monotonic() + 2)  # 首触发：send 抛异常
        assert len(calls) == 1
        assert s._tasks[task["id"]]["firing"] is False, "异常后 firing 未复位，任务将永久停摆"
        s.tick(time.monotonic() + 2.001)  # 下一 tick 仍可正常触发
        assert len(calls) == 2
        assert s.list_tasks() == [], "第二次送达后一次性任务应正常出表"


# ═══════════════════════════════════════════════════════════════
# 组 2：窗口定位（UIPluginRegistry mock，先例 test_welcome_card_plugin_context）
# ═══════════════════════════════════════════════════════════════


class _StubCapRegistry:
    """只替换 SDK 发送能力，定位、订阅与授权仍走真实能力池。"""

    def __init__(self):
        self.sent = []
        self.hosts = []

    def install(self, monkeypatch, scheduler):
        module = sys.modules[type(scheduler).__module__]
        resolve = module.caps_for

        def lookup(name, *, plugin, surface):
            if name != "session.send":
                return resolve(name, plugin=plugin, surface=surface)

            def send(text, *, window_id, mode, expected_session_id):
                self.hosts.append({"surface": surface, "wid": window_id, "plugin": plugin})
                self.sent.append((window_id, text, mode))
                return bool(expected_session_id)

            return send

        monkeypatch.setattr(module, "caps_for", lookup)


def _mount_window(reg, wid: str, session_id: str):
    """挂一个空闲状态的假窗口：忙判据三个数据源都显式给 False。

    MagicMock 的未设属性是 truthy 的 MagicMock，若不显式置空，
    TimerScheduler._widget_busy 会把每个假窗口都判成 busy；统一会话的
    后台会话判据（_session_in_window / _session_by_id / session_runner）
    同样必须显式置空，否则任意 session_id 都会被误判成属于该窗口。
    """
    win = MagicMock()
    win._window_id = wid
    win.session_manager.get_current_session.return_value.session_id = session_id
    win.backend.engine_state.is_streaming = False
    win.backend.session_by_id.return_value = None
    win.backend.session_runner.return_value = None
    win.backend.internal_delivery_is_busy.return_value = False
    win._session_in_window.return_value = False
    win._is_streaming = False
    win._deferred_send_pending = 0
    reg._window_main_widgets = {wid: win}
    return win


class TestWindowResolve:
    @pytest.fixture(autouse=True)
    def _isolated_registry(self):
        from drifox_zero.capabilities.bootstrap import reset_bootstrap
        from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

        # reset() 会置空单例（_instance=None）→ 必须重解析后再 mount，
        # 否则 _find_window 里 get_instance() 拿到的是另一个空实例
        UIPluginRegistry.get_instance().reset()
        self._reg = UIPluginRegistry.get_instance()
        yield
        UIPluginRegistry.get_instance().reset()
        # 桩用例期间 ensure_registered 可能置位 bootstrap._READY["tool"]，
        # teardown 清标记，避免污染后续真链路用例
        reset_bootstrap()

    def _mount_window(self, wid: str, session_id: str):
        return _mount_window(self._reg, wid, session_id)

    def test_send_goes_to_matched_window(self, timer_mod, monkeypatch):
        """session_id 命中 → 经该窗口能力池 session.send，prompt 文本与 wid 正确"""
        s = _scheduler_mod(timer_mod).TimerScheduler()
        stub = _StubCapRegistry()
        stub.install(monkeypatch, s)
        self._mount_window("w1", "s-target")
        s.add_task("s-target", "定点提醒", delay_seconds=1)
        s.tick(time.monotonic() + 5)
        assert stub.sent == [("w1", "⏰ 定时任务触发：定点提醒", "queue")]
        assert stub.hosts == [{"surface": "tool", "wid": "w1", "plugin": "system-timer"}]
        assert s.list_tasks() == []  # 一次性送达出表
        s.stop()

    def test_send_mode_passthrough(self, timer_mod, monkeypatch):
        """add_task 的 mode 存任务表并透传到 session.send"""
        s = _scheduler_mod(timer_mod).TimerScheduler()
        stub = _StubCapRegistry()
        stub.install(monkeypatch, s)
        self._mount_window("w1", "s-target")
        task = s.add_task("s-target", "催收", delay_seconds=1, mode="hook")
        assert task["mode"] == "hook"
        assert [t["mode"] for t in s.list_tasks()] == ["hook"]
        s.tick(time.monotonic() + 5)
        assert stub.sent == [("w1", "⏰ 定时任务触发：催收", "hook")]
        assert s.list_tasks() == []
        s.stop()

    def test_session_mismatch_skips(self, timer_mod, monkeypatch):
        """会话切走（session 不匹配）：一次性 missed 终结，循环顺延"""
        s = _scheduler_mod(timer_mod).TimerScheduler()
        stub = _StubCapRegistry()
        stub.install(monkeypatch, s)
        self._mount_window("w1", "s-elsewhere")
        once = s.add_task("s-mine", "会错过的", delay_seconds=1)
        loop = s.add_task("s-mine", "继续的", interval_minutes=1)
        s.tick(time.monotonic() + 5)
        assert stub.sent == [], "不匹配窗口不得串发"
        ids = {t["id"] for t in s.list_tasks()}
        assert once["id"] not in ids
        assert loop["id"] in ids
        s.stop()

    def test_destroyed_window_session_raises_skips(self, timer_mod, monkeypatch):
        """已销毁窗口（session_manager 访问抛 RuntimeError）：跳过不崩"""
        s = _scheduler_mod(timer_mod).TimerScheduler()
        stub = _StubCapRegistry()
        stub.install(monkeypatch, s)
        win = MagicMock()
        win._window_id = "w-dead"
        win.session_manager.get_current_session.side_effect = RuntimeError("wrapped C/C++ object deleted")
        win.backend.engine_state.is_streaming = False
        win._is_streaming = False
        win._deferred_send_pending = 0
        self._reg._window_main_widgets = {"w-dead": win}
        loop = s.add_task("s1", "窗口已死", interval_minutes=1)
        s.tick(time.monotonic() + 5)
        assert stub.sent == []
        assert loop["id"] in {t["id"] for t in s.list_tasks()}
        s.stop()


# ═══════════════════════════════════════════════════════════════
# 组 2b：多任务同 tick 的窗口忙闸门（queue 模式串行化）
# ═══════════════════════════════════════════════════════════════


class TestBusyWindowGate:
    """同 tick 多条到期：queue 模式必须等目标窗口空闲才发。

    回归场景（2026-11-23）：三条定时同时到期 → 同批 send 落进主程序
    ActionQueue → drain 循环里第 3 条撞上 engine 已流式 → 回滚 UI 并
    按 busy_enter_behavior=interject 降级成插话，「后几条被并进上一轮
    回答，没各自开新一轮」。
    """

    @pytest.fixture(autouse=True)
    def _isolated_registry(self):
        from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

        UIPluginRegistry.get_instance().reset()
        self._reg = UIPluginRegistry.get_instance()
        yield
        UIPluginRegistry.get_instance().reset()

    def _scheduler_with_send(self, timer_mod):
        """调度器 + _send 桩：每发一条就把窗口置忙（模拟主程序同步开流）。"""
        s = _scheduler_mod(timer_mod).TimerScheduler()
        win = _mount_window(self._reg, "w1", "s1")
        calls = []

        def fake_send(text, window_id, mode="queue", session_id=""):
            calls.append((window_id, text, mode))
            win.backend.engine_state.is_streaming = True
            return True

        s._send = fake_send
        return s, win, calls

    def test_same_tick_queue_tasks_fire_one_by_one(self, timer_mod):
        s, win, calls = self._scheduler_with_send(timer_mod)
        base = time.monotonic()
        t1 = s.add_task("s1", "第一条", delay_seconds=1)
        t2 = s.add_task("s1", "第二条", delay_seconds=1)
        t3 = s.add_task("s1", "第三条", delay_seconds=1)

        s.tick(base + 5)
        assert [c[1] for c in calls] == ["⏰ 定时任务触发：第一条"], "同 tick 只应发出首条"
        left = {t["id"] for t in s.list_tasks()}
        assert left == {t2["id"], t3["id"]}, "被闸门拦下的任务保留到期状态，不得出表"
        assert all(not t.get("firing") for t in s.list_tasks() if t["id"] in left)

        # 首轮结束（窗口转空闲）→ 下个 tick 发第二条，仍不连带第三条
        win.backend.engine_state.is_streaming = False
        s.tick(base + 6)
        assert [c[1] for c in calls][-1] == "⏰ 定时任务触发：第二条"
        assert len(calls) == 2
        assert {t["id"] for t in s.list_tasks()} == {t3["id"]}
        s.stop()

    def test_busy_window_keeps_task_not_missed(self, timer_mod):
        s, win, calls = self._scheduler_with_send(timer_mod)
        win.backend.engine_state.is_streaming = True  # 已有别的轮次在跑
        once = s.add_task("s1", "等空闲", delay_seconds=1)
        s.tick(time.monotonic() + 5)
        assert calls == [], "窗口忙时 queue 任务不得入队"
        assert [t["id"] for t in s.list_tasks()] == [once["id"]], "忙碌不是 missed，任务必须留表"
        s.stop()

    def test_loop_task_does_not_advance_while_busy(self, timer_mod):
        """循环任务被闸门拦下时 fire_at 不推进（否则本轮被静默吞掉）。"""
        s, win, calls = self._scheduler_with_send(timer_mod)
        win.backend.engine_state.is_streaming = True
        task = s.add_task("s1", "每分钟", interval_minutes=1)
        fire_at_before = s._tasks[task["id"]]["fire_at"]
        s.tick(time.monotonic() + 61)
        assert calls == []
        assert s._tasks[task["id"]]["fire_at"] == fire_at_before, "到期未发不得推进 fire_at"
        s.stop()

    def test_skip_mode_not_gated(self, timer_mod):
        """skip 语义是「忙时直接忽略」，不能改成排队等待。"""
        s, win, calls = self._scheduler_with_send(timer_mod)
        win.backend.engine_state.is_streaming = True
        s.add_task("s1", "跳过本次", delay_seconds=1, mode="skip")
        s.tick(time.monotonic() + 5)
        assert [c[2] for c in calls] == ["skip"], "skip 模式必须照常交给 session.send 判定"
        s.stop()

    def test_busy_fallback_when_engine_missing(self, timer_mod):
        """engine 缺失时回退 UI 标志：_is_streaming / _deferred_send_pending 同样算忙。"""
        s = _scheduler_mod(timer_mod).TimerScheduler()
        win = _mount_window(self._reg, "w1", "s1")
        win.backend = None
        win._is_streaming = True
        win._deferred_send_pending = 0
        assert s._session_busy("s1") is True

        win._is_streaming = False
        win._deferred_send_pending = 1
        assert s._session_busy("s1") is True, "已登记 defer、worker 未启动的 tick 也算忙"

        win._deferred_send_pending = 0
        assert s._session_busy("s1") is False
        s.stop()


# ═══════════════════════════════════════════════════════════════
# 组 2c：统一会话后台会话（单窗口多会话）
# ═══════════════════════════════════════════════════════════════

class TestUnifiedSessionBackground:
    """单窗口化后切走会话不再换窗口：定时任务必须能送达后台会话。

    回归：_find_window_entry 只匹配窗口当前会话，目标会话切走后找不到窗口
    → 一次性任务按 missed 终结；且忙判定读窗口当前引擎，当前会话流式会
    误拦后台会话的定时任务。
    """

    @pytest.fixture(autouse=True)
    def _isolated_registry(self):
        from drifox_zero.capabilities.bootstrap import reset_bootstrap
        from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

        UIPluginRegistry.get_instance().reset()
        self._reg = UIPluginRegistry.get_instance()
        yield
        UIPluginRegistry.get_instance().reset()
        reset_bootstrap()

    def _mount_background(self, timer_mod, monkeypatch, busy=False):
        s = _scheduler_mod(timer_mod).TimerScheduler()
        stub = _StubCapRegistry()
        stub.install(monkeypatch, s)
        win = _mount_window(self._reg, "w1", "s-current")
        win._session_in_window = lambda sid: sid == "s-bg"
        win.backend.session_by_id = lambda sid: object() if sid == "s-bg" else None
        win.backend.session_runner = lambda sid: object() if sid == "s-bg" else None
        win.backend.internal_delivery_is_busy = lambda sid: bool(busy and sid == "s-bg")
        return s, stub, win

    def test_background_session_task_fires(self, timer_mod, monkeypatch):
        s, stub, _win = self._mount_background(timer_mod, monkeypatch)
        s.add_task("s-bg", "后台会话提醒", delay_seconds=1)
        s.tick(time.monotonic() + 5)
        assert stub.sent == [("w1", "⏰ 定时任务触发：后台会话提醒", "queue")]
        assert s.list_tasks() == []
        s.stop()

    def test_current_session_busy_does_not_block_background_task(self, timer_mod, monkeypatch):
        s, stub, win = self._mount_background(timer_mod, monkeypatch)
        win.backend.engine_state.is_streaming = True  # 窗口当前会话在流式
        s.add_task("s-bg", "后台照发", delay_seconds=1)
        s.tick(time.monotonic() + 5)
        assert [c[1] for c in stub.sent] == ["⏰ 定时任务触发：后台照发"]
        s.stop()

    def test_background_session_busy_keeps_task(self, timer_mod, monkeypatch):
        s, stub, _win = self._mount_background(timer_mod, monkeypatch, busy=True)
        task = s.add_task("s-bg", "等后台空闲", delay_seconds=1)
        s.tick(time.monotonic() + 5)
        assert stub.sent == []
        assert [t["id"] for t in s.list_tasks()] == [task["id"]]
        s.stop()

# ═══════════════════════════════════════════════════════════════
# 组 3：QTimer 壳（qapp + _drain，先例 test_deferred_task_queue）
# ═══════════════════════════════════════════════════════════════


class TestQTimerShell:
    def test_start_stop_idempotent(self, timer_mod):
        s = _scheduler_mod(timer_mod).TimerScheduler()
        try:
            s.start()
            t1 = s._timer
            assert t1.isActive()
            s.start()  # 幂等：不重复创建
            assert s._timer is t1
            s.add_task("s1", "x", delay_seconds=3600)
            s.stop()
            assert not t1.isActive()
            assert s.list_tasks() == []  # stop 清表
            s.stop()  # 幂等：二连 stop 不崩
        finally:
            s.stop()

    def test_real_timer_drives_tick(self, timer_mod, monkeypatch):
        """真 QTimer 推进：10ms interval 端到端送达一条一次性任务"""
        monkeypatch.setattr(_scheduler_mod(timer_mod), "_TICK_MS", 10)
        s = _scheduler_mod(timer_mod).TimerScheduler()
        rec = _SendRecorder(delivered=True)
        _arm(s, rec)
        try:
            s.start()
            s.add_task("s1", "真定时器", delay_seconds=1)
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline and not rec.calls:
                _drain(50)
            assert len(rec.calls) == 1, f"真 QTimer 未推进任务：{rec.calls}"
            assert s.list_tasks() == []
        finally:
            s.stop()

    def test_unload_ui_stops_and_register_revives(self, timer_mod, qapp):
        """unload_ui：QTimer 停 + 表空 + 单例置 None；重新 register_ui 可复活"""
        from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

        sched = _scheduler_mod(timer_mod)
        UIPluginRegistry.get_instance().reset()
        try:
            timer_mod.register_ui(None)
            s1 = sched.get_scheduler()
            assert s1 is not None and s1._timer.isActive()
            s1.add_task("s1", "将被清空", delay_seconds=3600)
            timer_mod.unload_ui(None)
            assert sched.get_scheduler() is None, "unload 后单例必须置 None（防热重载双调度器）"
            assert s1._timer is None and s1.list_tasks() == []  # stop 置 None + 清表
            timer_mod.register_ui(None)  # 热重载复活
            s2 = sched.get_scheduler()
            assert s2 is not None and s2 is not s1
            assert s2._timer.isActive() and s2.list_tasks() == []
        finally:
            timer_mod.unload_ui(None)
            UIPluginRegistry.get_instance().reset()

    def test_tools_resolve_scheduler_via_ui_module(self, qapp):
        """锁「定时调度器未就绪」断裂：ui 真实加载路径下工具侧解析必须命中单例

        回归：ui/__init__.py 曾把 from .scheduler import 放在 register_ui 函数体内
        （局部绑定，父模块命名空间无 get_scheduler），tools 侧 _resolve_scheduler
        经 sys.modules[ui 父模块] 解析恒 None → create 全灭。本用例按宿主真实
        顺序（ui loader 加载 + register_ui → tool loader 加载工具模块）全链路验证。
        """
        p = _ROOT / "plugins" / "system-timer" / "tools" / "timer_tasks.py"
        spec = importlib.util.spec_from_file_location("_plugin_tool_system_timer_timer_tasks", p)
        assert spec is not None and spec.loader is not None
        tool = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(tool)

        mod = _load_ui_module()  # 清前缀缓存后按 ui loader 方式重载
        mod.register_ui(None)
        try:
            sched = tool._resolve_scheduler()
            assert sched is not None, "工具侧解析不到调度器单例（ui 模块未暴露 get_scheduler？）"
            assert sched is _scheduler_mod(mod).get_scheduler()
            res = tool._timer_impl({"session_id": "s-wire"}, action="create", prompt="接线验证", delay_seconds=60)
            assert res.success is True, f"真实链路 create 失败：{res.error}"
            assert sched.cancel(all_tasks=True, session_id="s-wire") == 1
        finally:
            mod.unload_ui(None)


# ═══════════════════════════════════════════════════════════════
# 组 4：provider 真链路（先例 test_capability_tool_host_compat）
# ═══════════════════════════════════════════════════════════════


class _Registry:
    def __init__(self):
        self.providers = {}

    def register(self, cap_id, provider, **kwargs):
        self.providers[cap_id] = provider


class _Host:
    def __init__(self, window_id: str):
        self._window_id = window_id


class TestProviderRealChain:
    WID = "w-t3-provider"

    def test_session_send_provider_enqueues(self):
        """B2 形状锁：session.send provider 返回裸可调用（非 dict），直调即入队"""
        from plugins.conversation_engine.core.conversation.action_queue import get_action_queue
        from plugins.conversation_engine.capabilities import tool_core

        q = get_action_queue()
        q.clear(self.WID)
        reg = _Registry()
        tool_core.register(reg)
        send = reg.providers["session.send"](_Host(self.WID))
        assert callable(send), "session.send 形状回归：应为裸可调用"
        assert send("⏰ 定时任务触发：真链路") is True
        pending = q.peek(self.WID)
        assert [item["action"] for item in pending] == ["send"]
        assert pending[0]["payload"] == {
            "text": "⏰ 定时任务触发：真链路",
            "ephemeral": False,
            "hook_event": "SessionSend",
        }
        q.clear(self.WID)

    def test_scheduler_send_real_chain_enqueues(self, timer_mod, monkeypatch):
        """scheduler._send 全真链路：真 build_pool + 真 provider → 入队可见

        测试环境 PluginManager 无 system-timer 注册 → 声明按兼容期全量放行，
        session.send 可用（宿主环境则由 manifest capabilities=["session.send"] 授权）。
        """
        from plugins.conversation_engine.core.conversation.action_queue import get_action_queue
        from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

        q = get_action_queue()
        q.clear(self.WID)
        # reset() 置空单例 → 重解析后再 mount（与 _find_window 里 get_instance 同源）
        UIPluginRegistry.get_instance().reset()
        reg = UIPluginRegistry.get_instance()
        s = _scheduler_mod(timer_mod).TimerScheduler()  # 构造无副作用，try 外建供 finally 兑底
        try:
            from plugins.conversation_engine.services import clients

            self_win = MagicMock()
            monkeypatch.setattr(clients, "by_scope", {self.WID: self_win}.get)
            self_win._window_id = self.WID
            self_win.backend._window_id = self.WID
            self_win.backend.owns_session.side_effect = lambda sid: sid == "s-real"
            self_win.session_manager.get_current_session.return_value.session_id = "s-real"
            self_win.backend.engine_state.is_streaming = False
            self_win._deferred_send_pending = 0
            self_win._is_streaming = False
            self_win._deferred_send_pending = 0
            reg._window_main_widgets = {self.WID: self_win}
            s = _scheduler_mod(timer_mod).TimerScheduler()
            s.add_task("s-real", "全真链路", delay_seconds=1)
            s.tick(time.monotonic() + 5)
            pending = q.peek(self.WID)
            assert [item["action"] for item in pending] == ["send"]
            assert pending[0]["payload"]["expected_session_id"] == "s-real"
            assert "⏰ 定时任务触发：全真链路" in pending[0]["payload"]["text"]
            assert s.list_tasks() == []
        finally:
            s.stop()
            q.clear(self.WID)
            reg.reset()


# ═══════════════════════════════════════════════════════════════
# 组 5：drain 信号桥接（T2 修法=候选 b：入队观察者 + MainWidget 信号 + 槽）
# ═══════════════════════════════════════════════════════════════


class _Bridge(QObject):
    """main_widget.__init__ 观察者闭包的信号侧替身（emit 线程安全 → 主线程槽）"""

    _action_enqueued = pyqtSignal(str)


class TestDrainSignalBridge:
    WID = "w-t3-bridge"

    @pytest.fixture()
    def wired(self, qapp):
        """真 queue + 真 provider + 桥接信号 + mock win（unbound 槽入口）"""
        from plugins.conversation_engine.core.conversation.action_queue import add_enqueue_observer, get_action_queue
        from plugins.conversation_engine.core.conversation.action_queue import remove_enqueue_observer
        from plugins.qt_frontend.main_widget import OpenAIChatToolWindow
        from plugins.conversation_engine.capabilities import tool_core

        q = get_action_queue()
        q.clear(self.WID)
        reg = _Registry()
        tool_core.register(reg)
        send_fn = reg.providers["session.send"](_Host(self.WID))
        win = MagicMock()
        win._window_id = self.WID
        win._worker_actually_busy.return_value = False
        # 槽内 self._drain_action_queue() 必须走真实现（MagicMock 自动属性会吞掉调用），
        # 只把最末端 _on_send_clicked 留给 mock 记录
        win._drain_action_queue = lambda: OpenAIChatToolWindow._drain_action_queue(win)
        win._handle_action_send = lambda p: OpenAIChatToolWindow._handle_action_send(win, p)
        bridge = _Bridge()
        bridge._action_enqueued.connect(lambda wid: OpenAIChatToolWindow._on_action_enqueued(win, wid))

        def observer(wid: str):
            bridge._action_enqueued.emit(str(wid))

        add_enqueue_observer(observer)

        class _Wiring:
            queue = q
            window = win
            send = staticmethod(lambda text, mode="queue": send_fn(text))
            observer: Any = None  # 类级声明；实例上覆盖为真实回调供用例摘取

        wiring = _Wiring()
        wiring.observer = observer

        yield wiring
        remove_enqueue_observer(observer)
        q.clear(self.WID)

    def test_idle_enqueue_consumed_via_signal(self, wired, qapp):
        """空闲期入队：enqueue → 观察者 → 信号 → 槽 → drain → send handler"""
        wired.send("⏰ 定时任务触发：桥接链路")
        qapp.processEvents()
        # session.send modes（a45e3cf5f）起 payload 带 hook_event，drain 侧透传给窗口
        wired.window._on_send_clicked.assert_called_once_with(
            "⏰ 定时任务触发：桥接链路",
            preserve_input=True,
            ephemeral=False,
            hook_event="SessionSend",
        )
        assert wired.queue.peek(self.WID) == [], "drain 后队列应清空"

    def test_busy_enqueue_not_consumed_early(self, wired, qapp):
        """busy 期入队：判忙守卫拦住，维持「本轮结束 drain」原契约"""
        wired.window._worker_actually_busy.return_value = True
        wired.send("⏰ busy 期入队")
        qapp.processEvents()
        # busy 期不得提前消费（assert_not_called 不收 message 参，说明放注释）
        wired.window._on_send_clicked.assert_not_called()
        assert len(wired.queue.peek(self.WID)) == 1, "动作应保留待 _on_stream_finished 消费"

    def test_wid_mismatch_no_drain(self, wired):
        """其他窗口的入队不触发本窗口 drain（多窗口隔离）

        须先摘观察者再入队：否则 enqueue 自身经观察者→信号→槽立即 drain
        （这正是产品行为，会消费掉断言用的队列条目）。
        """
        from plugins.conversation_engine.core.conversation.action_queue import add_enqueue_observer, remove_enqueue_observer
        from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

        remove_enqueue_observer(wired.observer)
        try:
            wired.queue.enqueue(self.WID, "send", {"text": "待消费"})
            OpenAIChatToolWindow._on_action_enqueued(wired.window, "w-other")
            assert len(wired.queue.peek(self.WID)) == 1, "wid 不匹配时不得 drain 本窗口队列"
        finally:
            add_enqueue_observer(wired.observer)
            wired.queue.clear(self.WID)

    def test_observer_lifecycle_and_dedup(self):
        """观察者注册去重 / 反注册后不再收到 / 未注册回调反注册幂等"""
        from plugins.conversation_engine.core.conversation.action_queue import (
            add_enqueue_observer,
            get_action_queue,
            remove_enqueue_observer,
        )

        q = get_action_queue()
        q.clear("w-t3-obs")
        got = []
        observer = lambda wid: got.append(wid)
        add_enqueue_observer(observer)
        add_enqueue_observer(observer)  # 去重
        assert q.enqueue("w-t3-obs", "send", {"text": "x"}) is True
        assert got == ["w-t3-obs"]
        remove_enqueue_observer(observer)
        assert q.enqueue("w-t3-obs", "send", {"text": "y"}) is True
        assert got == ["w-t3-obs"], "反注册后不应再收到回调"
        remove_enqueue_observer(observer)  # 幂等：重复反注册不崩
        q.clear("w-t3-obs")

    def test_observer_exception_does_not_break_enqueue(self):
        """单个观察者异常被吞：enqueue 仍返回 True（入队主链路不受污染）"""
        from plugins.conversation_engine.core.conversation.action_queue import (
            add_enqueue_observer,
            get_action_queue,
            remove_enqueue_observer,
        )

        q = get_action_queue()
        q.clear("w-t3-boom")

        def _boom(wid):
            raise RuntimeError("observer boom")

        add_enqueue_observer(_boom)
        try:
            assert q.enqueue("w-t3-boom", "send", {"text": "x"}) is True
            assert len(q.peek("w-t3-boom")) == 1
        finally:
            remove_enqueue_observer(_boom)
            q.clear("w-t3-boom")

    def test_signal_wired_to_slot_in_init(self):
        """B1 防回归：__init__ 里信号必须连接到槽

        PyQt5 未连接信号 emit 是空操作——缺这条接线时 _on_action_enqueued
        成死代码，空闲期入队无人消费（挂死），且组5 其余用例抓不住
        （它们绕过信号直调槽）。接线发生在实例 __init__，无法离屏实例化
        真 MainWidget，故以源码断言锁接线（照 B1 事故现场的修复行）。
        """
        import inspect

        from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

        source = inspect.getsource(OpenAIChatToolWindow.__init__)
        assert "self._action_enqueued.connect(self._on_action_enqueued, Qt.ConnectionType.QueuedConnection)" in source, (
            "_action_enqueued 信号未连接 _on_action_enqueued 槽：空闲期入队将无人消费（B1 回归）"
        )


# ═══════════════════════════════════════════════════════════════
# 组 6：事件触发（watch 匹配 / repeat 冷却 / max_fires / 模板）
# ═══════════════════════════════════════════════════════════════


class TestEventTrigger:
    def _add(self, s, **over):
        kwargs = dict(
            session_id="s1",
            prompt="成员答完了",
            event="stream_finished",
            watch_kind="session",
            watch_value="s1",
            watch_label="当前会话",
        )
        kwargs.update(over)
        return s.add_event_task(**kwargs)

    def test_once_fires_and_leaves_table(self, fresh_scheduler):
        s = fresh_scheduler
        rec = _SendRecorder(delivered=True)
        _arm(s, rec)
        task = self._add(s, prompt="成员答完了：{response}")
        s._on_event("stream_finished", "w-x", "s1", {"response": "报告已生成"})
        assert len(rec.calls) == 1
        assert "🔔 事件触发" in rec.calls[0][1]
        assert "回复结束" in rec.calls[0][1] and "stream_finished" not in rec.calls[0][1]
        assert "报告已生成" in rec.calls[0][1]
        assert s.list_tasks() == [], "一次性事件任务命中后应出表"
        assert task["id"]

    def test_event_name_mismatch_skips(self, fresh_scheduler):
        s = fresh_scheduler
        rec = _SendRecorder(delivered=True)
        _arm(s, rec)
        self._add(s, event="stream_finished")
        s._on_event("error_occurred", "w-x", "s1", {})
        assert rec.calls == []
        assert len(s.list_tasks()) == 1

    def test_watch_window_mismatch_then_hit(self, fresh_scheduler):
        s = fresh_scheduler
        rec = _SendRecorder(delivered=True)
        _arm(s, rec)
        self._add(s, watch_kind="window", watch_value="w-target", watch_label="窗口 w-target")
        s._on_event("stream_finished", "w-other", "s1", {})
        assert rec.calls == [], "非目标窗口不得触发"
        s._on_event("stream_finished", "w-target", "s1", {})
        assert len(rec.calls) == 1

    def test_session_changed_matches_new_session_id(self, fresh_scheduler):
        s = fresh_scheduler
        rec = _SendRecorder(delivered=True)
        _arm(s, rec)
        self._add(s, event="session_changed", watch_kind="session", watch_value="s-new")
        s._on_event("session_changed", "w1", "s-old", {})
        assert rec.calls == []
        s._on_event("session_changed", "w1", "s-new", {})
        assert len(rec.calls) == 1

    def test_watch_all_hits_any_window(self, fresh_scheduler):
        s = fresh_scheduler
        rec = _SendRecorder(delivered=True)
        _arm(s, rec)
        self._add(s, watch_kind="all", watch_value="", watch_label="所有窗口")
        s._on_event("stream_finished", "w-any", "s-any", {})
        assert len(rec.calls) == 1

    def test_repeat_cooldown_blocks_second_hit(self, fresh_scheduler):
        s = fresh_scheduler
        rec = _SendRecorder(delivered=True)
        _arm(s, rec)
        task = self._add(s, repeat=True, cooldown_seconds=60, max_fires=10)
        s._on_event("stream_finished", "w-x", "s1", {})
        s._on_event("stream_finished", "w-x", "s1", {})
        assert len(rec.calls) == 1, "冷却窗口内重复事件应被抑制"
        with s._lock:
            s._tasks[task["id"]]["last_fire_at"] -= 61.0
        s._on_event("stream_finished", "w-x", "s1", {})
        assert len(rec.calls) == 2

    def test_repeat_max_fires_removes_task(self, fresh_scheduler):
        s = fresh_scheduler
        rec = _SendRecorder(delivered=True)
        _arm(s, rec)
        self._add(s, repeat=True, cooldown_seconds=0, max_fires=2)
        for _ in range(3):
            s._on_event("stream_finished", "w-x", "s1", {})
        assert len(rec.calls) == 2, "max_fires 是硬上限，不得多触发"
        assert s.list_tasks() == []

    def test_undelivered_once_leaves_table(self, fresh_scheduler):
        s = fresh_scheduler
        _arm(s, _SendRecorder(delivered=False))
        self._add(s)
        s._on_event("stream_finished", "w-x", "s1", {})
        assert s.list_tasks() == [], "未送达的一次性事件任务按错过终结"

    def test_response_truncated_to_500(self, fresh_scheduler):
        s = fresh_scheduler
        rec = _SendRecorder(delivered=True)
        _arm(s, rec)
        self._add(s, prompt="{response}")
        s._on_event("stream_finished", "w-x", "s1", {"response": "字" * 900})
        body = rec.calls[0][1]
        assert body.count("字") == 500, "response 占位必须截断 500 字，防上下文爆炸"

    def test_tick_ignores_event_tasks(self, fresh_scheduler):
        s = fresh_scheduler
        rec = _SendRecorder(delivered=True)
        _arm(s, rec)
        self._add(s)
        s.tick(time.monotonic() + 10**6)
        assert rec.calls == [], "事件任务不得被时间 tick 误触发"
        assert len(s.list_tasks()) == 1

    def test_resolve_watch_forms(self, fresh_scheduler):
        s = fresh_scheduler
        assert s.resolve_watch("", "s1")[:3] == ("session", "s1", "当前会话")
        assert s.resolve_watch("*", "s1")[:3] == ("all", "", "所有窗口")
        assert s.resolve_watch("session:abc", "s1")[:2] == ("session", "abc")
        assert s.resolve_watch("window:w1", "s1")[:2] == ("window", "w1")
        assert s.resolve_watch("session:", "s1")[3], "空会话 ID 必须报错"
        assert s.resolve_watch("bogus", "s1")[3], "未知写法必须报错"

    def test_resolve_watch_agent_uses_member_window(self, fresh_scheduler, monkeypatch):
        s = fresh_scheduler
        monkeypatch.setattr(s, "_resolve_agent_window", lambda ident: "w-agent")
        kind, value, label, err = s.resolve_watch("agent:build@w-agent", "s1")
        assert err == ""
        assert (kind, value) == ("session", "w-agent"), "成员标识=会话 id，应按会话匹配"
        assert "build" in label

    def test_resolve_watch_agent_missing_member(self, fresh_scheduler, monkeypatch):
        s = fresh_scheduler
        monkeypatch.setattr(s, "_resolve_agent_window", lambda ident: "")
        _kind, _value, _label, err = s.resolve_watch("agent:ghost", "s1")
        assert "未找到团队成员" in err


# ═══════════════════════════════════════════════════════════════
# 组 7：事件桥接线（backend 信号 → 主线程桥 → 调度器）
# ═══════════════════════════════════════════════════════════════


class _FakeSessionManager:
    def __init__(self, session_id: str):
        self._session_id = session_id

    def get_current_session(self):
        return type("S", (), {"session_id": self._session_id})()


class _FakeWidget:
    def __init__(self, session_id: str, backend):
        self.session_manager = _FakeSessionManager(session_id)
        self.backend = backend


class _FakeBackend(QObject):
    stream_finished = pyqtSignal(str)
    stream_started = pyqtSignal()
    messages_updated = pyqtSignal()
    error_occurred = pyqtSignal(str)
    session_changed = pyqtSignal(str)


class TestEventBridgeWiring:
    def test_ensure_subscriptions_wires_backend_to_task(self, timer_mod, qapp, monkeypatch):
        sched_mod = _scheduler_mod(timer_mod)
        s = sched_mod.TimerScheduler()
        rec = _SendRecorder(delivered=True)
        _arm(s, rec)
        backend = _FakeBackend()
        widget = _FakeWidget("s1", backend)
        reg = type("R", (), {"_window_main_widgets": {"w1": widget}})()

        from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

        monkeypatch.setattr(UIPluginRegistry, "get_instance", classmethod(lambda cls: reg))
        s.add_event_task(
            session_id="s1",
            prompt="答完了：{response}",
            event="stream_finished",
            watch_kind="session",
            watch_value="s1",
            watch_label="当前会话",
        )
        s._ensure_subscriptions()
        assert backend.receivers(backend.stream_finished) == 1
        # 幂等：二次扫描不重复建桥
        s._ensure_subscriptions()
        assert backend.receivers(backend.stream_finished) == 1

        backend.stream_finished.emit("报告内容")
        assert len(rec.calls) == 1, "backend 信号应经桥触达调度器"
        assert "报告内容" in rec.calls[0][1]

        s.stop()
        backend.stream_finished.emit("stop 后")
        assert len(rec.calls) == 1, "stop 后必须断连，事件不得再触发"

    def test_dead_widget_without_backend_skipped(self, timer_mod, qapp, monkeypatch):
        sched_mod = _scheduler_mod(timer_mod)
        s = sched_mod.TimerScheduler()
        reg = type("R", (), {"_window_main_widgets": {"w-dead": object()}})()

        from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

        monkeypatch.setattr(UIPluginRegistry, "get_instance", classmethod(lambda cls: reg))
        s._ensure_subscriptions()
        assert s._find_window("s1") is None
        s.stop()


def test_session_event_signal_drives_background_member_task(timer_mod, qapp, monkeypatch):
    """后台成员会话（非窗口当前会话）的 stream_finished 也应命中 watch=session 任务。"""
    sched_mod = _scheduler_mod(timer_mod)
    s = sched_mod.TimerScheduler()
    rec = _SendRecorder(delivered=True)
    rec.find_window = lambda session_id, window_id="": "w-se"
    _arm(s, rec)

    class _BackendSE(QObject):
        session_event = pyqtSignal(str, str, dict)
        session_changed = pyqtSignal(str)

    backend = _BackendSE()
    widget = _FakeWidget("s-current", backend)
    reg = type("R", (), {"_window_main_widgets": {"w-se": widget}})()
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

    monkeypatch.setattr(UIPluginRegistry, "get_instance", classmethod(lambda cls: reg))
    s.add_event_task(
        session_id="s-member",
        prompt="收到：{response}",
        event="stream_finished",
        watch_kind="session",
        watch_value="s-member",
        watch_label="成员会话",
    )
    s._ensure_subscriptions()
    backend.session_event.emit("s-member", "stream_finished", {"response": "后台完成"})
    assert len(rec.calls) == 1, "后台成员会话事件应触达调度器事件任务"
    assert "后台完成" in rec.calls[0][1]
    s.stop()

def test_session_removal_cancels_only_its_tasks(fresh_scheduler, qapp):
    from plugins.foundation.infra.ui_event_bus import UIEventBus

    scheduler = fresh_scheduler
    scheduler.start()
    try:
        for sid in ("a", "b"):
            scheduler.add_task(sid, "repeat", interval_minutes=30)
        UIEventBus.get_instance().publish("session_removed", session_id="a", window_id="w")
        assert [task["session_id"] for task in scheduler.list_tasks()] == ["b"]
        UIEventBus.get_instance().publish("session_removed", session_id="", window_id="w")
        assert len(scheduler.list_tasks()) == 1
        from drifox_zero.capabilities.registry import CapabilityRegistry

        CapabilityRegistry.get_instance().release_plugin("system-timer")
        UIEventBus.get_instance().publish("session_removed", session_id="b", window_id="w")
        assert len(scheduler.list_tasks()) == 1
    finally:
        scheduler.stop()
