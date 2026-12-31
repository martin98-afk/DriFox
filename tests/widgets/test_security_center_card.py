# -*- coding: utf-8 -*-
"""安全中心卡 smoke 测试：实例化 / 配置读写联动 / 名单编辑回调"""

import sys
import threading
import weakref

import pytest
from PyQt5.QtWidgets import QApplication


def _ensure_qapp():
    return QApplication.instance() or QApplication(sys.argv)


@pytest.fixture(scope="session")
def _app_keepalive():
    """进程级持有 QApplication 引用（防 GC 销毁后重建损坏 Qt 全局状态，见 test_command_card_pin.py）"""
    app = _ensure_qapp()
    yield app


@pytest.fixture(autouse=True)
def _qapp(_app_keepalive):
    yield


@pytest.fixture
def isolated_cfg(tmp_path, monkeypatch):
    """隔离 SandboxConfig：单例指向 tmp_path 配置文件（沙箱默认显式开启）"""
    from plugins.tool_backend.toolkit.sandbox import SandboxConfig

    SandboxConfig.reset_instance()
    cfg = SandboxConfig(config_path=str(tmp_path / "sandbox_config.json"))
    cfg.set("sandbox_enabled", True)  # 测试关注开启态行为，不依赖全局默认值
    monkeypatch.setattr(SandboxConfig, "_instance", cfg)
    yield cfg
    SandboxConfig.reset_instance()


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    """隔离 app_data_dir（快照统计/清理都基于它）"""
    from plugins.foundation.utils import app_paths as utils_mod

    d = tmp_path / "appdata"
    d.mkdir()
    monkeypatch.setattr(utils_mod, "get_app_data_dir", lambda: d)
    return d


def _make_card():
    from plugins.qt_frontend.widgets.cards.settings.security_center_card import SecurityCenterCard

    return SecurityCenterCard()


@pytest.fixture
def finish_snapshot_scan(monkeypatch, qapp):
    """用真实后台线程，把扫描完成的时机控制在关闭窗口之前或之后。"""
    from plugins.qt_frontend.widgets.cards.settings.security_center_card import SecurityCenterCard

    started = threading.Event()
    released = threading.Event()
    workers = []

    def scan():
        workers.append(threading.current_thread())
        started.set()
        released.wait(5)
        return 1, 3 * 1024**3

    def finish():
        assert started.wait(5)
        released.set()
        worker = workers.pop()
        assert worker is not threading.main_thread()
        worker.join(timeout=5)
        assert not worker.is_alive()
        qapp.processEvents()

    monkeypatch.setattr(SecurityCenterCard, "_deleted_dir_stats", staticmethod(scan))
    yield finish
    released.set()


def test_card_released_while_snapshot_scan_and_editor_resize_are_pending(isolated_cfg, finish_snapshot_scan):
    card = _make_card()
    card._add_path_entry("whitelist", "sample")
    ref = weakref.ref(card)
    card.close()
    del card
    # 不依赖后续循环 GC，尤其不能等到下一次 PyQt 原生扩展导入时才析构。
    assert ref() is None
    finish_snapshot_scan()


def test_parent_teardown_cancels_editor_resize_and_discards_late_snapshot(isolated_cfg, finish_snapshot_scan):
    from PyQt5 import sip
    from PyQt5.QtWidgets import QWidget

    from plugins.qt_frontend.widgets.cards.settings.security_center_card import SecurityCenterCard

    parent = QWidget()
    card = SecurityCenterCard(parent)
    card._add_path_entry("delete_exempt", "sample")
    sip.delete(parent)
    finish_snapshot_scan()
    assert sip.isdeleted(card) and card._snapshot_cache is None


def test_queued_snapshot_keeps_full_byte_count(isolated_cfg, finish_snapshot_scan, qtbot):
    card = _make_card()
    qtbot.addWidget(card)
    finish_snapshot_scan()
    assert card._snapshot_cache == (1, 3 * 1024**3)
    assert "3072.0 MB" in card.snapshot_label.text()


