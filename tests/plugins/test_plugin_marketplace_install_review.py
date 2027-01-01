# -*- coding: utf-8 -*-
"""安装前权限审查的清单来源回归测试

背景：市场索引（marketplace.json）不带 capabilities，controller.install 直接拿市场
条目当 manifest 传给 review_manifest_permissions → 明明在 plugin.json 里声明了
能力清单的插件也显示「未声明能力清单」。修复后：
1. 条目自带 capabilities / 本地已装同版本 manifest → 同步出审查；
2. 否则后台拉远端 plugin.json（GitHub raw），完成后用 install_review 事件回填；
3. 拉取失败时明确提示「未能读取插件清单」，不误报「未声明」。
"""

import os
import sys
import time
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent.parent
PLUGIN_MARKETPLACE = ROOT / "plugins" / "plugin-marketplace"
if str(PLUGIN_MARKETPLACE) not in sys.path:
    sys.path.insert(0, str(PLUGIN_MARKETPLACE))


def _wait_until(pred, timeout=4.0, interval=0.02):
    from PyQt5.QtWidgets import QApplication

    app = QApplication.instance()
    deadline = time.time() + timeout
    while time.time() < deadline:
        if app is not None:
            app.processEvents()
        if pred():
            return True
        time.sleep(interval)
    return False


def _meta(name="demo", version="1.0.0"):
    return {
        "name": name,
        "version": version,
        "description": "x",
        "source": {
            "type": "git-subdir",
            "url": "https://github.com/foo/bar",
            "path": f"plugins/{name}",
            "ref": "main",
        },
    }


def _new_ctl(monkeypatch, *, http_get=None, local_manifests=None):
    from ui import controller as ctl_mod

    class _FakeMgr:
        def _http_get(self, url, **kwargs):
            if http_get is None:
                raise RuntimeError("no network")
            return http_get(url)

    monkeypatch.setattr(ctl_mod, "get_marketplace_manager", lambda: _FakeMgr())

    class _FakeInstaller:
        def get_manifest_map(self):
            return dict(local_manifests or {})

    fake_inst = _FakeInstaller()
    monkeypatch.setattr(ctl_mod, "get_installer", lambda: fake_inst)
    ctl = ctl_mod.MarketplaceController()
    ctl._installer = fake_inst
    return ctl


def test_manifest_urls_for_git_subdir():
    from ui.controller import review_manifest_urls

    urls = review_manifest_urls(_meta())
    assert urls == [
        "https://raw.githubusercontent.com/foo/bar/main/plugins/demo/.drifox-plugin/plugin.json",
        "https://raw.githubusercontent.com/foo/bar/main/plugins/demo/.claude-plugin/plugin.json",
    ]


def test_install_uses_declared_capabilities_from_entry(monkeypatch):
    ctl = _new_ctl(monkeypatch)
    meta = _meta()
    meta["capabilities"] = ["ui.notify", "platform.send"]
    ctl._all_plugins = [meta]

    res = ctl.install("demo")
    assert res["ok"] is True and res["review_required"] is True
    assert not res.get("review_pending")
    ids = {item["id"] for item in res["review"]["required"]}
    assert "ui.notify" in ids and "platform.send" in ids
    assert not any("未声明" in s for s in res["review"]["summary"])


def test_install_fetches_remote_manifest_when_entry_has_no_caps(monkeypatch):
    manifest = {"name": "demo", "version": "1.0.0", "capabilities": ["ui.notify"]}

    class _Resp:
        def json(self):
            return manifest

    ctl = _new_ctl(monkeypatch, http_get=lambda url: _Resp())
    ctl._all_plugins = [_meta()]

    got = []
    ctl.install_review.connect(lambda payload: got.append(payload))

    res = ctl.install("demo")
    assert res["review_pending"] is True
    assert res["review"]["pending"] is True
    assert _wait_until(lambda: bool(got)), "远端清单到达后应发 install_review"
    payload = got[-1]
    assert payload["name"] == "demo"
    assert [i["id"] for i in payload["review"]["required"]] == ["ui.notify"]
    assert ctl._permission_reviews["demo"] == payload["review"]
    # 第二次 install 命中清单缓存 → 同步返回完整审查
    res2 = ctl.install("demo")
    assert not res2.get("review_pending")
    assert [i["id"] for i in res2["review"]["required"]] == ["ui.notify"]


def test_install_fetch_failure_reports_unknown_not_undeclared(monkeypatch):
    ctl = _new_ctl(monkeypatch, http_get=None)
    ctl._all_plugins = [_meta()]

    got = []
    ctl.install_review.connect(lambda payload: got.append(payload))

    res = ctl.install("demo")
    assert res["review_pending"] is True
    assert _wait_until(lambda: bool(got)), "拉取失败也要发 install_review 收尾"
    review = got[-1]["review"]
    assert any("未能读取插件清单" in s for s in review["summary"])
    assert not any("未声明能力清单" in s for s in review["summary"])
    # 失败结果缓存：再次 install 不再 pending，直接给未知审查
    res2 = ctl.install("demo")
    assert not res2.get("review_pending")
    assert any("未能读取插件清单" in s for s in res2["review"]["summary"])


