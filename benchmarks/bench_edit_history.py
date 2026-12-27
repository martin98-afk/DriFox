"""离线回放曾经原样重发的短串。只在临时文本文件中执行，不使用历史路径，不输出正文。"""

import argparse
import json
import re
import sqlite3
import tempfile
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path

from benchmarks.bench_edit_recovery import BASE, versions


def repeated_pairs(database):
    from plugins.session_storage.store.message_log import read_messages, revision

    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        for sid, value in db.execute("SELECT session_id, messages FROM sessions"):
            if head := revision(value):
                yield from _pairs_in_session(read_messages(db, sid, head, recent=0))


def _pairs_in_session(messages):
    calls, groups = {}, defaultdict(list)
    for result in messages:
        for call in result.get("tool_calls") or []:
            fn = call.get("function") or {}
            if fn.get("name") in ("edit", "multi_edit") and call.get("id"):
                calls[call["id"]] = fn.get("arguments")
        if result.get("role") != "tool" or result.get("name") not in ("edit", "multi_edit"):
            continue
        args = calls.get(result.get("tool_call_id"))
        try:
            if isinstance(args, str):
                args = json.loads(args)
        except ValueError:
            continue
        if not isinstance(args, dict) or not isinstance(args.get("path"), str):
            continue
        items = args.get("edits") or [args]
        if isinstance(items, list):
            groups[args["path"]].append((items, result))
    for sequence in groups.values():
        for i, (items, result) in enumerate(sequence):
            if result.get("success"):
                continue
            for number in re.findall(r"#(\d+): 可见范围内未找到 oldString", str(result.get("content"))):
                if not 1 <= int(number) <= len(items):
                    continue
                pair = items[int(number) - 1]
                if not isinstance(pair, dict) or set(pair) != {"oldString", "newString"}:
                    continue
                if not pair["oldString"] or not all(isinstance(s, str) for s in pair.values()):
                    continue
                if any(
                    next_result.get("success") and pair in others for others, next_result in sequence[i + 1 : i + 5]
                ):
                    yield pair


def replay(ft, pairs, compact):
    totals = Counter()
    for pair in pairs:
        with tempfile.TemporaryDirectory() as tmp:
            header = "unrelated_header = 0\n"
            old, new = (pair[k].replace("\r\n", "\n").replace("\r", "\n") for k in ("oldString", "newString"))
            raw = (header + old).encode()
            path = Path(tmp) / "sample.txt"
            path.write_bytes(raw)
            state = {}
            ctx = {"workdir": tmp, "services": {"window_state": {"get": state.get, "set": state.__setitem__}}}
            ft._read_impl(ctx, path=path.name, endline=1)
            failure = ft._edit_impl(ctx, path=path.name, **pair)
            if failure.success or path.read_bytes() != raw:
                raise AssertionError("未读区域发生写入")
            if not failure.data or not failure.data.get("transaction"):
                totals["no_transaction"] += 1
                continue
            ft._read_impl(ctx, path=path.name, startline=2)
            correction = {"id": 1} if compact else {"id": 1, **pair}
            args = dict(
                path=path.name, description="重试", resume=failure.data["transaction"], corrections=[correction]
            )
            result = ft._edit_impl(ctx, **args)
            totals["argument_bytes"] += len(json.dumps(args, ensure_ascii=False, separators=(",", ":")).encode())
            actual = path.read_bytes()
            if result.success and actual == (header + new).encode():
                totals["passed"] += 1
            elif actual != raw:
                totals["wrong"] += 1
            else:
                totals["failed"] += 1
    return dict(totals)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument("--base", default=BASE)
    args = parser.parse_args()
    pairs = list(repeated_pairs(args.database))
    if not pairs:
        raise SystemExit("没有可配对的历史替换项")
    with tempfile.TemporaryDirectory() as tmp:
        report = {arm: replay(ft, pairs, arm == "after") for arm, ft in versions(Path(tmp), args.base).items()}
    print(json.dumps({"pairs": len(pairs), **report}))
    if any(row.get("passed") != len(pairs) for row in report.values()):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
