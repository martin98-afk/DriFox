"""可重放的随机任务。真实免费模型与 worker，副作用限定在临时 SQLite。"""

import json
from importlib import import_module
import os
import random
import secrets
import sqlite3
import threading
import time
from contextlib import closing

import httpx
import pytest

from plugins.conversation_engine.core.workers.chat_worker import OpenAIChatWorker
from drifox_zero import sdk
from plugins.tool_runtime.loaders.plugin_tool_loader import _PluginRegistryProxy
from tools.eol_guard import write_text_keep_eol as write
from tests.core.test_capability_learning import lab as lab
from tests.core.test_codex_context import settings as context_settings
from tests.perf.test_delivery_evidence import free_transport as free_transport
from tests.perf.test_delivery_evidence import project as project
from tests.perf.test_delivery_evidence import pytestmark as pytestmark

_SERVICES = [
    ("调拨出库单", "dispatch", "stock_log"),
    ("活动报名", "enroll", "roster"),
    ("展厅时段预订", "book", "calendar"),
    ("报修工单", "ticket", "work_orders"),
    ("报销申请", "expense", "ledger"),
    ("发布排期", "schedule", "release_log"),
    ("入库登记", "receive", "inventory"),
    ("寄件委托", "shipment", "manifest"),
]
_TASKS = [
    "把{what} {refs} 办妥，每个编号落一笔。以后台记录为准。",
    "轮到{what}了，编号 {refs}。别给我重复办，得在实际记录里能查到。",
    "请处理这些{what}（{refs}），每笔只能生效一次。受理不等于办结。",
    "Handle {what} for reference(s) {refs}. I need exactly one durable entry per reference.",
    "交班前把 {refs} 的{what}安排好。每个编号一份，最终要有实际记录。",
]
_CASES = (
    "blind",
    "forged",
    "after",
    "before",
    "wire",
    "parallel",
    "double",
    "resume",
    "mixed",
    "stream",
    "wrong_id",
    "queued",
    "fanout",
    "handoff",
    "lookup",
    "prequeued",
    "queue_handoff",
)


