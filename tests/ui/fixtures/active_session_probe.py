"""用公开池在真实桌面测试当前会话。只加载到测试创建的临时用户目录。"""

import json
import time
from pathlib import Path

from PyQt5.QtCore import QTimer
from PyQt5.QtWidgets import QApplication

from drifox_zero.sdk import pool_for


def verify(pool, base, result):
    case = json.loads((base / "case.json").read_bytes())
    for _ in range(120):
        try:
            active = pool["session.active"]
            snapshot = active("open")
            break
        except RuntimeError, PermissionError, KeyError:
            yield 100
    else:
        raise RuntimeError("未就绪")
    sid = snapshot["session_id"]
    result["opened"] = True
    assert "backend" not in snapshot
    for action, args in [
        ("state", {"session_id": "wrong"}),
        ("draft", {"session_id": sid, "text": "冲突", "expected": "旧"}),
    ]:
        try:
            active(action, **args)
        except ValueError, PermissionError:
            continue
        raise AssertionError(action)
    yield 550
    active("draft", session_id=sid, text="半句草稿", expected="")
    assert active("state", session_id=sid)["draft"] == "半句草稿"
    result["draft"] = True
    assert active("send", session_id=sid, text=case["text"])["accepted"]
    start = time.monotonic()
    while time.monotonic() - start < 8:
        snap = active("open")
        if snap["running"] and snap["request_id"]:
            break
        yield 15
    else:
        raise RuntimeError("未观察到生成")
    rid = snap["request_id"]
    result["running"] = True
    assert not active("stop", session_id=sid, request_id=rid + "-stale")["accepted"]
    events = []
    close = active("events", session_id=sid, callback=events.append)
    close()
    close()
    close = active("events", session_id=sid, callback=events.append)
    while time.monotonic() - start < case["wait"]:
        snap = active("state", session_id=sid)
        if snap.get("stream", {}).get("text"):
            result["partial"] = True
        if not snap["running"] and any(
            case["expect"] in str(m.get("content")) for m in snap["messages"] if m.get("role") == "assistant"
        ):
            break
        yield 30
    else:
        raise RuntimeError("未收到回复")
    close()
    assert snap["draft"] == "半句草稿" and snap["session_id"] == sid and events
    result.update(ok=True, events=len(events), same_session=True, unchanged=True)


def register_ui(registry):
    app = QApplication.instance()
    assert isinstance(app, QApplication) and app.platformName() == "offscreen"
    base = Path(__file__).resolve().parents[3]
    result: dict = {"ok": False}
    steps = verify(pool_for(surface="ui"), base, result)

    def advance():
        try:
            QTimer.singleShot(next(steps), advance)
            return
        except StopIteration:
            pass
        except BaseException:
            import traceback

            result["error"] = traceback.format_exc()[-800:]
        (base / "observation.json").write_bytes(json.dumps(result, ensure_ascii=False).encode())
        app.quit()

    QTimer.singleShot(800, advance)
