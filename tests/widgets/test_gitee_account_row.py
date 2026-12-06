# -*- coding: utf-8 -*-
"""Tab 模式 Gitee 账户快捷栏测试"""

from unittest.mock import ANY, MagicMock, patch

import pytest
from PySide6.QtCore import QObject, Signal

from app.widgets.cards.settings.gitee_card import GiteeAccountRow


class _FakeConfigItem(QObject):
    valueChanged = Signal(object)

    def __init__(self, value):
        super().__init__()
        self._value = value

    @property
    def value(self):
        return self._value

    @value.setter
    def value(self, value):
        if value == self._value:
            return
        self._value = value
        self.valueChanged.emit(value)


class _FakeSettings:
    def __init__(self, *, bound=False, owner="", repo="DriFox_uploads"):
        self.gitee_bound = _FakeConfigItem(bound)
        self.gitee_user_owner = _FakeConfigItem(owner)
        self.gitee_user_repo = _FakeConfigItem(repo)
        # 浮动卡片构建需要读取的其它配置项（弹窗定位回归测试用）
        self.ui_font_family = _FakeConfigItem("Arial")
        self.ui_light_mode = _FakeConfigItem(True)
        self.window_always_on_top = _FakeConfigItem(False)
        self.current_version = "v0.0.0"
        self.load = MagicMock()


@pytest.fixture
def row_factory(qtbot, monkeypatch):
    monkeypatch.setattr("app.widgets.cards.settings.gitee_card._fetch_avatar_bytes", lambda: None)
    created = []

    def _create(*, bound=False, owner="", repo="DriFox_uploads"):
        cfg = _FakeSettings(bound=bound, owner=owner, repo=repo)
        sync_service = MagicMock()
        sync_service._state = "idle"
        with (
            patch(
                "app.widgets.cards.settings.gitee_card.Settings.get_instance",
                return_value=cfg,
            ),
            patch(
                "app.core.sync.config_sync.ConfigSyncService.get_instance",
                return_value=sync_service,
            ),
            # 头像拉取是后台真线程：测试内必须断网（否则真请求 gitee）
            patch(
                "app.core.auth.gitee.fetch_user_avatar_url",
                return_value=(None, "test-skip"),
            ),
        ):
            row = GiteeAccountRow()
        qtbot.addWidget(row)
        created.append(row)
        return row, cfg, sync_service

    return _create


def test_unbound_state_shows_bind_action(row_factory):
    row, _, _ = row_factory()

    assert row._name_label._full_text == "Gitee 未绑定"
    assert row._name_label.toolTip() == "绑定后可备份与分享"
    assert row._settings_btn.isEnabled() is True
    assert row._bound_owner == ""
    assert row._avatar.toolTip() == "未绑定"


def test_bound_state_shows_owner_and_repository(row_factory):
    row, _, _ = row_factory(bound=True, owner="martin98-afk")

    assert row._name_label._full_text == "martin98-afk"
    assert "DriFox_uploads" in row._avatar.toolTip()
    assert row._settings_btn.isEnabled() is True
    assert row._bound_owner == "martin98-afk"
    assert row._bound_repo == "DriFox_uploads"
    assert "martin98-afk/DriFox_uploads" in row._name_label.toolTip()


def test_config_changes_refresh_existing_row(row_factory):
    row, cfg, _ = row_factory()

    cfg.gitee_user_owner.value = "new-owner"
    cfg.gitee_user_repo.value = "DriFox_uploads"
    cfg.gitee_bound.value = True

    assert row._name_label._full_text == "new-owner"
    assert "DriFox_uploads" in row._avatar.toolTip()
    assert row._settings_btn.isEnabled() is True


def test_clicking_account_opens_bound_repository(row_factory):
    row, _, _ = row_factory(bound=True, owner="martin98-afk")

    with patch("app.widgets.cards.settings.gitee_card.webbrowser.open") as open_url:
        row._open_repository()

    open_url.assert_called_once_with("https://gitee.com/martin98-afk/DriFox_uploads")


def test_start_oauth_disables_button_and_starts_worker(row_factory):
    row, _, _ = row_factory()

    with patch("app.widgets.cards.settings.gitee_card.threading.Thread") as thread_cls:
        row._start_oauth(repo_private=True)

    assert row._binding is True
    assert row._settings_btn.isEnabled() is False
    # 第二个参数是中止信号（threading.Event），新增后同样必须传给工作线程
    thread_cls.assert_called_once_with(target=row._do_oauth, args=(True, ANY), daemon=True)
    thread_cls.return_value.start.assert_called_once_with()


