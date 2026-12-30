"""Fox 回合的并发审计与异常路径都不能在后台持有已结束回合的文件。"""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from plugins.conversation_engine.contracts.agent_runtime import AgentStep, AgentTurn
from plugins.conversation_engine.registries.agent_runtime_registry import AgentRuntimeRegistry, runtime_options


@pytest.fixture
def driver():
    runtime_options()
    return AgentRuntimeRegistry.get_instance().drivers()["fox-runtime"]


def test_overlapping_turns_hold_archive_until_last_exit(driver, tmp_path):
    module = driver.run.__func__.__globals__
    acquire = module["_archive"]
    path = tmp_path / "overlap.sqlite3"
    entered, finish = Event(), Event()

    def concurrent_turn():
        with acquire(path) as other:
            entered.set()
            assert finish.wait(10)
            assert other.previous("session") == ""
            return other

    with ThreadPoolExecutor(max_workers=1) as pool:
        try:
            with acquire(path) as first:
                future = pool.submit(concurrent_turn)
                assert entered.wait(10)
                assert first.previous("session") == ""
            # 发起回合先结束，另一个回合仍可读取。
            assert first.previous("session") == ""
        finally:
            finish.set()
        assert future.result(timeout=10) is first
    assert path not in module["_archives"]
    with pytest.raises(sqlite3.ProgrammingError):
        first.previous("session")
    with acquire(path) as reopened:
        assert reopened is not first and reopened.previous("session") == ""


@pytest.mark.parametrize("fail", [False, True])
def test_archive_released_even_when_turn_is_retained(driver, tmp_path, monkeypatch, fail):
    module = driver.run.__func__.__globals__
    path = tmp_path / "plugin_data" / driver.id / "runs.sqlite3"
    monkeypatch.setitem(module, "caps_for", lambda cap, **_: tmp_path if cap == "storage.data_dir" else None)

    def infer():
        if fail:
            raise RuntimeError("model interrupted")
        return AgentStep("answer")

    turn = AgentTurn("test-session", infer, lambda: False, lambda: False, lambda: False)
    if fail:
        with pytest.raises(RuntimeError):
            driver.run(turn)
    else:
        driver.run(turn)
        assert turn.done
    assert path.exists() and path not in module["_archives"]
    assert turn.audit and turn.audit.closed
    with pytest.raises(sqlite3.ProgrammingError):
        turn.audit.journal.previous("test-session")
    with module["_archive"](path) as reopened:
        assert reopened.previous("test-session") == turn.audit.run_id


def test_cannot_open_archive_does_not_block_chat_or_poison_next_turn(driver, tmp_path, monkeypatch):
    module = driver.run.__func__.__globals__
    path = tmp_path / "plugin_data" / driver.id / "runs.sqlite3"
    monkeypatch.setitem(module, "caps_for", lambda cap, **_: tmp_path if cap == "storage.data_dir" else None)

    def broken(*_, **kwargs):
        raise sqlite3.OperationalError("read only")

    with monkeypatch.context() as patch:
        patch.setitem(module, "RunJournal", broken)
        turn = AgentTurn("test-session", lambda: AgentStep("answer"), lambda: False, lambda: False, lambda: False)
        driver.run(turn)
        assert turn.done and path not in module["_archives"]
    with module["_archive"](path) as recovered:
        assert recovered.previous("test-session") == ""


def test_failed_archive_initialization_closes_new_connection(driver, tmp_path, monkeypatch):
    module = driver.run.__func__.__globals__
    acquire = module["_archive"]
    path = tmp_path / "unavailable.sqlite3"
    opened = []
    connect = sqlite3.connect

    class FailingConnection(sqlite3.Connection):
        def execute(self, sql, *args, **kwargs):
            if "CREATE TABLE" in sql:
                raise sqlite3.OperationalError("模拟建表失败")
            return super().execute(sql, *args, **kwargs)

    def fail_schema(*args, **kwargs):
        conn = connect(*args, **kwargs, factory=FailingConnection)
        opened.append(conn)
        return conn

    with monkeypatch.context() as patch:
        patch.setattr(sqlite3, "connect", fail_schema)
        # 工作线程的异常可能由 Future 保留，关闭连接不应依赖异常和调用栈被回收。
        with pytest.raises(sqlite3.OperationalError, match="模拟建表失败") as failure, acquire(path):
            pytest.fail("初始化失败不应发布新连接")
    assert failure.value.__traceback__ is not None
    assert path not in module["_archives"]
    (conn,) = opened
    with pytest.raises(sqlite3.ProgrammingError):
        conn.execute("SELECT 1")
    with acquire(path) as journal:
        assert journal.previous("session") == ""
