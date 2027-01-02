"""Window-independent, JSON-only presentation for an authorized team view.

Compatibility projector for older Workers without the curated DTO. The
current Worker owns and projects team state in tool_backend; this optional
plugin remains usable on older hosts. This module only projects an already scoped snapshot and never resolves a session or executes an
action. Frontends can render the same feature in any available presentation.
"""
from collections import Counter

FEATURE_ID = "team.members"
VERSION = 1
_STATUS = (
    ("question", "待确认"),
    ("error", "出错"),
    ("streaming", "执行中"),
    ("thinking", "思考中"),
    ("closed", "已关闭"),
    ("replied", "已回复"),
    ("idle", "空闲"),
)


def _text(value):
    return value if isinstance(value, str) else ""


def member_rows(run):
    """Use stable session ids; display names may repeat without merging members."""
    records = []
    seen = set()
    for m in run.get("members", ()):
        if isinstance(m, dict) and _text(m.get("window_id")) and _text(m.get("agent_name")):
            sid = m["window_id"]
            if sid not in seen:
                seen.add(sid)
                records.append(m)
    counts = Counter(_text(m["agent_name"]) for m in records)
    prefixes = Counter((m["agent_name"], m["window_id"][:6]) for m in records)
    states = run.get("states") or {}
    return [
        {
            "window_id": m["window_id"],
            "role": m["agent_name"],
            "name": m["agent_name"] if counts[m["agent_name"]] == 1 else (
                f"{m['agent_name']} · {m['window_id'][:6] if prefixes[(m['agent_name'], m['window_id'][:6])] == 1 else m['window_id']}"
            ),
            "state": _text(states.get(m["window_id"])) or "idle",
        }
        for m in sorted(records, key=lambda row: row["agent_name"] != "leader")
    ]


def _summary(rid, row, members):
    info = row.get("info") or {}
    ids = {m["window_id"] for m in members}
    leader = _text(row.get("leader"))
    if leader not in ids:
        leader = ""
    reply = _text(info.get("reply"))
    states = {m["state"] for m in members}
    state = next((k for k, _ in _STATUS[:4] if k in states), None)
    state = state or ("closed" if not members else "replied" if reply else "idle")
    return {
        "label": _text(info.get("label")) or "团队",
        "reply": reply,
        "number": "#" + (leader[-4:] if leader else rid[:6]),
        "count": len(members),
        "leader": leader,
        "urgent": state in ("question", "error"),
        "status": state,
        "state": dict(_STATUS)[state],
    }


def project(snapshot, session_id):
    """Project only the selected member's run or runs attached to this origin.

    Do not copy membership capability details, arbitrary metadata, or return
    another origin's mail. Legacy worker fields stay intact in the source
    snapshot; this public DTO is additive.
    """
    result = {
        "feature_id": FEATURE_ID, "version": VERSION, "session_id": session_id,
        "run_id": "", "runs": {}, "progress": None,
    }
    if not isinstance(session_id, str) or not session_id or not isinstance(snapshot, dict):
        return result
    current = _text(snapshot.get("run_id"))
    for rid, row in (snapshot.get("runs") or {}).items():
        if not isinstance(rid, str) or not rid or not isinstance(row, dict):
            continue
        members = member_rows(row)
        ids = {m["window_id"] for m in members}
        if current:
            if rid != current or session_id not in ids:
                continue
        elif row.get("origin") != session_id:
            continue
        summary = _summary(rid, row, members)
        if not members and not summary["reply"]:
            continue
        result["runs"][rid] = {
            "members": members, "origin": _text(row.get("origin")),
            "leader": summary["leader"],
            "entry_member": summary["leader"] or next(
                (m["window_id"] for m in row.get("members", ()) if isinstance(m, dict) and _text(m.get("window_id")) in ids),
                "",
            ),
            "summary": summary,
        }
        if rid == current:
            result["run_id"] = rid
    progress = snapshot.get("progress")
    if (isinstance(progress, dict) and result["run_id"] and progress.get("run_id") == result["run_id"]
            and all(type(progress.get(key)) is int and progress[key] >= 0 for key in ("total", "completed", "blocked"))):
        result["progress"] = {"run_id": result["run_id"], **{
            key: progress[key] for key in ("version", "total", "completed", "blocked") if type(progress.get(key)) is int
        }}
    return result


def origin_rows(view):
    return {
        rid: dict(run["summary"])
        for rid, run in sorted(
            view.get("runs", {}).items(),
            key=lambda item: (not item[1]["summary"]["urgent"], not item[1]["summary"]["count"]),
        )
    } if not view.get("run_id") else {}


def presentation(action, *, snapshot=None, session_id=""):
    if action == "describe":
        return {"id": FEATURE_ID, "version": VERSION, "kind": "collection"}
    if action == "project":
        return project(snapshot, session_id)
    raise ValueError("未知团队表现层操作")
