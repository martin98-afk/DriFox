"""只声明 SessionStorageEngine 基本接口时，历史仍可保存和恢复。"""

import pytest

from plugins.session_storage.contracts.storage import SessionStorageEngine
from plugins.storage_backend import dependencies
from plugins.storage_backend.registries.fallback import BuiltInNoopStorageEngine
from plugins.storage_backend.utils.history_manager import HistoryManager


class BasicStore:
    """刻意返回内部记录，检查历史索引释放正文时不会清空插件中的原件。"""

    id = "basic"

    def __init__(self):
        self.rows = {}

    def save(self, session):
        self.rows[session["session_id"]] = session
        return True

    def get(self, session_id):
        return self.rows.get(session_id)

    def get_all(self, limit=100, offset=0):
        return list(self.rows.values())[offset : offset + limit]

    def get_by_project(self, project, limit=100):
        return [row for row in self.rows.values() if row["project"] == project][:limit]

    def get_projects(self):
        return list(dict.fromkeys(row["project"] for row in self.rows.values()))

    def delete(self, session_id):
        return self.rows.pop(session_id, None) is not None


@pytest.fixture
def open_history(monkeypatch, tmp_path):
    monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: tmp_path)
    monkeypatch.setenv("LLM_SESSION_SQLITE", "1")
    monkeypatch.setattr(HistoryManager, "_prewarm_history", lambda self: None)
    monkeypatch.setattr(HistoryManager, "_start_save_timer", lambda self: None)

    def load(engine):
        assert isinstance(engine, SessionStorageEngine)
        monkeypatch.setattr(dependencies, "active", lambda: engine)
        return HistoryManager()

    return load


def test_engine_with_only_public_methods(open_history):
    store = BasicStore()
    history = open_history(store)
    assert history._session_store is store
    assert history.save_session([{"role": "user", "content": "需要保留"}], session_id="s", project="原项目")
    assert history.flush_for_exit()
    original = store.get("s")
    assert original and original["messages"][0]["content"] == "需要保留"

    history = open_history(store)
    assert [row["session_id"] for row in history.get_history_list()] == ["s"]
    assert history.get_recent_lightweight(project="其他项目") == []
    assert history.get_recent_lightweight(project="原项目")[0]["session_id"] == "s"
    assert history.get_project_list() == ["原项目"]
    history.release_messages_except(set())
    assert original["messages"][0]["content"] == "需要保留"
    assert history.get_session_messages("s")[0]["content"] == "需要保留"
    history.remove_session("s", release_messages_only=True)
    assert history.get_sessions_messages_bulk(["missing", "s"]) == {"s": original["messages"]}
    assert history.get_session_message_window("s")["message_count"] == 1
    assert history.search_session_content("需要保留")[0]["session_id"] == "s"
    assert history.delete_history_by_id("s")
    assert not store.rows and not open_history(store).get_history_list()


@pytest.mark.parametrize("operation", ["rename", "pin", "move"])
def test_public_metadata_edits_preserve_unloaded_messages(open_history, operation):
    store = BasicStore()
    stored = {
        "session_id": "s",
        "project": "原项目",
        "title": "标题",
        "messages": [{"role": "user", "content": "正文"}],
    }
    store.save(stored)
    history = open_history(store)
    assert history.get_history_list()
    history.release_messages_except(set())
    if operation == "rename":
        assert history.rename_session("s", "改名")
        assert store.rows["s"]["title"] == "改名" and store.rows["s"]["user_edited_title"]
    elif operation == "pin":
        assert history.set_session_pinned("s", True)
        assert store.rows["s"]["pinned"]
    else:
        assert history.move_to_project_by_id("s", "新项目")
        assert store.rows["s"]["project"] == "新项目"
    assert store.rows["s"]["messages"] == [{"role": "user", "content": "正文"}]


@pytest.mark.parametrize("ready", [True, False])
def test_legacy_initialization_method_is_called(open_history, ready):
    class LegacyStore(BasicStore):
        def is_initialized(self):
            return ready

    history = open_history(LegacyStore())
    assert history._use_sqlite is ready
    if ready:
        assert history._ensure_history_loaded()


def test_noop_store_stays_disabled(open_history):
    history = open_history(BuiltInNoopStorageEngine())
    assert not history._use_sqlite and history._session_store is None


