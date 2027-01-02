# -*- coding: utf-8 -*-
"""回归：会话模型选择持久化 + 卡片模型标签多供应商消歧。

症状（前后端架构重构后）：
1. 单窗口多会话共用窗口级模型：选模型只写进内存 session.metadata["model"]，
   会话元数据不随会话落库（sessions 表无 metadata 列、保存链不带 metadata），
   切会话从历史库重建 ChatSession 后选择丢失 → 模型串会话。
2. assistant 消息只落 model_name，缺 config_id/provider_name（worker 不写、
   UI 收尾只补本轮第一条），点击页脚模型名时多供应商同名模型
   （如 deepseek-v4.1-flash）无法唯一解析 → 弹「未找到供应商」。
"""

import sys
import types
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import plugins.storage_backend.utils.history_manager as history_module
from plugins.storage_backend.utils.history_manager import HistoryManager

_SHARED_MODEL = "deepseek-v4.1-flash"
_CFG_SHARED = {
    "cid-1": {"provider_name": "P1", "display_name": "P1", "模型名称": _SHARED_MODEL, "模型列表": [_SHARED_MODEL]},
    "cid-2": {"provider_name": "P2", "display_name": "P2", "模型名称": _SHARED_MODEL, "模型列表": [_SHARED_MODEL]},
}
_CFG_BASIC = {
    "cid-cur": {"provider_name": "Cur", "display_name": "Cur", "模型名称": "model-cur", "模型列表": ["model-cur"]},
    "cid-a": {"provider_name": "Alpha", "display_name": "Alpha", "模型名称": "model-a", "模型列表": ["model-a"]},
    "cid-b": {"provider_name": "Beta", "display_name": "Beta", "模型名称": "model-b", "模型列表": ["model-b"]},
}


# ==================== 会话 metadata 持久化 ====================


def _mk_session(sid: str, **kw):
    base = {
        "session_id": sid,
        "title": f"会话{sid}",
        "project": "默认项目",
        "messages": [{"role": "user", "content": "hi", "timestamp": "2026-12-20 00:00:00"}],
    }
    base.update(kw)
    return base


@pytest.fixture
def store(tmp_path):
    from plugins.storage_backend.store.session_store import SessionStore
    from plugins.storage_backend.utils.db_manager import DatabaseManager

    SessionStore._instance = None
    DatabaseManager._instance = None
    s = SessionStore(str(tmp_path))
    assert s.is_initialized
    yield s
    try:
        s.close()
    except Exception:
        pass
    SessionStore._instance = None
    DatabaseManager._instance = None


def test_store_metadata_roundtrip(store):
    """保存的 session.metadata 落库并能从完整读取/轻量列表读回。"""
    meta = {"model": {"config_id": "cid-1", "model_name": _SHARED_MODEL, "provider_name": "P1"}}
    store.save_session(_mk_session("s1", metadata=meta))
    assert store.get_session("s1")["metadata"] == meta
    rows = {r["session_id"]: r for r in store.get_sessions_lightweight()}
    assert rows["s1"]["metadata"] == meta
    assert store.get_session("s1")["messages"], "消息本体不受 metadata 列影响"


def test_store_migration_adds_metadata_to_old_db(tmp_path):
    """老库（无 metadata 列）启动时 ALTER 补齐且默认空 dict。"""
    import sqlite3

    from plugins.storage_backend.store.session_store import SessionStore
    from plugins.storage_backend.utils.db_manager import DatabaseManager

    db_path = tmp_path / "sessions.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        "CREATE TABLE sessions (session_id TEXT PRIMARY KEY, title TEXT, project TEXT, "
        "messages BLOB, system_prompt TEXT, compaction_state BLOB, compaction_cache BLOB, "
        "message_count INTEGER, user_edited_title INTEGER, created_at TEXT, updated_at TEXT, "
        "pinned INTEGER DEFAULT 0)"
    )
    conn.execute(
        "INSERT INTO sessions (session_id, title, project, messages, message_count, created_at, updated_at) "
        "VALUES ('old1', '老会话', '默认项目', x'00', 1, '2026-12-01 00:00:00', '2026-12-01 00:00:00')"
    )
    conn.commit()
    conn.close()

    SessionStore._instance = None
    DatabaseManager._instance = None
    store = SessionStore(str(tmp_path))
    try:
        cols = [c["name"] for c in store._db.get_table_info(store.TABLE_NAME)]
        assert "metadata" in cols
        got = store.get_session("old1")
        assert got is not None and got.get("metadata") == {}
    finally:
        store.close()
        SessionStore._instance = None
        DatabaseManager._instance = None