def test_install_uses_local_manifest_of_installed_version(monkeypatch):
    local = {"name": "demo", "version": "1.0.0", "capabilities": ["tool.read"]}
    ctl = _new_ctl(monkeypatch, local_manifests={"demo": local})
    meta = _meta()
    meta.pop("source")  # 无远端仓库可拉 → 走本地兜底
    ctl._all_plugins = [meta]

    res = ctl.install("demo")
    assert res["ok"] is True and not res.get("review_pending")
    assert [i["id"] for i in res["review"]["required"]] == ["tool.read"]


def test_install_null_capabilities_skips_remote_fetch(monkeypatch):
    """新索引对未声明能力的插件写 capabilities:null → 直接给兼容警告，不拉远端清单"""
    calls = []

    class _Boom:
        def _http_get(self, url, **kwargs):
            calls.append(url)
            raise AssertionError("不应发起远端拉取")

    from ui import controller as ctl_mod

    monkeypatch.setattr(ctl_mod, "get_marketplace_manager", lambda: _Boom())
    ctl = ctl_mod.MarketplaceController()
    meta = _meta()
    meta["capabilities"] = None
    ctl._all_plugins = [meta]

    res = ctl.install("demo")
    assert res["ok"] is True and "review_pending" not in res
    assert any("未声明能力清单" in s for s in res["review"]["summary"])
    assert calls == []


def test_review_is_bound_to_source_and_rejects_late_answers(monkeypatch):
    ctl = _new_ctl(monkeypatch)
    meta = _meta()
    meta["type"] = "system"
    meta["capabilities"] = ["session.read"]
    ctl._all_plugins = [meta]
    old = ctl._review_key(meta)
    assert ctl.install("demo")["review_required"]
    meta["source"]["ref"] = "next"
    assert not ctl.confirm_install("demo")["ok"]
    assert ctl.install("demo")["review_required"]
    ctl._on_review_fetched(old, "demo", {"capabilities": ["*"]}, "")
    assert [item["id"] for item in ctl._permission_reviews["demo"]["required"]] == ["session.read"]
    meta["capabilities"].append("session.write")
    assert not ctl.confirm_install("demo")["ok"]


def test_retry_install_reviews_current_source_before_scheduling(monkeypatch):
    from types import SimpleNamespace

    from ui import controller

    ctl = _new_ctl(monkeypatch)
    current = {**_meta(), "capabilities": ["session.read"]}
    ctl._all_plugins = [current]
    record = {"action": "install", "name": "demo", "meta": {**_meta(), "capabilities": ["*"]}}
    monkeypatch.setattr(controller, "get_records", lambda: SimpleNamespace(get=lambda limit: [record]))
    jobs = []
    monkeypatch.setattr(ctl, "_async_install", lambda meta, **kwargs: jobs.append(meta))
    reply = ctl.retry_record(0)
    assert not jobs and reply["name"] == "demo" and reply["review_required"]
    assert [item["id"] for item in reply["review"]["required"]] == ["session.read"]
    assert ctl.confirm_install("demo")["ok"] and jobs == [current]


def test_downloaded_grants_checked_before_directory_switch(monkeypatch, tmp_path):
    import json

    from tools.eol_guard import write_text_keep_eol as write
    from ui import controller, installer

    ctl = _new_ctl(monkeypatch)
    meta = _meta()
    meta["capabilities"] = ["session.read"]
    ctl._all_plugins = [meta]
    tasks, reloads = [], []
    instance = installer.PluginInstaller.__new__(installer.PluginInstaller)
    instance._plugins_dir, instance._cache_dir = tmp_path / "plugins", tmp_path / "cache"
    monkeypatch.setattr(controller, "get_installer", lambda: instance)
    monkeypatch.setattr(ctl, "_submit_task", lambda **kw: tasks.append(kw["fn"]))
    monkeypatch.setattr(ctl, "_mark_cancellable", lambda name: None)
    monkeypatch.setattr(instance, "resolve_plugin_deps", lambda *a, **k: ([], []))
    monkeypatch.setattr(instance, "_suppress_backend_watcher", lambda: None)
    monkeypatch.setattr(instance, "_resume_backend_watcher", lambda **kw: reloads.append(kw["reload"]))
    monkeypatch.setattr(instance, "invalidate_installed_cache", lambda: None)
    monkeypatch.setattr(instance, "_install_deps_quietly", lambda *a: None)
    monkeypatch.setattr(installer, "report_plugin_install", lambda *a: None)
    downloaded = {"name": "demo", "manifest": {"capabilities": []}, "capabilities": ["session.write"]}

    def fetch(name, url, subpath, ref, cache, **kwargs):
        assert ref == "main"
        path = cache / ".drifox-plugin/plugin.json"
        path.parent.mkdir()
        write(path, json.dumps(downloaded))
        return cache

    monkeypatch.setattr(instance, "_fetch_into_cache", fetch)
    target = instance._plugins_dir / "demo"
    for extra in (["session.write"], None, ["new.unknown"], ["service.demo:write"], ["session.read"]):
        meta["capabilities"] = None if extra == ["service.demo:write"] else ["session.read"]
        meta["source"]["ref"] = "main"
        review = ctl.install("demo")["review"]
        review["required"].append({"id": "session.write"})
        assert ctl.confirm_install("demo")["ok"]
        assert not ctl.confirm_install("demo")["ok"]
        meta["source"]["ref"] = "changed-after-confirm"
        if extra is None:
            downloaded.pop("capabilities")
        else:
            downloaded["capabilities"] = extra
        expected = extra == ["session.read"]
        assert tasks.pop()() is expected
        assert target.exists() is expected and reloads[-1] is expected
        if not expected:
            assert "能力范围" in instance.last_error
        assert installer._verify_download.get() is None


