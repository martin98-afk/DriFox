"""只读工具选择子代理的权限、预算、排序和调用链。"""

import json
import threading
import time
from types import SimpleNamespace

import pytest

from plugins.tool_runtime.runtime import tool_selection as selection
from plugins.foundation.utils.config import Settings
from tests.core.test_capability_hint import _worker
from tests.core.test_capability_learning import lab as lab


@pytest.fixture
def setup(lab, monkeypatch):
    cfg = Settings.get_instance()
    cfg.tool_selection = SimpleNamespace(value="auto")
    cfg.tool_selection_model = SimpleNamespace(value="")
    lab.setting.value = False
    lab.add("z_first", "查询库存")
    lab.add("z_second", "查询库存")
    lab.reg.get("z_second").schema["function"]["parameters"] = {
        "type": "object",
        "properties": {"day": {"type": "string", "description": "历史日期", "default": "不应暴露的值"}},
        "required": ["day"],
    }
    worker, events = _worker(lab, "查昨天的库存", "session-A")
    worker.llm_config = {"API_URL": "https://model.invalid", "API_KEY": "mock-key", "模型名称": "test"}
    lab.ctx["_session_events"] = events
    lab.worker = worker
    lab.events = events
    lab.inputs = []
    lab.responses = []

    def complete(config, sid, messages, cancelled, timeout):
        assert sid == "session-A"
        assert "不应暴露" not in str(messages) and "mock-key" not in str(messages)
        lab.inputs.append(json.loads(messages[-1]["content"]))
        return lab.responses.pop(0)

    monkeypatch.setattr(selection, "_complete", complete)
    selection.bind(events, worker)
    return lab


def search(lab, query="查询库存", **kw):
    result = lab.call("tool_search", queries=[query], top_k=1, **kw)
    assert result.success, result.error
    return result.content


def test_reorder_before_pagination_no_side_effects(setup):
    lab = setup
    lab.responses = ['{"pick":[2]}']
    assert "z_second" in search(lab)
    assert "z_first" in search(lab, page=2)
    assert "z_second" in search(lab)
    assert len(lab.inputs) == 1 and not lab.calls
    assert lab.inputs[0]["candidates"][1]["args"]["day"] == [True, "string", "历史日期"]
    assert lab.inputs[0]["task"] == "查昨天的库存"
    lab.denied.add("z_second")
    assert "z_second" not in search(lab)


def test_expand_and_validate_after_failure(setup):
    lab = setup
    lab.add("additional", "historical ledger")
    lab.responses = ['{"search":[{"step":1,"query":"historical ledger"}]}', '{"pick":[1]}']
    assert "additional" in search(lab, "完全无交集")
    assert len(lab.inputs) == 2 and not lab.inputs[0]["candidates"]
    lab.events.selection.observe([dict(name="additional", success=False)])
    lab.responses = ['{"pick":[1]}']
    assert "additional" in search(lab, "historical ledger")
    assert lab.inputs[-1]["candidates"][0]["previous_failure"]
    assert not lab.calls


def test_none_found_only_one_search_budget(setup):
    lab = setup
    lab.responses = ['{"search":[{"step":1,"query":"invisible"}]}']
    assert "没有找到" in search(lab, "无匹配")
    assert len(lab.inputs) == 1


@pytest.mark.parametrize("reason", ["closed", "child", "restricted", "role", "cancel", "sid", "nested", "fast"])
def test_no_delegation_when_scoped_or_cancelled(setup, reason):
    lab = setup
    if reason == "closed":
        lab.events.emit("abort")
    if reason == "child":
        lab.ctx["is_subagent_call"] = True
    if reason == "restricted":
        lab.events.allowed_tools = {"tool_search"}
    if reason == "role":
        lab.denied.add("subagent")
    if reason == "cancel":
        lab.ctx["_cancelled"] = lambda: True
    if reason == "sid":
        lab.events.sid = "other"
    if reason == "nested":
        lab.ctx["_expected_entry"] = lab.reg.get("tool_search")
    if reason == "fast":
        lab.events.selection.mode = "fast"
    lab.call("tool_search", queries=["查询库存"])
    assert not lab.inputs and not lab.calls


def test_explicit_and_unambiguous_skips(setup):
    lab = setup
    lab.add("unique_sample", "标本校准")
    assert "unique_sample" in search(lab, "标本校准")
    lab.events.selection.mode = "precise"
    for kw in (dict(tool_names=["z_second"]), dict(mode="list"), dict(mode="experience", queries=["库存"])):
        assert lab.call("tool_search", **kw).success
    assert not lab.inputs
    lab.responses = ['{"pick":[1]}']
    assert "unique_sample" in search(lab, "标本校准")
    assert len(lab.inputs) == 1


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "bad",
        '{"pick":[true]}',
        '{"pick":[-1]}',
        '{"pick":[100]}',
        '{"pick":["z_second"]}',
        '{"call":"z_second","arguments":{}}',
    ],
)
def test_invalid_response_cannot_forge_definition(setup, bad):
    lab = setup
    lab.responses = [bad]
    assert "z_first" in search(lab)
    assert not lab.calls and len(lab.inputs) == 1 and not lab.events.selection.cache


