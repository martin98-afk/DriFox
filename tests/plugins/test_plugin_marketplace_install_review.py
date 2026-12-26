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

    monkeypatch.setattr(ctl_mod, "get_installer", lambda: _FakeInstaller())
    return ctl_mod.MarketplaceController()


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