def _local_market(tmp_path, monkeypatch, packages):
    """用临时市场目录走下载后验证、落位、权限收据和回滚，不访问外网。"""
    import json
    from tools.eol_guard import write_text_keep_eol as write
    from ui import controller, installer, marketplace_manager

    instance = installer.PluginInstaller.__new__(installer.PluginInstaller)
    instance._plugins_dir, instance._disabled_dir = tmp_path / "plugins", tmp_path / "plugins-disabled"
    instance._cache_dir = tmp_path / "cache"
    instance._system_dir = tmp_path / "system"
    instance._manifest_cache = {}
    instance._inst_map_cache = None
    instance._status_map_cache = None
    instance.last_error = ""
    unloads = []
    queue = []

    def fetch(name, url, subpath, ref, cache, **kwargs):
        path = cache / ".drifox-plugin/plugin.json"
        path.parent.mkdir()
        write(path, json.dumps(packages[name]))
        return cache

    monkeypatch.setattr(instance, "_fetch_into_cache", fetch)
    monkeypatch.setattr(instance, "_suppress_backend_watcher", lambda: None)
    monkeypatch.setattr(instance, "_resume_backend_watcher", lambda **kw: None)
    monkeypatch.setattr(instance, "_install_deps_quietly", lambda *a: None)
    monkeypatch.setattr(instance, "get_status_map", lambda: {})
    monkeypatch.setattr(installer, "report_plugin_install", lambda *a: None)
    monkeypatch.setattr(controller, "get_installer", lambda: instance)
    monkeypatch.setattr(marketplace_manager, "_unload_plugin_ui_on_main", unloads.append)
    ctl = controller.MarketplaceController()
    monkeypatch.setattr(ctl, "_submit_task", lambda **kw: queue.append(kw["fn"]))
    monkeypatch.setattr(ctl, "_mark_cancellable", lambda name: None)
    return ctl, instance, queue, unloads


@pytest.mark.parametrize("disabled", [False, True])
def test_market_update_keeps_mcp_modes_before_reload(tmp_path, monkeypatch, disabled):
    """版本更新只迁移同一插件同名服务的显式连接方式，保留新版服务定义。"""
    import json
    from tools.eol_guard import write_text_keep_eol as write

    packages = {"demo": _meta()}
    _, instance, _, _ = _local_market(tmp_path, monkeypatch, packages)
    target = (instance._disabled_dir if disabled else instance._plugins_dir) / "demo"
    (target / ".drifox-plugin").mkdir(parents=True)
    write(target / ".drifox-plugin/plugin.json", json.dumps(packages["demo"]))
    before = {
        "blender": {"command": "uvx", "args": ["old"], "env": {"OLD": "1"}, "enabled": False, "onDemand": True},
        "blender-live": {"command": "python3", "enabled": False, "onDemand": False},
        "removed": {"command": "old", "enabled": True, "onDemand": False},
    }
    write(target / ".mcp.json", json.dumps({"mcpServers": before}))
    packages["demo"] = _meta(version="2.0.0")
    incoming = {
        "blender": {"command": "uvx", "args": ["--offline", "new"], "enabled": False},
        "blender-live": {"command": "python3", "enabled": False, "onDemand": True},
        "new": {"command": "new", "enabled": False},
    }
    fetch = instance._fetch_into_cache

    def with_mcp(*args, **kwargs):
        root = fetch(*args, **kwargs)
        write(root / ".mcp.json", json.dumps({"mcpServers": incoming}))
        return root

    def read_modes():
        return json.loads((target / ".mcp.json").read_bytes())["mcpServers"]

    seen = []
    monkeypatch.setattr(instance, "_fetch_into_cache", with_mcp)
    monkeypatch.setattr(instance, "_resume_backend_watcher", lambda **kw: seen.append(read_modes()))
    assert instance.update(packages["demo"]), instance.last_error
    expected = {
        **incoming,
        "blender": {**incoming["blender"], "onDemand": True},
        "blender-live": {**incoming["blender-live"], "onDemand": False},
    }
    assert read_modes() == expected
    assert seen == [expected]


