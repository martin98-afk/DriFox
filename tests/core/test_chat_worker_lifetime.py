# -*- coding: utf-8 -*-
"""Worker 硬性寿命守卫 — MAX_WORKER_LIFETIME_S / MAX_CONTINUATIONS 回归。

修复背景：默认 LoopPolicy（max_rounds=None + stop_hook_injected → CONTINUE）下，
Stop hook 与退出前 hook 队列注入反复 ``continue`` 续命，``run()`` 永不走正常完成
路径 → ``finished`` 永不发出 → executor T6-A 收尾与 engine_session 残留回收均无
触发点（实测单 worker 最长存活 4511s）。

超限保存消息后走错误终态，正常完成信号只用于成功。

阈值三条语义（MAX_WORKER_LIFETIME_S / MAX_CONTINUATIONS 两个参数统一）：
``0`` = 显式关闭限制；正数 = 生效；负数 / 非数字 / nan / inf = 非法，回退默认并
WARNING。此处的 ``0`` 只涉及寿命/续轮，与权限审批路径的 ``0`` 语义无关。

默认取值：总寿命默认 **0（关闭）**，续轮默认 8。墙钟截断会切断正常的多小时任务
（用户实测连续对话在 3600s 被中断），防挂死改由续轮上限独立承担——正常对话到不了
8 次续命，只有 hook 反复 CONTINUE 这条异常路径会触顶。

交互等待默认不限时，显式配置寿命时也要检查超限。
"""

import time
from pathlib import Path

import pytest
from plugins.foundation.infra.dispatch import Worker

_ROOT = Path(__file__).resolve().parents[2]

def _make_worker():
    """__new__ 桩：绕过 __init__，仅初始化运行状态。"""
    worker_cls = pytest.importorskip("plugins.conversation_engine.core.workers.chat_worker").OpenAIChatWorker
    w = worker_cls.__new__(worker_cls)
    Worker.__init__(w)
    return w

# ── 判定函数行为级 ────────────────────────────────────────────────────

def test_reason_empty_for_fresh_stub():
    """干净桩（未跑 run、无 _run_started_at）→ 未超限。"""
    w = _make_worker()
    assert w._worker_lifetime_reason() == ""

def test_reason_empty_when_under_limits():
    """寿命与续轮均在限内 → 空串。"""
    w = _make_worker()
    w._run_started_at = time.monotonic() - 1.0  # 远小于 3600s
    w._continuation_count = 0
    assert w._worker_lifetime_reason() == ""

def test_reason_reports_lifetime_exceeded():
    """总寿命超限 → 返回原因（含「总寿命」）。"""
    w = _make_worker()
    w.MAX_WORKER_LIFETIME_S = 10.0
    w._run_started_at = time.monotonic() - 11.0
    w._continuation_count = 0
    reason = w._worker_lifetime_reason()
    assert reason
    assert "总寿命" in reason

def test_reason_reports_continuation_exceeded():
    """续轮次数超限（> MAX_CONTINUATIONS）→ 返回原因（含「续命」）。"""
    w = _make_worker()
    w._run_started_at = time.monotonic()  # 寿命未超
    w.MAX_CONTINUATIONS = 4
    w._continuation_count = 5
    reason = w._worker_lifetime_reason()
    assert reason
    assert "续命" in reason

def test_reason_boundary_equal_is_not_exceeded(monkeypatch):
    """边界：恰好等于上限不超限（> 语义）。

    monkeypatch time.monotonic 返回确定值：真实 monotonic 两次调用间必有
    微秒级流逝，elapsed 会略大于 100 而稳定翻红（实测踩过），必须消除竞态。
    """
    w = _make_worker()
    w.MAX_WORKER_LIFETIME_S = 100.0
    w._run_started_at = 1000.0
    monkeypatch.setattr("time.monotonic", lambda: 1100.0)  # elapsed 恰等于 100
    w.MAX_CONTINUATIONS = 4
    w._continuation_count = 4
    assert w._worker_lifetime_reason() == ""

def test_reason_zero_threshold_means_disabled():
    """阈值 0 = 显式关闭限制 → 永不超限。"""
    w = _make_worker()
    w.MAX_WORKER_LIFETIME_S = 0.0
    w._run_started_at = time.monotonic() - 10**9  # 极长寿命
    w.MAX_CONTINUATIONS = 0
    w._continuation_count = 10**9
    assert w._worker_lifetime_reason() == ""

def test_zero_lifetime_keeps_continuation_guard(monkeypatch):
    """P0 单边耦合回归：寿命设 0 只关寿命，续轮守卫必须独立生效。

    修复前 `lifetime_s == 0: return ""` 提前返回，连带关掉续轮检查——
    用户只想关寿命，防挂死主守卫被顺手关掉且无任何日志。
    """
    w = _make_worker()
    w.MAX_WORKER_LIFETIME_S = 0.0
    w._run_started_at = time.monotonic() - 10**9  # 寿命维度早已超限，但已关闭
    w.MAX_CONTINUATIONS = 8
    w._continuation_count = 9
    reason = w._worker_lifetime_reason()
    assert reason
    assert "续命" in reason

