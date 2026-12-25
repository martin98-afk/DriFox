"""能力管理页的本机学习记录。按一次调用路径排除，保留原始执行证据。"""

import re
import sqlite3
import time
from contextlib import closing

import orjson

from app.core.services import capability_learning as learning
from app.core.services import capability_quality as quality

_PAGE_SIZE = 8
_CRITERIA = {
    "test": "测试摘要",
    "write": "文件回读",
    "image": "图像数据",
    "exit": "退出码",
    "read": "读取结果",
    "answer": "交付字段",
    "page": "结果完整性",
    "script": "子调用",
    "json": "JSON 字段",
    "contains": "文本片段",
    "exit_zero": "退出码",
    "written": "文件回读",
}


def _summary(stamp, scope, event, trace, excluded):
    reason = quality.negative(event)
    if reason:
        label = quality.REASONS[reason]
    elif quality.evidence(event) == "verified":
        label = "各步验收通过，已交付"
    elif event.get("check") == "verified":
        label = "本步验收通过"
    elif event.get("check") == "observed":
        label = "已核对操作，任务未确认"
    else:
        label = "仅调用成功"
    return dict(
        trace=trace,
        scope=scope[:8],
        time=time.strftime("%m-%d %H:%M:%S", time.localtime(stamp)),
        name=event["key"][1],
        origin={"direct": "直接调用", "discovery": "检索或提示"}.get(event.get("origin"), ""),
        criterion=_CRITERIA.get(event.get("criterion"), ""),
        status=label,
        chain=[part["key"][1] for part in event.get("chain", [])],
        ok=bool(event["ok"]),
        excluded=trace in excluded,
    )


def records(raw: str) -> dict:
    """仅由能力管理页面主动打开。列表和写入响应都不返回任务特征或对话。"""
    try:
        req = orjson.loads(raw)
        if not isinstance(req, dict):
            return {"error": "无效请求"}
        page = req.get("page", 1)
        if type(page) is not int or not 1 <= page <= learning._LIMIT:
            return {"error": "无效页码"}
        path = learning._db_path()
        if not path.is_file():
            return {"rows": [], "page": 1, "total": 0}
        now = time.time()
        cutoff = now - 30 * learning._DAY
        with closing(sqlite3.connect(path, timeout=0.1)) as db, db:
            if "trace" in req:
                trace = req["trace"]
                if (
                    not isinstance(trace, str)
                    or not re.fullmatch("[a-f0-9]{32}", trace)
                    or type(req.get("exclude")) is not bool
                ):
                    return {"error": "无效操作"}
                db.execute("BEGIN IMMEDIATE")
                if not db.execute(
                    "SELECT 1 FROM observations WHERE stamp>=? AND json_extract(CAST(sample AS TEXT),'$.trace')=? LIMIT 1",
                    (cutoff, trace),
                ).fetchone():
                    return {"error": "记录已过期，请刷新"}
                db.execute("CREATE TABLE IF NOT EXISTS excluded_traces (trace TEXT PRIMARY KEY,stamp REAL NOT NULL)")
                db.execute("DELETE FROM excluded_traces WHERE stamp<? OR trace=?", (cutoff, trace))
                if req["exclude"]:
                    db.execute("INSERT INTO excluded_traces VALUES(?,?)", (trace, now))
            excluded = learning.excluded_traces(db)
            total = db.execute("SELECT COUNT(*) FROM observations WHERE stamp>=?", (cutoff,)).fetchone()[0]
            page = min(page, max(1, (total + _PAGE_SIZE - 1) // _PAGE_SIZE))
            rows = []
            for stamp, scope, sample in db.execute(
                "SELECT stamp,scope,sample FROM observations WHERE stamp>=? ORDER BY id DESC LIMIT ? OFFSET ?",
                (cutoff, _PAGE_SIZE, (page - 1) * _PAGE_SIZE),
            ):
                event = orjson.loads(sample)
                rows.append(_summary(stamp, scope, event, event.get("trace", ""), excluded))
            return {"rows": rows, "page": page, "more": page * _PAGE_SIZE < total, "total": total}
    except sqlite3.Error, ValueError, TypeError, KeyError, IndexError:
        return {"error": "学习记录暂时不可用，请稍后刷新"}