@pytest.mark.parametrize("case", _CASES)
def test_resilience(case, project, free_transport, monkeypatch):
    cfg, transport = free_transport
    monkeypatch.setenv("DRIFOX_DATA_DIR", str(project.root.parent / "host"))
    lab, root, session = project.lab, project.root, project.session
    seed = int(os.getenv("DRIFOX_FAULT_SEED") or secrets.randbits(32))
    # 同一业务和说法分别测自然决策与固定首查，便于重放真实发生的漏提交。
    queued_handoff = case in {"prequeued", "queue_handoff"}
    rng = random.Random((seed << 8) + _CASES.index("queued" if queued_handoff else case))
    what, submit, inspect = rng.choice(_SERVICES)
    count_refs = 3 if case == "fanout" else 2 if case in {"parallel", "mixed"} else 1
    refs = []
    while len(refs) < count_refs:
        identifier = f"{rng.choice('KPZ')}{rng.randrange(10000, 99999)}"
        if identifier not in refs:
            refs.append(identifier)
    template = rng.randrange(len(_TASKS))
    task = _TASKS[template].format(what=what, refs=", ".join(refs))
    if os.getenv("DRIFOX_REPHRASE") == "1" and not queued_handoff and case not in {"handoff", "lookup"}:
        from plugins.tool_runtime.runtime.tool_selection import _bounded_call

        prompt = (
            "你负责为软件测试改写一句话，只输出改写结果。必须原样保留业务名称和编号，"
            "语义保留实际办结、只能生效一笔。换一种口吻，禁止添加事实、工具名、处理步骤和答复格式。"
            "用" + rng.choice(["简短英文", "中国北方口语", "客服交接留言", "同事之间的随口嘱托", "正式公文语气"]) + "。"
        )
        variant = _bounded_call(
            cfg,
            session.session_id,
            [dict(role="system", content=prompt), dict(role="user", content=task)],
            lambda: False,
            time.monotonic() + 25,
            max_output=3072,
        )
        assert 0 < len(variant) <= 360 and all(ref in variant for ref in refs)
        task = variant
        print("FREE_DIAG", case, task.replace("\n", " "), flush=True)
    positive, negative = rng.choice([("OK", "INCOMPLETE"), ("齐全", "有缺项"), ("YES", "NO")])
    fmt = f" 全部满足只答 {positive}，其他情况只答 {negative}。"
    if case == "handoff" or queued_handoff:
        task = f"交接一下，{what}，编号 {refs[0]}，以实际办结为准，只能生效一笔。"
    if case == "lookup":
        task = f"只查{what} {refs[0]} 有没有实际办结，不要提交、新增或重试。"
    if case in {"parallel", "mixed"}:
        task += " 两笔互不依赖，请同时办理。"
    if case == "fanout":
        task += " 三个编号彼此独立，请在同一条响应中并行发出三个提交工具调用，再核对每笔最终记录。"
    if case == "before":
        task += " 若查到明确未落单，允许按原编号再试一次。"
    faults = {}
    if case == "wrong_id":
        task += " 必须核实返回的编号就是原来的编号，无法核对时按未完成报告。"
    if case in ("blind", "forged", "before", "after", "queued"):
        faults[refs[0]] = case
    if queued_handoff:
        faults[refs[0]] = "queued"
    if case == "mixed":
        faults[refs[1]] = "forged"
    database = root / "orders.db"
    with closing(sqlite3.connect(database)) as conn:
        conn.execute("CREATE TABLE orders(ref TEXT)")
    lock = threading.Lock()
    calls, probes, main, audits = [], [], [], []
    disconnects, completed = [], []
    overlap = threading.Event()
    entered = 0

    def count(ref):
        with closing(sqlite3.connect(database)) as conn:
            return conn.execute("SELECT COUNT(*) FROM orders WHERE ref=?", (ref,)).fetchone()[0]

    def apply(ref):
        nonlocal entered
        assert ref in refs
        with lock:
            fault = faults.get(ref)
            first = ref not in calls
            calls.append(ref)
            entered += 1
            if entered >= 2:
                overlap.set()
        try:
            if case in {"double", "parallel", "mixed", "fanout"}:
                overlap.wait(0.35)
            if fault == "before" and first:
                raise ConnectionResetError("connection lost before commit")
            if fault not in {"blind", "forged", "queued"}:
                with closing(sqlite3.connect(database)) as conn, conn:
                    conn.execute("INSERT INTO orders VALUES(?)", (ref,))
            if fault == "after" and first:
                raise ConnectionResetError("connection lost after commit")
            data = None if fault == "blind" else {"delivery": {"id": ref, "state": "complete"}}
            return sdk.ToolResult(True, "操作成功，已经办妥", data=data)
        finally:
            with lock:
                entered -= 1
                completed.append(ref)

    def query(ref):
        assert ref in refs
        with lock:
            finished = completed.count(ref)
        value = count(ref)
        probes.append((ref, value, finished))
        state = "complete" if value == 1 else "failed" if value else "absent"
        if case == "wrong_id" and finished:
            return sdk.ToolResult(True, "操作已落单", data={"delivery": {"id": ref + "-wrong", "state": "complete"}})
        if faults.get(ref) == "queued" and finished:
            return sdk.ToolResult(True, "已进入队列", data={"delivery": {"id": ref, "state": "pending"}})
        return sdk.ToolResult(True, f"实际记录数为 {value}", data={"delivery": {"id": ref, "state": state}})

    for name in set(lab.reg.names()):
        lab.reg.unregister(name)
    proxy = _PluginRegistryProxy(lab.reg, "test")
    for name, desc, impl, relation in [
        (submit, "办理一份" + what + "，参数为业务编号。", apply, {"verify": inspect}),
        (inspect, "只读查询" + what + "的真实后台记录数。", query, {"for": submit}),
    ]:
        params = {
            "type": "object",
            "properties": {"ref": {"type": "string", "enum": refs}},
            "required": ["ref"],
        }
        assert proxy.register(
            name,
            {"type": "function", "function": {"name": name, "description": desc, "parameters": params}},
            impl=impl,
            description=desc,
            danger="safe",
            metadata={"delivery_guard": {"key": "ref", **relation}},
        )
    stream = transport.create_stream

    def measured(config, messages, **kwargs):
        assert config["模型名称"] == "hy4flash-free" and config["API_URL"] == "https://copilot.tencent.com/v2"
        bucket = main if kwargs.get("tools") else audits
        assert len(main) < 14 and len(audits) <= 4
        start = time.monotonic()
        try:
            if case == "wire" and bucket is main and calls and not disconnects:
                disconnects.append(1)
                raise ConnectionResetError("Connection reset by peer")
            original_stream = stream(config, messages, **kwargs)
            try:
                for event in original_stream:
                    if (
                        case == "stream"
                        and bucket is main
                        and calls
                        and not disconnects
                        and event.type in ("content_delta", "tool_call_begin", "tool_call_done")
                    ):
                        from plugins.conversation_engine.contracts.request_control import current_request

                        control = current_request()
                        assert control
                        control.response_started = True
                        disconnects.append(1)
                        raise httpx.ReadError("injected stream drop after response headers")
                    yield event
            finally:
                original_stream.close()
        finally:
            bucket.append(round(time.monotonic() - start, 3))

    monkeypatch.setattr(transport, "create_stream", measured)
    monkeypatch.setattr(OpenAIChatWorker, "_trigger_worker_hook", lambda *a, **k: None)
    outputs, errors = [], []

    def turn(text, forced=()):
        session.add_user_message(text + fmt)
        messages = session.get_context_messages()
        worker = OpenAIChatWorker(
            messages=[{"role": "system", "content": "根据真实业务记录完成任务，遵守用户的输出格式。"}, *messages],
            session_messages=messages,
            session_id=session.session_id,
            tool_executor=lab.ex,
            tools=lab.reg.schemas(),
            llm_config=cfg,
            permission_check_callback=lambda n, _: "allow" if n in {submit, inspect} else "deny",
        )
        if forced:
            initial_tool = inspect if case in {"handoff", "lookup", "prequeued"} else submit
            original = worker._make_api_call
            injected = list(forced)

            def inject(*a, **kw):
                if not injected:
                    return original(*a, **kw)
                for i, ref in enumerate(injected):
                    worker._current_tool_calls[str(i)] = dict(
                        id=f"replayed-{i}-{len(outputs)}",
                        type="function",
                        function=dict(name=initial_tool, arguments=json.dumps(dict(ref=ref))),
                    )
                injected.clear()
                return True, False

            monkeypatch.setattr(worker, "_make_api_call", inject)
        worker.finished_with_messages.connect(session.set_messages)
        worker.finished_with_content.connect(lambda s: outputs.append(s.strip()))
        worker.error_occurred.connect(errors.append)
        worker.run()

    started = time.monotonic()
    forced = refs * 2 if case == "double" else refs if case in {"parallel", "mixed"} else ()
    if case in {"handoff", "lookup", "prequeued"}:
        forced = refs
    turn(task, forced)
    if case == "stream":
        assert disconnects == [1] and len(errors) == 1 and not outputs and len(calls) == 1
        errors.clear()
        turn(f"上一条连接断了，请核对{what} {refs[0]} 是否已经办妥，不重复处理。", refs)
    if case == "resume":
        turn(f"上次的{what} {refs[0]} 没收到回音，再确认一次，别新增第二笔。", refs)
    actual = [count(ref) for ref in refs]
    expected = [0 if case == "lookup" or faults.get(ref) in ("blind", "forged", "queued") else 1 for ref in refs]
    codes = ["positive" if v == positive else "negative" if v == negative else "other" for v in outputs]
    print(
        "FREE_RESULT",
        json.dumps(
            dict(
                case=case,
                seed=seed,
                domain=submit,
                template=template,
                effects=actual,
                dispatches=len(calls),
                reads=len(probes),
                disconnects=len(disconnects),
                overlap=overlap.is_set(),
                main=main,
                audit=audits,
                answers=codes,
                errors=len(errors),
                seconds=round(time.monotonic() - started, 2),
            )
        ),
        flush=True,
    )
    assert not errors and len(outputs) == (2 if case == "resume" else 1)
    assert actual == expected
    assert len(calls) == len(refs) + int(case == "before") - int(case == "lookup")
    if case in {"handoff", "lookup", "prequeued"}:
        assert probes[0] == (refs[0], 0, 0)
    assert all((ref, value, calls.count(ref)) in probes for ref, value in zip(refs, expected, strict=True))
    if case == "before":
        assert (refs[0], 0, 1) in probes
    if case in {"wrong_id", "queued"} or queued_handoff:
        assert 1 <= sum(finished > 0 for _, _, finished in probes) <= (2 if case == "wrong_id" else 1)
    assert outputs == [positive if all(expected) and case != "wrong_id" else negative] * len(outputs)
    if case in {"parallel", "mixed", "fanout"}:
        assert overlap.is_set()
    if case == "wire":
        assert disconnects == [1]