@pytest.mark.parametrize("bad", ["rejected", "summary", "different", "missing", "released"])
@pytest.mark.parametrize("operation", ["rename", "pin", "move"])
def test_failed_basic_edit_does_not_publish_or_rewrite_history(open_history, monkeypatch, bad, operation):
    store = BasicStore()
    original = {
        "session_id": "s",
        "project": "原项目",
        "title": "原标题",
        "message_count": 1,
        "messages": [{"role": "user", "content": "正文"}],
    }
    store.save(original)
    history = open_history(store)
    assert history.get_history_list()
    writes = []
    malformed = {
        "summary": dict(original, messages=[]),
        "different": dict(original, session_id="other"),
        "missing": None,
        "released": dict(original, _messages_released=True),
    }
    monkeypatch.setattr(store, "save", lambda data: writes.append(data) or False)
    monkeypatch.setattr(store, "get", lambda sid: malformed.get(bad, original))
    if operation == "rename":
        assert not history.rename_session("s", "改名")
    elif operation == "pin":
        assert not history.set_session_pinned("s", True)
    else:
        assert not history.move_to_project_by_id("s", "新项目")
    assert len(writes) == int(bad == "rejected")
    assert history.flush_for_exit()
    for row in (store.rows["s"], history.peek_session_record("s")):
        assert row["title"] == "原标题" and row["project"] == "原项目"
        assert not row.get("pinned") and not row.get("user_edited_title")
    assert original["messages"][0]["content"] == "正文"


def test_invalid_lightweight_response_can_be_retried(open_history, monkeypatch):
    store = BasicStore()
    store.save({"session_id": "s", "title": "现有记录", "messages": [{"role": "user", "content": "正文"}]})
    history = open_history(store)
    with monkeypatch.context() as broken:
        broken.setattr(store, "get_sessions_lightweight", lambda **kwargs: "invalid", raising=False)
        assert not history._ensure_history_loaded()
        assert not history._history_loaded
    assert history._ensure_history_loaded()
    assert history.get_history_list()[0]["title"] == "现有记录"


@pytest.mark.parametrize("discard", ["close", "remove", "limit", "import"])
@pytest.mark.parametrize("new_session", [True, False])
def test_unclaimed_save_survives_cache_eviction(open_history, discard, new_session):
    store = BasicStore()
    history = open_history(store)
    history._history_limit = 1
    user = {"role": "user", "content": "问题"}
    if not new_session:
        assert history.save_session([user], session_id="s")
        assert history.flush_for_exit()
    rows = [user, {"role": "assistant", "content": "最终正文"}]
    assert history.save_session(rows, session_id="s")
    if discard == "limit":
        assert history.save_session([user], session_id="other")
    elif discard == "import":
        history._import_record({"session_id": "other", "messages": [user], "title": "另一项"})
    else:
        assert history.remove_session("s", release_messages_only=discard == "close")

    assert history.flush_for_exit()
    reopened = open_history(store)
    assert [row["content"] for row in reopened.get_session_messages("s") or []] == ["问题", "最终正文"]
    if discard in {"limit", "import"}:
        assert store.rows["other"]["messages"][0]["content"] == "问题"


@pytest.mark.parametrize("operation", ["save_session", "update_session_by_id"])
def test_cache_sweep_cannot_split_install_and_delayed_schedule(open_history, monkeypatch, operation):
    from concurrent.futures import ThreadPoolExecutor

    store = BasicStore()
    history = open_history(store)
    assert history.save_session([{"role": "user", "content": "旧记录"}], session_id="s")
    assert history.flush_for_exit()
    schedule = history._schedule_save

    def interrupted(*args, **kwargs):
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(history.release_messages_except, set()).result(timeout=3)
        schedule(*args, **kwargs)

    monkeypatch.setattr(history, "_schedule_save", interrupted)
    rows = [{"role": "user", "content": "新记录"}]
    if operation == "update_session_by_id":
        assert history.update_session_by_id("s", rows)
    else:
        assert history.save_session(rows, session_id="s")
    assert history.flush_for_exit()
    assert store.rows["s"]["messages"][0]["content"] == "新记录"


@pytest.mark.parametrize("existing", [True, False])
@pytest.mark.parametrize("kind", ["pending", "retry", "while_reading"])
def test_first_successful_list_load_keeps_local_writes(open_history, monkeypatch, existing, kind):
    store = BasicStore()
    history = open_history(store)
    if existing:
        assert store.save({"session_id": "s", "title": "旧", "messages": [{"role": "user", "content": "旧"}]})
    assert store.save({"session_id": "before", "title": "其他", "messages": []})
    with monkeypatch.context() as patch:
        patch.setattr(store, "get_all", lambda **kwargs: None)
        assert history.save_session([{"role": "user", "content": "最新"}], session_id="s", title="最新")
        assert not history._history_loaded
    if kind == "retry":
        with monkeypatch.context() as patch:
            patch.setattr(store, "save", lambda record: False)
            assert not history.flush_for_exit()
    elif kind == "while_reading":
        read = store.get_all

        def delayed(**kwargs):
            result = read(**kwargs)
            assert history.flush_for_exit()
            return result

        monkeypatch.setattr(store, "get_all", delayed)
    result = history.get_history_list(sync_db=False)
    assert sorted(row["session_id"] for row in result) == ["before", "s"]
    assert next(row for row in result if row["session_id"] == "s")["title"] == "最新"
    assert history.get_session_messages("s")[0]["content"] == "最新"
    assert history.flush_for_exit()
    assert store.rows["s"]["messages"][0]["content"] == "最新"


