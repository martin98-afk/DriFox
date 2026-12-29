# -*- coding: utf-8 -*-
"""数据层 — SQLite 存储（收藏/历史/下载）+ QThread 异步 Worker

表结构：
- bookmarks(url PK, title, created_at, folder, icon)
- history(url, title, visited_at, visit_count)
- downloads(id, url, path, state, bytes_received, bytes_total, created_at)

数据目录：<app_data>/plugin_data/system-browser/browser.db（v1.5.3 起；旧版在插件安装目录）

设计约束（闭包）：
- 不导入 plugins.conversation_engine.core 或 plugins.qt_frontend.widgets 内部的任何模块
- 所有文件操作直接通过 sqlite3/stdlib 完成
- 写操作快速同步执行（单条 INSERT，毫秒级）；读操作（补全/管理面板）
  走 QThread worker，避免阻塞 UI
"""

from contextlib import closing
from functools import partial

import sqlite3
import threading
from pathlib import Path
from typing import Callable, List, Tuple

from PyQt5 import sip
from PyQt5.QtCore import QObject, QRunnable, QThreadPool, Qt, pyqtSignal
from loguru import logger

from .paths import data_dir

# ── 路径 ────────────────────────────────────────────────

def _db_path() -> Path:
    """数据库文件路径（延迟解析：能力池就绪与旧数据迁移都在首次使用时完成）"""
    return data_dir() / "browser.db"

# ── 数据库初始化 ──────────────────────────────────────────

_lock = threading.Lock()

_SCHEMA = """
CREATE TABLE IF NOT EXISTS bookmarks (
    url         TEXT PRIMARY KEY,
    title       TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    folder      TEXT NOT NULL DEFAULT '',
    icon        TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS history (
    url         TEXT PRIMARY KEY,
    title       TEXT NOT NULL DEFAULT '',
    visited_at  TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    visit_count INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS downloads (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    url            TEXT NOT NULL,
    path           TEXT NOT NULL DEFAULT '',
    state          TEXT NOT NULL DEFAULT 'downloading',
    bytes_received INTEGER NOT NULL DEFAULT 0,
    bytes_total    INTEGER NOT NULL DEFAULT 0,
    created_at     TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);
CREATE INDEX IF NOT EXISTS idx_history_visited ON history(visited_at DESC);
CREATE INDEX IF NOT EXISTS idx_downloads_created ON downloads(created_at DESC);
CREATE TABLE IF NOT EXISTS saved_passwords (
    id          TEXT PRIMARY KEY,
    origin      TEXT NOT NULL,
    username    TEXT NOT NULL DEFAULT '',
    updated_at  TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);
CREATE INDEX IF NOT EXISTS idx_saved_passwords_origin ON saved_passwords(origin);
"""


def _ensure_db() -> None:
    """确保数据库文件与表结构存在（线程安全，幂等）"""
    with _lock:
        try:
            data_dir().mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(_db_path()), timeout=5)
            conn.executescript(_SCHEMA)
            # 轻量迁移：旧库补 icon 列（收藏栏 favicon）
            cols = {row[1] for row in conn.execute("PRAGMA table_info(bookmarks)")}
            if "icon" not in cols:
                conn.execute(
                    "ALTER TABLE bookmarks ADD COLUMN icon TEXT NOT NULL DEFAULT ''"
                )
            conn.commit()
            conn.close()
        except Exception as e:
            logger.error(f"[browser] 数据库初始化失败: {e}")


def _get_conn() -> sqlite3.Connection:
    """获取数据库连接（row_factory=sqlite3.Row）"""
    conn = sqlite3.connect(str(_db_path()), timeout=5)
    conn.row_factory = sqlite3.Row
    return conn



def save_password_index(identifier: str, origin: str, username: str) -> bool:
    """只保存密码管理器的公开索引；密码本身单独进入系统钥匙串。"""
    _ensure_db()
    try:
        with closing(_get_conn()) as conn:
            with conn:
                conn.execute(
                    "INSERT INTO saved_passwords(id, origin, username) VALUES(?, ?, ?) "
                    "ON CONFLICT(id) DO UPDATE SET origin=excluded.origin, username=excluded.username, "
                    "updated_at=datetime('now', 'localtime')",
                    (identifier, origin, username),
                )
        return True
    except Exception as e:
        logger.error(f"[browser] 保存密码索引失败: {e}")
        return False


