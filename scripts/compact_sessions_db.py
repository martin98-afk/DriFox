#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""离线压缩 sessions.db 消息日志：保留最近 K 个版本、回收孤儿对象、VACUUM 改页大小。

与启动时的一次性迁移（SessionStore._compact_message_log_once）等价，供需要
手动重跑或关闭应用后单独执行的场景使用。默认先备份数据库。

用法：
  python scripts/compact_sessions_db.py --dry-run
  python scripts/compact_sessions_db.py --keep 4 --page-size 65536
"""

from __future__ import annotations

import argparse
import os
import shutil
import sqlite3
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

DEFAULT_DB = PROJECT_ROOT / ".drifox" / "sessions.db"


def _size_mb(path: Path) -> float:
    try:
        return path.stat().st_size / 1048576
    except OSError:
        return 0.0


def main() -> int:
    ap = argparse.ArgumentParser(description="压缩 sessions.db 消息日志并回收空间")
    ap.add_argument("--db", default=str(DEFAULT_DB), help="sessions.db 路径")
    ap.add_argument("--keep", type=int, default=4, help="每会话保留最近版本数（默认 4）")
    ap.add_argument("--page-size", type=int, default=65536, help="VACUUM 后页大小（默认 65536）")
    ap.add_argument("--dry-run", action="store_true", help="只统计，不写库")
    ap.add_argument("--no-backup", action="store_true", help="跳过执行前备份")
    args = ap.parse_args()

    db = Path(args.db)
    if not db.exists():
        print(f"数据库不存在: {db}")
        return 3

    conn = sqlite3.connect(str(db), timeout=2)
    try:
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("ROLLBACK")
        except sqlite3.OperationalError as e:
            print(f"数据库被占用（请先关闭 DriFox）: {e}")
            return 2

        events = conn.execute("SELECT count(*) FROM session_message_events").fetchone()[0]
        objects = conn.execute("SELECT count(*) FROM session_message_objects").fetchone()[0]
        sessions = conn.execute("SELECT count(*) FROM sessions").fetchone()[0]
        page_size = conn.execute("PRAGMA page_size").fetchone()[0]
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        print(
            f"库: {db} ({_size_mb(db):.1f}MB) sessions={sessions} events={events} "
            f"objects={objects} page_size={page_size} user_version={version}"
        )
        if args.dry_run:
            print("dry-run：未写入。")
            return 0

        if not args.no_backup:
            backup = db.with_name(f"{db.name}.bak-{time.strftime('%Y%m%d-%H%M%S')}")
            shutil.copy2(db, backup)
            print(f"已备份: {backup} ({_size_mb(backup):.1f}MB)")

        from plugins.session_storage.store import message_log

        conn.execute("BEGIN IMMEDIATE")
        try:
            stats = message_log.compact_all(conn, keep=args.keep)
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        print(f"压缩完成: {stats}")

        conn.execute("DROP INDEX IF EXISTS idx_project")
        conn.execute("DROP INDEX IF EXISTS idx_msg_extras_session")

        changed_page_size = page_size < args.page_size
        if changed_page_size:
            # WAL 下改页大小会被静默忽略：切回 DELETE 再 VACUUM
            conn.execute("PRAGMA journal_mode=DELETE")
            conn.execute(f"PRAGMA page_size={args.page_size}")
        try:
            conn.execute("VACUUM")
        finally:
            if changed_page_size:
                conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("ANALYZE")
        conn.execute("PRAGMA user_version=1")
        print(
            f"VACUUM 完成: {_size_mb(db):.1f}MB page_size={conn.execute('PRAGMA page_size').fetchone()[0]} "
            f"integrity={conn.execute('PRAGMA integrity_check').fetchone()[0]}"
        )
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
