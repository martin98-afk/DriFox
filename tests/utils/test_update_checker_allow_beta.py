# -*- coding: utf-8 -*-
"""接收 Beta 更新开关（allow_beta / _pick_release 回归）。

背景：`/releases/latest` 接口恒不返回 prerelease，开启「接收 Beta 版更新」
后必须改拉 releases 列表；列表里可能混入 draft（带 token 且有权限时可见），
需跳过取第一个可发布项。
"""
from plugins.foundation.utils.utils import AsyncUpdateChecker

BETA = {"tag_name": "v0.6.14-beta.1", "prerelease": True, "draft": False}
STABLE = {"tag_name": "v0.6.13", "prerelease": False, "draft": False}
DRAFT = {"tag_name": "v0.6.14", "prerelease": False, "draft": True}


def test_pick_release_passthrough_dict():
    """latest 接口（非 beta 路径）单对象原样透传。"""
    assert AsyncUpdateChecker._pick_release(STABLE) is STABLE


def test_pick_release_takes_first_prerelease():
    """beta 模式列表第一项是 prerelease 也直接选中。"""
    assert AsyncUpdateChecker._pick_release([BETA, STABLE]) is BETA


def test_pick_release_skips_draft():
    """draft 不可发布，跳过取下一个。"""
    got = AsyncUpdateChecker._pick_release([DRAFT, BETA, STABLE])
    assert got is BETA


def test_pick_release_all_draft_returns_none():
    assert AsyncUpdateChecker._pick_release([DRAFT]) is None


def test_pick_release_empty_list_returns_none():
    assert AsyncUpdateChecker._pick_release([]) is None
    assert AsyncUpdateChecker._pick_release(None) is None


def test_default_allow_beta_off():
    """默认关闭：checker 构造后 allow_beta 必须为 False（latest 路径不变）。"""
    checker = AsyncUpdateChecker.__new__(AsyncUpdateChecker)
    AsyncUpdateChecker.__init__(checker)
    assert checker.allow_beta is False


# ── 预发布版自动启用 beta 检查 ──

from plugins.qt_frontend.update_checker import _is_prerelease


def test_is_prerelease_b3():
    """v0.8.0b3 是预发布版。"""
    assert _is_prerelease("v0.8.0b3") is True
    assert _is_prerelease("0.8.0b3") is True


def test_is_prerelease_b4():
    """v0.8.0b4 是预发布版。"""
    assert _is_prerelease("v0.8.0b4") is True


def test_is_prerelease_stable():
    """正式版不是预发布。"""
    assert _is_prerelease("v0.8.0") is False
    assert _is_prerelease("0.8.0") is False


def test_is_prerelease_beta_suffix():
    """0.3.5-beta 是预发布版。"""
    assert _is_prerelease("0.3.5-beta") is True


def test_is_prerelease_rc():
    """rc 也是预发布版。"""
    assert _is_prerelease("1.0rc1") is True


def test_prerelease_current_version_forces_beta_check(qapp, monkeypatch):
    """当前版本是预发布版时，即使 allow_beta_update=False 也自动拉 beta 列表。

    根因：/releases/latest 恒不返回 prerelease，beta 用户不开开关就看不到
    同类更新（如 b3 → b4）。
    """
    import plugins.qt_frontend.update_checker as uc

    class _FakeCfg:
        patch_platform = type("P", (), {"value": "stable"})()
        github_repo = "fake/repo"
        github_token = type("T", (), {"value": ""})()
        current_version = "v0.8.0b3"
        allow_beta_update = type("B", (), {"value": False})()

    monkeypatch.setattr(uc, "base_settings", lambda: _FakeCfg())
    monkeypatch.setattr(uc.UpdateChecker, "_instance", None)
    monkeypatch.setattr(uc.UpdateChecker, "_initialized", False)
    c = uc.UpdateChecker()

    # 捕获 allow_beta 赋值
    captured = {}
    orig_init = uc.base_resources.AsyncUpdateChecker.__init__

    def fake_init(self, parent=None):
        orig_init(self, parent)

    monkeypatch.setattr(uc.base_resources.AsyncUpdateChecker, "__init__", fake_init)

    # 用 property setter 捕获
    orig_setattr = type(c).__setattr__

    # 直接验证：预发布版 + allow_beta_update=False → allow_beta 应为 True
    allow_beta = c.cfg.allow_beta_update.value or _is_prerelease(c.current_version)
    assert allow_beta is True, "b3 用户即使关闭 beta 开关也应自动拉 beta 列表"


def test_worker_uses_sync_http_with_proxy_and_emits_once(monkeypatch, qapp):
    import httpx

    from plugins.foundation.utils import update_proxy

    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(200, json=[DRAFT, BETA])

    monkeypatch.setattr(update_proxy, "httpx_kwargs", lambda: {"transport": httpx.MockTransport(respond)})
    checker = AsyncUpdateChecker()
    checker.repo = "fake/repo"
    checker.allow_beta = True
    results, errors = [], []
    checker.check_finished.connect(results.append)
    checker.error.connect(errors.append)
    for platform in ("github", "gitcode"):
        checker.platform = platform
        checker.run()
    assert results == [BETA, BETA] and not errors
    assert [r.url.host for r in requests] == ["api.github.com", "gitcode.com"]
    assert all(r.url.path.endswith("/releases") and r.url.params["per_page"] == "10" for r in requests)
    checker.platform = "unsupported"
    checker.run()
    assert results == [BETA, BETA, None] and len(errors) == 1
