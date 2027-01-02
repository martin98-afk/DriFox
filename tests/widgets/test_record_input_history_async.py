# -*- coding: utf-8 -*-
"""[I12] 发送路径输入历史零 SQL 回归。

== 目标语义 ==
_record_input_history 主线程不再同步执行 4~5 次 SQL 往返（add 去重 SELECT +
INSERT + COUNT(+DELETE) + get_all LIMIT 100）：UI 缓存由内存镜像维护（与
InputHistoryRepository 相邻去重/最新在前/100 条上限同口径），落账转后台
daemon 线程；镜像未就绪时回退原同步路径。

== 等价性验证 ==
内存镜像演化序列 与 真库 add+get_all 演化序列 在同一操作序列下逐条一致。
"""

import ast
import sys
from importlib import import_module
from pathlib import Path

import pytest

pytest.importorskip("PyQt5.QtWidgets")

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
_SRC_PATH = _REPO_ROOT / "plugins" / "qt_frontend" / "main_widget.py"


def _load_method(name: str) -> ast.FunctionDef:
    paths = [_SRC_PATH] + sorted((_REPO_ROOT / "plugins" / "qt_frontend" / "widgets" / "conversation").glob("*.py"))
    for path in paths:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                for item in node.body:
                    if isinstance(item, ast.FunctionDef) and item.name == name:
                        return item
    raise AssertionError(f"未找到方法 OpenAIChatToolWindow.{name}")


def _direct_attr_calls(method: ast.FunctionDef, attr: str) -> int:
    """方法体顶层（不含嵌套函数/lambda）中 self.<attr>(...) 调用数。

    嵌套 FunctionDef 内的调用属于后台闭包（如 _bg_record），不计入主线程
    同步调用。lambda（如 QTimer.singleShot 回调）按表达式内联计入——当前
    该方法无 lambda 调库场景。
    """
    count = 0

    def walk(node):
        nonlocal count
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if isinstance(child, ast.Call) and isinstance(child.func, ast.Attribute) and child.func.attr == attr:
                count += 1
            walk(child)

    walk(method)
    return count


class TestRecordInputHistoryZeroSql:
    """主线程发送路径零同步 SQL"""

    def test_no_sync_add_on_main_path(self):
        method = _load_method("_record_input_history")
        assert _direct_attr_calls(method, "add_input_history") == 0, (
            "_record_input_history 主线程不得同步调 add_input_history（应转后台线程落账）"
        )

    def test_sync_get_only_as_mirror_fallback(self):
        method = _load_method("_record_input_history")
        assert _direct_attr_calls(method, "get_input_history") <= 1, (
            "get_input_history 只允许出现在镜像未就绪的回退分支（≤1 次）"
        )

    def test_background_thread_present(self):
        method = _load_method("_record_input_history")
        src = ast.unparse(method)
        assert "threading.Thread" in src, "落账必须转后台线程"
        assert "daemon=True" in src, "后台落账线程必须 daemon（不阻塞进程退出）"
        assert "_merge_input_history_cache" in src, "UI 缓存必须走内存镜像合并"

    def test_load_history_seeds_mirror(self):
        method = _load_method("_load_input_history")
        src = ast.unparse(method)
        assert "_input_history_cache" in src, "启动加载必须回填内存镜像（发送路径零 SQL 的前提）"


class TestMergeCacheEquivalence:
    """内存镜像演化 与 真库 add+get_all 演化 逐条一致（写入/读取等价性）"""

    def _merge(self, cache, text, attachments=None, limit=100):
        from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

        return OpenAIChatToolWindow._merge_input_history_cache(cache, text, attachments, limit)

    def test_pure_function_semantics(self):
        # prepend 最新在前
        assert self._merge([], "a") == [{"text": "a", "attachments": []}]
        assert self._merge([{"text": "a", "attachments": []}], "b") == [
            {"text": "b", "attachments": []},
            {"text": "a", "attachments": []},
        ]
        # 相邻去重：同 text 同 attachments 跳过
        cache = [{"text": "a", "attachments": ["x"]}]
        assert self._merge(cache, "a", ["x"]) is cache
        # 不同 attachments 不去重
        merged = self._merge(cache, "a", ["y"])
        assert merged[0] == {"text": "a", "attachments": ["y"]}
        # 空白 text 跳过
        assert self._merge(cache, "   ") is cache
        # 截断 100（与存储层 MAX_COUNT 同口径）
        big = [{"text": f"t{i}", "attachments": []} for i in range(120)]
        merged = self._merge(big, "new")
        assert len(merged) == 100
        assert merged[0] == {"text": "new", "attachments": []}
        assert merged[1] == big[0]
        # 显式 limit 仍按传入值截断
        assert len(self._merge(big, "new", limit=20)) == 20
        # 旧形态（纯字符串）兼容
        merged = self._merge(["old"], "new")
        assert merged == [{"text": "new", "attachments": []}, "old"]

    def test_mirror_matches_sqlite_evolution(self, tmp_path):
        """同一操作序列：真库 add+get_all 演化 == 内存镜像演化。"""
        from plugins.storage_backend.store.session_store import SessionStore
        from plugins.storage_backend.utils.db_manager import DatabaseManager

        SessionStore._instance = None
        DatabaseManager._instance = None
        store = None
        try:
            store = SessionStore(str(tmp_path))
            assert store.is_initialized

            ops = [
                ("hello", None),
                ("world", ["D:/a.txt"]),
                ("world", ["D:/a.txt"]),  # 相邻重复：两侧都应跳过
                ("hello", None),  # 非相邻重复：两侧都应保留
                ("  spaced  ", None),  # 空白归一后入账
                ("spaced", None),  # 与上一条（strip 后）相邻重复：跳过
                ("", ["D:/photo.png"]),  # 纯媒体消息不需要合成文字
                ("tail", []),
            ]
            mirror: list = []
            for text, attrs in ops:
                store.add_input_history(text, attrs)
                mirror = self._merge(mirror, text, attrs)

            db_list = store.get_input_history() or []
            assert len(mirror) == len(db_list), (
                f"镜像与真库条数不一致：mirror={len(mirror)} db={len(db_list)}"
            )
            for i, (m, d) in enumerate(zip(mirror, db_list)):
                assert m.get("text") == (d.get("text") or "").strip(), f"第 {i} 条 text 不一致"
                assert (m.get("attachments") or []) == (d.get("attachments") or []), (
                    f"第 {i} 条 attachments 不一致"
                )
        finally:
            if store is not None:
                try:
                    store.close()
                except Exception:
                    pass
            SessionStore._instance = None
            DatabaseManager._instance = None


