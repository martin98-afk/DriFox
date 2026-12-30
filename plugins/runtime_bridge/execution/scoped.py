"""短期独立会话。运行时驱动推理和工具循环，调用方限定可用操作及回合预算。"""

from copy import deepcopy
from threading import Event, Lock
from uuid import uuid4

from drifox_zero import turns

from ..dependencies import agent_runtime_api, agent_runtime_registry_api, inference


def run_scoped(*args, agent_runtime="", **kwargs):
    driver = agent_runtime_registry_api.resolve_runtime(None, override=agent_runtime)
    version = turns.current() or turns.begin_dispatch()
    if version is None:
        raise RuntimeError("正在更新运行时，请稍后重试")
    return version.run(_run, driver, *args, **kwargs)


def _run(driver, session_id, messages, tools, *, config, complete, invoke, cancelled, max_requests, plan_batch=None):
    schemas = deepcopy([tool.get("function", tool) for tool in tools])
    allowed = {schema["name"] for schema in schemas}
    pending = {}
    finished = Event()
    lock = Lock()
    error = ""
    failure = None
    requests = 0
    settled = False

    def close(reason=""):
        nonlocal error
        error = reason
        finished.set()

    def stopped():
        return finished.is_set() or cancelled() or failure is not None

    def request(current, _schemas):
        nonlocal requests, failure, settled
        with lock:
            try:
                if stopped() or settled or requests >= max_requests:
                    raise ValueError("已达到本次会话的请求上限")
                requests += 1
                pending.clear()
                response = complete(current, requests)
                for call in response["calls"]:
                    cid = call["id"]
                    if not cid or cid in pending:
                        raise ValueError("工具调用标识缺失或重复")
                    pending[cid] = (call["name"], deepcopy(call["arguments"]))
                if pending and plan_batch is not None and getattr(driver, "parallel_tool_calls", False) is True:
                    plan_batch(response["calls"])
                settled = not pending
                return response
            except Exception as exc:
                failure = exc
                raise

    def external(cid, name, args):
        nonlocal failure
        # 只保护一次性授权的校验与消费。交互由调用方按自身的审批域互斥。
        with lock:
            if stopped() or name not in allowed or pending.get(cid) != (name, args):
                return dict(ok=False, content="工具调用不在本轮授权范围内")
            del pending[cid]
        try:
            return invoke(cid, name, args)
        except Exception as exc:
            with lock:
                failure = exc
            raise

    services = agent_runtime_api.RuntimeServices(
        emit=lambda event: None,
        invoke=external,
        authorize=lambda *_: dict(ok=False, content="独立会话未开启原生工具"),
        cancelled=stopped,
        model_info=lambda: inference.model_info(config),
        complete=request,
        pending=list,
        close=close,
        hook=lambda *_: {},
    )
    session = driver.create_session(
        dict(
            session_id=session_id,
            turn_id=uuid4().hex,
            temporary=True,
            messages=deepcopy(messages),
            tools=schemas,
            native=[],
            state={},
            cwd="",
        ),
        services,
    )
    try:
        session.start()
        while not finished.wait(0.1):
            if stopped():
                session.interrupt()
                break
        if failure is not None:
            raise failure
        if not cancelled() and (error or not settled):
            raise RuntimeError(error or "运行时未完成本次会话")
    finally:
        finished.set()
        session.dispose()
