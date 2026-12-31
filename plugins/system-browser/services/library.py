"""浏览器数据库。仅保存密码公开索引，密码本体仍由系统钥匙串管理。"""

import sqlite3
import threading
from contextlib import closing
from pathlib import Path
from typing import List, Tuple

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
            path = _db_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(str(path), timeout=5)) as conn, conn:
                conn.executescript(_SCHEMA)
                # 轻量迁移：旧库补 icon 列（收藏栏 favicon）
                cols = {row[1] for row in conn.execute("PRAGMA table_info(bookmarks)")}
                if "icon" not in cols:
                    conn.execute("ALTER TABLE bookmarks ADD COLUMN icon TEXT NOT NULL DEFAULT ''")
        except Exception as e:
            logger.error(f"[browser] 数据库初始化失败: {e}")


def _get_conn() -> sqlite3.Connection:
    """获取数据库连接（row_factory=sqlite3.Row）"""
    conn = sqlite3.connect(str(_db_path()), timeout=5)
    conn.row_factory = sqlite3.Row
    return conn


def _write(label: str, sql: str, params: tuple[str | int, ...] = ()) -> int | None:
    """事务成功后返回影响行数。零行也算成功，执行或提交失败返回 None。"""
    _ensure_db()
    try:
        with closing(_get_conn()) as conn, conn:
            return conn.execute(sql, params).rowcount
    except Exception as e:
        logger.error(f"[browser] {label}失败: {e}")
        return None


def _query(label: str, sql: str, params: tuple[str | int, ...]) -> List[dict]:
    _ensure_db()
    try:
        with closing(_get_conn()) as conn:
            return [dict(row) for row in conn.execute(sql, params)]
    except Exception as e:
        logger.error(f"[browser] {label}失败: {e}")
        return []


def save_password_index(identifier: str, origin: str, username: str) -> bool:
    """只保存密码管理器的公开索引；密码本身单独进入系统钥匙串。"""
    affected = _write(
        "保存密码索引",
        "INSERT INTO saved_passwords(id, origin, username) VALUES(?, ?, ?) "
        "ON CONFLICT(id) DO UPDATE SET origin=excluded.origin, username=excluded.username, "
        "updated_at=datetime('now', 'localtime')",
        (identifier, origin, username),
    )
    return affected is not None


_PASSWORD_INDEX = "SELECT id, origin, username, updated_at FROM saved_passwords"


def query_saved_passwords(origin: str | None = None, limit: int = 500) -> List[dict]:
    """列出已保存的站点与用户名，不读取或返回密码。"""
    sql = _PASSWORD_INDEX + (" WHERE origin=?" if origin else "") + " ORDER BY updated_at DESC LIMIT ?"
    return _query("读取密码索引", sql, (origin, limit) if origin else (limit,))


def get_saved_password_index(identifier: str) -> dict | None:
    """按不透明 ID 读取一条不含密码的索引记录。"""
    rows = _query("读取密码索引", _PASSWORD_INDEX + " WHERE id=?", (identifier,))
    return rows[0] if rows else None


def remove_saved_password_index(identifier: str) -> bool:
    return _write("删除密码索引", "DELETE FROM saved_passwords WHERE id=?", (identifier,)) is not None


def add_bookmark(url: str, title: str = "", folder: str = "", icon: str = "") -> bool:
    """添加或更新收藏，空图标保留已有 favicon。"""
    affected = _write(
        "添加收藏",
        "INSERT INTO bookmarks(url, title, folder, icon) VALUES(?, ?, ?, ?) "
        "ON CONFLICT(url) DO UPDATE SET title=excluded.title, folder=excluded.folder, "
        "icon=CASE WHEN excluded.icon!='' THEN excluded.icon ELSE bookmarks.icon END",
        (url, title, folder, icon),
    )
    return affected is not None


def update_bookmark_icon(url: str, icon: str) -> None:
    """回填收藏 favicon（仅当该收藏存在且此前无图标，幂等）"""
    if icon:
        _write("更新收藏图标", "UPDATE bookmarks SET icon=? WHERE url=? AND icon=''", (icon, url))


def remove_bookmark(url: str) -> bool:
    return _write("删除收藏", "DELETE FROM bookmarks WHERE url=?", (url,)) is not None