def test_oauth_failure_restores_bind_action(row_factory):
    row, _, _ = row_factory()
    row._binding = True
    row._refresh_ui()

    with patch("app.widgets.cards.settings.gitee_card.InfoBar.error") as show_error:
        row._on_oauth_result(False, "授权超时")

    assert row._binding is False
    assert row._settings_btn.isEnabled() is True
    show_error.assert_called_once()


def test_unbind_requires_confirmation(row_factory):
    row, _, _ = row_factory(bound=True, owner="martin98-afk")
    dialog = MagicMock()

    with patch(
        "app.widgets.cards.settings.gitee_card.ConfirmDialog",
        return_value=dialog,
    ):
        row._on_unbind()

    dialog.confirmed.connect.assert_called_once_with(row._do_unbind)
    dialog.exec_.assert_called_once_with()


def test_do_unbind_stops_sync_and_resets_state(row_factory):
    row, cfg, sync_service = row_factory(bound=True, owner="martin98-afk")
    backend = MagicMock()
    uploader = MagicMock()

    def clear_binding():
        cfg.gitee_bound.value = False
        cfg.gitee_user_owner.value = ""
        cfg.gitee_user_repo.value = ""
        return True, "已解绑 Gitee 账号"

    backend.unbind.side_effect = clear_binding
    sync_service.restore_local.return_value = True

    with (
        patch("app.core.auth.get_oauth_backend", return_value=backend),
        patch(
            "app.core.net.gitee_uploader.GiteeUploader.get_instance",
            return_value=uploader,
        ),
        patch("app.widgets.cards.settings.gitee_card.InfoBar.success"),
    ):
        row._do_unbind()

    sync_service.disable.assert_called_once_with()
    backend.unbind.assert_called_once_with()
    uploader.reset_config.assert_called_once_with()
    sync_service.restore_local.assert_called_once_with()
    cfg.load.assert_called_once_with()
    assert row._settings_btn.isEnabled() is True


def test_bound_render_does_not_start_remote_sync(qtbot):
    cfg = _FakeSettings(bound=True, owner="martin98-afk")
    sync_service = MagicMock()
    sync_service._state = "disabled"
    backend = MagicMock()
    backend.get_bound_info.return_value = {
        "token": "test-token",
        "owner": "martin98-afk",
    }

    with (
        patch(
            "app.widgets.cards.settings.gitee_card.Settings.get_instance",
            return_value=cfg,
        ),
        patch(
            "app.core.sync.config_sync.ConfigSyncService.get_instance",
            return_value=sync_service,
        ),
        patch("app.core.auth.get_oauth_backend", return_value=backend),
        patch(
            "app.core.auth.gitee.fetch_user_avatar_url",
            return_value=(None, "test-skip"),
        ),
    ):
        row = GiteeAccountRow()

    qtbot.addWidget(row)
    # 头像拉取（后台 daemon 线程）是绑定态渲染的预期轻量副作用，会调
    # get_bound_info；等线程消费完再断言，避免竞态。核心守卫不变：
    # 远程同步（ConfigSync.enable）不得由渲染路径启动。
    qtbot.waitUntil(lambda: backend.get_bound_info.called, timeout=3000)
    sync_service.enable.assert_not_called()


def test_oauth_success_enables_sync(row_factory):
    row, cfg, sync_service = row_factory()
    sync_service._state = "disabled"
    cfg.gitee_bound._value = True
    cfg.gitee_user_owner._value = "martin98-afk"
    cfg.gitee_user_repo._value = "DriFox_uploads"
    backend = MagicMock()
    backend.get_bound_info.return_value = {
        "token": "test-token",
        "owner": "martin98-afk",
    }
    uploader = MagicMock()

    with (
        patch("app.core.auth.get_oauth_backend", return_value=backend),
        patch(
            "app.core.net.gitee_uploader.GiteeUploader.get_instance",
            return_value=uploader,
        ),
        patch("app.widgets.cards.settings.gitee_card.InfoBar.success"),
    ):
        row._on_oauth_result(True, "绑定成功")

    uploader.reset_config.assert_called_once_with()
    sync_service.enable.assert_called_once_with("test-token", "martin98-afk")