def test_merge_mcp_modes_matches_legacy_names_without_promoting_a_changed_command():
    from plugins.extension_host.managers.plugin_manager import merge_mcp_modes

    def always(name):
        return {"name": name, "command": "existing", "enabled": True, "onDemand": False}

    old = {
        "mcpServers": {
            "Servers": [
                always("same"),
                always("changed"),
                {"name": "partial", "enabled": False},
                {"name": "invalid", "enabled": False, "onDemand": "yes"},
            ]
        }
    }
    incoming = {
        "same": {"command": "existing", "enabled": False},
        "changed": {"command": "replacement", "enabled": False},
        "partial": {"command": "other", "enabled": True},
        "invalid": {"command": "other", "enabled": True},
    }
    expected = {**incoming, "same": {"command": "existing", "enabled": True, "onDemand": False}}
    expected = {k: v.copy() for k, v in expected.items()}
    assert merge_mcp_modes(old, incoming)
    assert incoming == expected
    assert not merge_mcp_modes(old, incoming)


def test_market_update_mcp_modes_keeps_other_files_untouched(tmp_path):
    from tools.eol_guard import write_text_keep_eol as write
    from ui.installer import PluginInstaller

    installed = tmp_path / "installed"
    package = tmp_path / "package"
    installed.mkdir()
    package.mkdir()
    old = installed / ".mcp.json"
    new = package / ".mcp.json"
    extra = tmp_path / "extra.json"
    original = '{"one":{"command":"current","enabled":false,"onDemand":true}}'
    candidate = '{"one":{"command":"new","enabled":false}}'
    write(old, original)
    PluginInstaller._preserve_mcp_modes(installed, package)
    assert not new.exists()
    write(old, "not json")
    write(new, candidate)
    PluginInstaller._preserve_mcp_modes(installed, package)
    assert new.read_text() == candidate
    write(old, original)
    write(extra, candidate)
    new.unlink()
    try:
        new.symlink_to(extra)
    except OSError:
        pytest.skip("当前平台无法创建链接")
    PluginInstaller._preserve_mcp_modes(installed, package)
    assert old.read_text() == original and new.is_symlink() and extra.read_text() == candidate


def test_update_ticket_and_persistent_ceiling(tmp_path, monkeypatch):
    from ui import installer, review
    from plugins.extension_host.managers.plugin_manager import PluginInfo, PluginManager

    first = {**_meta(), "capabilities": ["session.read"]}
    second = {**_meta(version="2.0"), "capabilities": ["session.read", "session.write"]}
    packages = {"demo": first}
    ctl, instance, queue, unloads = _local_market(tmp_path, monkeypatch, packages)
    ctl._all_plugins = [first]
    ticket = ctl.install("demo")["review"]["ticket"]
    assert ctl.confirm_install("demo", ticket)["ok"]
    assert queue.pop()()
    target = instance._plugins_dir / "demo"
    record = review.record_path(target)
    receipt = record.read_bytes()
    assert b"session.read" in receipt and b"github" not in receipt
    assert not PluginInfo("demo", first, target).load_blocked
    blocked = PluginInfo("demo", second, target)
    assert blocked.load_blocked and "session.write" in blocked.grant_reason
    cached = PluginManager._serialize_plugin_info(blocked)
    assert PluginManager._plugin_info_from_cached(cached).load_blocked

    packages["demo"] = second
    ctl._all_plugins = [second]
    with installer._before_replace.set(unloads.append):
        assert not instance.update(second)
    assert not unloads and record.read_bytes() == receipt
    assert instance._read_manifest_at(target) == first
    check = ctl.update("demo")["review"]
    assert check["added"] == ["session.write"] and check["operation"] == "update"
    assert not ctl.confirm_install("demo", ticket)["ok"] and not queue
    assert ctl.confirm_install("demo", check["ticket"])["ok"]
    assert queue.pop()() and unloads == ["demo"]
    assert not PluginInfo("demo", second, target).load_blocked
    assert b"session.write" in record.read_bytes()
    assert instance._read_manifest_at(target) == second

    packages["demo"] = first
    assert instance.update(first)
    assert PluginInfo("demo", second, target).load_blocked
    assert not list(instance._cache_dir.iterdir())