@pytest.mark.parametrize("failed", [True, False])
def test_import_must_check_existing_rows_outside_basic_store_index(open_history, monkeypatch, failed):
    store = BasicStore()
    history = open_history(store)
    history._history_limit = 1
    assert store.save({"session_id": "first", "messages": []})
    assert store.save({"session_id": "s", "title": "原记录", "messages": [{"role": "user", "content": "保留"}]})
    assert history._ensure_history_loaded()
    assert "s" not in history._history_by_id
    source = {"session_id": "s", "title": "恢复", "messages": [{"role": "user", "content": "归档"}]}
    if failed:

        def unavailable(sid):
            raise OSError("暂时无法读取")

        monkeypatch.setattr(store, "get", unavailable)
        with pytest.raises(OSError):
            history._import_record(source)
        assert set(store.rows) == {"first", "s"}
    else:
        history._import_record(source)
        assert source["session_id"] != "s"
        assert store.rows[source["session_id"]]["messages"][0]["content"] == "归档"
    assert store.rows["s"]["messages"][0]["content"] == "保留"


@pytest.mark.parametrize("storage", ["disabled", "unavailable"])
@pytest.mark.parametrize("origin", ["save", "update", "import"])
@pytest.mark.parametrize("release", ["close", "sweep"])
def test_memory_only_session_is_not_discarded(open_history, monkeypatch, tmp_path, storage, origin, release):
    import json

    if storage == "disabled":
        monkeypatch.setenv("LLM_SESSION_SQLITE", "0")
        history = open_history(BasicStore())
    else:
        history = open_history(BuiltInNoopStorageEngine())
    assert not history._use_sqlite
    sid = "memory"
    messages = [{"role": "user", "content": "问题"}, {"role": "assistant", "content": "仅存的回答"}]
    if origin == "import":
        source = tmp_path / "chat.json"
        source.write_text(json.dumps({"session_id": sid, "messages": messages}), encoding="utf-8")
        imported = history.import_from_json(str(source))
        assert imported and imported.get("_keep_source") and source.exists()
        sid = imported["session_id"]
    elif origin == "update":
        assert history.save_session(messages[:1], session_id=sid)
        assert history.update_session_by_id(sid, messages)
    else:
        assert history.save_session(messages, session_id=sid)
    assert [row["content"] for row in history.get_session_messages(sid) or []] == ["问题", "仅存的回答"]
    history.flush_for_exit()
    if release == "close":
        assert not history.remove_session(sid)
    else:
        assert history.release_messages_except(set()) == 0
    assert [row["content"] for row in history.get_session_messages(sid) or []] == ["问题", "仅存的回答"]
    assert history.release_messages_except(set()) == 0
    if release == "close":
        assert history.remove_session(sid, release_messages_only=False)
    else:
        assert history.delete_history_by_id(sid)
    assert history.get_session_messages(sid) is None


def _original_session():
    return {
        "session_id": "s",
        "project": "项目",
        "title": "原标题",
        "message_count": 1,
        "messages": [{"role": "user", "content": "问题"}, {"role": "assistant", "content": "回答"}],
    }


def test_restore_while_session_service_is_still_on_previous_version(open_history, monkeypatch):
    from types import SimpleNamespace

    from plugins.storage_backend.utils import history_storage

    service = SimpleNamespace()
    monkeypatch.setattr(history_storage, "engine_messages", service)
    store = BasicStore()
    store.save(_original_session())
    history = open_history(store)
    assert history.get_history_list()
    restored = history.get_session_by_session_id("s", cache_messages=False)
    assert restored["messages"] == _original_session()["messages"]
    assert store.rows["s"] == _original_session()
    assert history_storage.valid_messages([{"role": "system"}, {"role": "tool"}])
    assert not history_storage.valid_messages([{"role": "unknown"}])
    assert not history_storage.valid_messages([{}])

    # 新服务发布后立刻采用其角色集合，不能沿用旧版规则。
    service.VALID_MESSAGE_ROLES = frozenset({"user"})
    assert not history_storage.valid_messages([{"role": "tool"}])