def record_history(url: str, title: str = "") -> bool:
    """记录访问历史（url 主键，visit_count 累加），返回实际提交结果。"""
    if not url or url == "about:blank":
        return False
    affected = _write(
        "记录历史",
        "INSERT INTO history(url, title, visited_at) VALUES(?, ?, datetime('now', 'localtime')) "
        "ON CONFLICT(url) DO UPDATE SET "
        "title=CASE WHEN excluded.title!='' THEN excluded.title ELSE history.title END, "
        "visited_at=excluded.visited_at, visit_count=history.visit_count + 1",
        (url, title),
    )
    return affected is not None


def upsert_download(
    url: str,
    path: str = "",
    state: str = "downloading",
    bytes_received: int = 0,
    bytes_total: int = 0,
) -> int:
    """记录下载项，返回新行 id，失败时返回 0。"""
    _ensure_db()
    try:
        with closing(_get_conn()) as conn, conn:
            cur = conn.execute(
                "INSERT INTO downloads(url, path, state, bytes_received, bytes_total) "
                "VALUES(?, ?, ?, ?, ?) ON CONFLICT(id) DO NOTHING",
                (url, path, state, bytes_received, bytes_total),
            )
            return cur.lastrowid or 0
    except Exception as e:
        logger.error(f"[browser] 记录下载失败: {e}")
        return 0


def update_download_state(download_id: int, state: str, bytes_received: int, bytes_total: int) -> None:
    _write(
        "更新下载状态",
        "UPDATE downloads SET state=?, bytes_received=?, bytes_total=? WHERE id=?",
        (state, bytes_received, bytes_total, download_id),
    )


def query_history(limit: int = 200) -> List[dict]:
    """查询历史（按访问时间倒序）"""
    return _query(
        "查询历史", "SELECT url, title, visited_at, visit_count FROM history ORDER BY visited_at DESC LIMIT ?", (limit,)
    )


def recent_web_pages() -> List[dict]:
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


def query_bookmarks(limit: int = 500) -> List[dict]:
    """查询收藏（按创建时间倒序）"""
    return _query(
        "查询收藏",
        "SELECT url, title, folder, created_at, icon FROM bookmarks ORDER BY created_at DESC LIMIT ?",
        (limit,),
    )


def query_downloads(limit: int = 100) -> List[dict]:
    """查询下载记录（按创建时间倒序）"""
    return _query(
        "查询下载记录",
        "SELECT id, url, path, state, bytes_received, bytes_total, created_at "
        "FROM downloads ORDER BY created_at DESC, id DESC LIMIT ?",
        (limit,),
    )


def clear_downloads() -> int:
    """清空下载记录，返回删除条数"""
    return _write("清空下载", "DELETE FROM downloads") or 0


def query_suggestions(limit: int = 50) -> List[Tuple[str, str]]:
    """按网址合并地址栏补全项。先列最近收藏，再按访问次数补足历史。"""
    _ensure_db()
    try:
        merged: dict[str, str] = {}
        with closing(_get_conn()) as conn:
            for sql in (
                "SELECT url, title FROM bookmarks ORDER BY created_at DESC LIMIT ?",
                "SELECT url, title FROM history ORDER BY visit_count DESC LIMIT ?",
            ):
                for url, title in conn.execute(sql, (limit,)):
                    if url:
                        merged.setdefault(url, title)
        return list(merged.items())[:limit]
    except Exception as e:
        logger.error(f"[browser] 查询补全失败: {e}")
        return []


def search_history(keyword: str, limit: int = 100) -> List[dict]:
    """按关键词搜索历史"""
    literal = keyword.replace("!", "!!").replace("%", "!%").replace("_", "!_")
    pattern = f"%{literal}%"
    return _query(
        "搜索历史",
        "SELECT url, title, visited_at, visit_count FROM history "
        "WHERE url LIKE ? ESCAPE '!' OR title LIKE ? ESCAPE '!' ORDER BY visited_at DESC LIMIT ?",
        (pattern, pattern, limit),
    )


def clear_history() -> int | None:
    """清空历史，返回已提交删除条数；None 表示没有确认完成。"""
    return _write("清空历史", "DELETE FROM history")