def test_card_instantiates_and_binds_config(isolated_cfg):
    """总开关反映配置；切开关写回配置"""
    from plugins.qt_frontend.widgets.cards.settings.security_center_card import SecurityCenterCard

    card = SecurityCenterCard()
    # 总开关反映配置（fixture 显式开启）
    assert card.sandbox_switch.isChecked() is True
    # 切开关写回配置
    card.sandbox_switch.setChecked(False)
    assert isolated_cfg.get("sandbox_enabled") is False
    # 删除保护与系统豁免同理
    card.delete_switch.setChecked(False)
    assert isolated_cfg.get("delete_protection") is False
    card.sys_switch.setChecked(True)
    assert isolated_cfg.get("sys_tools_bypass") is True


def test_path_list_editor_roundtrip(isolated_cfg):
    """名单增删回调写回配置（card 级接口按 key 路由）"""
    from plugins.qt_frontend.widgets.cards.settings.security_center_card import SecurityCenterCard

    card = SecurityCenterCard()
    card._add_path_entry("whitelist", "D:/other_proj")
    assert "D:/other_proj" in isolated_cfg.get("path.whitelist")
    card._remove_path_entry("whitelist", 0)
    assert isolated_cfg.get("path.whitelist") == []


def test_list_editor_delete_button_removes_its_own_row(isolated_cfg):
    from PyQt5.QtWidgets import QPushButton

    card = _make_card()
    card._add_path_entry("whitelist", "first")
    card._add_path_entry("whitelist", "second")
    row = card._path_white._rows_layout.itemAt(1)
    assert row is not None
    wrapper = row.widget()
    assert wrapper is not None
    button = wrapper.findChild(QPushButton, "sciDelete")
    assert button is not None
    button.click()
    assert isolated_cfg.get("path.whitelist") == ["first"]


def test_command_and_network_lists_route_to_config(isolated_cfg):
    """命令/网络名单编辑路由到正确的配置键"""
    from plugins.qt_frontend.widgets.cards.settings.security_center_card import SecurityCenterCard

    card = SecurityCenterCard()
    card._add_path_entry("allow_prefixes", "git")
    card._add_path_entry("confirm_prefixes", "git push")
    card._add_path_entry("blacklist_domains", "evil.com")
    assert isolated_cfg.get("command.allow_prefixes") == ["git"]
    assert isolated_cfg.get("command.confirm_prefixes") == ["git push"]
    assert isolated_cfg.get("network.blacklist_domains") == ["evil.com"]


def test_duplicate_add_is_idempotent(isolated_cfg):
    """重复添加同一名单条目不产生重复项"""
    from plugins.qt_frontend.widgets.cards.settings.security_center_card import SecurityCenterCard

    card = SecurityCenterCard()
    card._add_path_entry("blacklist", "D:/secrets")
    card._add_path_entry("blacklist", "D:/secrets")
    assert isolated_cfg.get("path.blacklist") == ["D:/secrets"]


# ══════════════ EU-G12 网络外传检测开关 ══════════════


def test_network_enabled_toggle(isolated_cfg):
    """切网络开关 → 配置写回 network.enabled"""
    card = _make_card()
    assert card.net_switch.isChecked() is True  # 默认 True
    card.net_switch.setChecked(False)
    assert isolated_cfg.get("network.enabled") is False
    card.net_switch.setChecked(True)
    assert isolated_cfg.get("network.enabled") is True


def test_network_switch_reflects_config(isolated_cfg):
    """开关初值反映配置（非硬编码）"""
    isolated_cfg.set("network.enabled", False)
    card = _make_card()
    assert card.net_switch.isChecked() is False


# ══════════════ EU-G9 job_limits 三项 ══════════════


def test_job_limits_spin_reflects_config(isolated_cfg):
    """三个 SpinBox 初值反映配置"""
    card = _make_card()
    assert card.job_spins["memory_mb"].value() == 2048
    assert card.job_spins["active_process"].value() == 64
    assert card.job_spins["cpu_time_ms"].value() == 0


