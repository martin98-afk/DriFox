"""长文件流式写入和多行替换的进度成本。定时点与最终统计分开断言。"""

import json
from statistics import median
from time import perf_counter_ns

import pytest

from plugins.tool_backend.execution.tool_arg_lines import StreamingLineCounter


class _Snapshot:
    def __init__(self, before: str):
        self.rows = before.splitlines()

    def original(self, _args, _item):
        return self.rows


def _case(mode: str, size=3000):
    before = "".join(f'    field_{i} = "注释 {i}"\r\n' for i in range(size))
    text = before.replace(f"注释 {size // 2}", "修改过的内容")
    if mode == "write":
        args = {"path": "demo.py", "content": text}
        snap = _Snapshot(before)
    else:
        args = {"path": "demo.py", "oldString": before, "newString": text}
        snap = None
    raw = json.dumps(args, ensure_ascii=False)
    return snap, [raw[i : i + 32] for i in range(0, len(raw), 32)]


def _replay(cls, mode, snap, chunks):
    counter = cls(mode, snap)
    frames = []
    for i, chunk in enumerate(chunks):
        counter.feed(chunk)
        if i % 16 == 0:
            frames.append(counter.lines)
    assert counter.complete
    frames.append(counter.lines)
    return frames


@pytest.mark.perf
@pytest.mark.parametrize("mode", ["write", "edit"])
def test_progress_replay(mode):
    snap, chunks = _case(mode)
    samples = []
    for _ in range(6):
        start = perf_counter_ns()
        frames = _replay(StreamingLineCounter, mode, snap, chunks)
        samples.append((perf_counter_ns() - start) / 1e6)
        assert frames[0] == (0, 0)
        assert frames[-1] == (1, 1)
    print(f"{mode} chunks={len(chunks)} frames={len(frames)} median_ms={median(samples[1:]):.3f}")
