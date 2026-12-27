"""通过现有离屏桌面入口对照两种主运行时，只修改临时应用配置，模型在本机回环。"""

import argparse
import json
from contextlib import contextmanager
from unittest.mock import patch

from tools import verify_zero_stream
from tools.eol_guard import write_text_keep_eol
from tools.fox_audit import runs
from tools.verify_zero_reload import verify


def check(driver, *, scene="stream") -> dict:
    expected = {"stream": 3, "subagent": 1, "context": 2, "handoff": 5}[scene]
    loopback = verify_zero_stream.loopback
    completed = []

    @contextmanager
    def configured(project, root, **kwargs):
        with loopback(project, root, **kwargs):
            path = root / "data/app.config"
            cfg = json.loads(path.read_bytes())
            cfg["LLM"]["AgentRuntime"] = driver
            write_text_keep_eol(path, json.dumps(cfg))
            yield
            db = root / "data/plugin_data/fox-runtime/runs.sqlite3"
            if db.exists():
                completed.extend(r for r in runs(db) if r["status"] == "completed")
            if driver == "fox-runtime":
                assert len(completed) >= expected, "未在 Fox 运行库确认主循环"
            else:
                assert not completed, "内置循环不应产生 Fox 审计"

    with patch.object(verify_zero_stream, "loopback", configured):
        result = verify(
            stream=scene == "stream",
            subagent=scene == "subagent",
            context=scene == "context",
            handoff=scene == "handoff",
        )
    return dict(runtime=driver, completed_fox_runs=len(completed), result=result)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    for mode in ("subagent", "context", "handoff"):
        group.add_argument(f"--{mode}", dest="scene", action="store_const", const=mode, default="stream")
    args = parser.parse_args()
    pair = [check(driver, scene=args.scene) for driver in ("builtin", "fox-runtime")]
    fields = {
        "subagent": ("agent", "received"),
        "context": ("summary", "old", "tool", "steps", "after", "budget"),
        "handoff": ("handoff", "turns", "delivered", "stored", "draft_preserved"),
        "stream": ("delivered", "stored", "im", "im_stored", "parallel_stored", "draft_preserved"),
    }
    for field in fields[args.scene]:
        assert pair[0]["result"][field] == pair[1]["result"][field], field
    print(json.dumps(pair, ensure_ascii=False))
