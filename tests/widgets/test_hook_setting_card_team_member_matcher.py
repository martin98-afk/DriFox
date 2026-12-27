"""用实际网页 Hook 表单的匹配器验证团队开关。只替代 DOM 元素，不模拟选择逻辑。"""

import json
from pathlib import Path

import pytest
import quickjs

_SCRIPT = Path(__file__).resolve().parents[2] / "plugins/capability-manager/ui/view.js"


@pytest.fixture
def field():
    script = _SCRIPT.read_text(encoding="utf-8")
    start = script.index("const HOOK_MATCH_FALLBACK_TOOLS")
    end = script.index("function paintHookEditorForm", start)
    engine = quickjs.Context()
    engine.eval("""
    function el(){
        return {
            children: [], dataset: {}, attrs: {},
            set textContent(value){ this.children.length = 0 },
            setAttribute(key, value){ this.attrs[key] = value },
            appendChild(child){ this.children.push(child) },
            append(...items){ this.children.push(...items) }
        };
    }
    const button = (label, action) => Object.assign(el(), {click: action});
    """)
    engine.eval(script[start:end])
    run = engine.eval("""
    (event, initial, actions) => {
        let saved;
        const field = makeHookMatcherField(initial, {}, value => saved = value);
        field.init(event);
        const [chips, input] = field.el.children;
        for (const action of JSON.parse(actions)){
            if (action.startsWith('event=')) field.setEvent(action.slice(6));
            else if (action.startsWith('input=')) { input.value = action.slice(6); input.oninput(); }
            else chips.children.find(btn => btn.title === action).click();
        }
        return JSON.stringify({
            saved, input: input.value, options: chips.children.map(btn => btn.title),
            checked: chips.children.filter(btn => btn.attrs["aria-pressed"] === "true").map(btn => btn.title)
        });
    }
    """)
    return lambda event, initial="", *actions: json.loads(run(event, initial, json.dumps(actions)))


@pytest.mark.parametrize("event", ["Stop", "SessionStart"])
@pytest.mark.parametrize("initial", ["", "#team_member", "自定义"])
def test_matcher_is_preserved_and_shows_team_only_when_selected(field, event, initial):
    result = field(event, initial)
    assert result["saved"] == initial
    assert result["checked"] == (["#team_member"] if initial == "#team_member" else [])


@pytest.mark.parametrize(
    "event,options",
    [
        ("Stop", ["completed", "cancelled", "error", "#team_member"]),
        ("SessionStart", ["startup", "resume", "clear", "compact", "#team_member"]),
    ],
)
def test_event_presets_and_new_card(field, event, options):
    assert field(event)["options"] == options
    before = field("PreToolUse")
    assert "#team_member" not in before["options"]
    assert field("PreToolUse", "", f"event={event}")["options"] == options


def test_regular_toggles_remain_multiselect(field):
    assert field("Stop", "completed")["checked"] == ["completed"]
    assert field("Stop", "", "completed", "error")["saved"] == "completed|error"
    assert field("Stop", "", "completed", "completed")["saved"] == ""
    assert field("SessionStart", "startup", "resume")["saved"] == "startup|resume"


@pytest.mark.parametrize("event,regular", [("Stop", "completed"), ("SessionStart", "resume")])
def test_team_overrides_regular_toggle_and_custom_text(field, event, regular):
    after = field(event, regular + "|custom", "#team_member")
    assert after["saved"] == "#team_member"
    assert after["checked"] == ["#team_member"]
    assert after["input"] == ""
    assert field(event, "#team_member", "#team_member")["saved"] == ""


@pytest.mark.parametrize("event,regular", [("Stop", "cancelled"), ("SessionStart", "startup")])
def test_regular_or_custom_matcher_unchecks_team(field, event, regular):
    result = field(event, "#team_member", regular)
    assert result["saved"] == regular and result["checked"] == [regular]
    assert field(event, "#team_member", "input=custom")["saved"] == "custom"


def test_tool_names_and_custom_patterns_are_unchanged(field):
    assert field("PreToolUse", "^custom", "Read", "Edit")["saved"] == "Read|Edit|^custom"
    assert field("PreToolUse", "#team_member", "Read")["saved"] == "Read|#team_member"


@pytest.mark.parametrize("event", ["SessionStart", "Stop"])
def test_save_rejects_mixed_conditions_from_old_or_manually_edited_drafts(event):
    from importlib import import_module

    page = import_module("plugins.capability-manager.ui.page")
    ok, err, _ = page.CapabilityPage._apply_hook_form_save(
        None, {"event": event, "type": "prompt", "body": "示例", "matcher": "custom | #team_member"}
    )
    assert not ok and "单独使用" in err
