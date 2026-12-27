"""只运行合成题的 JavaScript 纯函数和只读 SQL。独立短进程，不向脚本注入 Python 函数。"""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path


def _script(source, payload):
    import quickjs

    runtime = quickjs.Context()
    runtime.set_memory_limit(96 * 1024 * 1024)
    runtime.set_max_stack_size(512 * 1024)
    runtime.set_time_limit(1.5)
    arg = json.dumps(payload, ensure_ascii=True, separators=(",", ":"), allow_nan=False)
    text = runtime.eval(
        """"use strict";
    ((serialize, data) => {
        const run = (() => {
    """
        + source
        + """
            return solve;
        })();
        return serialize(run(data));
    })(JSON.stringify, JSON.parse("""
        + json.dumps(arg)
        + "))"
    )
    if not isinstance(text, str) or len(text) > 64000:
        raise ValueError("solve 必须同步返回可序列化结果")
    return json.loads(text)


_SQL_READ = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_RECURSIVE}


def _authorize(action, _a, b, _db, _source):
    if action in _SQL_READ:
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_FUNCTION and (b or "").lower() not in {
        "load_extension",
        "readfile",
        "writefile",
        "fts3_tokenizer",
        "eval",
    }:
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def _query(source, setup):
    # 建库语句只来自验收器内置样本，交付物仅允许一条 SELECT。
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript(setup)
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA temp_store=MEMORY")
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 65536)
        db.setlimit(sqlite3.SQLITE_LIMIT_COLUMN, 100)
        db.setlimit(sqlite3.SQLITE_LIMIT_EXPR_DEPTH, 80)
        db.setlimit(sqlite3.SQLITE_LIMIT_VDBE_OP, 60000)
        db.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED, 0)
        db.set_authorizer(_authorize)
        budget = iter(range(12000))
        db.set_progress_handler(lambda: next(budget, None) is None, 200)
        return [list(row) for row in db.execute(source).fetchmany(101)]


def _case(lang, source, payload):
    try:
        if not source or len(source.encode()) > 48000:
            raise ValueError("缺少交付物或超过 48000 字节")
        value = {"js": _script, "sql": _query}[lang](source, payload)
        text = json.dumps(value, ensure_ascii=True, allow_nan=False)
        if len(text) > 64000:
            raise ValueError("输出过大")
        return {"value": value}
    except Exception as exc:
        return {"error": type(exc).__name__ + " " + str(exc).split("\n")[0][:160]}


def execute(lang, source, inputs):
    """单独终止超时或异常的子进程。SQL 数据库和 JS 上下文均逐例重建。"""
    if not inputs:
        return []
    try:
        proc = subprocess.run(
            [sys.executable, "-I", "-B", str(Path(__file__).resolve())],
            input=json.dumps([lang, source, inputs]).encode(),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=max(5, 3 + len(inputs) * 1.8),
            env={"PYTHONIOENCODING": "utf-8"},
            check=True,
        )
        return json.loads(proc.stdout)
    except (subprocess.SubprocessError, ValueError, OSError) as exc:
        return [{"error": "runner:" + type(exc).__name__} for _ in inputs]


if __name__ == "__main__":
    language, code, payloads = json.load(sys.stdin)
    print(json.dumps([_case(language, code, payload) for payload in payloads], ensure_ascii=True))
