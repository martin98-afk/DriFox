"""追问生成只读取最近对话，使用独立的模型设置。"""

import json
from importlib import import_module
from pathlib import Path

import pytest

generator = import_module("plugins.system-follow-up.ui.generator")
ROOT = Path(__file__).resolve().parents[2] / "plugins"


def test_recent_conversation_only():
    history = [
        {"role": "system", "content": "系统提示"},
        {"role": "user", "content": "第一轮"},
        {"role": "assistant", "content": "第一轮回复"},
        {"role": "user", "content": "比较两个算法"},
        {"role": "assistant", "content": "上轮结果"},
        {"role": "user", "content": [{"type": "text", "text": "内存呢"}, {"type": "image_url", "url": "图片"}]},
        {"role": "assistant", "content": "调用工具", "tool_calls": [{"name": "read"}]},
        {"role": "tool", "content": "工具返回结果"},
        {"role": "user", "content": "注入内容", "_hook_injected": True},
        {"role": "assistant", "content": "<think>思考</think>第二个更省内存<ask>旧追问</ask>"},
    ]
    assert generator.conversation(history) == [
        *history[1:5],
        {"role": "user", "content": "内存呢"},
        {"role": "assistant", "content": "第二个更省内存"},
    ]
    assert not generator.conversation(history[:-1])
    assert not generator.conversation(history + [{"role": "user", "content": "新请求"}])


@pytest.mark.parametrize("output", ["", "NONE", "none", "<ask>问题</ask>", "第一条\n第二条", "/clear", "长" * 121])
def test_unsuitable_output_is_silent(output):
    assert generator.prediction(output) == ""


def test_simple_prediction():
    assert generator.prediction("<think>思考</think>\n“再比较一下耗时”") == "再比较一下耗时"


def test_picker_roundtrip(qtbot, tmp_path, monkeypatch):
    from plugins.extension_host.contracts.plugin_config import parse_config_schema
    from plugins.extension_host.managers.plugin_config_store import PluginConfigStore
    from plugins.extension_host.registries.plugin_config_registry import PluginConfigRegistry
    from plugins.qt_frontend.widgets.cards.settings.plugin_config_form import PluginConfigForm

    name = "system-follow-up"
    manifest = json.loads((ROOT / name / ".drifox-plugin/plugin.json").read_text())
    assert {"model.complete", "provider.list", "model.enumerate", "input.suggest"} <= set(manifest["capabilities"])
    assert "input.write" not in manifest["capabilities"]
    assert "<ask>" not in (ROOT / "system-hooks/hooks/hooks.json").read_text()
    registry = PluginConfigRegistry()
    monkeypatch.setattr(PluginConfigRegistry, "get_instance", lambda: registry)
    monkeypatch.setattr(PluginConfigStore, "_path", lambda self, plugin: tmp_path / plugin / "config.json")
    monkeypatch.setattr(
        PluginConfigForm, "_load_model_tree", lambda self: [("本地", [("chat", False), ("mini", False)])]
    )
    registry.register(parse_config_schema(name, manifest["config_schema"]))
    form = PluginConfigForm(name)
    qtbot.addWidget(form)
    picker = form._rows["follow_up_model"]
    assert picker.currentData() == ""
    picker.provider_combo.setCurrentIndex(1)
    picker.model_combo.setCurrentIndex(1)
    assert PluginConfigStore().get(name, "follow_up_model") == "本地:mini"
    restored = PluginConfigForm(name)
    qtbot.addWidget(restored)
    picker = restored._rows["follow_up_model"]
    assert picker.currentData() == "本地:mini"
    picker.provider_combo.setCurrentIndex(0)
    assert not PluginConfigStore().get(name, "follow_up_model")


@pytest.mark.parametrize(
    ("raw", "text"),
    [
        ('{"suggestion":"再测内存","confidence_score":0.83,"p_iqv3_low":0.1}', "再测内存"),
        ('{"suggestion":null}', ""),
        ('{"suggestion":false}', ""),
        ('{"suggestion":"第一条\\n第二条"}', ""),
        ('{"suggestion":"<ask>旧追问</ask>"}', ""),
        ('{"suggestion":["第一条","第二条"]}', ""),
        ('{"suggestion":"未结束', ""),
        ('{"explanation":"无建议"}', ""),
        ('```json\n{"suggestion":"再测一次"}\n```', "再测一次"),
        ('<think>reason</think>{"suggestion":"帮我对比一下"}', "帮我对比一下"),
    ],
)
def test_structured_suggestion(raw, text):
    assert generator.prediction(raw) == text


def test_history_preserves_recent_user_goals_and_limits_payload():
    rows = []
    for i in range(12):
        rows.extend([{"role": "user", "content": f"目标{i}"}, {"role": "assistant", "content": f"回复{i}"}])
    history = generator.conversation(rows)
    assert len(history) == 16 and history[0]["content"] == "目标4"
    assert history[-1]["content"] == "回复11"
    for row in rows:
        row["content"] = row["content"] + "长" * 8000 + "末尾"
    history = generator.conversation(rows)
    assert sum(len(row["content"]) for row in history) <= 12000
    assert history[0]["role"] == "user"
    assert history[-1]["content"].startswith("回复11") and history[-1]["content"].endswith("末尾")


@pytest.mark.parametrize("meta", [{"_partial": True}, {"finish_reason": "cancelled"}, {"tool_calls": [{}]}])
def test_unfinished_history_never_predicts_from_previous_turn(meta):
    rows = [{"role": "user", "content": "问题"}, {"role": "assistant", "content": "结果"}]
    assert not generator.conversation([*rows, rows[0], {**rows[1], **meta}])

def test_draft_conversation_matches_final_conversation_key():
    import importlib

    pred = importlib.import_module("plugins.system-follow-up.ui.prediction")
    base = [
        {"role": "user", "content": "第一轮目标"},
        {"role": "assistant", "content": "第一轮回复"},
        {"role": "user", "content": "帮我修这个内存泄漏"},
    ]
    answer = "定位到了：是缓存池持有了引用，清掉 after 回调即可。"
    final_messages = base + [{"role": "assistant", "content": answer}]
    partial_messages = base + [{"role": "assistant", "content": answer, "_partial": True}]
    prefix_only = list(base)

    t_final = pred.conversation(final_messages)
    assert t_final == pred.draft_conversation(final_messages, answer)
    assert t_final == pred.draft_conversation(partial_messages, answer)
    assert t_final == pred.draft_conversation(prefix_only, answer)


def test_only_saved_sessions_use_disk_cache(qtbot, tmp_path):
    from PyQt5.QtCore import QObject

    cache_module = import_module("plugins.system-follow-up.ui.history_cache")
    pool = {"storage.data_dir": tmp_path, "session.history": {"find_index": lambda sid: 0 if sid == "saved" else None}}
    owner = QObject()
    cache = cache_module.HistoryCache(owner, pool, limit=2)
    history = [{"role": "user", "content": "敏感的上下文"}, {"role": "assistant", "content": "回复原文"}]
    key = generator._turn_key("saved", "mini", history)
    cache.remember(key, "再比较内存", pool)
    cache.remember(generator._turn_key("temporary", "", history), "不该写入", pool)
    cache.flush()
    raw = cache.path.read_text()
    assert "敏感的上下文" not in raw and "回复原文" not in raw and "不该写入" not in raw
    restored = cache_module.HistoryCache(owner, pool, limit=2)
    assert restored.entries == {"saved": ("mini", key.fingerprint, "再比较内存")}
    restored.forget("saved")
    restored.flush()
    assert not cache_module.HistoryCache(owner, pool, limit=2).entries