def test_job_limits_spin_writes_config(isolated_cfg):
    """改 SpinBox → 写回 job_limits 三键（且不丢其它键）"""
    card = _make_card()
    card.job_spins["memory_mb"].setValue(4096)
    card.job_spins["active_process"].setValue(128)
    card.job_spins["cpu_time_ms"].setValue(30000)

    limits = isolated_cfg.get("job_limits")
    assert limits["memory_mb"] == 4096
    assert limits["active_process"] == 128
    assert limits["cpu_time_ms"] == 30000


def test_job_limits_ranges(isolated_cfg):
    """范围与步进符合规格（防溢出 SIZE_T）"""
    card = _make_card()
    assert card.job_spins["memory_mb"].minimum() == 0
    assert card.job_spins["memory_mb"].maximum() == 65536
    assert card.job_spins["active_process"].maximum() == 1024
    assert card.job_spins["cpu_time_ms"].maximum() == 3600000


def test_job_limits_change_persists_without_restart(isolated_cfg):
    """改动即时落盘：create_quota_job 下次读取即可见（无需重启）"""
    card = _make_card()
    card.job_spins["memory_mb"].setValue(512)
    from plugins.tool_backend.toolkit.sandbox import SandboxConfig

    assert SandboxConfig.get_instance().get("job_limits.memory_mb") == 512


# ══════════════ EU-G10 备份上限 + 立即清理 ══════════════


def test_backup_limit_spin_writes_config(isolated_cfg):
    card = _make_card()
    card.backup_limit_spin.setValue(5000)
    assert isolated_cfg.get("backup_limit_mb") == 5000


def test_backup_limit_spin_reflects_config(isolated_cfg):
    isolated_cfg.set("backup_limit_mb", 1234)
    card = _make_card()
    assert card.backup_limit_spin.value() == 1234


def test_clean_btn_disabled_when_limit_zero(isolated_cfg):
    """0 = 不限 → 清理按钮禁用 + tooltip 说明（UI 层消歧）"""
    card = _make_card()
    card.backup_limit_spin.setValue(0)
    assert card.clean_btn.isEnabled() is False
    assert "不限" in card.clean_btn.toolTip()

    card.backup_limit_spin.setValue(500)
    assert card.clean_btn.isEnabled() is True
    assert card.clean_btn.toolTip() == ""


def test_clean_btn_noop_when_limit_zero(isolated_cfg, data_dir, monkeypatch):
    """limit=0 时点击不触发清理（双保险，防止绕过禁用态调用）"""
    calls = []
    import plugins.foundation.utils.file_operation_recorder as rec_mod

    monkeypatch.setattr(rec_mod, "cleanup_backups_partitioned", lambda *a, **k: calls.append((a, k)) or {})
    card = _make_card()
    card.backup_limit_spin.setValue(0)
    card._on_clean_backups()
    assert calls == [], "0 = 不限时不得执行清理"


def test_clean_btn_calls_cleanup_partitioned(isolated_cfg, data_dir, monkeypatch, qtbot):
    """点清理 → 调 cleanup_backups_partitioned 且路径指向 backups 根、limit 传当前值"""
    calls = []
    import plugins.foundation.utils.file_operation_recorder as rec_mod

    def _fake(backups_dir, limit_mb):
        calls.append((backups_dir, limit_mb))
        return {"file_backups_removed": [], "snapshots_removed": [], "snapshot_limit_mb": 0}

    monkeypatch.setattr(rec_mod, "cleanup_backups_partitioned", _fake)
    card = _make_card()
    card.backup_limit_spin.setValue(777)
    card._on_clean_backups()
    assert not card.clean_btn.isEnabled()
    card._on_clean_backups()
    qtbot.waitUntil(lambda: card._backup_cleanup is None)
    assert card.clean_btn.isEnabled()
    assert len(calls) == 1
    path, limit = calls[0]
    assert str(path).endswith("backups")
    assert limit == 777


def test_backup_hint_text_reflects_limit(isolated_cfg):
    card = _make_card()
    card.backup_limit_spin.setValue(0)
    assert "未设上限" in card.backup_hint.text()
    card.backup_limit_spin.setValue(3000)
    assert "3000 MB" in card.backup_hint.text()


# ══════════════ EU-G11 删除快照 ══════════════