def test_deep_verify_and_permission_change(setup, monkeypatch):
    lab = setup
    lab.events.selection.mode = "deep"
    lab.denied.add("z_first")
    lab.add("team", "查询库存")
    lab.reg.get("team").team_only = True
    lab.responses = ['{"pick":[1]}', '{"pick":[1]}']
    assert "z_second" in search(lab)
    assert len(lab.inputs) == 2 and lab.inputs[-1]["verify"] == [1]
    assert all(c["name"] == "z_second" for body in lab.inputs for c in body["candidates"])
    lab.denied.clear()

    def deny(*a):
        lab.denied.add("z_second")
        return '{"pick":[2]}'

    monkeypatch.setattr(selection, "_complete", deny)
    assert "z_second" not in search(lab, "库存")


def test_time_limit_ignores_late_results(setup, monkeypatch):
    lab = setup
    release = threading.Event()
    started = threading.Event()

    def slow(*args):
        started.set()
        release.wait(3)
        return '{"pick":[2]}'

    monkeypatch.setattr(selection, "_complete", slow)
    monkeypatch.setitem(selection._LIMITS, "auto", (2, 3, 0.1))
    start = time.monotonic()
    try:
        assert "z_first" in search(lab)
        assert started.is_set() and time.monotonic() - start < 1
    finally:
        release.set()
    assert not lab.events.selection.cache and not lab.calls


def test_per_turn_budget_and_new_message(setup):
    lab = setup
    agent = lab.events.selection
    lab.responses = ['{"pick":[1]}'] * 5
    agent.mode = "precise"
    for i in range(7):
        search(lab, "库存" + str(i))
    assert agent.requests == 4
    lab.worker.session_messages.append(dict(role="user", _turn_id="next", content="查看新库存"))
    selection.bind(lab.events, lab.worker)
    assert lab.events.selection is not agent and lab.events.selection.requests == 0
    assert lab.events.selection.task == "查看新库存"
    lab.events.emit("finish")
    assert lab.events.selection is None


def test_available_models_and_exact_session_resolution():
    config = {"模型名称": "small", "模型列表": ["small"], "display_name": "服务商", "API_KEY": "private"}
    saved = {"provider": config, "other": {"capability_type": "image_generation", "模型名称": "img"}}
    cfg = SimpleNamespace(llm_saved_providers=SimpleNamespace(value=saved))
    assert selection.model_choices(cfg) == {"provider||small": "服务商 · small"}

    class Window:
        _valid_configs = saved

        def current(self):
            pass

        def _get_model_list_for_provider(self, cid):
            return ["small"]

        def _finalize_model_config(self, data, model):
            return data

    ex = SimpleNamespace(_backend=SimpleNamespace(_get_model_config=Window().current))
    assert selection._resolve_model("provider||small", {}, ex) == config
    assert not selection._resolve_model("other||img", {}, ex)
    assert not selection._resolve_model("provider||missing", {}, ex)
    assert not selection._resolve_model("removed||small", {}, ex)


def test_multi_query_returns_selected_definition_first(setup):
    lab = setup
    lab.add("z_third", "historical ledger")
    lab.responses = ['{"pick":[3]}']
    result = lab.call("tool_search", queries=["查询库存", "historical ledger"], top_k=1)
    assert result.success and "z_third" in result.content and "z_first" not in result.content
    assert len(lab.inputs) == 1


def test_cancel_in_flight_never_expands_queries(setup, monkeypatch):
    lab = setup
    cancelled = threading.Event()
    lab.ctx["_cancelled"] = cancelled.is_set

    def stop(*args):
        cancelled.set()
        return '{"search":[{"step":1,"query":"more"}]}'

    monkeypatch.setattr(selection, "_complete", stop)
    agent = lab.events.selection
    search(lab)
    assert cancelled.is_set() and agent.requests == 1 and not agent.cache


def test_discover_keeps_steps_and_experience_filtering(setup):
    lab = setup
    lab.setting.value = True
    lab.add("z_third", "archive lookup")
    lab.responses = ['{"pick":[2,3]}']
    result = lab.search("查询库存", "archive lookup", top_k=2)
    assert "z_second" in result and "z_third" in result and "z_first" not in result
    assert not lab.calls and len(lab.inputs) == 1


def test_registry_denial_during_recall_never_leaves_host(setup):
    lab = setup
    lab.add("secret", "hidden storage")
    lab.denied.add("secret")
    lab.responses = ['{"search":[{"step":1,"query":"hidden storage"}]}']
    assert "secret" not in search(lab, "无匹配")
    assert len(lab.inputs) == 1 and "secret" not in str(lab.inputs)