@pytest.mark.parametrize("initial", ["ready", "unavailable", "raised"])
def test_scheduled_history_keeps_submission_order_and_first_send(monkeypatch, initial):
    from threading import Lock
    from types import SimpleNamespace

    from plugins.qt_frontend.widgets.conversation import attachment_input_mixin as module

    pending = []
    rows = [{"text": "早期记录", "attachments": []}]

    def read():
        if initial == "raised":
            raise RuntimeError("暂时读不到数据")
        return list(rows) if initial == "ready" else None

    def write(text, paths):
        rows.insert(0, {"text": text, "attachments": paths})
        return True

    def thread(*, target, **kwargs):
        return SimpleNamespace(start=lambda: pending.append(target))

    monkeypatch.setattr(module, "threading", SimpleNamespace(Thread=thread, Lock=Lock))
    mixin = module.AttachmentInputMixin
    host = SimpleNamespace(
        session_store=SimpleNamespace(get_input_history=read, add_input_history=write),
        input_area=SimpleNamespace(load_history=lambda entries: None),
        _merge_input_history_cache=mixin._merge_input_history_cache,
    )
    mixin._record_input_history(host, "第一条", ["a"])
    initial = "ready"
    mixin._record_input_history(host, "第二条", ["b"])
    # 恢复读取时，写入线程尚未得到调度。
    mixin._load_input_history(host, retry=1)
    while pending:
        pending.pop()()
    assert [row["text"] for row in rows] == ["第二条", "第一条", "早期记录"]
    assert host._input_history_cache == rows
    mixin._record_input_history(host, "第三条", [])
    pending.pop()()
    assert host._input_history_cache == rows


def test_input_history_sqlite_delayed_writer_keeps_latest_hundred(tmp_path, monkeypatch):
    from threading import Event
    from types import SimpleNamespace

    from plugins.qt_frontend.widgets.conversation.attachment_input_mixin import AttachmentInputMixin
    from plugins.storage_backend.store.session_store import SessionStore
    from plugins.storage_backend.utils.db_manager import DatabaseManager

    monkeypatch.setattr(SessionStore, "_instance", None)
    monkeypatch.setattr(DatabaseManager, "_instance", None)
    monkeypatch.setattr(SessionStore, "_start_background_maintenance", lambda *_: None)
    store = SessionStore(str(tmp_path))
    started, release, completed = Event(), Event(), Event()
    writes = []

    def delayed_write(text, paths):
        if text == "0":
            started.set()
            release.wait(5)
        writes.append(store.add_input_history(text, paths))
        if len(writes) == 120:
            completed.set()
        return writes[-1]

    host = SimpleNamespace(
        session_store=SimpleNamespace(get_input_history=store.get_input_history, add_input_history=delayed_write),
        input_area=SimpleNamespace(load_history=lambda entries: None),
        _merge_input_history_cache=AttachmentInputMixin._merge_input_history_cache,
    )
    try:
        for i in range(120):
            AttachmentInputMixin._record_input_history(host, str(i), [f"{i}.txt"])
            if not i:
                assert started.wait(2)
        assert not writes
        release.set()
        assert completed.wait(10)
        assert all(writes)
        assert [x["text"] for x in host._input_history_cache] == [str(i) for i in range(119, 19, -1)]
        assert store.get_input_history() == host._input_history_cache
    finally:
        release.set()
        store.close()


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))


@pytest.mark.parametrize("send_before_initial_read", [False, True])
def test_delayed_initial_history_does_not_block_send_or_overwrite_new_input(monkeypatch, send_before_initial_read):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from threading import Lock
    from plugins.qt_frontend.widgets.conversation import attachment_input_mixin as module

    pending, reads = [], []
    store = SimpleNamespace(get_input_history=Mock(side_effect=AssertionError("sync read")),
                            get_input_history_async=lambda done: reads.append(done),
                            add_input_history=Mock(return_value=True))
    monkeypatch.setattr(module, "threading", SimpleNamespace(Thread=lambda **kw: SimpleNamespace(
        start=lambda: pending.append(kw["target"])), Lock=Lock))
    mixin = module.AttachmentInputMixin
    host = SimpleNamespace(session_store=store, input_area=SimpleNamespace(load_history=Mock()),
                           _merge_input_history_cache=mixin._merge_input_history_cache)
    if not send_before_initial_read:
        mixin._load_input_history(host)
        assert len(reads) == 1 and host._input_history_cache == []
    mixin._record_input_history(host, "新输入", [])
    assert len(reads) == 1
    reads[0]([{"text": "旧输入", "attachments": []}], None)
    assert [row["text"] for row in host._input_history_cache] == ["新输入", "旧输入"]
    store.get_input_history.assert_not_called()
    assert not host._input_history_unseeded
    pending.pop()()
    store.add_input_history.assert_called_once()
