"""运行时统计存档。键为摘要，值为管理插件筛选后的数值投影。"""

import json
import sqlite3
from contextlib import closing
from pathlib import Path

from loguru import logger

from ..dependencies import base_paths


def metrics_archive(sid, tid=None, save=None, *, path=None):
    try:
        path = path or Path(base_paths.get_app_data_dir()) / "plugin_data/runtime_service/metrics.sqlite3"
        if save is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
        elif not path.exists():
            return {}
        with closing(sqlite3.connect(path, timeout=0.3)) as db, db:
            if save is not None:
                db.execute("CREATE TABLE IF NOT EXISTS turns (sid TEXT,tid TEXT,data TEXT,PRIMARY KEY(sid,tid))")
                db.execute("INSERT OR REPLACE INTO turns VALUES (?,?,?)", (sid, tid, json.dumps(save)))
                return {}
            rows = (
                db.execute("SELECT tid,data FROM turns WHERE sid=? AND tid=?", (sid, tid))
                if tid
                else db.execute("SELECT tid,data FROM turns WHERE sid=?", (sid,))
            )
            return {k: json.loads(data) for k, data in rows}
    except Exception:
        logger.warning("运行统计存档暂不可用")
        return {}
