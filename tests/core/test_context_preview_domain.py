from types import SimpleNamespace

from plugins.context_pipeline.services import context_editor


def test_trial_does_not_send_connection_fields(monkeypatch):
    received = {}

    def preview(stage, plan, messages, config, system, root):
        received.update(config)
        return messages, set(), SimpleNamespace(stats=[], step_outputs={})

    monkeypatch.setattr(context_editor, "preview", preview)
    plan = SimpleNamespace(chain=[])
    sample = ("", [{"role": "user", "content": "sample"}])
    config = {"context_limit": 8000, "API_KEY": "private", "extra_account": "private"}
    result = context_editor.project_sample("send", plan, config, sample=sample)
    assert received == {"context_limit": 8000}
    assert "private" not in repr(result)
    assert config["API_KEY"] == "private"


def test_edit_auto_budget_updates_units_in_same_draft():
    field = SimpleNamespace(type="number", min=None, max=None, pipeline={
        "role": "line", "scale": "auto", "unit_field": "unit"
    })
    assert context_editor.draft_changes("test::limit", 200, field, 90) == {
        "test::limit": 100, "test::unit": "percent"
    }