def test_deleted_snapshot_stats_empty(isolated_cfg, data_dir):
    """目录不存在 → (0, 0)"""
    from plugins.qt_frontend.widgets.cards.settings.security_center_card import SecurityCenterCard

    assert SecurityCenterCard._deleted_dir_stats() == (0, 0)


def test_deleted_snapshot_stats_counts(isolated_cfg, data_dir):
    """造 tmp 目录 + 文件 → (N, bytes)"""
    from plugins.qt_frontend.widgets.cards.settings.security_center_card import SecurityCenterCard

    d = data_dir / "backups" / "deletes"
    d.mkdir(parents=True)
    (d / "20260921_120000_a.txt").write_bytes(b"x" * 100)
    (d / "20260921_120001_b.txt").write_bytes(b"y" * 250)
    count, size = SecurityCenterCard._deleted_dir_stats()
    assert count == 2
    assert size == 350


def test_deleted_snapshot_stats_recurses(isolated_cfg, data_dir):
    """目录型快照（copytree 产物）应递归统计"""
    from plugins.qt_frontend.widgets.cards.settings.security_center_card import SecurityCenterCard

    sub = data_dir / "backups" / "deletes" / "20260921_120000_dir" / "inner"
    sub.mkdir(parents=True)
    (sub / "f.txt").write_bytes(b"z" * 10)
    count, size = SecurityCenterCard._deleted_dir_stats()
    assert count == 1
    assert size == 10


def test_snapshot_label_shows_stats(isolated_cfg, data_dir):
    d = data_dir / "backups" / "deletes"
    d.mkdir(parents=True)
    (d / "a.txt").write_bytes(b"x" * 1024)
    card = _make_card()
    # 统计已改后台线程（2026-10-25 卡死事故），测试直接同步回填避免 race
    card._on_snapshot_stats_ready(*card._deleted_dir_stats())
    text = card.snapshot_label.text()
    assert "1 项" in text
    assert "MB" in text
    assert "恢复" in text, "应提示快照的恢复价值"


def test_snapshot_clear_btn_disabled_when_empty(isolated_cfg, data_dir):
    card = _make_card()
    card._on_snapshot_stats_ready(*card._deleted_dir_stats())
    assert card.snapshot_clear_btn.isEnabled() is False
    assert "没有删除备份" in card.snapshot_clear_btn.toolTip()


def _answer_snapshot_dialog(card, monkeypatch, label):
    """真实遮罩的取消和确认都会关闭窗口，不能用 0/1 假定它的返回值。"""
    from PyQt5.QtCore import QTimer
    from PyQt5.QtWidgets import QPushButton

    from plugins.qt_frontend.widgets import common_dialogs

    clicks = []

    class Dialog(common_dialogs.ConfirmDialog):
        def exec_(self):
            button = next(b for b in self.findChildren(QPushButton) if b.text() == label)
            button.clicked.connect(lambda: clicks.append(label))
            QTimer.singleShot(0, button.click)
            return super().exec_()

    monkeypatch.setattr(common_dialogs, "ConfirmDialog", Dialog)
    card._on_clear_snapshots()
    assert clicks == [label]


def test_snapshot_clear_requires_confirmation(isolated_cfg, data_dir, monkeypatch):
    """清空必须走二次确认：用户取消 → 文件保留"""
    d = data_dir / "backups" / "deletes"
    d.mkdir(parents=True)
    target = d / "keep.txt"
    target.write_bytes(b"important")

    card = _make_card()
    card._on_snapshot_stats_ready(*card._deleted_dir_stats())
    assert card.snapshot_clear_btn.isEnabled() is True

    _answer_snapshot_dialog(card, monkeypatch, "取消")
    assert target.exists(), "用户取消后快照必须保留"


def test_snapshot_clear_removes_when_confirmed(isolated_cfg, data_dir, monkeypatch):
    """确认后清空"""
    d = data_dir / "backups" / "deletes"
    d.mkdir(parents=True)
    (d / "gone.txt").write_bytes(b"x")

    card = _make_card()
    card._on_snapshot_stats_ready(*card._deleted_dir_stats())
    _answer_snapshot_dialog(card, monkeypatch, "确认")
    assert not d.exists() or not any(d.rglob("*")), "确认后应清空"
    assert card.snapshot_clear_btn.isEnabled() is False