def test_unbind_failure_preserves_bound_state(row_factory):
    row, _, sync_service = row_factory(bound=True, owner="martin98-afk")
    backend = MagicMock()
    backend.unbind.return_value = False, "配置保存失败"

    with (
        patch("app.core.auth.get_oauth_backend", return_value=backend),
        patch("app.widgets.cards.settings.gitee_card.InfoBar.error") as show_error,
    ):
        row._do_unbind()

    sync_service.disable.assert_called_once_with()
    assert row._settings_btn.isEnabled() is True
    assert row._bound_owner == "martin98-afk"
    show_error.assert_called_once()


# ── T8B：GiteeCard._auto_enable_sync 失效链路 ──────────────────────────


class _FakeGiteeCardSettings:
    """GiteeCard 场景的 FakeSettings（含 token/expires 字段 + save）"""

    def __init__(self, *, bound=False, owner="", repo="DriFox_uploads"):
        self.gitee_bound = _FakeConfigItem(bound)
        self.gitee_user_owner = _FakeConfigItem(owner)
        self.gitee_user_repo = _FakeConfigItem(repo)
        self.gitee_user_token = _FakeConfigItem("token" if bound else "")
        self.gitee_user_refresh_token = _FakeConfigItem("refresh" if bound else "")
        self.gitee_token_expires_at = _FakeConfigItem(1234567890.0 if bound else 0.0)
        self.load = MagicMock()
        self.save = MagicMock()


@pytest.fixture
def gitee_card_factory(qtbot, monkeypatch):
    monkeypatch.setattr("app.widgets.cards.settings.gitee_card._fetch_avatar_bytes", lambda: None)
    created = []

    def _create(*, bound=False, owner="martin98-afk", repo="DriFox_uploads", bound_info=None):
        cfg = _FakeGiteeCardSettings(bound=bound, owner=owner, repo=repo)
        sync_service = MagicMock()
        sync_service._state = "disabled"
        uploader = MagicMock()
        backend = MagicMock()
        # 默认：get_bound_info 返回 None（token 无法刷新场景）；bound_info 参数可覆盖
        backend.get_bound_info.return_value = bound_info
        monkeypatch.setattr("app.core.auth.get_oauth_backend", lambda name: backend)
        with (
            patch(
                "app.widgets.cards.settings.gitee_card.Settings.get_instance",
                return_value=cfg,
            ),
            patch(
                "app.core.sync.config_sync.ConfigSyncService.get_instance",
                return_value=sync_service,
            ),
            patch(
                "app.core.net.gitee_uploader.GiteeUploader.get_instance",
                return_value=uploader,
            ),
            patch("app.core.auth.get_oauth_backend", return_value=backend),
        ):
            from app.widgets.cards.settings.gitee_card import GiteeCard

            card = GiteeCard()
        qtbot.addWidget(card)
        created.append(card)
        return card, cfg, sync_service, backend

    return _create


def test_auto_enable_sync_bound_info_none_with_bound_true_triggers_invalid(gitee_card_factory):
    """断点①：曾绑定（bound=True）但 get_bound_info 返回 None → 清绑 + 红标 + 提醒"""
    card, cfg, sync_service, backend = gitee_card_factory(
        bound=True, bound_info={"token": "valid-token", "owner": "martin98-afk"}
    )
    # 构造时 _refresh_ui 已用有效 token enable 一次，重置计数以便精确断言
    sync_service.enable.reset_mock()
    cfg.save.reset_mock()
    # 模拟 token 之后被吊销：get_bound_info 返回 None
    backend.get_bound_info.return_value = None
    row = MagicMock()
    tm = MagicMock()
    tm._windows = [MagicMock()]
    tm._windows[0]._tab_panel._gitee_account_row = row
    ctrl = MagicMock()

    with (
        patch("app.core.auth.get_oauth_backend", return_value=backend),
        patch(
            "app.widgets.tab_manager_window.TabManagerWindow.get_instance",
            return_value=tm,
        ),
        patch(
            "app.widgets.cards.global_card_controller.get_global_card_controller",
            return_value=ctrl,
        ),
    ):
        card._auto_enable_sync()

    # sync 未启动（bound_info 无效）→ enable 不被调用
    sync_service.enable.assert_not_called()
    # 清绑
    assert cfg.gitee_bound.value is False
    assert cfg.gitee_user_token.value == ""
    cfg.save.assert_called_once()
    # 账户行红标置位
    row.set_invalid.assert_called_once_with(True)
    # 全局失效提醒触发
    ctrl.check_gitee_token_invalid_reminder.assert_called_once()


