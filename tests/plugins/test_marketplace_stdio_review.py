"""通过离线市场下载、审查和安装路径核对跨语言入口授权。"""

import json

import pytest

from .test_plugin_marketplace_install_review import _local_market, _meta


def _plugin(runtime="node", entry="main.mjs", version="1.0.0"):
    process = {"actions": ["ping"]}
    if runtime:
        process["stdio"] = {"runtime": runtime, "entry": entry}
    return {**_meta(version=version), "api_version": 2, "capabilities": [], "service_process": process}


@pytest.mark.parametrize("caps", [[], None])
def test_stdio_install_requires_review_even_without_host_permissions(tmp_path, monkeypatch, caps):
    from ui import review

    package = _plugin()
    if caps is None:
        package.pop("capabilities")
    ctl, instance, jobs, _ = _local_market(tmp_path, monkeypatch, {"demo": package})
    ctl._all_plugins = [{**package, "capabilities": caps}]
    result = ctl.install("demo")
    assert result["review_required"] and not jobs
    check = result["review"]
    assert check["requires_confirmation"]
    assert any("node" in s and "main.mjs" in s and "本机" in s for s in check["summary"])
    assert ctl.confirm_install("demo", check["ticket"])["ok"] and jobs.pop()()
    record = review.record_path(instance._plugins_dir / "demo")
    assert json.loads(record.read_bytes())["scope"]["stdio"] == package["service_process"]["stdio"]


@pytest.mark.parametrize("change", [_plugin("bun"), _plugin(entry="new.mjs"), _plugin(None)])
def test_runtime_or_entry_change_requires_ticket_and_rechecks_download(tmp_path, monkeypatch, change):
    from ui import review

    old = _plugin()
    packages = {"demo": old}
    ctl, instance, jobs, unloads = _local_market(tmp_path, monkeypatch, packages)
    ctl._all_plugins = [old]
    ticket = ctl.install("demo")["review"]["ticket"]
    assert ctl.confirm_install("demo", ticket)["ok"] and jobs.pop()()
    target = instance._plugins_dir / "demo"
    record = review.record_path(target)
    receipt = record.read_bytes()
    ctl._all_plugins = [{**change, "version": "2.0"}]
    check = ctl.update("demo")["review"]
    assert "main.mjs" in " ".join(check["added"]) and not jobs
    assert ctl.confirm_install("demo", check["ticket"])["ok"]
    packages["demo"] = _plugin("other")
    assert not jobs.pop()() and not unloads
    assert record.read_bytes() == receipt and instance._read_manifest_at(target) == old
    packages["demo"] = ctl._all_plugins[0]
    check = ctl.update("demo")["review"]
    assert ctl.confirm_install("demo", check["ticket"])["ok"] and jobs.pop()()
    assert json.loads(record.read_bytes())["scope"].get("stdio") == change["service_process"].get("stdio")


def test_external_runtime_added_in_batch_update(tmp_path, monkeypatch):
    old = _plugin(None)
    packages = {"demo": old}
    ctl, instance, jobs, _ = _local_market(tmp_path, monkeypatch, packages)
    ctl._all_plugins = [old]
    assert ctl.install("demo") == {"ok": True} and jobs.pop()()
    ctl._version_map = instance.get_installed_map()
    ctl._installed_set = set(ctl._version_map)
    ctl._all_plugins = [_plugin(version="2.0.0")]
    check = ctl.update_all()["review"]
    assert not jobs and "main.mjs" in " ".join(check["changes"][0]["added"])


def test_unreviewed_external_install_cannot_use_index_or_missing_fields(tmp_path, monkeypatch):
    package = _plugin()
    packages = {"demo": package}
    _, instance, _, _ = _local_market(tmp_path, monkeypatch, packages)
    for meta in (_meta(), package, _plugin(None)):
        assert not instance.install_with_dependencies(meta)
        assert not (instance._plugins_dir / "demo").exists()
    packages["demo"] = _plugin(None)
    assert not instance.install_with_dependencies(package)


def test_wasi_label_and_invalid_external_review():
    from ui import review

    wasi = review.summarize({"service_process": {"sandbox": "wasi"}})
    assert "WASI" in " ".join(wasi["summary"])
    broken = _plugin(entry="../outside")
    check = review.summarize(broken)
    assert check["requires_confirmation"] and "无效" in " ".join(check["summary"])
    with pytest.raises(PermissionError):
        review.verifier("demo", check)(_plugin(None))