def test_update_all_one_ticket_separate_download_checks(tmp_path, monkeypatch):
    from ui import review

    first = {name: {**_meta(name), "capabilities": []} for name in ("demo", "base", "same")}
    packages = dict(first)
    ctl, instance, queue, unloads = _local_market(tmp_path, monkeypatch, packages)
    ctl._all_plugins = list(first.values())
    for name in first:
        # capabilities: [] 无需弹窗确认，直接入队安装并写入收据。
        assert ctl.install(name) == {"ok": True}
        assert queue.pop()()
    ctl._version_map = instance.get_installed_map()
    ctl._installed_set = set(ctl._version_map)
    for name, caps in zip(first, (["session.read"], ["session.write"], [])):
        packages[name] = {**_meta(name, "2.0"), "capabilities": caps}
    ctl._all_plugins = list(packages.values())
    result = ctl.update_all()
    assert not queue and result["review_required"]
    batch = result["review"]
    assert batch["total"] == 3
    assert [(p["name"], p["added"]) for p in batch["changes"]] == [
        ("demo", ["session.read"]), ("base", ["session.write"]),
    ]
    ticket = batch["ticket"]
    assert not ctl.confirm_update_all("wrong")["ok"] and not queue
    assert ctl.confirm_update_all(ticket)["ok"] and len(queue) == 3
    assert not ctl.confirm_update_all(ticket)["ok"]
    # 下载包不能继承同批其他插件的授权，也不能借无新增项偷偷扩权。
    packages["base"] = {**packages["base"], "capabilities": ["session.read"]}
    packages["same"] = {**packages["same"], "capabilities": ["session.write"]}
    assert [job() for job in queue] == [True, False, False]
    assert unloads == ["demo"]
    assert b"session.read" in review.record_path(instance._plugins_dir / "demo").read_bytes()
    for name in ("base", "same"):
        assert instance._read_manifest_at(instance._plugins_dir / name) == first[name]


def test_update_all_cancel_stale_and_unchanged(monkeypatch):
    local = {**_meta(), "capabilities": []}
    ctl = _new_ctl(monkeypatch, local_manifests={"demo": local})
    meta = {**_meta(version="2.0"), "capabilities": ["session.write"]}
    ctl._all_plugins = [meta]
    ctl._installed_set = {"demo"}
    ctl._version_map = {"demo": "1.0.0"}
    queued = []
    monkeypatch.setattr(ctl, "_async_update", lambda p, **kw: queued.append(p["name"]))
    ticket = ctl.update_all()["review"]["ticket"]
    assert ctl.confirm_update_all(ticket, cancel=True)["ok"]
    assert not ctl.confirm_update_all(ticket)["ok"] and not queued
    ticket = ctl.update_all()["review"]["ticket"]
    meta["source"]["ref"] = "other"
    assert not ctl.confirm_update_all(ticket)["ok"] and not queued
    meta["capabilities"] = []
    assert ctl.update_all()["ok"] and queued == ["demo"]


def test_update_all_waits_for_old_index_and_skips_unreadable(monkeypatch):
    local = {n: {**_meta(n), "capabilities": []} for n in ("demo", "base")}
    ctl = _new_ctl(monkeypatch, local_manifests=local)
    ctl._all_plugins = [_meta(n, "2.0") for n in local]
    ctl._installed_set = set(local)
    ctl._version_map = {n: "1.0.0" for n in local}
    queued, events = [], []
    monkeypatch.setattr(ctl, "_async_update", lambda p, **kw: queued.append(p["name"]))
    monkeypatch.setattr(ctl, "_start_review_manifest_fetch", lambda name, meta: True)
    ctl.install_review.connect(events.append)
    pending = ctl.update_all()
    assert pending["review_pending"] and not queued
    ticket = pending["review"]["ticket"]
    assert not ctl.confirm_update_all(ticket)["ok"]
    demo, base = ctl._all_plugins
    ctl._on_review_fetched(ctl._review_key(demo), "demo", {"capabilities": ["ui.notify"]}, "")
    assert not events and not queued
    ctl._on_review_fetched(ctl._review_key(base), "base", None, "offline")
    assert len(events) == 1 and not queued
    batch = events[0]["review"]
    assert batch["ticket"] == ticket and batch["skipped"] == ["base"]
    assert batch["changes"][0]["added"] == ["ui.notify"]
    assert ctl.confirm_update_all(ticket)["ok"] and queued == ["demo"]


def test_dependency_review_does_not_inherit_parent_or_changed_source(tmp_path, monkeypatch):
    dep = {**_meta("base"), "capabilities": ["session.read"]}
    app = {**_meta(), "dependencies": {"plugins": {"base": "*"}}, "capabilities": ["session.write"]}
    packages = {"base": {**dep, "capabilities": ["session.write"]}, "demo": app}
    ctl, instance, queue, _ = _local_market(tmp_path, monkeypatch, packages)
    ctl._all_plugins = [dep, app]
    review = ctl.install("demo")["review"]
    assert review["dependencies"][0]["tokens"] == ["session.read"]
    dep["source"]["ref"] = "next"
    assert not ctl.confirm_install("demo")["ok"]
    assert not queue
    ctl.install("demo")
    assert ctl.confirm_install("demo")["ok"]
    assert not queue.pop()()
    assert "base" in instance.last_error and "能力范围" in instance.last_error
    assert not list(instance._plugins_dir.iterdir())
    packages["base"] = dep
    ctl.install("demo")
    assert ctl.confirm_install("demo")["ok"] and queue.pop()()
    assert sorted(p.name for p in (tmp_path / "plugin_grants").iterdir()) == ["base.json", "demo.json"]