def test_auto_enable_sync_never_bound_skips_invalid(gitee_card_factory):
    """从未绑定（bound=False）+ get_bound_info None → 正常跳过不误报"""
    card, cfg, sync_service, backend = gitee_card_factory(bound=False)
    backend.get_bound_info.return_value = None
    ctrl = MagicMock()

    with (
        patch("app.core.auth.get_oauth_backend", return_value=backend),
        patch(
            "app.widgets.cards.global_card_controller.get_global_card_controller",
            return_value=ctrl,
        ),
    ):
        card._auto_enable_sync()

    sync_service.enable.assert_not_called()
    cfg.save.assert_not_called()
    ctrl.check_gitee_token_invalid_reminder.assert_not_called()


def test_auto_enable_sync_bound_info_valid_starts_sync(gitee_card_factory):
    """bound_info 有效 → 正常启动同步（不触发失效处理）"""
    card, cfg, sync_service, backend = gitee_card_factory(
        bound=True, bound_info={"token": "valid-token", "owner": "martin98-afk"}
    )
    sync_service.enable.reset_mock()
    cfg.save.reset_mock()
    ctrl = MagicMock()

    with (
        patch("app.core.auth.get_oauth_backend", return_value=backend),
        patch(
            "app.widgets.cards.global_card_controller.get_global_card_controller",
            return_value=ctrl,
        ),
    ):
        card._auto_enable_sync()

    sync_service.enable.assert_called_once_with("valid-token", "martin98-afk")
    cfg.save.assert_not_called()
    ctrl.check_gitee_token_invalid_reminder.assert_not_called()


def test_account_row_uploader_token_invalid_sets_red_badge(row_factory):
    """断点②：GiteeAccountRow 收到 tokenInvalid → 失效红标 + 提醒"""
    row, _, _ = row_factory(bound=True, owner="martin98-afk")
    ctrl = MagicMock()

    with patch(
        "app.widgets.cards.global_card_controller.get_global_card_controller",
        return_value=ctrl,
    ):
        row._on_uploader_token_invalid()

    assert row._invalid is True
    assert row._name_label._full_text == "绑定已失效"
    ctrl.check_gitee_token_invalid_reminder.assert_called_once()


# ── T8C：GiteeCard 配置变化（外部清绑/自动解绑/其他入口绑定）时按钮同步 ──


def test_gitee_card_button_refreshes_on_external_unbind(gitee_card_factory):
    """外部入口（ConfigSync 自动清绑 / 其他窗口解绑）修改配置 → 卡片按钮同步为「绑定」"""
    card, cfg, _, _ = gitee_card_factory(bound=True, bound_info={"token": "valid-token", "owner": "martin98-afk"})
    assert card._bind_btn.text() == "解绑"

    # 模拟 ConfigSyncService 自动清绑 / GiteeAccountRow 解绑改配置（不经 GiteeCard）
    cfg.gitee_bound.value = False
    cfg.gitee_user_owner.value = ""
    cfg.gitee_user_repo.value = ""

    assert card._bind_btn.text() == "绑定"
    assert card._bound_owner == ""
    assert card._avatar.toolTip() == "未绑定"


def test_gitee_card_button_refreshes_on_external_bind(gitee_card_factory):
    """外部入口（侧边栏账户行绑定成功）修改配置 → 卡片按钮同步为「解绑」"""
    card, cfg, sync_service, backend = gitee_card_factory(bound=False)
    assert card._bind_btn.text() == "绑定"

    # 模拟 GiteeAccountRow 绑定成功后写配置（不经 GiteeCard）
    backend.get_bound_info.return_value = {"token": "valid-token", "owner": "martin98-afk"}
    cfg.gitee_bound.value = True
    cfg.gitee_user_owner.value = "martin98-afk"
    cfg.gitee_user_repo.value = "DriFox_uploads"

    assert card._bind_btn.text() == "解绑"
    assert card._bound_owner == "martin98-afk"


