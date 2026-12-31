"""工具回调并发收尾时，只提交一次顺序完整的批次。"""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from types import SimpleNamespace

from plugins.runtime_bridge.execution.delegation import SubAgentExecutor
from plugins.runtime_bridge.execution.runtime_child import run_child
from tests.runtime_probe import runtime_port


def _parallel_results(emit):
    calls = [{"id": cid, "name": "lookup", "arguments": {}} for cid in ("one", "two")]
    emit({"type": "assistant", "calls": calls})
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(emit, {"type": "result", "id": cid, "ok": True, "text": cid}) for cid in ("two", "one")]
        for job in jobs:
            job.result(timeout=5)


def test_runtime_commits_parallel_results_once():
    port = runtime_port([], [], {}, agent_runtime=SimpleNamespace(id="parallel"), checkpoint_tools=True)
    port._session_events = SimpleNamespace(turn_id="turn", review=None, evidence=None)
    port._runtime_audit = lambda: None
    gate = Barrier(2, timeout=3)
    port._observation = SimpleNamespace(assistant=lambda event: None, result=lambda ok: gate.wait())
    checkpoints = []
    port.finished_with_messages.connect(checkpoints.append, mode="direct")
    _parallel_results(port._emit)
    (checkpoint,) = checkpoints
    assert [row["content"] for row in checkpoint] == ["", "one", "two"]
    assert port.get_interrupted_messages() == checkpoint


def test_child_does_not_checkpoint_unfinished_results():
    def create_session(config, services):
        def start():
            _parallel_results(services.emit)
            services.close("")

        return SimpleNamespace(start=start, dispose=lambda: None)

    gate = Barrier(2, timeout=3)
    task = SubAgentExecutor("child", "build", "offline", {}, None, max_iterations=1)
    task._runtime_driver = SimpleNamespace(create_session=create_session)
    task._runtime_grant = SimpleNamespace(audit=SimpleNamespace(result=lambda *args: gate.wait()))
    task._serialize_for_api = lambda rows: SimpleNamespace(messages=rows)
    checkpoints = []
    task.thread_store = SimpleNamespace(checkpoint=lambda tid, history: checkpoints.append(list(history)))
    run_child(task, [], [], {})
    initial, completed = checkpoints
    assert initial == []
    assert [row["content"] for row in completed] == ["", "one", "two"]
