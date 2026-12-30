"""用内存模型驱动真实的 Fox 会话线程。"""

from types import SimpleNamespace
from threading import Event

from plugins.conversation_engine.contracts.agent_runtime import RuntimeServices


def make_turn(sid="private-session", *, task="", infer=None, temporary=False):
    return SimpleNamespace(session_id=sid, task=task, infer=infer, temporary=temporary, done=False, cancelled=False)


def run_session(driver, turn, grant=None):
    done = Event()
    errors = []

    def complete(messages, tools):
        turn.audit = session.audit
        usage = turn.infer() if turn.infer else {}
        return dict(text="answer", calls=[], usage=usage or {}, reasoning="")

    def close(error=""):
        turn.done = True
        turn.audit = session.audit
        errors.append(error)
        done.set()

    ports = RuntimeServices(
        lambda e: None, None, None, lambda: turn.cancelled, None, complete, lambda: [], close, lambda *_: {}
    )
    session = driver.create_session(
        dict(
            session_id=turn.session_id,
            turn_id=turn.task,
            temporary=turn.temporary,
            tools=[],
            native=[],
            messages=[{"role": "user", "content": "test"}],
            state={},
            grant=grant,
        ),
        ports,
    )
    session.start()
    assert done.wait(timeout=5)
    session.dispose()
    assert len(errors) == 1
    if errors[0]:
        raise RuntimeError(errors[0])
    return session