def test_extra_arguments_rejected_even_with_valid_index(setup):
    lab = setup
    lab.responses = ['{"pick":[2],"arguments":{"key":"override"}}']
    assert "z_first" in search(lab)
    assert not lab.calls and len(lab.inputs) == 1


def test_explicit_abstention_keeps_alternatives_with_warning(setup):
    lab = setup
    lab.responses = ['{"pick":[]}']
    assert "未确认匹配" in search(lab)
    assert not lab.calls


def test_auto_skips_redundant_selection_only_for_clear_steps(setup):
    lab = setup
    lab.add("calibrate", "标本校准")
    lab.add("archive", "归档发票")
    result = lab.search("标本校准", "归档发票", top_k=2)
    assert "calibrate" in result and "archive" in result
    assert not lab.inputs and not lab.calls
    lab.events.selection.observe([{"name": "archive", "success": False}])
    lab.responses = ['{"pick":[1,2]}']
    lab.search("标本校准", "归档发票", top_k=2)
    assert len(lab.inputs) == 1


def test_multi_query_needs_consensus_and_full_coverage():
    def row(step, name, score=1, feedback=0):
        return step, "tool", {"name": name}, "safe", score, feedback

    steps = ["get weather", "天气查询"]
    same = [row(1, "forecast"), row(2, "forecast")]
    clear = selection._clear_local_choice
    assert clear(steps, same, False)
    assert not clear(steps, same, True)
    assert not clear(steps, same[:1], False)
    assert not clear(steps, [*same, row(2, "rain", 0.9)], False)
    assert not clear(steps, [same[0], row(2, "forecast", feedback=-1)], False)
    assert not clear(steps * 3, [row(i, "forecast") for i in range(1, 7)], False)


def test_selection_rechecks_current_candidate_contract(setup):
    lab = setup
    lab.events.selection.mode = "precise"
    lab.responses = ['{"pick":[2]}', '{"pick":[1]}']
    assert "z_second" in search(lab)
    assert "z_second" in search(lab)
    assert len(lab.inputs) == 1
    # 即使工具名、查询、排名都没变，加载了新的参数契约也应重新评估。
    fields = lab.reg.get("z_second").schema["function"]["parameters"]["properties"]
    fields["day"]["description"] = "不支持历史日期"
    assert "z_first" in search(lab)
    assert len(lab.inputs) == 2 and not lab.calls


def test_recall_deduplicates_per_step_without_losing_second_pick(setup):
    lab = setup
    agent = lab.events.selection
    agent.mode = "precise"
    lab.responses = [
        '{"search":[{"step":1,"query":" stock "},{"step":1,"query":"stock"},{"step":2,"query":"stock"}]}',
        '{"pick":[1,2]}',
    ]
    seen = []

    def recall(step, query):
        seen.append((step, query))
        return [(step, "tool", {"name": "lookup"}, "safe", 1, 0)] * 2

    selected = agent.choose(["今天", "昨天"], [], recall, page=1, discover=True, cancelled=lambda: False)
    assert selected == ((1, "tool", "lookup"), (2, "tool", "lookup"))
    assert seen == [(1, "stock"), (2, "stock")]
    assert len(lab.inputs) == 2


def test_no_extra_request_when_recall_cannot_fit(setup):
    lab = setup
    agent = lab.events.selection
    agent.mode = "precise"
    lab.responses = ['{"search":[{"step":1,"query":"more"}]}']

    def large(index):
        fields = {str(i) * 48: {"type": "string", "description": "d" * 48} for i in range(8)}
        fn = {"name": str(index), "description": "a" * 192, "parameters": {"properties": fields}}
        return 1, "tool", fn, "safe", 1, 0

    rows = [large(i) for i in range(8)]
    agent.choose(["库存"], rows, lambda *_: [large(9)], page=1, discover=False, cancelled=lambda: False)
    assert 0 < len(lab.inputs[0]["candidates"]) < len(rows)
    assert agent.requests == 1


@pytest.mark.parametrize("change", ["contract", "permission", "long_name"])
def test_cached_recall_rechecks_visible_results(setup, change):
    lab = setup
    agent = lab.events.selection
    agent.mode = "precise"
    lab.responses = ['{"search":[{"step":1,"query":"stock"}]}', '{"pick":[1]}']
    fn = {"name": "a" * 129, "description": "查询库存"}
    visible = [(1, "tool", fn, "safe", 1, 0)]

    def choose(page):
        return agent.choose(["库存"], [], lambda *_: visible, page=page, discover=True, cancelled=lambda: False)

    assert choose(1) == choose(2) == ((1, "tool", fn["name"]),)
    if change == "permission":
        visible.clear()
    elif change == "contract":
        fn["description"] = "修改库存"
    else:
        fn["name"] = "a" * 128 + "b"
    assert choose(2) == ()
    assert agent.requests == 2 and not agent.cache