def test_snapshot_clear_noop_when_empty(isolated_cfg, data_dir, monkeypatch):
    """无快照时不弹确认框（避免空操作打扰）"""
    shown = []
    import plugins.qt_frontend.widgets.common_dialogs as cd

    class _FakeDialog:
        def __init__(self, **kwargs):
            shown.append(True)

        def exec_(self):
            return 1

    monkeypatch.setattr(cd, "ConfirmDialog", _FakeDialog)
    card = _make_card()
    card._on_clear_snapshots()
    assert shown == []


# ══════════════ 读路径文案澄清（追加裁定）══════════════


def _security_card_source() -> str:
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent.parent
    return (root / "plugins" / "qt_frontend" / "widgets" / "cards" / "settings" / "security_center_card.py").read_text(encoding="utf-8")


def test_whitelist_copy_clarifies_write_only(isolated_cfg):
    """白名单文案必须点明"仅写入"，消除读场景的虚假安全感

    源码级断言：qfluentwidgets 的 ExpandGroupSettingCard 标题属性名随版本变化，
    直接查构造文案字符串更稳，且直指真源。
    """
    src = _security_card_source()
    assert "写入白名单" in src, "白名单标题未改为「写入白名单」"
    assert "仅约束写入" in src, "白名单文案未点明读操作不受限"


def test_blacklist_copy_mentions_both_modes(isolated_cfg):
    """黑名单文案必须点明"读写均拦截"（消除"只拦读"或"只拦写"的误解）"""
    src = _security_card_source()
    assert "读写均拦截" in src, "黑名单文案未体现读写都拦"


def test_note_explains_read_path_semantics(isolated_cfg):
    """说明区必须总述读路径语义（读除黑名单外不受约束）"""
    src = _security_card_source()
    assert "读操作除黑名单外不受路径约束" in src
    assert "白名单与 workdir 边界仅约束写入" in src


# ══════════════ 文案批次（H1/H2/C2/N1/N3~N7 + MCP + 跨平台）══════════════


def test_h1_allow_prefix_placeholder_accurate(isolated_cfg):
    """H1：放行前缀 placeholder 必须说明"破坏性子命令仍会确认"

    旧文案「如 git、npm run」引导用户以为填 git 就全放行，
    而实测 `git rm -rf .` 会连带走白名单（G24 已修，文案需同步为准确表述）。
    """
    src = _security_card_source()
    assert "如 git status、npm run build" in src
    assert "破坏性操作仍会确认" in src
    assert "如 git、npm run" not in src, "旧的高危 placeholder 应已替换"


def test_h2_env_placeholder_warns_exact_match(isolated_cfg):
    """H2：文件黑名单 placeholder 必须提示 `.env` 不拦 `.env.local`"""
    src = _security_card_source()
    assert ".env 不拦 .env.local" in src


def test_n1_note_mentions_default_off(isolated_cfg):
    """N1：说明区必须提示默认关闭（避免用户以为装了就有防护）"""
    src = _security_card_source()
    assert "默认关闭，需手动开启后才会拦截" in src


def test_n3_relative_path_semantics_documented(isolated_cfg):
    """N3：白名单与删除豁免都需说明相对路径按 workdir 解析

    注意：G5/G26 已统一两侧语义，故文案写"按工作目录解析"而非"不支持"。
    """
    src = _security_card_source()
    assert src.count("相对路径按工作目录解析") >= 2, "白名单与删除豁免都应注明"


def test_n4_delete_exempt_mentions_no_snapshot(isolated_cfg):
    """N4：删除豁免需说明"也不进垃圾箱" """
    src = _security_card_source()
    assert "不再弹审批，也不进垃圾箱" in src


def test_n5_job_quota_scope_documented(isolated_cfg):
    """N5：进程配额需说明作用范围与内存口径

    2026-10-25 加强：除了「仅约束 bash/后台命令」，还须说明
    ① 不受沙箱总开关影响（实测确认它始终生效）
    ② 内存上限按单进程计，不是进程树总和（用户最容易误解的一点）
    """
    src = _security_card_source()
    assert "仅约束 bash、后台命令与持久 shell" in src
    assert "不受沙箱开关影响，始终生效" in src
    assert "内存上限按单个进程计，不是进程树总和" in src