class _FakeSessionStore:
    is_initialized = True

    def __init__(self, sessions):
        self.sessions = sessions
        self.saved = {}

    def get_sessions_lightweight(self, limit=500):
        return [dict(s) for s in self.sessions[:limit]]

    def get_session_count(self):
        return len(self.sessions)

    def save_session(self, session):
        self.saved[session["session_id"]] = session
        return True

    def get_session(self, session_id):
        return self.saved.get(session_id)

    def get_projects(self):
        return ["默认项目"]


def _make_manager(monkeypatch, tmp_path):
    monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: tmp_path)
    monkeypatch.setattr(HistoryManager, "_init_storage", lambda self: None)
    return HistoryManager()


def test_history_save_session_keeps_existing_metadata(monkeypatch, tmp_path):
    """保存链不传 metadata（None）时保留会话现有元数据（模型选择不丢）。"""
    manager = _make_manager(monkeypatch, tmp_path)
    meta = {"model": {"config_id": "cid-1", "model_name": _SHARED_MODEL, "provider_name": "P1"}}
    manager._history_loaded = True
    manager._history_sessions = [
        {**_mk_session("s1"), "metadata": meta},
    ]
    manager._persist_session = lambda _record: None
    manager.save_session(
        [{"role": "user", "content": "更新", "timestamp": "2026-12-20 01:00:00"}],
        session_id="s1",
    )
    rec = next(s for s in manager._history_sessions if s["session_id"] == "s1")
    assert rec["metadata"] == meta


def test_history_update_session_by_id_keeps_and_updates_metadata(monkeypatch, tmp_path):
    manager = _make_manager(monkeypatch, tmp_path)
    old_meta = {"model": {"config_id": "cid-1", "model_name": _SHARED_MODEL, "provider_name": "P1"}}
    new_meta = {"model": {"config_id": "cid-2", "model_name": _SHARED_MODEL, "provider_name": "P2"}}
    manager._history_loaded = True
    manager._history_sessions = [{**_mk_session("s1"), "metadata": old_meta}]
    manager._persist_session = lambda _record: None

    manager.update_session_by_id("s1", [{"role": "user", "content": "hi2"}])
    rec = next(s for s in manager._history_sessions if s["session_id"] == "s1")
    assert rec["metadata"] == old_meta

    manager.update_session_by_id("s1", [{"role": "user", "content": "hi3"}], metadata=new_meta)
    rec = next(s for s in manager._history_sessions if s["session_id"] == "s1")
    assert rec["metadata"] == new_meta


def test_persistable_metadata_filters_private_keys():
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    session = types.SimpleNamespace(
        metadata={
            "model": {"config_id": "cid-1", "model_name": _SHARED_MODEL},
            "project": "p",
            "_pending_command": {"name": "x"},
            "_ephemeral_session": True,
        }
    )
    assert OpenAIChatToolWindow._persistable_session_metadata(session) == {
        "model": {"config_id": "cid-1", "model_name": _SHARED_MODEL},
        "project": "p",
    }
    assert OpenAIChatToolWindow._persistable_session_metadata(object()) == {}


# ==================== 会话模型恢复 / 选择落库 ====================


def _make_window_stub(valid_configs=None, session=None):
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    inst = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    inst._valid_configs = dict(valid_configs or {})
    inst._current_provider_name = "cid-cur"
    inst._current_model_name = "model-cur"
    inst._user_manually_selected_model = False
    inst._pending_model_restore = None
    inst._display_to_config_id = {}
    inst._refresh_count = 0
    inst.session_manager = types.SimpleNamespace(get_current_session=lambda: session)
    inst._update_model_selector_btn = lambda: None
    inst._refresh_context_usage_indicator = lambda: setattr(inst, "_refresh_count", inst._refresh_count + 1)
    return inst


def test_follow_session_meta_model_restores_selection():
    session = types.SimpleNamespace(
        metadata={"model": {"config_id": "cid-b", "model_name": "model-b", "provider_name": "Beta"}},
        messages=[],
    )
    inst = _make_window_stub(_CFG_BASIC, session)
    inst._follow_session_meta_model(session)
    assert (inst._current_provider_name, inst._current_model_name) == ("cid-b", "model-b")


def test_follow_session_meta_model_pending_when_configs_not_loaded():
    """启动早期 _valid_configs 未加载 → 暂存待 _load_model_configs 补恢复。"""
    session = types.SimpleNamespace(
        metadata={"model": {"config_id": "cid-b", "model_name": "model-b", "provider_name": "Beta"}},
        messages=[],
    )
    inst = _make_window_stub({}, session)
    inst._follow_session_meta_model(session)
    assert inst._pending_model_restore == ("model-b", "Beta", "cid-b")
    assert (inst._current_provider_name, inst._current_model_name) == ("cid-cur", "model-cur")


