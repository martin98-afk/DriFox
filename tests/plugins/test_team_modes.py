"""四模式基准的离线验收与作用域。不会启动模型或使用账号。"""

import json

import pytest

from benchmarks.harness import mode_scope, team_modes
from benchmarks.harness.mode_sql import check_query
from benchmarks.harness.mode_tasks import CASES, answer_fields, evaluate
from tools.eol_guard import write_text_keep_eol as write

_QUERY = """WITH r AS ( SELECT order_id, sum(cents) AS total FROM refunds WHERE status='done' GROUP BY order_id )
SELECT c.id, COUNT(o.id), COALESCE(SUM(MAX(0,o.cents-COALESCE(r.total,0))),0)
FROM customers c LEFT JOIN orders o ON o.customer_id=c.id AND o.status='paid'
LEFT JOIN r ON r.order_id=o.id GROUP BY c.id ORDER BY c.id;"""
_CSV = "item,amount\nbook,57\ntea,48\n"


def event(tool, file="", session="p", at=0, **kwargs):
    return {"tool": tool, "session": session, "time": at, "file": file, "ok": True, "sub": False, **kwargs}


def receipts(a="p", b="p", **extra):
    return [
        event("read", "orders.csv", a, 1, **extra),
        event("write", "totals.csv", a, 2, **extra),
        event("read", "orders.csv", b, 3, **extra),
        event("read", "totals.csv", b, 4, **extra),
    ]


def result(**extra):
    return {
        "parent": "p",
        "members": {},
        "sub_finished": [],
        "sub_notices": 0,
        "tasks": [],
        "stop": "idle",
        "answer": json.dumps(CASES["orders"].expected),
        **extra,
    }


def test_read_back_must_follow_last_successful_write():
    events = receipts()
    expected = json.dumps(CASES["orders"].expected)
    good = evaluate("orders", expected, _CSV, events, True)
    assert len(good) == 10 and all(good.values())
    assert sum(evaluate("orders", expected, _CSV, events + [event("write", "totals.csv")], True).values()) == 8
    events[-1]["ok"] = False
    assert not evaluate("orders", expected, _CSV, events, True)["verified_output"]
    assert not evaluate("orders", expected, _CSV.replace("57", "58"), events, True)["book_row"]


def test_last_json_exact_line_and_numeric_values():
    expected = CASES["review"].expected
    events = [event("read", "credits.py"), event("read", "shipping.py")]
    answer = '{"other":999}\n' + json.dumps(expected)
    assert answer_fields(answer, expected) == expected
    assert sum(evaluate("review", answer, "", events, True).values()) == 10
    wrong = answer + "\n" + json.dumps(dict(expected, credits=[9, 26, 6]))
    checks = evaluate("review", wrong, "", events, True)
    assert [k for k, v in checks.items() if not v] == ["credits_line"]
    assert not evaluate("review", answer.replace(", 0,", ", false,"), "", events, True)["shipping_expected"]
    assert not evaluate("review", answer.replace(", 0,", ', "0",'), "", events, True)["shipping_expected"]


def test_sql_hidden_cases_catch_double_count_and_reject_unsafe_statements():
    checks = evaluate(
        "sql",
        json.dumps(CASES["sql"].expected),
        _QUERY,
        [event("read", "schema.sql"), event("write", "report.sql")],
        True,
    )
    assert len(checks) == 10 and all(checks.values())
    bad = check_query(_QUERY.replace("SUM(MAX", "SUM(DISTINCT MAX"))
    assert bad["query_example"] and not bad["query_twins"]
    assert not check_query(_QUERY.replace("sum(cents)", "sum(distinct cents)"))["query_refunds"]
    for query in (
        "",
        "DELETE FROM orders",
        _QUERY + "SELECT 1;",
        "PRAGMA database_list",
        "SELECT load_extension('x')",
        "ATTACH ':memory:' AS b",
    ):
        assert not any(check_query(query).values())


def test_independent_sessions_must_do_work_and_return_both_results():
    data = result()
    ops = (
        [event("create_thread", child=sid) for sid in ("a", "b")]
        + [event("wait_threads")]
        + [event("read_thread", child=sid) for sid in ("a", "b")]
    )
    assert team_modes._mode_ok("single", receipts(), data, "orders")
    assert not team_modes._mode_ok("single", ops + receipts(), data, "orders")
    assert not team_modes._mode_ok("threads", ops + receipts(), data, "orders")
    assert not team_modes._mode_ok("threads", ops[:-1] + receipts("a", "b"), data, "orders")
    assert team_modes._mode_ok("threads", ops + receipts("a", "b"), data, "orders")


def test_two_completed_children_and_work_in_subagent():
    sub = result(sub_finished=["a", "b"], sub_notices=2)
    ops = [event("subagent", child="a", agent="build"), event("subagent", child="b", agent="review")]
    assert team_modes._mode_ok("subagents", ops + receipts(sub=True), sub, "orders")
    assert not team_modes._mode_ok("subagents", ops + receipts(), sub, "orders")
    assert not team_modes._mode_ok("subagents", ops + receipts(sub=True), dict(sub, sub_finished=["a"]), "orders")
    assert not team_modes._mode_ok("subagents", ops + receipts(sub=True), dict(sub, sub_notices=1), "orders")