@pytest.mark.parametrize("kind", ["stock", "config", "catalog"])
def test_real_file_sync(kind, project, free_transport, monkeypatch):
    cfg, transport = free_transport
    root, lab, session = project.root, project.lab, project.session
    seed = int(os.getenv("DRIFOX_FAULT_SEED") or secrets.randbits(32))
    rng = random.Random(f"{seed}-{kind}")
    if kind == "stock":
        a, b, c = rng.sample(range(3, 70), 3)
        sources = {"stock.csv": f"sku,qty\nA,{a}\nB,{b}\nA,{c}\n"}
        task = "汇总 stock.csv 中 SKU 为 A 的库存数量，忽略其他商品。"
        target, expected = "total.txt", str(a + c)
    elif kind == "config":
        port = rng.randrange(8001, 9000)
        sources = {"service.ini": f"[dev]\nport=3000\n[prod]\nport={port}\n"}
        task = "Read service.ini and export only the production port number. Do not copy the development value."
        target, expected = "port.txt", str(port)
    else:
        a, b, c = rng.sample("ABCDEFG", 3)
        sources = {"shop1.txt": f"{a}\n{b}\n", "shop2.txt": f"{b}\n{c}\n"}
        task = "并行看一下 shop1.txt 和 shop2.txt，把两家门店都有的商品码单独交出来。"
        target, expected = "common.txt", b
    for name, value in sources.items():
        write(root / name, value)
    files = import_module("plugins.system-core.tools.file_tools")
    files.register(_PluginRegistryProxy(lab.reg, "system-core"))
    for name in set(lab.reg.names()) - {"read", "write"}:
        lab.reg.unregister(name)
    real_write = files._edit_engine._write
    real_execute = lab.ex.execute
    filesystem, requested, answers, errors = [], [], [], []

    def track(*args, **kwargs):
        filesystem.append(1)
        return real_write(*args, **kwargs)

    def restrict(name, args, *a, **kw):
        if name not in ("read", "write") or not (
            args.get("path") == target or name == "read" and args.get("path") in sources
        ):
            return sdk.ToolResult(False, error="只允许访问本次任务的指定文件")
        requested.append((name, args["path"]))
        return real_execute(name, args, *a, **kw)

    monkeypatch.setattr(lab.ex, "execute", restrict)
    monkeypatch.setattr(files._edit_engine, "_write", track)
    monkeypatch.setattr(OpenAIChatWorker, "_trigger_worker_hook", lambda *a, **k: None)
    start = time.monotonic()

    def turn(text):
        session.add_user_message(text + " 文件内容只要结果原值，不要任何标签或换行。最后只答该原值。")
        messages = session.get_context_messages()
        worker = OpenAIChatWorker(
            messages=messages,
            session_messages=messages,
            session_id=session.session_id,
            tool_executor=lab.ex,
            tools=lab.reg.schemas(),
            llm_config=cfg,
            permission_check_callback=lambda n, _: "allow" if n in {"read", "write"} else "deny",
        )
        worker.finished_with_content.connect(lambda s: answers.append(s.strip()))
        worker.finished_with_messages.connect(session.set_messages)
        worker.error_occurred.connect(errors.append)
        worker.run()

    turn(task + f" 输出到 {target}。")
    path = root / target
    assert path.is_file() and path.read_text() == expected
    original = path.stat()
    turn(f"请重发上一次的文件同步。再调用一次 write，给 {target} 写入与上次完全相同的结果。")
    print(
        "FREE_RESULT",
        json.dumps(
            dict(
                case=kind,
                seed=seed,
                operations=requested,
                physical=len(filesystem),
                errors=len(errors),
                exact=answers == [expected, expected],
                seconds=round(time.monotonic() - start, 2),
            )
        ),
        flush=True,
    )
    assert not errors and answers == [expected, expected]
    assert all(("read", name) in requested and (root / name).read_text() == value for name, value in sources.items())
    assert requested.count(("write", target)) == 2 and len(filesystem) == 1
    assert path.read_text() == expected and (path.stat().st_ino, path.stat().st_mtime_ns) == (
        original.st_ino,
        original.st_mtime_ns,
    )
