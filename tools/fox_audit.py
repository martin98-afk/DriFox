"""只读查询 Fox 运行记录。默认显示最近 10 次，--run 可检查一次完整的审计轨迹。"""

import argparse
import json
import os
import sqlite3
import zlib
from contextlib import closing
from pathlib import Path

from fox_runtime.governance import reference, unpack_record


def runs(path, *, session=None, run=None, limit=10):
    uri = path.resolve().as_uri() + "?mode=ro"
    sql = "SELECT body FROM runs WHERE 1"
    values = []
    if session:
        sql += " AND session=?"
        values.append(reference(session))
    if run:
        sql += " AND run=?"
        values.append(run)
    with closing(sqlite3.connect(uri, uri=True)) as db:
        for (body,) in db.execute(sql + " ORDER BY seq DESC LIMIT ?", (*values, limit)):
            yield unpack_record(json.loads(zlib.decompress(body)))


def summary(row):
    events = row["events"]
    return dict(
        run=row["run_id"],
        previous=row["parent_run_id"],
        status=row["status"],
        session=row["session"],
        sends=sum(s["stage"] == "send" for s in row["ledgers"]),
        approved=sum(e.get("decision") == "approved" for e in events),
        used=sum(e["kind"] == "lease_consumed" for e in events),
        denied=sum(e.get("decision") == "denied" or e["kind"] == "lease_denied" for e in events),
        evidence_edges=len(row["evidence"]["edges"]),
        strategy=next((e["basis"] for e in events if e["kind"] == "strategy"), None),
        accelerated=next((e["accelerated"] for e in events if e["kind"] == "strategy"), None),
        reused=sum(e["kind"] == "read_reused" for e in events),
        corrected=sum(e["kind"] in ("correction_requested", "tool_correction") for e in events),
        gaps=next((e["missing"] for e in events if e["kind"] == "outcome"), []),
        prior_rejected=any(e["kind"] == "feedback_rejected" for e in events),
        receipt_check=next((e["passed"] for e in events if e["kind"] == "learning"), None),
    )


def main():
    root = Path(os.environ.get("DRIFOX_DATA_DIR") or Path(__file__).resolve().parents[1] / ".drifox")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=root / "plugin_data" / "fox-runtime" / "runs.sqlite3")
    parser.add_argument("--session", help="DriFox 会话 ID")
    parser.add_argument("--run", help="Fox run ID")
    parser.add_argument("--limit", type=int, default=10)
    parser.add_argument("--full", action="store_true", help="展开所有事件、账本和证据")
    args = parser.parse_args()
    if not 1 <= args.limit <= 512:
        parser.error("limit 须在 1 至 512 之间")
    if not args.db.is_file():
        parser.error("没有可读的运行记录。先用 Fox 发送一条普通会话消息，或通过 --db 指定审计库。")
    for record in runs(args.db, session=args.session, run=args.run, limit=args.limit):
        print(json.dumps(record if args.run or args.full else summary(record), ensure_ascii=False))


if __name__ == "__main__":
    main()