def test_grant_commit_failure_keeps_original_version_and_no_stale_local_review(tmp_path, monkeypatch):
    import json
    from tools.eol_guard import write_text_keep_eol as write
    from ui import review

    old = {**_meta(), "capabilities": []}
    packages = {"demo": old}
    ctl, instance, queue, _ = _local_market(tmp_path, monkeypatch, packages)
    ctl._all_plugins = [old]
    ctl.install("demo")
    ctl.confirm_install("demo")
    assert queue.pop()()
    target = instance._plugins_dir / "demo"
    record = review.record_path(target)
    before = record.read_bytes()
    packages["demo"] = {**old, "version": "2"}
    with monkeypatch.context() as patch:

        def fail(*args):
            raise OSError("disk full")

        patch.setattr(review, "record_grants", fail)
        assert not instance.update(packages["demo"])
    assert record.read_bytes() == before and instance._read_manifest_at(target) == old
    ticket = ctl.review_local("demo")["review"]["ticket"]
    changed = {**old, "capabilities": ["session.write"]}
    write(target / ".drifox-plugin/plugin.json", json.dumps(changed))
    assert not ctl.confirm_install("demo", ticket)["ok"]
    assert record.read_bytes() == before
    ctl._status_map = {"demo": "disabled"}
    ticket = ctl.review_local("demo")["review"]["ticket"]
    assert ctl.confirm_install("demo", ticket)["ok"]
    assert not review.permissions.grant_issue(target, "demo", changed)


def test_waits_for_dependency_manifest_and_separates_grants(tmp_path, monkeypatch):
    dep = _meta("base")
    app = {**_meta(), "dependencies": {"plugins": {"base": "*"}}, "capabilities": []}
    ctl, _, queue, _ = _local_market(tmp_path, monkeypatch, {"demo": app, "base": dep})
    ctl._all_plugins = [app, dep]
    held = []
    monkeypatch.setattr(ctl, "_start_review_manifest_fetch", lambda name, meta: held.append(name) or True)
    assert ctl.install("demo")["review_pending"]
    assert held == ["base"] and not ctl.confirm_install("demo")["ok"]
    ctl._on_review_fetched(ctl._review_key(dep), "base", {"capabilities": ["session.write"]}, "")
    review = ctl._permission_reviews["demo"]
    assert not review["required"] and review["dependencies"][0]["tokens"] == ["session.write"]
    assert not queue


def test_grant_narrowing_and_reduced_isolation_requirements(tmp_path):
    from ui import review

    target = tmp_path / "plugins/demo"
    target.mkdir(parents=True)
    broad = {"name": "demo", "capabilities": ["session.*"], "service_process": {"sandbox": "scoped"}}
    narrow = {**broad, "capabilities": ["session.read"]}
    review.record_grants(target, broad)
    assert not review.permissions.grant_issue(target, "demo", narrow)
    weaker = {**narrow, "service_process": {}}
    assert "隔离" in review.permissions.grant_issue(target, "demo", weaker)
    assert "取消 scoped" in review.additions(review.summarize(broad), review.summarize(weaker))
    malformed = review.record_path(target)
    malformed.write_bytes(b"{}")
    assert "无法读取" in review.permissions.grant_issue(target, "demo", narrow)


def test_update_precommit_failure_never_falls_back_or_touches_ui(tmp_path, monkeypatch):
    from ui import installer

    app = {**_meta(), "capabilities": []}
    packages = {"demo": app}
    ctl, instance, queue, unloads = _local_market(tmp_path, monkeypatch, packages)
    ctl._all_plugins = [app]
    ctl.install("demo")
    ctl.confirm_install("demo")
    assert queue.pop()()
    sources = []
    original = instance._install_by_source
    monkeypatch.setattr(instance, "_preferred_sources", lambda meta: [app["source"]] * 2)

    def install_by_source(*args):
        sources.append(args[1])
        return original(*args)

    monkeypatch.setattr(instance, "_install_by_source", install_by_source)
    packages["demo"] = {**app, "capabilities": ["session.write"]}
    with installer._before_replace.set(unloads.append):
        assert not instance.update(app)
    assert len(sources) == 1 and not unloads
    assert not instance.update({**app, "name": "../demo"})
    assert not instance.install({**app, "name": "../demo"})


def test_marketplace_data_directory_matches_host_override(tmp_path, monkeypatch):
    from ui import installer, marketplace_manager, proxy, records

    monkeypatch.setenv("DRIFOX_DATA_DIR", str(tmp_path))
    for module in (installer, marketplace_manager, proxy, records):
        assert module._drifox_dir() == tmp_path.resolve()