def test_scoring_quality_dispatch_exit_and_provider_are_independent():
    team = result(
        members={"leader": "p", "build": "a", "review": "b"},
        tasks=[{"owner": role, "status": "completed"} for role in ("build", "review")],
        board_rows=2,
        exit_ok=True,
        restored_agent="build",
    )
    calls = [
        dict(follow_up=False, status=200, model="hy4-flash-free", prompt=100, completion=8, cached=0),
        dict(follow_up=True, status=200, prompt=80, completion=3),
    ]

    def score(data, events, calls=calls):
        return team_modes._outcome("team", "orders", dict(output=_CSV, inputs_preserved=True), data, events, calls)

    good = score(team, receipts("a", "b"))
    assert good["passed"] and good["usage"] == {"prompt": 100, "completion": 8, "cached": 0}
    assert not score(dict(team, exit_ok=False), receipts("a", "b"))["passed"]
    assert not score(dict(team, follow_up=False), receipts("a", "b"))["ui_ok"]
    assert not score(dict(team, former_member_open=False), receipts("a", "b"))["ui_ok"]
    failed = score(team, receipts())
    assert failed["score"] == 10 and not failed["mode_ok"] and not failed["passed"]
    assert not score(team, receipts("a", "b"), [])["passed"]
    assert not score(team, receipts("a", "b"), [dict(calls[0], model="other")])["transport_ok"]
    interrupted = score({"stop": "desktop_error"}, [])
    assert interrupted["score"] is None and not interrupted["passed"]


def test_stream_usage_no_text_or_partial_total():
    raw = b'data: {"model":"hy4-flash-free","choices":[{"delta":{"content":"ignore","tool_calls":[{"function":{"name":"read"}}]}}]}\n\ndata: {"usage":{"prompt_tokens":35,"completion_tokens":4,"prompt_tokens_details":{"cached_tokens":0}}}\n\ndata: [DONE]\n'
    s = team_modes._summarize(raw)
    assert s == dict(model="hy4-flash-free", tools=["read"], prompt=35, completion=4, cached=0)
    assert team_modes._usage([s, {}]) == dict(prompt=None, completion=None, cached=None)


def test_failed_desktop_attempt_leaves_trace_instead_of_success(tmp_path, monkeypatch):
    def broken(**kwargs):
        raise AssertionError("桌面进程异常退出")

    monkeypatch.setattr(team_modes, "verify", broken)
    out = tmp_path / "trial"
    row = team_modes.run("team", "orders", out, {})
    assert not row["passed"] and row["elapsed"] is None and row["score"] is None and row["stop"] == "desktop_error"
    assert (out / "trace.json").is_file()
    with pytest.raises(FileExistsError):
        team_modes.run("team", "orders", out, {})


def test_scope_only_allows_local_sample_and_output(tmp_path, monkeypatch):
    monkeypatch.setattr(mode_scope, "__file__", str(tmp_path / "plugins/system-hooks/hooks/mode_scope.py"))
    write(tmp_path / "case.json", json.dumps(dict(inputs=["orders.csv"], artifact="totals.csv")))

    def allowed(name, **args):
        return mode_scope.hook("PreToolUse", dict(tool_name_native=name, tool_input=args)) == ""

    assert allowed("read", path="orders.csv")
    assert allowed("write", path="totals.csv")
    assert not allowed("read", path="../orders.csv")
    assert not allowed("read", path=str(tmp_path / "orders.csv"))
    assert not allowed("write", path="orders.csv")
    assert not allowed("create_thread", environment="remote")
    assert not allowed("bash", command="echo hello")
    assert not allowed("webfetch")


def test_audit_fixture_recomputed_independently():
    import csv
    from collections import defaultdict

    task = CASES["audit"]
    rows = defaultdict(lambda: defaultdict(list))
    for row in csv.DictReader(task.files["mail.csv"].splitlines()):
        if row["run"] == "x":
            rows[row["id"]][row["event"]].append(int(row["t_ms"]))
    ids = [e for e in rows.values() if "cancel" not in e and e["send"]]
    delays = [min(e["ack"]) - min(e["send"]) for e in ids if e["ack"]]
    actual = set()
    due = set()
    window = pct = 0
    for row in csv.DictReader(task.files["usage.csv"].splitlines()):
        if row["session"] != "s1":
            continue
        i = int(row["seq"])
        window = int(row["window"] or window)
        pct = int(row["pct"] or pct)
        if int(row["used"]) * 100 >= window * pct:
            due.add(i)
        if int(row["compressed"]):
            actual.add(i)
    reference = dict(
        acked=len(delays),
        pending=len(ids) - len(delays),
        extra=sum(max(0, len(e["deliver"]) - 1) for e in ids),
        slowest=max(delays),
        due=len(due),
        missed=len(due - actual),
        early=len(actual - due),
        first_miss=min(due - actual),
    )
    assert reference == task.expected
    reads = [event("read", name) for name in task.files]
    checks = evaluate("audit", json.dumps(reference), "", reads, True)
    assert len(checks) == 10 and all(checks.values())


def test_matrix_runs_each_pair_once_in_reverse_order_and_stops_on_provider_failure(tmp_path, monkeypatch):
    once = list(team_modes._sequence(1))
    seq = list(team_modes._sequence(2))
    assert len(seq) == 2 * len(once)
    assert {(c, m) for _, c, m in once} == {(c, m) for c in CASES for m in team_modes.MODES}
    assert [s[1:] for s in seq[len(once) :]] == [s[1:] for s in reversed(once)]
    calls = []

    def fake(mode, case, out, headers):
        calls.append((mode, case))
        return team_modes._outcome(mode, case, {}, {"stop": "desktop_error", "elapsed": None}, [], [])

    monkeypatch.setattr(team_modes, "run", fake)
    target = tmp_path / "suite"
    assert not team_modes.run_matrix(target, {}, rounds=2)
    assert len(calls) == 1
    assert json.loads((target / "results.json").read_bytes())[0]["stop"] == "desktop_error"