def query_saved_passwords(origin: str | None = None, limit: int = 500) -> List[dict]:
    """列出已保存的站点与用户名，不读取或返回密码。"""
    _ensure_db()
    try:
        with closing(_get_conn()) as conn:
            if origin:
                rows = conn.execute(
                    "SELECT id, origin, username, updated_at FROM saved_passwords "
                    "WHERE origin=? ORDER BY updated_at DESC LIMIT ?",
                    (origin, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT id, origin, username, updated_at FROM saved_passwords "
                    "ORDER BY updated_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
        return [dict(row) for row in rows]
    except Exception as e:
        logger.error(f"[browser] 读取密码索引失败: {e}")
        return []


def get_saved_password_index(identifier: str) -> dict | None:
    """按不透明 ID 读取一条不含密码的索引记录。"""
    _ensure_db()
    try:
        with closing(_get_conn()) as conn:
            row = conn.execute(
                "SELECT id, origin, username, updated_at FROM saved_passwords WHERE id=?",
                (identifier,),
            ).fetchone()
        return dict(row) if row else None
    except Exception as e:
        logger.error(f"[browser] 读取密码索引失败: {e}")
        return None


def remove_saved_password_index(identifier: str) -> bool:
    _ensure_db()
    try:
        with closing(_get_conn()) as conn:
            with conn:
                conn.execute("DELETE FROM saved_passwords WHERE id=?", (identifier,))
        return True
    except Exception as e:
        logger.error(f"[browser] 删除密码索引失败: {e}")
        return False


# ══════════════════════════════════════════════════════════
# 写操作（同步，快速）
# ══════════════════════════════════════════════════════════


def add_bookmark(url: str, title: str = "", folder: str = "", icon: str = "") -> bool:
    """添加/更新收藏（url 为主键，upsert），返回是否成功。

    icon 为 favicon 的 base64 PNG；空值时保留已有图标（避免旧收藏被清空）。
    """
    _ensure_db()
    try:
        conn = _get_conn()
        conn.execute(
            "INSERT INTO bookmarks(url, title, folder, icon) VALUES(?, ?, ?, ?) "
            "ON CONFLICT(url) DO UPDATE SET title=excluded.title, folder=excluded.folder, "
            "  icon=CASE WHEN excluded.icon!='' THEN excluded.icon ELSE bookmarks.icon END",
            (url, title, folder, icon),
        )
        conn.commit()
        conn.close()
        return True
    except Exception as e:
        logger.error(f"[browser] 添加收藏失败: {e}")
        return False


def update_bookmark_icon(url: str, icon: str) -> None:
    """回填收藏 favicon（仅当该收藏存在且此前无图标，幂等）"""
    if not icon:
        return
    _ensure_db()
    try:
        conn = _get_conn()
        conn.execute(
            "UPDATE bookmarks SET icon=? WHERE url=? AND icon=''", (icon, url)
        )
        conn.commit()
        conn.close()
    except Exception as e:
        logger.error(f"[browser] 更新收藏图标失败: {e}")


def remove_bookmark(url: str) -> bool:
    _ensure_db()
    try:
        conn = _get_conn()
        conn.execute("DELETE FROM bookmarks WHERE url=?", (url,))
        conn.commit()
        conn.close()
        return True
    except Exception as e:
        logger.error(f"[browser] 删除收藏失败: {e}")
        return False


def record_history(url: str, title: str = "") -> None:
    """记录访问历史（url 主键，visit_count 累加）"""
    if not url or url in ("about:blank",):
        return
    _ensure_db()
    try:
        conn = _get_conn()
        conn.execute(
            "INSERT INTO history(url, title, visited_at) VALUES(?, ?, datetime('now', 'localtime')) "
            "ON CONFLICT(url) DO UPDATE SET "
            "  title=CASE WHEN excluded.title!='' THEN excluded.title ELSE history.title END, "
            "  visited_at=excluded.visited_at, "
            "  visit_count=history.visit_count + 1",
            (url, title),
        )
        conn.commit()
        conn.close()
    except Exception as e:
        logger.error(f"[browser] 记录历史失败: {e}")


def upsert_download(
    url: str, path: str = "", state: str = "downloading",
    bytes_received: int = 0, bytes_total: int = 0,
) -> int:
    """记录下载项，返回 id（url+path 维度 upsert）"""
    _ensure_db()
    try:
        conn = _get_conn()
        cur = conn.execute(
            "INSERT INTO downloads(url, path, state, bytes_received, bytes_total) "
            "VALUES(?, ?, ?, ?, ?) "
            "ON CONFLICT(id) DO NOTHING",
            (url, path, state, bytes_received, bytes_total),
        )
        conn.commit()
        new_id = cur.lastrowid
        conn.close()
        return new_id or 0
    except Exception as e:
        logger.error(f"[browser] 记录下载失败: {e}")
        return 0


def update_download_state(download_id: int, state: str, bytes_received: int, bytes_total: int) -> None:
    _ensure_db()
    try:
        conn = _get_conn()
        conn.execute(
            "UPDATE downloads SET state=?, bytes_received=?, bytes_total=? WHERE id=?",
            (state, bytes_received, bytes_total, download_id),
        )
        conn.commit()
        conn.close()
    except Exception as e:
        logger.error(f"[browser] 更新下载状态失败: {e}")


# ══════════════════════════════════════════════════════════
# 读操作（供 worker / 补全 / 管理面板）
# ══════════════════════════════════════════════════════════


def query_history(limit: int = 200) -> List[dict]:
    """查询历史（按访问时间倒序）"""
    _ensure_db()
    try:
        conn = _get_conn()
        rows = conn.execute(
            "SELECT url, title, visited_at, visit_count FROM history "
            "ORDER BY visited_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
        conn.close()
        return [dict(r) for r in rows]
    except Exception as e:
        logger.error(f"[browser] 查询历史失败: {e}")
        return []


def _recent_web_pages() -> List[dict]:
    """开始页只读已有历史，不因展示推荐而建库或迁移表结构。"""
    path = _db_path()
    if not path.is_file():
        return []
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.2)) as conn:
        rows = conn.execute(
            "SELECT url, title FROM history WHERE url LIKE 'https://%' OR url LIKE 'http://%' "
            "ORDER BY visited_at DESC, rowid DESC LIMIT 24"
        ).fetchall()
    return [{"url": url, "title": title} for url, title in rows]


def load_recent_web_pages(parent: QObject, on_done: Callable) -> None:
    """借用浏览器查询线程池，开始页提前销毁时由 Qt 自动断开回调。"""
    loader = AsyncDataLoader(parent)

    def finish(rows):
        loader.deleteLater()
        on_done(rows)

    loader.load("recent_web_pages", finish, on_error=lambda _error: finish([]))


def query_bookmarks(limit: int = 500) -> List[dict]:
    """查询收藏（按创建时间倒序）"""
    _ensure_db()
    try:
        conn = _get_conn()
        rows = conn.execute(
            "SELECT url, title, folder, created_at, icon FROM bookmarks "
            "ORDER BY created_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
        conn.close()
        return [dict(r) for r in rows]
    except Exception as e:
        logger.error(f"[browser] 查询收藏失败: {e}")
        return []


def query_downloads(limit: int = 100) -> List[dict]:
    """查询下载记录（按创建时间倒序）"""
    _ensure_db()
    try:
        conn = _get_conn()
        rows = conn.execute(
            "SELECT id, url, path, state, bytes_received, bytes_total, created_at "
            "FROM downloads ORDER BY created_at DESC, id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        conn.close()
        return [dict(r) for r in rows]
    except Exception as e:
        logger.error(f"[browser] 查询下载失败: {e}")
        return []


def clear_downloads() -> int:
    """清空下载记录，返回删除条数"""
    _ensure_db()
    try:
        conn = _get_conn()
        cur = conn.execute("DELETE FROM downloads")
        conn.commit()
        n = cur.rowcount
        conn.close()
        return n
    except Exception as e:
        logger.error(f"[browser] 清空下载失败: {e}")
        return 0


def query_suggestions(limit: int = 50) -> List[Tuple[str, str]]:
    """地址栏补全数据：历史 + 收藏 合并，按权重排序

    权重 = visit_count（历史）或固定 100（收藏），保证收藏靠前。
    Returns: [(url, title)]
    """
    _ensure_db()
    try:
        conn = _get_conn()
        rows = conn.execute(
            "SELECT url, title, visit_count FROM history ORDER BY visit_count DESC LIMIT ?",
            (limit,),
        ).fetchall()
        hist = [(r["url"], r["title"]) for r in rows]

        rows = conn.execute(
            "SELECT url, title FROM bookmarks ORDER BY created_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
        bm = [(r["url"], r["title"]) for r in rows]
        conn.close()

        # 合并去重（收藏优先）
        seen = set()
        merged: List[Tuple[str, str]] = []
        for url, title in bm + hist:
            if url in seen or not url:
                continue
            seen.add(url)
            merged.append((url, title))
        return merged[:limit]
    except Exception as e:
        logger.error(f"[browser] 查询补全失败: {e}")
        return []


def search_history(keyword: str, limit: int = 100) -> List[dict]:
    """按关键词搜索历史"""
    _ensure_db()
    try:
        conn = _get_conn()
        rows = conn.execute(
            "SELECT url, title, visited_at, visit_count FROM history "
            "WHERE url LIKE ? OR title LIKE ? "
            "ORDER BY visited_at DESC LIMIT ?",
            (f"%{keyword}%", f"%{keyword}%", limit),
        ).fetchall()
        conn.close()
        return [dict(r) for r in rows]
    except Exception as e:
        logger.error(f"[browser] 搜索历史失败: {e}")
        return []


def clear_history() -> int:
    """清空历史，返回删除条数"""
    _ensure_db()
    try:
        conn = _get_conn()
        cur = conn.execute("DELETE FROM history")
        conn.commit()
        n = cur.rowcount
        conn.close()
        return n
    except Exception as e:
        logger.error(f"[browser] 清空历史失败: {e}")
        return 0


class _QueryResult(QObject):
    finished = pyqtSignal(int, object, str)


class _ReadQuery(QRunnable):
    def __init__(self, request_id, query, result, retired):
        super().__init__()
        self.request_id = request_id
        self.query = query
        self.result = result
        self.retired = retired

    def run(self):
        if self.retired.is_set():
            return
        try:
            value, error = self.query(), ""
        except Exception as exc:
            value, error = None, str(exc)
        # 旧插件的查询可能晚于卡片卸载或 QApplication 退出。不要等待慢查询结束。
        if self.retired.is_set() or sip.isdeleted(self.result):
            return
        try:
            self.result.finished.emit(self.request_id, value, error)
        except RuntimeError:
            # 退出恰好发生在判断与 emit 之间，QRunnable 内的未捕获异常会导致进程中止。
            if not self.retired.is_set() and not sip.isdeleted(self.result):
                logger.exception("[browser] 查询结果投递失败")


class AsyncDataLoader(QObject):
    """查询在线程池执行。Qt 在卡片销毁时自动断开结果投递。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pending = {}
        self._next_id = 0
        self._retired = threading.Event()
        self.destroyed.connect(self._retired.set)
        self._result = _QueryResult()
        self._result.finished.connect(self._deliver, Qt.QueuedConnection)

    def load(self, query_name: str, on_done: Callable, *args, on_error: Callable | None = None, **kwargs):
        if self._retired.is_set():
            return
        query = {
            "history": query_history,
            "recent_web_pages": _recent_web_pages,
            "bookmarks": query_bookmarks,
            "downloads": query_downloads,
            "suggestions": query_suggestions,
            "search_history": search_history,
        }[query_name]
        self._next_id += 1
        request_id = self._next_id
        job = _ReadQuery(request_id, partial(query, *args, **kwargs), self._result, self._retired)
        pool = QThreadPool.globalInstance()
        if pool is None:
            raise RuntimeError("浏览器查询线程池不可用")
        self._pending[request_id] = (on_done, on_error)
        try:
            pool.start(job)
        except Exception:
            # 未入队的任务不会触发结果信号，不应一直保留卡片和回调。
            self._pending.pop(request_id, None)
            raise

    def _deliver(self, request_id, value, error):
        callbacks = self._pending.pop(request_id, None)
        if callbacks is None:
            return
        on_done, on_error = callbacks
        if error:
            if on_error is not None:
                on_error(error)
            else:
                logger.error(f"[browser] 数据查询失败: {error}")
        else:
            on_done(value)

    def cleanup(self):
        self._retired.set()
        self._pending.clear()
