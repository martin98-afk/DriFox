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