def test_n6_snapshot_quota_rule_documented(isolated_cfg):
    """N6：快照需说明独立配额规则（避免用户以为清理备份会连带清快照）"""
    src = _security_card_source()
    assert "独立配额 = 备份上限的 1/4" in src
    assert "不受「清理备份文件」影响" in src


def test_n7_backup_cleanup_timing_documented(isolated_cfg):
    """N7：备份上限需说明清理时机

    2026-10-25 修正：旧文案「改动上限后需重启才生效」容易读成「上限值需要重启」，
    实际是「清理动作」只在启动期与手动触发，上限值本身即时落盘。
    """
    src = _security_card_source()
    assert "下次启动或点「清理备份文件」时按从旧到新清理" in src
    assert "改动上限不影响已产生的备份" in src


def test_note_mentions_mcp_and_upload_scope(isolated_cfg):
    """说明区需提示 MCP 工具与 upload_file/webfetch 不在本页约束内"""
    src = _security_card_source()
    assert "MCP 工具（mcp__*）" in src
    assert "upload_file" in src and "webfetch" in src


def test_c2_backup_card_has_no_stale_number(isolated_cfg):
    """C2：备份卡文案不得含构造期数值快照（避免同屏两处数字不一致）"""
    src = _security_card_source()
    assert '"原文件备份位置（backups/edits）",' in src, "应改为不含数值的静态描述"
    assert "FileRecorder），上限 {" not in src, "构造期 f-string 数值快照应已移除"


def test_c2_backup_card_no_duplicate_title(isolated_cfg):
    """C2+：备份组内不得重复组头标题

    旧实现组头叫「编辑类备份」、组内第一行也叫「编辑类备份」，同屏两遍纯噪声。
    """
    card = _make_card()
    group_title = card._backup_group.card.titleLabel.text()
    row_title = card.backup_dir_card.titleLabel.text()
    assert row_title != group_title, f"组头与行标题重复：{group_title}"


def test_cross_platform_open_dir_branches(isolated_cfg):
    """跨平台：打开目录必须覆盖 win32 / darwin / 其他三分支"""
    src = _security_card_source()
    assert 'sys.platform == "win32"' in src
    assert 'sys.platform == "darwin"' in src
    assert '"xdg-open"' in src, "linux 分支缺失会导致点击静默无反应"


def test_open_backup_dir_reuses_cross_platform_helper(isolated_cfg):
    """_open_backup_dir 应复用跨平台实现（避免两套 explorer 调用漂移）"""
    src = _security_card_source()
    # 只应有一处 explorer 调用（在 _open_path_in_explorer 内）
    assert src.count('["explorer"') == 1, "explorer 调用应集中在一处"


# ══════════════ 审核处理组 ══════════════


def test_approval_group_defaults(isolated_cfg):
    """默认人工审批持续等待，设置正数超时后默认拒绝，模型跟随主模型。"""
    from plugins.tool_backend.toolkit.sandbox import read_approval_policy

    card = _make_card()
    assert card.approval_mode_combo.currentData() == "manual"
    assert card.approval_timeout_spin.value() == read_approval_policy(isolated_cfg)["timeout_sec"] == 0
    assert card.approval_timeout_action_combo.currentData() == "deny"
    assert card.approval_model_combo.currentData() == ""


def test_approval_group_writes_config(isolated_cfg):
    card = _make_card()
    idx = card.approval_mode_combo.findData("ai")
    card.approval_mode_combo.setCurrentIndex(idx)
    card.approval_timeout_spin.setValue(60)
    idx = card.approval_timeout_action_combo.findData("allow")
    card.approval_timeout_action_combo.setCurrentIndex(idx)
    node = isolated_cfg.get("approval")
    assert node["mode"] == "ai"
    assert node["timeout_sec"] == 60
    assert node["timeout_action"] == "allow"