def test_zero_continuation_keeps_lifetime_guard(monkeypatch):
    """反向组合：续轮设 0 只关续轮，寿命守卫必须独立生效。"""
    w = _make_worker()
    w.MAX_WORKER_LIFETIME_S = 3600.0
    w._run_started_at = 1000.0
    monkeypatch.setattr("time.monotonic", lambda: 5000.0)  # elapsed 4000 > 3600
    w.MAX_CONTINUATIONS = 0
    w._continuation_count = 10**9  # 续轮维度超限，但已关闭
    reason = w._worker_lifetime_reason()
    assert reason
    assert "总寿命" in reason

def test_reason_negative_threshold_falls_back_to_default(monkeypatch):
    """负数阈值 = 非法 → 回退 DEFAULT_WORKER_LIFETIME_S 并留痕。

    默认已改为 0（关闭），故这里显式把回退目标设为 3600，验证「非法 → 回退到默认」
    这条路径本身仍然成立，不随默认值取值而变。确定性时间源：elapsed 固定 4000s。
    """
    w = _make_worker()
    w.DEFAULT_WORKER_LIFETIME_S = 3600.0
    w.MAX_WORKER_LIFETIME_S = -5.0
    w._run_started_at = 1000.0
    monkeypatch.setattr("time.monotonic", lambda: 5000.0)
    w._continuation_count = 0
    reason = w._worker_lifetime_reason()
    assert reason
    assert "总寿命" in reason

def test_reason_nan_inf_threshold_falls_back_to_default(monkeypatch):
    """nan / inf 阈值 = 非法 → 回退默认（不能静默失效）。"""
    for bad in (float("nan"), float("inf")):
        w = _make_worker()
        w.DEFAULT_WORKER_LIFETIME_S = 3600.0
        w.MAX_WORKER_LIFETIME_S = bad
        w._run_started_at = 1000.0
        monkeypatch.setattr("time.monotonic", lambda: 5000.0)
        w._continuation_count = 0
        reason = w._worker_lifetime_reason()
        assert reason, bad
        assert "总寿命" in reason, bad

def test_reason_illegal_falls_back_to_disabled_default(monkeypatch):
    """默认关闭（DEFAULT=0）时，非法值回退后也是关闭，不得意外启用 3600 截断。

    回归背景：默认值从 3600 改为 0 后，若回退分支仍硬编码 3600.0，用户填一个
    非法值反而会重新打开一小时截断——与默认意图相反。
    """
    for bad in (-5.0, float("nan"), float("inf")):
        w = _make_worker()
        w.MAX_WORKER_LIFETIME_S = bad
        w._run_started_at = 1000.0
        monkeypatch.setattr("time.monotonic", lambda: 10**6)
        w._continuation_count = 0
        assert w._worker_lifetime_reason() == "", bad

def test_reason_lifetime_takes_priority():
    """寿命与续轮同时超限 → 报寿命（先查寿命）。"""
    w = _make_worker()
    w.MAX_WORKER_LIFETIME_S = 10.0
    w._run_started_at = time.monotonic() - 11.0
    w.MAX_CONTINUATIONS = 1
    w._continuation_count = 99
    assert "总寿命" in w._worker_lifetime_reason()

# ── 常量与环境变量 ────────────────────────────────────────────────────

def test_default_constants():
    """默认值：总寿命关闭（0 = 不截断）、续轮上限 8（防挂死主守卫仍生效）。

    寿命默认关闭的原因：墙钟截断会切断正常的多小时重构任务（用户实测被切断）。
    防挂死由 MAX_CONTINUATIONS 独立承担：正常对话到不了 8 次续命。
    """
    worker_cls = pytest.importorskip("plugins.conversation_engine.core.workers.chat_worker").OpenAIChatWorker
    assert worker_cls.MAX_WORKER_LIFETIME_S == 0.0
    assert worker_cls.DEFAULT_WORKER_LIFETIME_S == 0.0
    assert worker_cls.MAX_CONTINUATIONS == 8

def test_env_override_and_invalid_fallback(monkeypatch):
    """环境变量覆盖生效；非法值回退默认（import 不得崩溃）。"""
    worker_cls = pytest.importorskip("plugins.conversation_engine.core.workers.chat_worker")
    monkeypatch.setenv("DRIFOX_WORKER_MAX_LIFETIME_S", "120")
    monkeypatch.setenv("DRIFOX_WORKER_MAX_CONTINUATIONS", "2")
    assert worker_cls._env_float("DRIFOX_WORKER_MAX_LIFETIME_S", 0.0) == 120.0
    assert worker_cls._env_int("DRIFOX_WORKER_MAX_CONTINUATIONS", 8) == 2
    monkeypatch.delenv("DRIFOX_WORKER_MAX_LIFETIME_S", raising=False)
    monkeypatch.delenv("DRIFOX_WORKER_MAX_CONTINUATIONS", raising=False)
    assert worker_cls._env_float("DRIFOX_WORKER_MAX_LIFETIME_S", 0.0) == 0.0
    assert worker_cls._env_int("DRIFOX_WORKER_MAX_CONTINUATIONS", 8) == 8

