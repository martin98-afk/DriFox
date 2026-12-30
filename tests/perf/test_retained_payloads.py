"""测量历史工具正文和启动预编译队列中的对象。以下数字不等于进程常驻内存。"""

import marshal
import sys
import time
import tracemalloc
from pathlib import Path
from types import CodeType

import pytest

from plugins.conversation_engine.core.conversation.chat_session import ChatSession
from plugins.extension_host.loaders import tool_preflight as prep

pytestmark = pytest.mark.perf


@pytest.mark.parametrize("repeat", [True, False])
def test_restored_tool_payload(repeat):
    def message(index):
        text = f"{0 if repeat else index:04d}".ljust(20_000, "x")
        return {"role": "tool", "content": text, "tool_call_id": str(index), "name": "read"}

    def retained(messages):
        bodies = {id(msg["content"]): msg["content"] for msg in messages}
        return sum(map(sys.getsizeof, bodies.values()))

    raw = [message(i) for i in range(300)]
    start = time.perf_counter()
    restored = ChatSession(messages=raw).messages
    cost = time.perf_counter() - start
    assert [m["content"] for m in raw] == [m["content"] for m in restored]
    assert retained(restored) == retained(raw) // (300 if repeat else 1)
    print(
        f"300 条历史工具输出，重复={repeat}，正文 {retained(raw)} → {retained(restored)} 字节，重建 {cost * 1000:.2f} ms"
    )


def test_startup_compiler_payload():
    root = Path(__file__).resolve().parents[2] / "plugins"
    payloads = []
    remaining = prep._MAX_PENDING_BYTES
    for path in sorted(root.glob("*/ui/*.py")):
        size = path.stat().st_size
        if path.name != "__init__.py" and prep._ISOLATED_CHILD_BYTES <= size <= min(prep._MAX_BYTES, remaining):
            payloads.append(prep._compile_bytes(path.read_bytes(), str(path), sys.flags.optimize))
            remaining -= size
            if len(payloads) >= prep._MAX_BATCH_FILES:
                break
    if not payloads:
        pytest.skip("当前安装没有匹配的 UI 子模块")
    tracing = tracemalloc.is_tracing()
    if not tracing:
        tracemalloc.start()
    try:
        before = tracemalloc.get_traced_memory()[0]
        codes = [marshal.loads(data) for data in payloads]
        expanded = tracemalloc.get_traced_memory()[0] - before
    finally:
        if not tracing:
            tracemalloc.stop()
    assert all(isinstance(code, CodeType) for code in codes)
    times = []
    for data in payloads:
        start = time.perf_counter()
        code = marshal.loads(data)
        times.append((time.perf_counter() - start) * 1000)
        del code
    packed = sum(map(sys.getsizeof, payloads))
    print(
        f"{len(payloads)} 个 UI 子模块，展开对象约 {expanded} 字节，原始字节码 {packed} 字节，"
        f"单次展开 P95 {sorted(times)[int(len(times) * 0.95)]:.2f} ms"
    )