def test_approval_group_reflects_config(isolated_cfg):
    isolated_cfg.set("approval", {"mode": "ai", "timeout_sec": 30, "timeout_action": "ai", "ai_model": ""})
    card = _make_card()
    assert card.approval_mode_combo.currentData() == "ai"
    assert card.approval_timeout_spin.value() == 30
    assert card.approval_timeout_action_combo.currentData() == "ai"


def test_approval_ai_mode_disables_timeout_rows(isolated_cfg):
    """AI审批模式：超时时间/超时处理禁用（无人工等待语义）"""
    card = _make_card()
    assert card.approval_timeout_spin.isEnabled() is True
    idx = card.approval_mode_combo.findData("ai")
    card.approval_mode_combo.setCurrentIndex(idx)
    assert card.approval_timeout_spin.isEnabled() is False
    assert card.approval_timeout_action_combo.isEnabled() is False


def test_approval_summary_content_updates(isolated_cfg):
    """折叠卡摘要行随配置变化"""
    card = _make_card()
    assert "人工审批" in card._approval_card.card.contentLabel.text()
    idx = card.approval_mode_combo.findData("ai")
    card.approval_mode_combo.setCurrentIndex(idx)
    assert "AI审批" in card._approval_card.card.contentLabel.text()


# ══════════════ 垃圾桶开关 + 外提结构 ══════════════


def test_trash_switch_roundtrip(isolated_cfg):
    """垃圾桶开关读写回环（delete.trash_enabled，默认关）"""
    card = _make_card()
    assert card.trash_switch.isChecked() is False
    card.trash_switch.setChecked(True)
    assert isolated_cfg.get("delete.trash_enabled") is True
    card.trash_switch.setChecked(False)
    assert isolated_cfg.get("delete.trash_enabled") is False


def test_settings_navigation_keeps_related_controls_together(isolated_cfg):
    card = _make_card()
    card.navigation.setCurrentItem("approval")
    assert not card._sections["approval"].isHidden()
    assert card._sections["execution"].isHidden()
    assert card.sys_switch in card._command_group.widgets
    assert card.net_switch in card._net_group.widgets
    assert card._sections["approval"].isAncestorOf(card._approval_card)
    assert card._sections["recovery"].isAncestorOf(card.trash_switch)


def test_backup_group_separate_from_delete(isolated_cfg):
    """自动备份独立成组：备份卡在备份组，不在删除组"""
    card = _make_card()
    assert getattr(card, "_backup_group", None) is not None
    assert card.backup_dir_card in card._backup_group.widgets
    assert card.backup_dir_card not in card._data_group.widgets
    assert card.backup_limit_spin.parent() is not None


def test_data_group_height_tracks_exempt_items(isolated_cfg, qtbot):
    """折叠组内添加条目后高度必须增长（回归：sizeHint 滞后致内容截断）"""
    from PyQt5.QtTest import QTest

    card = _make_card()
    group = card._data_group
    group.setExpand(True)
    # 实际高度由动画逐帧更新，等到展开结束再量基准。
    qtbot.waitUntil(lambda: group.height() == group.card.height() + group.viewLayout.sizeHint().height())
    s0 = group.height() - group.card.height()
    assert s0 > 0
    card._add_path_entry("delete_exempt", "h1")
    card._add_path_entry("delete_exempt", "h2")
    QTest.qWait(120)
    s1 = group.height() - group.card.height()
    assert s1 >= s0 + 60, f"加 2 条后高度未增长: {s0} -> {s1}"
    card._remove_path_entry("delete_exempt", 0)
    QTest.qWait(120)
    s2 = group.height() - group.card.height()
    assert s2 < s1, f"删除条目后高度未回落: {s1} -> {s2}"


# ══════════════ 分组收纳结构 ══════════════


def test_page_grouped_layout(isolated_cfg):
    """首屏结构：状态条 + 开关 + 审核处理 + 六个按作用域划分的分组卡"""
    card = _make_card()
    for attr in (
        "_files_group",
        "_command_group",
        "_delete_group",
        "_net_group",
        "_quota_group",
        "_backup_group",
    ):
        assert getattr(card, attr, None) is not None, f"{attr} 缺失"
    # 名单编辑区均已挂入分组卡（父容器不再是页面本体）
    for editor in (card._path_white, card._path_black, card._cmd_allow, card._cmd_confirm, card._net_domains):
        assert editor.parent() is not None
        assert editor.parent() is not card