def test_follow_session_meta_model_stale_config_uses_provider_hint():
    session = types.SimpleNamespace(
        metadata={"model": {"config_id": "cid-gone", "model_name": "model-b", "provider_name": "Beta"}},
        messages=[],
    )
    inst = _make_window_stub(_CFG_BASIC, session)
    inst._follow_session_meta_model(session)
    assert (inst._current_provider_name, inst._current_model_name) == ("cid-b", "model-b")


def test_resolve_history_model_target_rejects_mismatched_config_id():
    """错配的 (config_id, model_name) 历史数据不得被当成合法目标。"""
    cfgs = {
        "cid-cmd": {
            "provider_name": "Cmd",
            "display_name": "Cmd",
            "模型名称": "vendor/model-b",
            "模型列表": ["vendor/model-b"],
        },
    }
    inst = _make_window_stub(cfgs, None)
    # 旧实现 config_id 直查不校验归属 → 会返回 ("cid-cmd", "model-b")
    assert inst._resolve_history_model_target("model-b", "", "cid-cmd") is None


def test_follow_session_model_disambiguates_by_session_metadata():
    session = types.SimpleNamespace(
        metadata={"model": {"config_id": "cid-2", "model_name": _SHARED_MODEL}},
        messages=[{"role": "assistant", "model_name": _SHARED_MODEL}],
    )
    inst = _make_window_stub(_CFG_SHARED, session)
    inst._follow_session_model(session.messages)
    assert (inst._current_provider_name, inst._current_model_name) == ("cid-2", _SHARED_MODEL)


def test_follow_session_model_disambiguates_by_history_config_id():
    messages = [
        {"role": "assistant", "model_name": _SHARED_MODEL, "config_id": "cid-1"},
        {"role": "assistant", "model_name": _SHARED_MODEL},
    ]
    session = types.SimpleNamespace(metadata={}, messages=messages)
    inst = _make_window_stub(_CFG_SHARED, session)
    inst._follow_session_model(messages)
    assert (inst._current_provider_name, inst._current_model_name) == ("cid-1", _SHARED_MODEL)


def test_follow_session_model_ambiguous_without_evidence_keeps_current():
    messages = [{"role": "assistant", "model_name": _SHARED_MODEL}]
    session = types.SimpleNamespace(metadata={}, messages=messages)
    inst = _make_window_stub(_CFG_SHARED, session)
    inst._follow_session_model(messages)
    assert (inst._current_provider_name, inst._current_model_name) == ("cid-cur", "model-cur")


def test_follow_session_model_ignores_window_current_for_disambiguation():
    """切会话恢复时窗口当前还是上一个会话的模型，不得拿它当依据。"""
    cfgs = {
        "cid-cur": {"provider_name": "Cur", "display_name": "Cur", "模型名称": _SHARED_MODEL, "模型列表": [_SHARED_MODEL]},
        "cid-2": {"provider_name": "P2", "display_name": "P2", "模型名称": _SHARED_MODEL, "模型列表": [_SHARED_MODEL]},
    }
    messages = [{"role": "assistant", "model_name": _SHARED_MODEL}]
    session = types.SimpleNamespace(metadata={}, messages=messages)
    inst = _make_window_stub(cfgs, session)
    inst._current_model_name = _SHARED_MODEL
    inst._follow_session_model(messages)
    assert (inst._current_provider_name, inst._current_model_name) == ("cid-cur", _SHARED_MODEL)


class _Item:
    def __init__(self, value):
        self.value = value


class _FakeCfg:
    def __init__(self, saved, selected):
        self.llm_saved_providers = _Item(saved)
        self.llm_selected_model = _Item(selected)

    def set(self, item, value, save=False):
        item.value = value


def test_selecting_model_records_session_metadata_and_persists(monkeypatch):
    """选模型 → 写 session.metadata["model"] → 置脏并触发会话保存。"""
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    saved = {k: dict(v) for k, v in _CFG_BASIC.items()}
    session = types.SimpleNamespace(session_id="s1", metadata={}, messages=[])
    inst = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    inst._valid_configs = {k: dict(v) for k, v in saved.items()}
    inst._display_to_config_id = {}
    inst._current_provider_name = "cid-a"
    inst._current_model_name = "model-a"
    inst._user_manually_selected_model = False
    inst._session_dirty = False
    inst._save_calls = []
    inst._save_current_session_to_history = lambda: inst._save_calls.append(True)
    inst._load_model_configs = lambda: None
    inst._update_model_selector_btn = lambda: None
    inst._refresh_context_usage_indicator = lambda: None
    inst._update_balance_display = lambda: None
    inst._model_selector_visible = lambda: False
    inst.cfg = _FakeCfg(saved, "cid-a")
    monkeypatch.setattr("plugins.model_backend.core.modelmeta.editor_settings.base_settings", lambda: inst.cfg)
    inst.session_manager = types.SimpleNamespace(get_current_session=lambda: session)

    from plugins.foundation.infra import usage_service

    monkeypatch.setattr(
        usage_service.UsageService,
        "get_instance",
        classmethod(lambda cls: types.SimpleNamespace(invalidate=lambda cid: None)),
    )

    inst._on_model_selected_from_popup("cid-b", "model-b")
    assert inst.cfg.llm_selected_model.value == "cid-b"
    assert session.metadata["model"] == {
        "config_id": "cid-b",
        "model_name": "model-b",
        "provider_name": "Beta",
    }
    assert inst._session_dirty is True
    assert inst._save_calls == [True]


