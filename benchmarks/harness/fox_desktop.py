"""通过现有离屏桌面入口对照两种主运行时，只修改临时应用配置，模型在本机回环。"""

import argparse
import json
from contextlib import contextmanager
from unittest.mock import patch

from tools import verify_zero_stream
from benchmarks.harness.reference_driver import install_reference
from tools.eol_guard import write_text_keep_eol
from tools.fox_audit import runs
from tools.verify_zero_reload import verify


def check(driver, *, scene="stream") -> dict:
    expected = {"stream": 3, "subagent": 1, "context": 2, "handoff": 5, "team": 4}[scene]
    loopback = verify_zero_stream.loopback
    completed = []
    use_default = driver == "fox-runtime" and scene == "stream"

    @contextmanager
    def configured(project, root, **kwargs):
        with loopback(project, root, **kwargs):
            install_reference(root / "data")
            path = root / "data/app.config"
            cfg = json.loads(path.read_bytes())
            # 子任务专门检查单会话覆盖全局，且两个方向都要成立。
            opposite = "benchmark-reference" if driver == "fox-runtime" else "fox-runtime"
            if use_default:
                cfg["LLM"].pop("AgentRuntime", None)
            else:
                cfg["LLM"]["AgentRuntime"] = opposite if scene == "subagent" else driver
            write_text_keep_eol(path, json.dumps(cfg))
            if scene == "subagent":
                write_text_keep_eol(root / "verify-runtime", driver)
                manifest = root / "data/plugins/zero-loopback/.drifox-plugin/plugin.json"
                probe = json.loads(manifest.read_bytes())
                probe["capabilities"].extend(
                    (
                        "service.fox-runtime:summary",
                        "service.fox-runtime:hooks",
                        "service.fox-runtime:subscribe",
                        "service.fox-runtime:lineage",
                    )
                )
                write_text_keep_eol(manifest, json.dumps(probe))
            yield
            db = root / "data/plugin_data/fox-runtime/runs.sqlite3"
            if db.exists():
                completed.extend(r for r in runs(db, limit=512) if r["status"] == "completed")
            if driver == "fox-runtime":
                assert len(completed) >= expected, "未在 Fox 运行库确认主循环"
                if scene == "team":
                    assert len({r["session"] for r in completed}) >= 4, "需要多个成员会话的运行证据"
            else:
                assert not completed, "测试基准不应产生 Fox 审计"

    with patch.object(verify_zero_stream, "loopback", configured):
        result = verify(
            stream=scene == "stream",
            subagent=scene == "subagent",
            context=scene == "context",
            team=scene == "team",
            handoff=scene == "handoff",
        )
    if scene == "subagent":
        if driver == "fox-runtime":
            parent, child = result["parent"], result["child"]
            assert parent and child and child["status"] == "completed", result
            assert parent["run_id"] != child["run_id"] and child["steps"] == 2, result
            assert result["lineage"]["delegated_by"] == parent["run_id"], result
            assert result["subscribed"][0] == "run_start" and result["subscribed"][-1] == "run_end", result
            events = [row["event"] for row in child["events"]]
            assert events[0] == "delegation_start" and events[-1] == "delegation_end", events
            assert events.count("before_tool") == events.count("after_tool") == 1, events
        else:
            assert all(not result[k] for k in ("parent", "child", "subscribed", "lineage")), result
    return dict(
        runtime=driver,
        runtime_source="default" if use_default else "session" if scene == "subagent" else "config",
        completed_fox_runs=len(completed),
        fox_sessions=len({r["session"] for r in completed}),
        result=result,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    for mode in ("subagent", "context", "handoff", "team"):
        group.add_argument(f"--{mode}", dest="scene", action="store_const", const=mode, default="stream")
    args = parser.parse_args()
    pair = [check(driver, scene=args.scene) for driver in ("benchmark-reference", "fox-runtime")]
    fields = {
        "subagent": ("agent", "received"),
        "team": (
            "team",
            "tools",
            "board",
            "members",
            "templates",
            "slash_commands",
            "disband",
            "cross_team",
            "leader_review",
        ),
        "context": ("summary", "old", "tool", "steps", "after", "budget"),
        "handoff": ("handoff", "turns", "delivered", "stored", "draft_preserved"),
        "stream": ("delivered", "stored", "im", "im_stored", "parallel_stored", "draft_preserved"),
    }
    for field in fields[args.scene]:
        assert pair[0]["result"][field] == pair[1]["result"][field], field
    print(json.dumps(pair, ensure_ascii=False))
