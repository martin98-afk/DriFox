"""SQLite 交付题。只在内存库执行一条受限的只读查询。隐藏数据留在评测进程。"""

from __future__ import annotations

import sqlite3
from contextlib import closing

_SCHEMA = """CREATE TABLE customers(id INTEGER PRIMARY KEY, name TEXT NOT NULL);
CREATE TABLE orders(id INTEGER PRIMARY KEY, customer_id INTEGER, status TEXT, cents INTEGER);
CREATE TABLE refunds(id INTEGER PRIMARY KEY, order_id INTEGER, status TEXT, cents INTEGER);
"""
SAMPLE = (
    _SCHEMA
    + """INSERT INTO customers VALUES(1,'Li'),(2,'Li'),(3,'Wu'),(4,'Mo');
INSERT INTO orders VALUES(10,1,'paid',1000),(11,1,'paid',350),(12,2,'paid',1000),(13,3,'cancelled',210);
INSERT INTO refunds VALUES(90,10,'done',180),(91,10,'done',70),(92,10,'pending',65),(93,12,'done',1200);
"""
)

# 每个断言都核对三列、顺序及行数。重复金额可抓出 SUM(DISTINCT amount) 误用。
CASES = {
    "example": (SAMPLE, [(1, 2, 1100), (2, 1, 0), (3, 0, 0), (4, 0, 0)]),
    "empty": (_SCHEMA + "INSERT INTO customers VALUES(105,'A'),(6,'B');", [(6, 0, 0), (105, 0, 0)]),
    "twins": (
        _SCHEMA
        + """INSERT INTO customers VALUES(5,'Neo'),(33,'Neo');
        INSERT INTO orders VALUES(2,5,'paid',31),(3,5,'paid',31),(4,33,'paid',25);
        """,
        [(5, 2, 62), (33, 1, 25)],
    ),
    "refunds": (
        _SCHEMA
        + """INSERT INTO customers VALUES(2,'alpha');
        INSERT INTO orders VALUES(11,2,'paid',98),(12,2,'paid',73);
        INSERT INTO refunds VALUES(1,11,'done',9),(2,11,'done',12),(3,11,'done',9),(4,12,'pending',85);
        """,
        [(2, 2, 141)],
    ),
    "per_order_floor": (
        _SCHEMA
        + """INSERT INTO customers VALUES(2,'alpha');
        INSERT INTO orders VALUES(77,2,'paid',25),(87,2,'paid',82),(99,2,'paid',9);
        INSERT INTO refunds VALUES(1,77,'done',39),(2,99,'done',9);
        """,
        [(2, 3, 82)],
    ),
    "invalid_status": (
        _SCHEMA
        + """INSERT INTO customers VALUES(7,'abc'),(8,'xyz');
        INSERT INTO orders VALUES(1,7,'cancelled',99),(2,8,'pending',80),(3,8,'paid',49);
        INSERT INTO refunds VALUES(1,1,'done',14),(2,3,'failed',8),(3,123,'done',29);
        """,
        [(7, 0, 0), (8, 1, 49)],
    ),
    "zero_paid": (
        _SCHEMA
        + """INSERT INTO customers VALUES(7,'x'),(8,'x'),(15,'z');
        INSERT INTO orders VALUES(1,15,'paid',0),(2,7,'paid',43),(8,7,'paid',30);
        INSERT INTO refunds VALUES(1,2,'done',11),(2,2,'done',29),(3,8,'done',1);
        """,
        [(7, 2, 32), (8, 0, 0), (15, 1, 0)],
    ),
}


def _authorize(action, arg1, arg2, _database, _trigger):
    if action == sqlite3.SQLITE_SELECT:
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_READ and arg1 in {"customers", "orders", "refunds"}:
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_FUNCTION and arg2 in {
        "coalesce",
        "ifnull",
        "max",
        "min",
        "round",
        "sum",
        "count",
        "total",
        "iif",
        "row_number",
        "nullif",
        "abs",
    }:
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def query_passes(sql, fixture, expected):
    if not sql or len(sql) > 12000:
        return False
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.executescript(fixture)
        conn.execute("PRAGMA query_only=ON")
        conn.execute("PRAGMA temp_store=MEMORY")
        conn.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 65536)
        conn.setlimit(sqlite3.SQLITE_LIMIT_COLUMN, 64)
        conn.setlimit(sqlite3.SQLITE_LIMIT_EXPR_DEPTH, 80)
        conn.setlimit(sqlite3.SQLITE_LIMIT_VDBE_OP, 25000)
        conn.set_authorizer(_authorize)
        budget = iter(range(2000))
        conn.set_progress_handler(lambda: next(budget, None) is None, 100)
        try:
            rows = conn.execute(sql).fetchmany(len(expected) + 1)
            return rows == expected
        except sqlite3.Error, ValueError, MemoryError:
            return False


def check_query(sql):
    return {f"query_{name}": query_passes(sql, fixture, expected) for name, (fixture, expected) in CASES.items()}