def test_env_float_zero_means_disabled_negative_falls_back(monkeypatch):
    """_env_float 三语义：0 → 0.0（关闭，不回退）；负数 → 非法回退 default。

    若误用 ``val <= 0`` 判非法，用户显式设 0 关闭会被静默改回默认——
    本用例钉死 ``0`` 必须原样通过。
    """
    worker_cls = pytest.importorskip("plugins.conversation_engine.core.workers.chat_worker")
    monkeypatch.setenv("DRIFOX_WORKER_MAX_LIFETIME_S", "0")
    assert worker_cls._env_float("DRIFOX_WORKER_MAX_LIFETIME_S", 0.0) == 0.0
    monkeypatch.setenv("DRIFOX_WORKER_MAX_LIFETIME_S", "-5")
    assert worker_cls._env_float("DRIFOX_WORKER_MAX_LIFETIME_S", 3600.0) == 3600.0

def test_env_float_rejects_non_finite(monkeypatch):
    """nan/inf 能被 float() 接受但会让守卫静默失效（elapsed > nan 恒 False）
    → 必须回退 default。"""
    worker_cls = pytest.importorskip("plugins.conversation_engine.core.workers.chat_worker")
    for bad in ("nan", "inf", "-inf"):
        monkeypatch.setenv("DRIFOX_WORKER_MAX_LIFETIME_S", bad)
        assert worker_cls._env_float("DRIFOX_WORKER_MAX_LIFETIME_S", 3600.0) == 3600.0, bad

def test_env_int_zero_means_disabled_negative_and_garbage_fall_back(monkeypatch):
    """_env_int：0 → 0（关闭）；nan/inf/1.5/abc/-2 → 回退 default。"""
    worker_cls = pytest.importorskip("plugins.conversation_engine.core.workers.chat_worker")
    monkeypatch.setenv("DRIFOX_WORKER_MAX_CONTINUATIONS", "0")
    assert worker_cls._env_int("DRIFOX_WORKER_MAX_CONTINUATIONS", 8) == 0
    for bad in ("nan", "inf", "1.5", "abc", "-2"):
        monkeypatch.setenv("DRIFOX_WORKER_MAX_CONTINUATIONS", bad)
        assert worker_cls._env_int("DRIFOX_WORKER_MAX_CONTINUATIONS", 8) == 8, bad

# ── 接线源码级（守卫必须在标定位置，超限必须走完成序列）──────────────

def _source() -> str:
    return (_ROOT / "plugins" / "conversation_engine" / "core" / "workers" / "chat_worker.py").read_text(encoding="utf-8")

def test_wiring_run_entry_records_lifetime_start():
    """run() 入口初始化 _run_started_at 与 _continuation_count（与 _loop_round_count 同点）。"""
    src = _source()
    anchor = src.index("self._loop_round_count = 0")
    block = src[anchor : anchor + 400]
    assert "self._run_started_at = time.monotonic()" in block
    assert "self._continuation_count = 0" in block

def test_lifetime_failure_reports_error_and_preserves_messages():
    cls = pytest.importorskip("plugins.conversation_engine.core.workers.chat_worker").OpenAIChatWorker
    w = cls(messages=[], session_messages=[], llm_config={"模型名称": "local-test"})
    w.MAX_WORKER_LIFETIME_S = 1
    w._run_started_at = time.monotonic() - 2
    trace = []
    w.finished_with_messages.connect(trace.append)
    w.finished_with_content.connect(trace.append)
    w.error_occurred.connect(trace.append)
    messages = [{"role": "user", "content": "check"}]
    assert w._stop_if_over_limit(messages)
    assert len(trace) == 2 and trace[0] == messages and trace[1].startswith("[timeout] ")


def test_wiring_stop_hook_continue_counts_continuation():
    """Stop hook CONTINUE 分支必须累加 _continuation_count（续命计数入口之一）。"""
    src = _source()
    anchor = src.index("if _lp_decision is LoopDecision.CONTINUE:")
    block = src[anchor : anchor + 300]
    assert "_continuation_count" in block
    assert 'getattr(self, "_continuation_count", 0) + 1' in block

def test_wiring_drain_guard_rejects_when_exceeded():
    src = _source()
    anchor = src.index("if self._drain_pending_hooks_before_exit(current_session_messages):")
    block = src[anchor : anchor + 600]
    assert block.index("_stop_if_over_limit") < block.index("return True")


def test_wiring_question_and_permission_event_waits():
    """两处等待默认按事件唤醒，显式寿命守卫和子工具截止时间均有效。"""
    src = _source()
    question = src.split("while self._pending_answer is None and not self._is_cancelled:")[1][:600]
    permission = src.split("def _wait_frontend_permission(")[1].split("def _sandbox_verdict(")[0]
    assert "_answer_event.wait(timeout=1.0)" in question
    assert "future.result(timeout=wait_s)" in permission
    assert "future.cancel()" in permission
    assert "deadline is None" in permission
    assert "_lifetime_expired()" in question and "_lifetime_expired()" in permission