# ==================== 卡片模型标签点击消歧 ====================


def _make_switch_stub(valid_configs, session=None):
    inst = _make_window_stub(valid_configs, session)
    inst._switch_calls = []
    inst._on_model_selected_from_popup = lambda cid, model: inst._switch_calls.append((cid, model))
    return inst


def test_switch_ambiguous_model_resolves_by_session_metadata():
    session = types.SimpleNamespace(
        metadata={"model": {"config_id": "cid-2", "model_name": _SHARED_MODEL}},
        messages=[],
    )
    inst = _make_switch_stub(_CFG_SHARED, session)
    assert inst._switch_to_message_model(_SHARED_MODEL, "", "") is True
    assert inst._switch_calls == [("cid-2", _SHARED_MODEL)]


def test_switch_ambiguous_model_resolves_by_history_config_id():
    session = types.SimpleNamespace(
        metadata={},
        messages=[{"role": "assistant", "model_name": _SHARED_MODEL, "config_id": "cid-1"}],
    )
    inst = _make_switch_stub(_CFG_SHARED, session)
    assert inst._switch_to_message_model(_SHARED_MODEL, "", "") is True
    assert inst._switch_calls == [("cid-1", _SHARED_MODEL)]


def test_switch_ambiguous_model_resolves_by_window_current():
    cfgs = {
        "cid-cur": {"provider_name": "Cur", "display_name": "Cur", "模型名称": _SHARED_MODEL, "模型列表": [_SHARED_MODEL]},
        "cid-2": {"provider_name": "P2", "display_name": "P2", "模型名称": _SHARED_MODEL, "模型列表": [_SHARED_MODEL]},
    }
    session = types.SimpleNamespace(metadata={}, messages=[])
    inst = _make_switch_stub(cfgs, session)
    inst._current_model_name = _SHARED_MODEL
    assert inst._switch_to_message_model(_SHARED_MODEL, "", "") is True
    assert inst._switch_calls == [("cid-cur", _SHARED_MODEL)]


def test_switch_ambiguous_model_without_evidence_rejected():
    session = types.SimpleNamespace(metadata={}, messages=[])
    inst = _make_switch_stub(_CFG_SHARED, session)
    assert inst._switch_to_message_model(_SHARED_MODEL, "", "") is False
    assert inst._switch_calls == []


# ==================== worker 消息模型元数据 ====================


def test_worker_attaches_model_metadata_triplet():
    from plugins.model_backend.inference.model_exchange import ModelExchange

    worker = ModelExchange.__new__(ModelExchange)
    worker._cached_model_name = _SHARED_MODEL
    worker._cached_config_id = "cid-1"
    worker._cached_provider_name = "P1"
    worker._last_llm_elapsed_ms = 0.0
    worker._last_ttft_ms = 0.0

    msg = worker._make_assistant_msg("hi", _SHARED_MODEL, None, "2026-12-20 02:00:00")
    assert msg["model_name"] == _SHARED_MODEL
    assert msg["config_id"] == "cid-1"
    assert msg["provider_name"] == "P1"

    tool_msg = worker._attach_model_meta({"role": "assistant", "timestamp": "x"})
    assert tool_msg["model_name"] == _SHARED_MODEL
    assert tool_msg["config_id"] == "cid-1"
    assert tool_msg["provider_name"] == "P1"


def test_resolve_model_config_for_carries_config_id():
    """发给 worker 的 llm_config 必须带 config_id（消息元数据与卡片回溯的来源）。"""
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    inst = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    inst._valid_configs = {
        "cid-b": dict(_CFG_BASIC["cid-b"]),
    }
    inst._display_to_config_id = {}
    inst._current_provider_name = "cid-b"
    inst._current_model_name = "model-b"
    inst.cfg = types.SimpleNamespace(llm_model_overrides=None)

    def _fake_apply_defaults(config, model_name, declared=None, provider=""):
        return config

    from plugins.model_backend.core.modelmeta import model_capabilities

    old = model_capabilities.apply_model_defaults
    model_capabilities.apply_model_defaults = _fake_apply_defaults
    try:
        cfg = OpenAIChatToolWindow._resolve_model_config_for(inst, "cid-b", "model-b")
    finally:
        model_capabilities.apply_model_defaults = old
    assert cfg.get("config_id") == "cid-b"
    assert cfg.get("模型名称") == "model-b"


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
