# -*- coding: utf-8 -*-
"""更新下载代理设置写入：写入必须落盘（回归测试）

背景（2026-10-14）：历史上旧 Qt 卡片曾用 `item.value = x` 直接赋值导致“内存生效、磁盘不变、
重启回退”。现设置页已由 `llm_settings_card.py` 的 SettingsWebPage schema + writers
（`_write_proxy_mode` / `_write_proxy_addr`）驱动，本测试改为直接绑定并验证这些真实生产 writer：
- 切换模式 / 写入合法地址 / 清空地址 → `cfg.set(..., save=True)` 落盘
- 非法地址 → 不写入磁盘

隔离：conftest 全局 DRIFOX_DATA_DIR 已指向 tests/.drifox-test，Settings 落盘
文件即该目录下 app.config，无需额外隔离。
"""

import json
from pathlib import Path

import pytest

from plugins.qt_frontend.qt import InfoBar
from plugins.foundation.utils import update_proxy
from plugins.foundation.utils.config import Settings


@pytest.fixture
def proxy_writer(qapp, monkeypatch):
    """绑定生产 LLMSettingsCard 的代理 writer 到轻量 host（不构造重型设置弹窗）。"""
    from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import LLMSettingsCard

    cfg = Settings.get_instance()
    cfg.set(cfg.update_proxy_mode, update_proxy.MODE_DIRECT, save=True)
    cfg.set(cfg.update_proxy_prefix, "https://ghfast.top/", save=True)
    cfg.set(cfg.update_proxy_url, "", save=True)

    errors = []

    class _Toast:
        def show(self):
            return None

    def _fake_error(**kw):
        errors.append(kw)
        return _Toast()

    monkeypatch.setattr(InfoBar, "error", _fake_error)

    host = type("ProxyWriterHost", (), {})()
    host.cfg = cfg
    host.window = lambda: None
    host._write_proxy_mode = LLMSettingsCard._write_proxy_mode.__get__(host)
    host._write_proxy_addr = LLMSettingsCard._write_proxy_addr.__get__(host)
    return host, errors


def _disk_update_section() -> dict:
    cfg = Settings.get_instance()
    data = json.loads(Path(cfg.file).read_text(encoding="utf-8"))
    return data.get("Update", {})


def test_mode_selection_persists(proxy_writer):
    """选择代理方式后 ProxyMode 必须出现在磁盘配置里"""
    host, _errors = proxy_writer
    host._write_proxy_mode(update_proxy.MODE_HTTP)
    assert host.cfg.update_proxy_mode.value == update_proxy.MODE_HTTP
    assert _disk_update_section()["ProxyMode"] == update_proxy.MODE_HTTP

    host._write_proxy_mode(update_proxy.MODE_SYSTEM)
    assert _disk_update_section()["ProxyMode"] == update_proxy.MODE_SYSTEM


def test_http_addr_commit_persists(proxy_writer):
    """手动代理地址提交后 ProxyUrl 必须落盘"""
    host, _errors = proxy_writer
    host._write_proxy_addr(update_proxy.MODE_HTTP, "http://127.0.0.1:7890")
    assert _disk_update_section()["ProxyUrl"] == "http://127.0.0.1:7890"


def test_addr_clear_persists_empty(proxy_writer):
    """清空地址提交后 ProxyUrl 必须落盘为空串（同样不允许只改内存）"""
    host, _errors = proxy_writer
    host._write_proxy_addr(update_proxy.MODE_HTTP, "http://127.0.0.1:7890")
    host._write_proxy_addr(update_proxy.MODE_HTTP, "")
    assert _disk_update_section()["ProxyUrl"] == ""


def test_invalid_addr_not_persisted(proxy_writer):
    """非法地址被拦截并弹错误提示：磁盘保持旧值"""
    host, errors = proxy_writer
    host._write_proxy_addr(update_proxy.MODE_HTTP, "http://127.0.0.1:7890")
    host._write_proxy_addr(update_proxy.MODE_HTTP, "http://127.0.0.1")  # 缺端口
    assert _disk_update_section()["ProxyUrl"] == "http://127.0.0.1:7890"
    assert len(errors) == 1, "非法地址必须拦截并弹出提示"


def test_update_page_switches_are_persisted_and_limited(proxy_writer):
    from unittest.mock import MagicMock

    from plugins.qt_frontend.dependencies import desktop_updates
    from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import LLMSettingsCard

    host = MagicMock(cfg=proxy_writer[0].cfg)
    LLMSettingsCard._build_update_page(host)
    writers = host._add_web_page.call_args.kwargs["writers"]
    before = desktop_updates.preferences()
    try:
        for key, disk_key in (("allow_beta_update", "AllowBetaUpdate"), ("auto_check_update", "AutoCheckUpdate")):
            enabled = not before[key]
            writers[key](str(enabled).lower())
            assert json.loads(Path(host.cfg.file).read_bytes())["General"][disk_key] is enabled
            with pytest.raises(ValueError):
                writers[key]("invalid")
            assert desktop_updates.preferences()[key] is enabled
        assert desktop_updates.auto_check_enabled() is not before["auto_check_update"]
        with pytest.raises(ValueError):
            desktop_updates.set_update_option("github_token", False)
        with pytest.raises(ValueError):
            desktop_updates.set_update_option("allow_beta_update", "false")
    finally:
        for key in ("allow_beta_update", "auto_check_update"):
            desktop_updates.set_update_option(key, before[key])
