# -*- coding: utf-8 -*-
"""
界面字号档位 delta 化迁移测试

- 旧档位键（small/medium/large/superlarge）自动迁移到 delta 键
- scale_font_size 按 delta 生效
- 导航按钮 QSS 跟随字号档位重建

（FontSizeStepperCard 已随设置页 Servo 化移除，原刻度条交互用例同步删除）
"""

from types import SimpleNamespace

from plugins.qt_frontend.utils import design_tokens


def test_font_size_options_delta_mapping():
    """design_tokens：旧键迁移映射 + 默认档位 + delta 生效"""
    assert design_tokens._LEGACY_FONT_SIZE_KEYS == {
        "small": "-1",
        "medium": "0",
        "large": "2",
        "superlarge": "4",
    }
    assert design_tokens._DEFAULT_FONT_SIZE_KEY == "4"
    opts = design_tokens.FONT_SIZE_OPTIONS
    assert opts["0"]["delta"] == 0 and opts["0"]["base"] == 14
    assert opts["-5"]["delta"] == -5
    assert opts["10"]["delta"] == 10


def test_scale_font_size_follows_delta(monkeypatch):
    """scale_font_size 按当前档位 delta 缩放（superlarge → +4）"""
    monkeypatch.setattr(design_tokens, "_cached_font_size_key", None)
    fake = SimpleNamespace(ui_font_size=SimpleNamespace(value="superlarge"))
    monkeypatch.setattr("plugins.foundation.utils.config.Settings.get_instance", lambda: fake)
    assert design_tokens.scale_font_size(14) == 18  # superlarge → delta +4
    assert design_tokens.get_ui_font_size_key() == "4"
    # 缓存清理，避免影响其他用例
    monkeypatch.setattr(design_tokens, "_cached_font_size_key", None)


def test_nav_btn_style_follows_font_delta(monkeypatch):
    """导航按钮 QSS 内嵌 font_size_css：档位变化后重建的样式用新字号

    （回归保护：旧 QSS 压制 setFont，字号切换须重建按钮样式才生效）
    """
    from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import LLMSettingsCard

    def _style_at(delta_key):
        monkeypatch.setattr(design_tokens, "_cached_font_size_key", None)
        fake = SimpleNamespace(
            ui_font_size=SimpleNamespace(value=delta_key),
            ui_font_family=SimpleNamespace(value=""),
        )
        monkeypatch.setattr("plugins.foundation.utils.config.Settings.get_instance", lambda: fake)
        return LLMSettingsCard._nav_btn_style(True)

    assert "font-size: 13px;" in _style_at("0")  # 导航基准 13 + delta 0
    assert "font-size: 18px;" in _style_at("5")  # 13 + 5
    monkeypatch.setattr(design_tokens, "_cached_font_size_key", None)


def _verify_nav_rebuild(monkeypatch, *, clear_on_emit):
    from PyQt5 import sip
    from PyQt5.QtCore import QObject, pyqtSignal

    from plugins.foundation.utils.config_items import ConfigItem
    from plugins.qt_frontend.dispatch import watch_setting
    from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import LLMSettingsCard

    calls = []

    class Card(QObject):
        configChanged = pyqtSignal()
        _on_config_changed = LLMSettingsCard._on_config_changed

        def _update_nav_styles(self):
            calls.append(self._nav_qss_dirty)

    def listener():
        if clear_on_emit:
            # 主窗口在收到通知时可能立即消费并清空标记。
            LLMSettingsCard._last_change_type = None

    monkeypatch.setattr(LLMSettingsCard, "_last_change_type", None)
    monkeypatch.setattr(design_tokens, "_cached_font_size_key", None)
    card = Card()
    card.cfg = SimpleNamespace(**{
        key: ConfigItem("test", key, "") for key in
        ("ui_font_size", "ui_font_family", "llm_font_family", "ui_light_mode", "ui_theme_mode", "ui_theme_style")
    })
    card.configChanged.connect(listener)
    items = (card.cfg.ui_font_size, card.cfg.llm_font_family, card.cfg.ui_font_family, card.cfg.ui_theme_style)
    for item in items:
        watch_setting(item, card._on_config_changed)
    try:
        for item in items[:3]:
            item.value = "changed"
        assert calls == [True, True, True]
        card.cfg.ui_theme_style.value = "new theme"
        assert calls == [True, True, True]
    finally:
        sip.delete(card)
    assert not any(item.valueChanged.has_listeners() for item in items)


def test_config_changed_rebuilds_nav_style_on_font_size(qapp, monkeypatch):
    """字号与字族经真实的配置通知适配器立即重建导航，主题变更不重建。"""
    _verify_nav_rebuild(monkeypatch, clear_on_emit=False)


def test_config_changed_rebuilds_nav_style_even_if_listener_clears_flag(qapp, monkeypatch):
    """同步监听者已清空标记时仍要重建导航。"""
    _verify_nav_rebuild(monkeypatch, clear_on_emit=True)


def test_chat_font_is_independent_of_ui_font(qapp, monkeypatch):
    from plugins.foundation.utils.config import Settings
    from plugins.qt_frontend.utils.design_tokens import _get_global_font, chat_font_family, invalidate_font_cache, system_font_family

    cfg = Settings.get_instance()
    with monkeypatch.context() as patch:
        patch.setattr(cfg.ui_font_family, "value", "Tahoma")
        patch.setattr(cfg.llm_font_family, "value", "")
        invalidate_font_cache()
        assert _get_global_font() == "Tahoma"
        assert chat_font_family() == system_font_family()
        patch.setattr(cfg.llm_font_family, "value", "Arial")
        assert chat_font_family() == "Arial"
        assert _get_global_font() == "Tahoma"
    invalidate_font_cache()
