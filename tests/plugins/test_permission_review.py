from plugins.extension_host.capabilities.permission_review import review_manifest_permissions


def test_review_expands_group_and_marks_high_risk():
    result = review_manifest_permissions({"capabilities": ["platform.send", "ui.*"]})

    ids = {item["id"] for item in result["required"]}
    assert "platform.send" in ids
    assert result["high_risk"]
    assert result["requires_confirmation"] is True


def test_review_keeps_unknown_capability_visible():
    result = review_manifest_permissions({"capabilities": ["does.not.exist"]})

    assert result["unknown"] == ["does.not.exist"]
    assert any("未知能力" in text for text in result["summary"])


def test_old_manifest_is_compatible_but_warns():
    result = review_manifest_permissions({"name": "legacy"})

    assert result["compatibility_mode"] is True
    assert result["requires_confirmation"] is True
    assert "未声明能力清单" in result["summary"][0]


def test_wasi_grant_requires_review_before_weakening_isolation(tmp_path):
    import json

    from plugins.extension_host.capabilities.permission_review import footprint, grant_issue
    from tools.eol_guard import write_text_keep_eol as write

    plugin = tmp_path / "plugins/sample"
    receipt = tmp_path / "plugin_grants/sample.json"
    receipt.parent.mkdir()
    manifest = {"capabilities": [], "service_process": {"actions": ["ping"], "sandbox": "wasi"}}
    write(receipt, json.dumps({"schema": 1, "name": "sample", "scope": footprint(manifest)}))
    assert grant_issue(plugin, "sample", manifest) == ""
    for mode in ("scoped", ""):
        manifest["service_process"]["sandbox"] = mode
        assert "隔离" in grant_issue(plugin, "sample", manifest)