def test_gitee_card_button_refreshes_on_clear_binding_path(gitee_card_factory):
    """断点③：GiteeCard._handle_binding_invalid 清绑后自身按钮同步为「绑定」"""
    card, cfg, sync_service, backend = gitee_card_factory(
        bound=True, bound_info={"token": "valid-token", "owner": "martin98-afk"}
    )
    sync_service.enable.reset_mock()
    cfg.save.reset_mock()
    # 之后 token 被吊销：get_bound_info 返回 None → 走失效清绑路径
    backend.get_bound_info.return_value = None
    row = MagicMock()
    tm = MagicMock()
    tm._windows = [MagicMock()]
    tm._windows[0]._tab_panel._gitee_account_row = row
    ctrl = MagicMock()

    with (
        patch("app.core.auth.get_oauth_backend", return_value=backend),
        patch(
            "app.widgets.tab_manager_window.TabManagerWindow.get_instance",
            return_value=tm,
        ),
        patch(
            "app.widgets.cards.global_card_controller.get_global_card_controller",
            return_value=ctrl,
        ),
    ):
        card._auto_enable_sync()

    # 清绑 + 按钮同步为「绑定」（配置变化 → valueChanged → _refresh_ui）
    assert cfg.gitee_bound.value is False
    assert card._bind_btn.text() == "绑定"
    assert card._bound_owner == ""
    assert card._avatar.toolTip() == "未绑定"


# ══════════════════════════════════════════════════════════
# 头像配色（渐变 + 降饱和，2026-10-26 视觉优化）
# ══════════════════════════════════════════════════════════


class TestAvatarPalette:
    def test_gradient_end_darker_than_start(self):
        """渐变深端必须比亮端暗（darker(122) ≈ 深 18%），球面感的前提"""
        from PySide6.QtGui import QColor

        from app.widgets.cards.settings.gitee_card import _avatar_palette

        c1, c2 = _avatar_palette(QColor("#e67e22"))
        v1 = c1.lightness()
        v2 = c2.lightness()
        assert v2 < v1, f"深端 lightness {v2} 应小于亮端 {v1}"

    def test_saturation_reduced(self):
        """降饱和 28%：高饱和色表在浅色卡上扎眼，压后柔和"""
        from PySide6.QtGui import QColor

        from app.widgets.cards.settings.gitee_card import _avatar_palette

        base = QColor("#e74c3c")
        c1, _c2 = _avatar_palette(base)
        # QColor RGB↔HSL 浮点往返有损，不比精确值，比语义：明显降饱和 + 色相不变
        assert c1.saturationF() < base.saturationF()
        assert c1.saturationF() > base.saturationF() * 0.6, "降过头会发灰失去辨识度"
        assert c1.hue() == base.hue(), "色相不得变（辨识度来自色相）"

    def test_gray_input_keeps_valid(self):
        """灰阶输入（h=-1）不走降饱和分支，输出仍为有效色"""
        from PySide6.QtGui import QColor

        from app.widgets.cards.settings.gitee_card import _avatar_palette

        c1, c2 = _avatar_palette(QColor("#808080"))
        assert c1.isValid() and c2.isValid()


def test_popup_visible_edge_hugs_account_row(row_factory, qtbot):
    """弹窗可见卡片底边紧贴账号行顶部（3px 呼吸）

    回归：定位曾用 popup 外框高度，把底部阴影透明边距（scale_font_size(7)）也算进
    视觉高度，可见间隙变成 3 + 边距（用户字号 delta=6 时 16px），看起来离分隔线很远。
    """
    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QApplication, QVBoxLayout, QWidget

    row, _, _ = row_factory()
    host = QWidget()
    qtbot.addWidget(host)
    host.resize(600, 700)
    layout = QVBoxLayout(host)
    layout.addStretch(1)
    layout.addWidget(row)
    host.show()
    QApplication.processEvents()

    row._toggle_popup()
    popup = row._popup
    assert popup is not None

    bottom_margin = popup.content_margins()[3]
    # 可见卡片底边（不含）＝ 外框底边减去底部透明阴影留白
    visible_bottom = popup.geometry().y() + popup.height() - bottom_margin
    row_top = row.mapToGlobal(QPoint(0, 0)).y()
    assert row_top - visible_bottom == 3

    popup.close()
    # row 先脱离宿主：否则 host 析构时连带删除 row 的 C++ 对象，
    # qtbot 随后再删 row wrapper 会报 RuntimeError
    row.setParent(None)
