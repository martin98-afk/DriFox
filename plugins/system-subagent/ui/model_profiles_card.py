# -*- coding: utf-8 -*-
"""子代理模型档案设置卡（插件详情页内的普通配置区块）。

配置读写只经过 ``plugin.config.read/write`` 能力，插件不直接接触宿主配置文件。

形态与 ``system-message-output`` 的 ``OutputSettingsCard`` 一致：普通 QWidget，
不带卡片边框/标题栏/关闭按钮，直接铺在插件详情页的配置面里。行布局沿用
``PluginConfigForm`` 的口径（左列字段名 + 说明，右列控件）。
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional

from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtWidgets import QHBoxLayout, QLabel, QLineEdit, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    ComboBox,
    StrongBodyLabel,
    SwitchButton,
    TransparentPushButton,
    TransparentToolButton,
)

from app.plugins.contracts.subagent import MODEL_TIERS, normalize_model_profiles
from app.plugins.sdk import bind_theme_qss, caps_for, font_size_css, get_icon, replay_theme_qss

_PLUGIN_NAME = "system-subagent"
# 与 app.plugins.contracts.subagent._PROFILE_ID_RE 同口径：小写字母开头，最长 48
_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{0,47}$")
_FOLLOW_UNIFIED = "跟随统一模型"
_MODEL_MIN_W = 210


def _hint_style(widget: QWidget) -> None:
    """说明文字：主题次要色 + 小一号（与 PluginConfigForm 的 configHint 同口径）"""
    bind_theme_qss(
        widget,
        lambda colors: f"color: {colors.TEXT_SECONDARY}; background: transparent; {font_size_css(12)}",
    )


class _NoWheelComboBox(ComboBox):
    """禁用滚轮切换（列表在滚动区里，滚轮应滚页面而不是改模型）"""

    def wheelEvent(self, event):  # noqa: N802 - Qt 命名
        event.ignore()


def _field_row(label_text: str, hint_text: str, control: QWidget, parent: QWidget) -> QHBoxLayout:
    """一行配置：左列字段名 + 说明，右列控件（比例与 PluginConfigForm 一致 3:2）"""
    row = QHBoxLayout()
    row.setContentsMargins(0, 7, 0, 7)
    row.setSpacing(16)
    text = QVBoxLayout()
    text.setSpacing(3)
    row.addLayout(text, 3)
    label = BodyLabel(label_text, parent)
    label.setObjectName("fieldLabel")
    text.addWidget(label)
    if hint_text:
        hint = CaptionLabel(hint_text, parent)
        hint.setWordWrap(True)
        _hint_style(hint)
        text.addWidget(hint)
    row.addWidget(control, 2)
    return row


class _ProfileRow(QWidget):
    """一条模型档案行；``is_new`` 时是待填写的编辑行（ID 可填 + 保存/取消）。

    行内只改名称、场景与模型：ID 是派发工具参数里的字符串，创建后固定，
    否则旧调用会静默失效。
    """

    changed = pyqtSignal(dict)
    removed = pyqtSignal(str)
    saved = pyqtSignal(dict)
    cancelled = pyqtSignal()

    def __init__(
        self,
        profile: Dict[str, str],
        options: tuple,
        is_new: bool = False,
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self._profile = dict(profile)
        self._is_new = is_new
        self.setObjectName("subagentProfileRow")
        self._id_edit: Optional[QLineEdit] = None
        self._build(options)
        bind_theme_qss(self, self._qss)

    # ── UI ──────────────────────────────────────────────

    def _build(self, options: tuple) -> None:
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 7, 0, 7)
        layout.setSpacing(16)

        text = QVBoxLayout()
        text.setSpacing(3)
        layout.addLayout(text, 3)

        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.setSpacing(8)
        if self._is_new:
            self._id_edit = QLineEdit(self._profile.get("id", ""), self)
            self._id_edit.setObjectName("subagentProfileField")
            self._id_edit.setPlaceholderText("档案 ID")
            self._id_edit.setFixedWidth(110)
            self._id_edit.setToolTip("小写字母开头，可含数字、下划线和短横线；创建后不可修改")
            title_row.addWidget(self._id_edit)
        else:
            badge = QLabel(self._profile["id"], self)
            badge.setObjectName("subagentProfileId")
            badge.setToolTip("档案 ID，派发工具参数里使用，创建后不可修改")
            title_row.addWidget(badge)

        self._name = QLineEdit(self._profile.get("label", ""), self)
        self._name.setObjectName("subagentProfileField")
        self._name.setPlaceholderText("显示名称")
        self._name.setToolTip("给人看的名称，可随时修改")
        title_row.addWidget(self._name, 1)
        text.addLayout(title_row)

        self._desc = QLineEdit(self._profile.get("description", ""), self)
        self._desc.setObjectName("subagentProfileField")
        self._desc.setPlaceholderText("适用场景，例如：跨系统设计、高风险决策")
        self._desc.setToolTip("说明这个档案适合什么任务")
        text.addWidget(self._desc)

        right = QHBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(4)
        layout.addLayout(right, 2)

        self._model = _NoWheelComboBox(self)
        # 不固定宽度：固定值会把「服务商:模型名」截成半截，右列拉伸后能看全
        self._model.setMinimumWidth(_MODEL_MIN_W)
        self._model.addItem(_FOLLOW_UNIFIED, userData="")
        for value, text_ in options:
            if value:
                self._model.addItem(text_, userData=value)
        self._model.setCurrentIndex(max(0, self._model.findData(self._profile.get("model", ""))))
        right.addWidget(self._model, 1)

        if self._is_new:
            confirm = TransparentToolButton(get_icon("check"), self)
            confirm.setFixedSize(26, 26)
            confirm.setToolTip("保存")
            confirm.clicked.connect(lambda: self.saved.emit(self._data()))
            cancel = TransparentToolButton(get_icon("关闭"), self)
            cancel.setFixedSize(26, 26)
            cancel.setToolTip("取消")
            cancel.clicked.connect(lambda: self.cancelled.emit())
            right.addWidget(confirm)
            right.addWidget(cancel)
        else:
            # 常驻可见：删除是高频动作，藏进 hover 等于只给鼠标留路径
            remove = TransparentToolButton(get_icon("删除"), self)
            remove.setFixedSize(26, 26)
            remove.setToolTip("删除该档案")
            remove.clicked.connect(lambda: self.removed.emit(self._profile["id"]))
            right.addWidget(remove)
            self._name.editingFinished.connect(self._commit)
            self._desc.editingFinished.connect(self._commit)
            self._model.currentIndexChanged.connect(lambda _index: self._commit())

    def _qss(self, colors) -> str:
        return f"""
        QWidget#subagentProfileRow {{
            background: transparent;
            border: none;
            border-bottom: 1px solid {colors.DIVIDER_COLOR};
        }}
        QLabel#subagentProfileId {{
            background: transparent;
            border: none;
            color: {colors.TEXT_ACCENT};
            {font_size_css(12)}
        }}
        QLineEdit#subagentProfileField {{
            background: transparent;
            border: none;
            border-bottom: 1px solid transparent;
            color: {colors.TEXT_PRIMARY};
            padding: 1px 0;
            {font_size_css(13)}
        }}
        QLineEdit#subagentProfileField:hover {{
            border-bottom: 1px solid {colors.BORDER};
        }}
        QLineEdit#subagentProfileField:focus {{
            border-bottom: 1px solid {colors.BORDER_ACCENT};
        }}
        """

    # ── 数据 ────────────────────────────────────────────

    def _data(self) -> Dict[str, str]:
        raw_id = self._id_edit.text() if self._id_edit is not None else self._profile["id"]
        profile_id = raw_id.strip().lower()
        return {
            "id": profile_id,
            "label": self._name.text().strip() or profile_id,
            "description": self._desc.text().strip(),
            "model": str(self._model.currentData() or ""),
        }

    def _commit(self) -> None:
        if self._is_new:
            return
        data = self._data()
        if data == self._profile:
            return
        self._profile = data
        self.changed.emit(data)


class ModelProfilesCard(QWidget):
    """统一模型、分级开关与可增删模型档案（插件详情页配置面）。"""

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._read = caps_for("plugin.config.read", plugin=_PLUGIN_NAME, surface="ui")
        self._write = caps_for("plugin.config.write", plugin=_PLUGIN_NAME, surface="ui")
        self._profiles: List[Dict[str, str]] = []
        self._options = self._load_model_options()
        self._editor: Optional[_ProfileRow] = None
        self._build()
        self._load()

    # ── UI ──────────────────────────────────────────────

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        title = StrongBodyLabel("模型档案", self)
        layout.addWidget(title)

        self._unified = _NoWheelComboBox(self)
        self._unified.setMinimumWidth(_MODEL_MIN_W)
        for value, label_text in self._options:
            self._unified.addItem(label_text, userData=value)
        self._unified.currentIndexChanged.connect(lambda _index: self._save_general())
        layout.addLayout(
            _field_row(
                "统一模型",
                "分级关闭或档案未指定模型时使用；留空跟随当前会话模型",
                self._unified,
                self,
            )
        )

        self._enabled = SwitchButton(self)
        self._enabled.setOnText("")
        self._enabled.setOffText("")
        self._enabled.checkedChanged.connect(lambda _value: self._save_general())
        switch_box = QWidget(self)
        switch_layout = QHBoxLayout(switch_box)
        switch_layout.setContentsMargins(0, 0, 0, 0)
        switch_layout.addWidget(self._enabled, 0, Qt.AlignLeft)
        switch_layout.addStretch(1)
        layout.addLayout(
            _field_row(
                "按任务难度分级",
                "关闭后全部子代理使用统一模型；开启后按档案选模型",
                switch_box,
                self,
            )
        )

        self._rows_host = QWidget(self)
        self._rows_layout = QVBoxLayout(self._rows_host)
        self._rows_layout.setContentsMargins(0, 0, 0, 0)
        self._rows_layout.setSpacing(0)
        layout.addWidget(self._rows_host)

        self._empty = CaptionLabel("暂无模型档案", self)
        _hint_style(self._empty)
        self._empty.setVisible(False)
        layout.addWidget(self._empty)

        self._error = CaptionLabel("", self)
        self._error.setWordWrap(True)
        bind_theme_qss(self._error, lambda colors: f"color: {colors.ERROR}; background: transparent;")
        self._error.setVisible(False)
        layout.addWidget(self._error)

        self._add_button = TransparentPushButton(get_icon("新建"), "新建档案", self)
        self._add_button.setToolTip("新增一条模型档案")
        self._add_button.clicked.connect(self._start_add)
        add_row = QHBoxLayout()
        add_row.setContentsMargins(0, 8, 0, 0)
        add_row.addWidget(self._add_button, 0, Qt.AlignLeft)
        add_row.addStretch(1)
        layout.addLayout(add_row)

    # ── 配置读写 ────────────────────────────────────────

    def _load_model_options(self) -> tuple:
        options = [("", "跟随当前会话模型")]
        seen = {""}
        try:
            list_providers = caps_for("provider.list", plugin=_PLUGIN_NAME, surface="ui")
            enumerate_models = caps_for("model.enumerate", plugin=_PLUGIN_NAME, surface="ui")
            if not callable(list_providers) or not callable(enumerate_models):
                return tuple(options)
            for provider in list_providers() or []:
                provider_id = str(provider.get("id") or "").strip()
                display = str(provider.get("display_name") or provider_id).strip()
                if not provider_id or not display:
                    continue
                for model in enumerate_models(provider_id) or []:
                    name = str(model.get("name") or "").strip()
                    value = f"{display}:{name}" if name else ""
                    if value and value not in seen:
                        seen.add(value)
                        options.append((value, value))
        except Exception:
            return tuple(options)
        return tuple(options)

    def _read_value(self, key: str, default: Any = "") -> Any:
        if not callable(self._read):
            return default
        try:
            return self._read(key, default)
        except Exception:
            return default

    def _load(self) -> None:
        legacy = {tier: self._read_value(f"model_{tier}", "") for tier in MODEL_TIERS}
        self._profiles = normalize_model_profiles(self._read_value("model_profiles", ""), legacy)
        self._enabled.blockSignals(True)
        self._enabled.setChecked(bool(self._read_value("tiered_models", False)))
        self._enabled.blockSignals(False)
        self._unified.blockSignals(True)
        unified = str(self._read_value("subagent_model", "") or "")
        self._unified.setCurrentIndex(max(0, self._unified.findData(unified)))
        self._unified.blockSignals(False)
        self._render()

    def _save_general(self) -> None:
        if not callable(self._write):
            return
        self._write("tiered_models", bool(self._enabled.isChecked()))
        self._write("subagent_model", str(self._unified.currentData() or ""))

    def _save_profiles(self) -> None:
        """落盘档案列表；只写不重绘（行内编辑重绘会丢焦点）。"""
        if not callable(self._write):
            return
        unique: List[Dict[str, str]] = []
        seen = set()
        for profile in self._profiles:
            profile_id = str(profile.get("id") or "").strip().lower()
            if not profile_id or profile_id in seen:
                continue
            seen.add(profile_id)
            unique.append(
                {
                    "id": profile_id,
                    "label": str(profile.get("label") or profile_id).strip(),
                    "description": str(profile.get("description") or "").strip(),
                    "model": str(profile.get("model") or "").strip(),
                }
            )
        self._profiles = unique
        self._write("model_profiles", json.dumps(unique, ensure_ascii=False))
        for tier in MODEL_TIERS:
            model = next((p["model"] for p in unique if p["id"] == tier), "")
            self._write(f"model_{tier}", model)

    # ── 列表 ────────────────────────────────────────────

    def _render(self) -> None:
        """按当前档案重绘全部行（只在增删后调用）。"""
        while self._rows_layout.count():
            item = self._rows_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        self._editor = None
        for profile in self._profiles:
            row = _ProfileRow(profile, self._options, parent=self._rows_host)
            row.changed.connect(self._on_row_changed)
            row.removed.connect(self._remove_profile)
            self._rows_layout.addWidget(row)
        self._empty.setVisible(not self._profiles)

    def _on_row_changed(self, data: Dict[str, str]) -> None:
        for index, profile in enumerate(self._profiles):
            if profile["id"] == data["id"]:
                self._profiles[index] = data
                break
        self._save_profiles()

    def _start_add(self) -> None:
        if self._editor is not None:
            return
        used = {p["id"] for p in self._profiles}
        index = 1
        while f"custom_{index}" in used:
            index += 1
        self._error.setVisible(False)
        self._editor = _ProfileRow(
            {"id": f"custom_{index}", "label": "", "description": "", "model": ""},
            self._options,
            is_new=True,
            parent=self._rows_host,
        )
        self._editor.saved.connect(self._commit_new)
        self._editor.cancelled.connect(self._cancel_new)
        self._rows_layout.addWidget(self._editor)

    def _commit_new(self, data: Dict[str, str]) -> None:
        profile_id = data["id"]
        if not _ID_RE.fullmatch(profile_id):
            self._show_error("ID 需小写字母开头，只能含小写字母、数字、下划线和短横线")
            return
        if any(p["id"] == profile_id for p in self._profiles):
            self._show_error(f"ID「{profile_id}」已存在")
            return
        self._profiles.append(data)
        self._save_profiles()
        self._render()

    def _cancel_new(self) -> None:
        if self._editor is None:
            return
        self._rows_layout.removeWidget(self._editor)
        self._editor.setParent(None)
        self._editor.deleteLater()
        self._editor = None
        self._error.setVisible(False)

    def _remove_profile(self, profile_id: str) -> None:
        """按 ID 删除（不用 index：重绘后行序会变，闭包捕获的 index 会删错行）。"""
        remaining = [p for p in self._profiles if p["id"] != profile_id]
        if not remaining:
            self._show_error("至少保留一个模型档案，全部删除会回退到内置四档")
            return
        self._profiles = remaining
        self._save_profiles()
        self._render()

    def _show_error(self, message: str) -> None:
        self._error.setText(message)
        self._error.setVisible(True)

    # ── 主题 ────────────────────────────────────────────

    def refresh_style(self) -> None:
        """插件详情页主题刷新入口：重放本子树登记的主题 QSS"""
        replay_theme_qss(self)