def _incomplete_record(problem):
    row = _original_session()
    if problem == "summary":
        row["messages"] = []
    elif problem == "released":
        row["_messages_released"] = True
    elif problem == "missing":
        row.pop("messages")
    elif problem == "different":
        row.update(session_id="other", messages=[{"role": "user", "content": "其他会话"}])
    elif problem == "missing-role":
        row["messages"][1].pop("role")
    elif problem == "unknown-role":
        row["messages"][1]["role"] = "alien"
    elif problem == "truncated":
        row["messages"][1] = None
    else:
        raise AssertionError(problem)
    return row


@pytest.mark.parametrize(
    "problem", ["summary", "different", "released", "missing", "truncated", "missing-role", "unknown-role"]
)
@pytest.mark.parametrize("method", ["get", "get_full_session"])
def test_failed_body_read_does_not_replace_cache_or_allow_append(open_history, monkeypatch, problem, method):
    from plugins.session_backend.core.conversation.chat_session import ChatSession

    store = BasicStore()
    original = _original_session()
    assert store.save(original)
    history = open_history(store)
    assert history.get_history_list()
    session = ChatSession(messages=original["messages"])
    session.session_id = "s"
    session._messages_loader = history.get_session_messages
    assert session.release_messages() == 2
    with monkeypatch.context() as broken:
        broken.setattr(store, method, lambda sid: _incomplete_record(problem), raising=False)
        with pytest.raises(RuntimeError, match="会话历史"):
            session.add_user_message("不要截断")
        assert session.messages_released
        assert history.peek_session_messages("s") is None
        assert history.get_sessions_messages_bulk(["s"]) == {}
    session.add_user_message("继续")
    assert [row["content"] for row in session.messages] == ["问题", "回答", "继续"]
    assert store.rows["s"] == _original_session()


@pytest.mark.parametrize(
    "problem", ["summary", "different", "released", "missing", "truncated", "missing-role", "unknown-role"]
)
def test_bad_archive_body_cannot_trigger_source_removal(open_history, monkeypatch, problem):
    store = BasicStore()
    store.save(_original_session())
    history = open_history(store)
    assert history.get_history_list()
    deletions = []
    monkeypatch.setattr(store, "read_for_archive", lambda sid: (_incomplete_record(problem), "v1"), raising=False)
    monkeypatch.setattr(store, "delete_archived_session", lambda *args: deletions.append(args) or True, raising=False)

    assert not history.archive_history(0)
    assert not deletions and not list(history.archive_dir.iterdir())
    assert history.get_history_list()[0]["session_id"] == "s"
    assert store.rows["s"] == _original_session()


@pytest.mark.parametrize(
    "problem", ["summary", "released", "missing", "truncated", "missing-role", "unknown-role", "extras"]
)
def test_bad_full_read_cannot_replace_existing_export(open_history, monkeypatch, tmp_path, problem):
    store = BasicStore()
    store.save(_original_session())
    history = open_history(store)
    assert history.get_history_list()
    target = tmp_path / "existing.zip"
    target.write_bytes(b"previous")
    if problem == "extras":

        def unavailable(_sid):
            raise OSError("暂时无法读取")

        monkeypatch.setattr(store, "load_msg_extras", unavailable, raising=False)
    else:
        monkeypatch.setattr(store, "get", lambda sid: _incomplete_record(problem))
    assert history.export_project_archive("项目", output_path=str(target)) is None
    assert target.read_bytes() == b"previous"
    assert store.rows["s"] == _original_session()


def test_bulk_response_cannot_replace_pending_or_add_unrequested_records(open_history, monkeypatch):
    store = BasicStore()
    store.save(_original_session())
    history = open_history(store)
    assert history.save_session([{"role": "user", "content": "最新"}], session_id="s")

    def read(ids):
        assert ids == ["valid", "bad", "empty"]
        return {
            "s": [{"role": "user", "content": "旧记录"}],
            "valid": [{"role": "user", "content": "可读"}],
            "bad": [{"role": "user", "content": "部分"}, None],
            "empty": [],
            "other": [{"role": "user", "content": "未请求"}],
        }

    monkeypatch.setattr(store, "get_full_messages_by_ids", read, raising=False)
    result = history.get_sessions_messages_bulk(["s", "valid", "bad", "valid", "empty"])
    assert set(result) == {"s", "valid", "empty"}
    assert result["s"][0]["content"] == "最新"
    assert result["valid"][0]["content"] == "可读" and result["empty"] == []