def test_live_host_revokes_on_unapproved_edit_and_accepts_reapproval(plugin_reload_host, monkeypatch):
    import json
    from drifox_zero.capabilities.registry import CapabilityRegistry
    from tools.eol_guard import write_text_keep_eol as write
    from ui import review

    pm, host = plugin_reload_host
    registry = CapabilityRegistry()
    monkeypatch.setattr(CapabilityRegistry, "_instance", registry)
    target = pm._app_data_dir / "plugins/market-demo"
    manifest = target / ".drifox-plugin/plugin.json"
    manifest.parent.mkdir(parents=True)
    entry = target / "services/__init__.py"
    entry.parent.mkdir()
    data = {
        "name": "market-demo",
        "api_version": 2,
        "components": {"services": True},
        "capabilities": ["service.market-demo:ping"],
    }
    write(manifest, json.dumps(data))
    write(entry, 'def register_services(pool): pool.provide("service.market-demo:ping", lambda: 1)')
    review.record_grants(target, data)
    try:
        assert host._do_single_reload("market-demo", "services")["services"]
        assert "market-demo" in registry._service_scopes
        data["capabilities"].append("session.write")
        write(manifest, json.dumps(data))
        host._do_single_reload("market-demo", "services")
        assert "session.write" in pm.get_plugin("market-demo").grant_reason
        assert "market-demo" not in registry._service_scopes
        review.record_grants(target, data)
        assert host._do_single_reload("market-demo", "services")["services"]
        assert not pm.get_plugin("market-demo").load_blocked
        assert "market-demo" in registry._service_scopes
    finally:
        registry.clear()


def test_process_details_distinguish_proxy_sleep_and_failure():
    from ui.controller import MarketplaceController

    data = {
        "ready": True,
        "pending": False,
        "dormant": True,
        "generation": 2,
        "starts": 0,
        "sleeps": 0,
        "sandbox": "scoped",
        "error": "",
    }
    label = MarketplaceController._process_label
    assert "等待首次调用" in label(data) and "受限计算" in label(data)
    assert "已休眠" in label({**data, "starts": 1, "sleeps": 1})
    assert "运行中" in label({**data, "dormant": False})
    assert "不可用" in label({**data, "ready": False, "error": "ServiceError"})


def test_zero_capability_installs_without_review_or_ticket(tmp_path, monkeypatch):
    """显式声明空能力 → 不弹窗直接安装；下载的真实清单若越权则在落位前被拦截。"""
    import json

    from tools.eol_guard import write_text_keep_eol as write

    clean = {**_meta(), "capabilities": []}
    dirty = {**clean, "capabilities": ["session.write"]}
    packages = {"demo": clean}
    ctl, instance, queue, _ = _local_market(tmp_path, monkeypatch, packages)
    ctl._all_plugins = [clean]

    res = ctl.install("demo")
    assert res == {"ok": True} and "review_required" not in res
    assert "demo" not in ctl._permission_reviews
    assert ctl.confirm_install("demo")["ok"] is False
    assert len(queue) == 1 and queue.pop()() is True

    # 下载的 plugin.json 比索引多出能力请求 → 安装器落位前拒绝，原包不受影响
    other = {**_meta("other"), "capabilities": []}
    ctl._all_plugins = [other]

    def fetch(name, url, subpath, ref, cache, **kw):
        path = cache / ".drifox-plugin/plugin.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        write(path, json.dumps({**dirty, "name": name}))
        return cache

    monkeypatch.setattr(instance, "_fetch_into_cache", fetch)
    assert ctl.install("other") == {"ok": True} and len(queue) == 1
    assert queue.pop(0)() is False
    assert "能力范围" in instance.last_error
    assert not (tmp_path / "plugins" / "other").exists()


def test_api_v2_omitted_capabilities_and_legacy_index_handling(monkeypatch):
    # api_version>=2 的索引写 capabilities:null：运行时按空清单处理 → 直接装，不弹兼容警告窗
    v2_missing = _meta()
    v2_missing["api_version"] = 2
    v2_missing["capabilities"] = None
    ctl = _new_ctl(monkeypatch)
    ctl._all_plugins = [v2_missing]
    jobs = []
    monkeypatch.setattr(ctl, "_async_install", lambda meta, **kw: jobs.append(meta["name"]))
    assert ctl.install("demo") == {"ok": True} and jobs == ["demo"]

    # 旧版插件（api_version<2）索引写 capabilities:null：兼容模式注入宿主能力 → 立即弹兼容提示
    legacy = _meta()
    legacy["capabilities"] = None
    ctl_legacy = _new_ctl(monkeypatch)
    ctl_legacy._all_plugins = [legacy]
    monkeypatch.setattr(
        ctl_legacy,
        "_async_install",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("兼容模式不应免弹窗")),
    )
    res = ctl_legacy.install("demo")
    assert res["review_required"] is True and not res.get("review_pending")
    assert res["review"]["compatibility_mode"] is True

    # 旧索引缺 capabilities 键且远端拉不到 → 静默核实后字符串事件回填未知/兼容提示，不静默安装
    meta_unknown = _meta()
    meta_unknown.pop("capabilities", None)
    ctl_unknown = _new_ctl(monkeypatch, http_get=None)
    ctl_unknown._all_plugins = [meta_unknown]
    events = []
    ctl_unknown.install_review.connect(events.append)
    jobs_unknown = []
    monkeypatch.setattr(ctl_unknown, "_async_install", lambda *a, **k: jobs_unknown.append(1))
    res_u = ctl_unknown.install("demo")
    assert res_u["review_required"] is False and res_u["review_pending"] is True
    assert _wait_until(lambda: len(events) == 1)
    assert jobs_unknown == [] and events[0].get("silent") is True
    assert any("未能读取插件清单" in s for s in events[0]["review"]["summary"])