def test_domain_blacklist_and_quota_are_separate_groups(isolated_cfg):
    """域名黑名单与进程配额必须分属不同分组

    旧实现把两者拼在「域名黑名单与进程配额」一组，一个管网络一个管资源，
    毫无关系却同组，是用户反馈"眼花缭乱"的主要来源。
    """
    card = _make_card()
    assert not card._quota_group.isAncestorOf(card._net_domains)
    assert any(w is card._net_domains for w in card._net_group.widgets)
    assert card.job_spins["memory_mb"].parent() is not None
    assert not card._net_group.isAncestorOf(card.job_spins["memory_mb"])


def test_path_rules_and_command_rules_separate(isolated_cfg):
    """路径规则与命令规则分属两组（两种匹配语义，不能同组）"""
    card = _make_card()
    assert card._path_white not in card._command_group.widgets
    assert card._cmd_allow not in card._files_group.widgets
    assert any(w is card._path_white for w in card._files_group.widgets)
    assert any(w is card._cmd_allow for w in card._command_group.widgets)


# ══════════════ 生效状态条 ══════════════


def test_checks_gate_rules_independently_of_execution_settings(isolated_cfg):
    card = _make_card()
    card.sandbox_switch.setChecked(False)
    assert not card._files_group.isEnabled()
    assert not card.delete_switch.isEnabled()
    assert card._approval_card.isEnabled()
    card.sandbox_switch.setChecked(True)
    assert card._files_group.isEnabled()
    card.net_switch.setChecked(False)
    assert not card._net_domains.isEnabled()
    if sys.platform == "win32":
        assert not hasattr(card, "mode_buttons")
        assert card.trash_switch.isEnabled()
        return
    card.mode_buttons["read-only"].click()
    assert not card.trash_switch.isEnabled()
    assert isolated_cfg.get("os_sandbox.level") == "read-only"
    assert isolated_cfg.get("os_sandbox.enabled") is True
    card.mode_buttons["off"].click()
    assert isolated_cfg.get("os_sandbox.enabled") is False
    assert card.trash_switch.isEnabled()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows 文件工具权限")
def test_windows_execution_controls_persist_without_os_sandbox(isolated_cfg):
    from plugins.tool_backend.toolkit.sandbox import SandboxConfig

    card = _make_card()
    combo = card.file_access_combo
    assert card._sections["execution"].isAncestorOf(combo)
    assert combo.currentData() == "off"
    card.sandbox_switch.setChecked(False)
    combo.setCurrentIndex(combo.findData("write"))
    assert SandboxConfig(isolated_cfg._path).get("windows_file_access") == "write"
    assert not isolated_cfg.get("os_sandbox.enabled")
    assert card._quota_group.isEnabled()


def test_web_and_native_approval_policy_round_trip(isolated_cfg):
    from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import LLMSettingsCard
    from plugins.tool_backend.toolkit.sandbox import read_approval_policy

    card = LLMSettingsCard.__new__(LLMSettingsCard)
    isolated_cfg.set("approval", {"ai_model": "local|model:7b", "timeout_sec": 0})
    values = card._security_values()
    assert values["approval_timeout"] == 0
    assert values["approval_model"] == "local:model:7b"
    writers = card._security_writers()
    writers["approval_model"]("local:next")
    writers["approval_timeout"]("90")
    assert read_approval_policy(isolated_cfg)["ai_model"] == "local:next"
    assert read_approval_policy(isolated_cfg)["timeout_sec"] == 90
    writers["approval_timeout"]("0")
    assert card._security_values()["approval_timeout"] == 0
    writers["os_level"]("read-only")
    assert isolated_cfg.get("os_sandbox.enabled")
    assert isolated_cfg.get("os_sandbox.level") == "read-only"
    writers["os_level"]("off")
    assert not isolated_cfg.get("os_sandbox.enabled")