def test_silent_manifest_fetch_decides_install_or_review(monkeypatch):
    """旧索引不带 capabilities → 静默拉清单：空清单直接入队不发事件；有权限才发事件弹窗。"""
    ctl = _new_ctl(monkeypatch)
    meta = _meta()
    ctl._all_plugins = [meta]
    monkeypatch.setattr(ctl, "_start_review_manifest_fetch", lambda name, m: True)
    queued = []
    monkeypatch.setattr(ctl, "_async_install", lambda meta, **kw: queued.append(kw["review"]))
    events = []
    ctl.install_review.connect(events.append)

    res = ctl.install("demo")
    assert res["review_required"] is False and res["review_pending"] is True
    key = ctl._review_key(meta)
    # 远端声明空能力 → 直接入队
    ctl._on_review_fetched(key, "demo", {"name": "demo", "capabilities": []}, "")
    assert len(queued) == 1 and queued[0]["required"] == [] and events == []

    # 远端声明权限 → 发带 silent=True 的事件，不自动入队
    meta2 = _meta("demo2")
    meta2["name"] = "demo2"
    ctl._all_plugins = [meta2]
    ctl.install("demo2")
    key2 = ctl._review_key(meta2)
    ctl._on_review_fetched(key2, "demo2", {"name": "demo2", "capabilities": ["session.read"]}, "")
    assert len(queued) == 1 and len(events) == 1 and events[0].get("silent") is True
    assert ctl.confirm_install("demo2", events[0]["review"]["ticket"])["ok"]
    assert len(queued) == 2


def test_zero_capability_with_capable_dependency_prompts(monkeypatch):
    dep = {**_meta("base"), "capabilities": ["tool.read"]}
    app = {**_meta(), "capabilities": [], "dependencies": {"plugins": {"base": "*"}}}
    ctl = _new_ctl(monkeypatch)
    ctl._installer.resolve_plugin_deps = lambda meta, **kw: ([dep], []) if meta["name"] == "demo" else ([], [])
    ctl._all_plugins = [dep, app]
    res = ctl.install("demo")
    assert res["review_required"] is True
    assert res["review"]["required"] == [] and res["review"]["dependencies"][0]["tokens"] == ["tool.read"]

    base0 = {**_meta("base"), "capabilities": []}
    ctl_ok = _new_ctl(monkeypatch)
    ctl_ok._installer.resolve_plugin_deps = lambda meta, **kw: ([base0], []) if meta["name"] == "demo" else ([], [])
    ctl_ok._all_plugins = [base0, app]
    queued = []
    monkeypatch.setattr(ctl_ok, "_async_install", lambda meta, **kw: queued.append(kw["plan"]))
    assert ctl_ok.install("demo") == {"ok": True}
    assert [p["name"] for p in queued[0]] == ["base"]


def test_update_checks_receipt_even_if_installed_manifest_already_changed(tmp_path, monkeypatch):
    from ui import review

    name = "vision-proxy"
    old = {**_meta(name, "0.2.8"), "capabilities": ["session.read", "ui.slots"]}
    packages = {name: old}
    ctl, instance, queue, unloads = _local_market(tmp_path, monkeypatch, packages)
    ctl._all_plugins = [old]
    assert ctl.confirm_install(name, ctl.install(name)["review"]["ticket"])["ok"]
    assert queue.pop()()
    target = instance._plugins_dir / name
    review.record_grants(target, {**old, "capabilities": ["session.read"]})
    packages[name] = {**old, "version": "0.2.9"}
    ctl._all_plugins = [packages[name]]
    ctl._version_map = instance.get_installed_map()
    ctl._installed_set = {name}
    batch = ctl.update_all()["review"]
    assert batch["changes"][0]["added"] == ["ui.slots"]
    assert ctl.confirm_update_all(batch["ticket"], cancel=True)["ok"]
    assert not instance.update(packages[name])
    assert not queue and not unloads
    check = ctl.update(name)["review"]
    assert check["added"] == ["ui.slots"]
    assert "ui.slots" in review.permissions.grant_issue(target, name, old)
    assert ctl.confirm_install(name, check["ticket"])["ok"]
    assert queue.pop()() and unloads == [name]
    assert not review.permissions.grant_issue(target, name, packages[name])
    assert instance._read_manifest_at(target) == packages[name]
