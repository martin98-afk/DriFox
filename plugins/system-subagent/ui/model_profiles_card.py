# -*- coding: utf-8 -*-
"""子代理模型档案设置卡（插件详情页内的普通配置区块）。

配置读写只经过 ``plugin.config.read/write`` 能力，插件不直接接触宿主配置文件。

形态与 ``system-message-output`` 的 ``OutputSettingsCard`` 一致：普通 QWidget，
不带卡片边框/标题栏/关闭按钮，直接铺在插件详情页的配置面里。行布局沿用
``PluginConfigForm`` 的口径（左列字段名 + 说明，右列控件）。
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Dict, List, Optional

from weakref import WeakSet

from PyQt5 import sip
from PyQt5.QtCore import QSignalBlocker, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QColor
from PyQt5.QtWidgets import QHBoxLayout, QLabel, QLineEdit, QScrollArea, QVBoxLayout, QWidget
from drifox_zero.sdk import (
    BodyLabel,
    CaptionLabel,
    PrimaryPushButton,
    StrongBodyLabel,
    SwitchButton,
    TransparentPushButton,
    TransparentToolButton,
)

from drifox_zero.sdk import MODEL_TIERS, normalize_model_profiles
from drifox_zero.sdk import bind_theme_qss, caps_for, font_size_css, get_icon, replay_theme_qss
from drifox_zero.sdk import get_font_family_css

_PLUGIN_NAME = "system-subagent"
# 与 plugins.runtime_bridge.contracts.subagent._PROFILE_ID_RE 同口径：小写字母开头，最长 48
_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{0,47}$")
_FOLLOW_UNIFIED = "跟随统一模型"
_MODEL_MIN_W = 140
# 等级 → 色条色相：只用 13 个内置主题都提供的 token（tag_green 仅 true-black
# 有，用它会退化成与 high 同色）。靠色相而非透明度区分，浅底/深底都能一眼分辨。
_TIER_TAG = {
    "top": "TAG_PURPLE",
    "high": "TAG_ACCENT",
    "medium": "SYNTAX_SUCCESS",
    "basic": "TAG_ORANGE",
}
# 自定义档案的色相：不用固定色池（2 个色装不下第 3 个档案，实测 3 个 ID
# 全撞成同一色），改为在主题 accent 的色相上按黄金角偏移——任意数量都能在
# 色环上均匀铺开，且饱和度/亮度继承主题，亮/暗主题下都协调。
_GOLDEN_ANGLE = 0.381966  # 137.508° / 360°，连续取点区分度最大


def _rgba(color: str, alpha: float) -> str:
    """把主题色（#rrggbb / rgb() / rgba()）转成指定透明度的 rgba() 串。

    QSS 里 hex 无法表达半透明，而主题色两种写法都存在，统一归一化。
    解析失败时原样返回，不让整块样式失效。
    """
    s = str(color or "").strip()
    try:
        if s.startswith("#"):
            h = s[1:]
            if len(h) == 3:
                h = "".join(c * 2 for c in h)
            r, g, b = (int(h[i : i + 2], 16) for i in (0, 2, 4))
        elif s.lower().startswith(("rgba(", "rgb(")):
            parts = [p.strip() for p in s[s.index("(") + 1 : s.rindex(")")].split(",")]
            r, g, b = (int(float(parts[i])) for i in range(3))
        else:
            return s
        return f"rgba({r}, {g}, {b}, {alpha:.2f})"
    except Exception:
        return s


def _tier_color(colors, profile_id: str) -> str:
    """取档案色：内置四档固定色相，自定义档案按 ID 稳定哈希在色环上取色。

    用哈希而非 ``random``：颜色必须与 ID 绑定，重绘/重开设置页都不能变，
    否则用户无法靠颜色识别档案。hashlib 而非内置 hash()——后者跨进程随机化。
    """
    attr = _TIER_TAG.get(profile_id)
    if attr is not None:
        return getattr(colors, attr, "") or colors.TEXT_ACCENT
    digest = hashlib.sha1(profile_id.encode("utf-8")).digest()
    slot = int.from_bytes(digest[:4], "big")
    return _shift_hue(colors.TEXT_ACCENT, slot * _GOLDEN_ANGLE)


def _parse_color(color: str) -> QColor:
    """解析主题色为 QColor，兼容 #rrggbb / rgb() / rgba() 三种写法。

    QColor 构造函数不认 CSS 的 rgb()/rgba()，直接传会得到无效色。
    """
    c = QColor(color)
    if c.isValid():
        return c
    s = str(color or "").strip()
    if s.lower().startswith(("rgba(", "rgb(")):
        try:
            parts = [p.strip() for p in s[s.index("(") + 1 : s.rindex(")")].split(",")]
            return QColor(int(float(parts[0])), int(float(parts[1])), int(float(parts[2])))
        except ValueError, IndexError:
            return QColor()
    return QColor()


def _shift_hue(color: str, turns: float) -> str:
    """把颜色在 HSV 色环上旋转 ``turns`` 圈，并钳制明度保证可读。

    只转色相不够：主题 accent 明度偏高时，转出来的青/绿在浅底上对比度
    只有 1.3，色条几乎看不见。这里把饱和度抬到 0.65、明度压到 0.55，
    白底对比度约 4:1，深底也仍醒目。
    """
    c = _parse_color(color)
    if not c.isValid():
        return color
    hue = (c.hueF() + turns) % 1.0
    return QColor.fromHsvF(hue, 0.65, 0.55).name()


def _hint_style(widget: QWidget) -> None:
    """说明文字：主题次要色 + 小一号（与 PluginConfigForm 的 configHint 同口径）"""
    bind_theme_qss(
        widget,
        lambda colors: f"color: {colors.TEXT_SECONDARY}; background: transparent; {font_size_css(12)}",
    )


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
        tree: list,
        is_new: bool = False,
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self._profile = dict(profile)
        self._is_new = is_new
        self.setObjectName("subagentProfileRow")
        # QWidget 子类不置位则 QSS 的 background/border 完全不绘制——
        # 行分隔线此前就是这样静默失效的，四行档案看不出边界。
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self._id_edit: Optional[QLineEdit] = None
        self._build(tree)
        bind_theme_qss(self, self._qss)

    # ── UI ──────────────────────────────────────────────

    def _build(self, tree: list) -> None:
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 7, 0, 7)
        layout.setSpacing(12)

        # 等级色条：独立控件而非行 border，行间自然留白，四段互不相连
        self._tier_bar = QWidget(self)
        self._tier_bar.setObjectName("subagentTierBar")
        self._tier_bar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._tier_bar.setFixedWidth(3)
        layout.addWidget(self._tier_bar)

        text = QVBoxLayout()
        text.setSpacing(3)
        layout.addLayout(text, 3)

        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.setSpacing(8)
        if self._is_new:
            self._id_edit = QLineEdit(self._profile.get("id", ""), self)
            self._id_edit.setObjectName("subagentProfileIdEdit")
            self._id_edit.setPlaceholderText("档案 ID")
            self._id_edit.setFixedWidth(110)
            self._id_edit.setToolTip("小写字母开头，可含数字、下划线和短横线；创建后不可修改")
            title_row.addWidget(self._id_edit)
        else:
            badge = QLabel(self._profile["id"], self)
            badge.setObjectName("subagentProfileId")
            badge.setMaximumWidth(110)
            badge.setToolTip(f"档案 ID 为 {self._profile['id']}，创建后不可修改")
            title_row.addWidget(badge)

        self._name = QLineEdit(self._profile.get("label", ""), self)
        self._name.setObjectName("subagentProfileName")
        self._name.setPlaceholderText("显示名称")
        self._name.setToolTip("给人看的名称，可随时修改")
        title_row.addWidget(self._name, 1)
        text.addLayout(title_row)

        self._desc = QLineEdit(self._profile.get("description", ""), self)
        self._desc.setObjectName("subagentProfileDesc")
        self._desc.setPlaceholderText("适用场景，例如：跨系统设计、高风险决策")
        self._desc.setToolTip("说明这个档案适合什么任务")
        text.addWidget(self._desc)

        right = QHBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(4)
        if self._is_new:
            text.addLayout(right)
        else:
            layout.addLayout(right, 2)

        from drifox_zero.sdk import ModelPickerRow

        self._model = ModelPickerRow(tree, follow_label=_FOLLOW_UNIFIED, parent=self)
        # 不固定宽度：固定值会把「服务商 + 模型名」截成半截，右列拉伸后能看全
        self._model.setMinimumWidth(_MODEL_MIN_W)
        self._model.setCurrentData(self._profile.get("model", ""))
        right.addWidget(self._model, 1)

        if self._is_new:
            confirm = PrimaryPushButton("保存", self)
            confirm.clicked.connect(lambda: self.saved.emit(self._data()))
            cancel = TransparentPushButton("取消", self)
            cancel.clicked.connect(lambda: self.cancelled.emit())
            right.addWidget(cancel)
            right.addWidget(confirm)
            for box in (self._name, self._desc, self._id_edit):
                if box is not None:
                    box.returnPressed.connect(confirm.click)
        else:
            # 常驻可见：删除是高频动作，藏进 hover 等于只给鼠标留路径
            remove = TransparentToolButton(get_icon("删除"), self)
            remove.setFixedSize(26, 26)
            remove.setToolTip("删除该档案")
            remove.clicked.connect(self._confirm_remove)
            right.addWidget(remove)
            self._name.editingFinished.connect(self._commit)
            self._desc.editingFinished.connect(self._commit)
            self._model.valueChanged.connect(lambda _value: self._commit())

    def _confirm_remove(self):
        from drifox_zero.sdk import ConfirmDialog

        name = self._name.text().strip() or self._profile["id"]
        dialog = ConfirmDialog(
            title="删除模型档案",
            content=f"确定删除「{name}」吗？引用这个档案的任务可能需要重新选择模型。",
            confirm_text="删除",
            cancel_text="取消",
            parent=self.window(),
        )
        dialog.confirmed.connect(lambda: self.removed.emit(self._profile["id"]))
        dialog.exec_()

    def _qss(self, colors) -> str:
        tier = _tier_color(colors, self._profile["id"])
        # 必须显式写 font-family：Qt 的 QSS 一旦设置任何字体属性（如 font-size），
        # 就会用控件默认字体族覆盖继承来的全局字体，中文会掉回 SimSun。
        family = get_font_family_css()
        return f"""
        QWidget#subagentProfileRow {{
            background: transparent;
            border: none;
            border-bottom: 1px solid {colors.DIVIDER_COLOR};
        }}
        QWidget#subagentProfileRow:hover {{
            background: {colors.HOVER_BG};
        }}
        QWidget#subagentTierBar {{
            background: {tier};
            border: none;
            border-radius: 1px;
        }}
        QLabel#subagentProfileId {{
            background: {_rgba(tier, 0.14)};
            border: none;
            border-radius: 4px;
            color: {tier};
            padding: 1px 6px;
            {family}
            {font_size_css(11)}
        }}
        QLineEdit#subagentProfileIdEdit {{
            background: {_rgba(tier, 0.14)};
            border: none;
            border-radius: 4px;
            color: {tier};
            padding: 1px 6px;
            {family}
            {font_size_css(11)}
        }}
        QLineEdit#subagentProfileIdEdit:focus {{
            border: 1px solid {tier};
        }}
        QLineEdit#subagentProfileName {{
            background: transparent;
            border: none;
            border-bottom: 1px solid transparent;
            color: {colors.TEXT_PRIMARY};
            padding: 1px 0;
            {family}
            {font_size_css(14)}
        }}
        QLineEdit#subagentProfileDesc {{
            background: transparent;
            border: none;
            border-bottom: 1px solid transparent;
            color: {colors.TEXT_SECONDARY};
            padding: 1px 0;
            {family}
            {font_size_css(12)}
        }}
        QLineEdit#subagentProfileName:hover, QLineEdit#subagentProfileDesc:hover {{
            border-bottom: 1px solid {colors.BORDER};
        }}
        QLineEdit#subagentProfileName:focus, QLineEdit#subagentProfileDesc:focus {{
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

    _cards = WeakSet()

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._read = caps_for("plugin.config.read", plugin=_PLUGIN_NAME, surface="ui")
        self._write = caps_for("plugin.config.write", plugin=_PLUGIN_NAME, surface="ui")
        self._profiles: List[Dict[str, str]] = []
        self._tree = self._load_model_tree()
        self._editor: Optional[_ProfileRow] = None
        self._build()
        self._load()
        self._cards.add(self)

    # ── UI ──────────────────────────────────────────────

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        title = StrongBodyLabel("模型档案", self)
        layout.addWidget(title)

        from drifox_zero.sdk import ModelPickerRow

        self._unified = ModelPickerRow(self._tree, follow_label=_FOLLOW_UNIFIED, parent=self)
        self._unified.setMinimumWidth(_MODEL_MIN_W)
        self._unified.valueChanged.connect(lambda _value: self._save_general())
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
        switch_layout.addWidget(self._enabled, 0, Qt.AlignmentFlag.AlignLeft)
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
        add_row.addWidget(self._add_button, 0, Qt.AlignmentFlag.AlignLeft)
        add_row.addStretch(1)
        layout.addLayout(add_row)

    # ── 配置读写 ────────────────────────────────────────

    @staticmethod
    def search_items():
        yield {"key": "subagent_model", "path": ["统一模型"]}
        yield {"key": "tiered_models", "path": ["按任务难度分级"]}
        yield {"key": "model_profiles", "path": ["新建档案"], "keywords": ["新增模型档案"]}
        for tier, label in (("top", "顶级"), ("high", "高级"), ("medium", "中级"), ("basic", "基础")):
            yield {"key": "model_" + tier, "path": [label, "模型"]}
            yield {"key": "label_" + tier, "path": [label, "档案名称"]}
            yield {"key": "desc_" + tier, "path": [label, "档案描述"]}

    def reveal_setting(self, key):
        general = {"subagent_model": self._unified, "tiered_models": self._enabled, "model_profiles": self._add_button}
        if key in general:
            return general[key]
        field, _, tier = key.partition("_")
        for row in self._rows_host.findChildren(_ProfileRow):
            if row._profile["id"] == tier:
                return {"model": row._model, "label": row._name, "desc": row._desc}.get(field)
        return None

    def _load_model_tree(self) -> list:
        """服务商树（provider.list × model.enumerate，按插件 manifest 授权裁剪）。"""
        list_providers = caps_for("provider.list", plugin=_PLUGIN_NAME, surface="ui")
        enumerate_models = caps_for("model.enumerate", plugin=_PLUGIN_NAME, surface="ui")
        if not callable(list_providers) or not callable(enumerate_models):
            return []
        from drifox_zero.sdk import build_model_tree

        return build_model_tree(list_providers, enumerate_models)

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
        self._unified.setCurrentData(str(self._read_value("subagent_model", "") or ""))
        self._unified.blockSignals(False)
        self._render()

    @classmethod
    def sync_assistant_changes(cls, event):
        if event.get("plugin_name") != _PLUGIN_NAME or event.get("source") != "assistant":
            return
        for card in tuple(cls._cards):
            if not sip.isdeleted(card):
                card._sync_models()

    def _sync_models(self):
        # 不重建编辑行，不覆盖正在编辑的名称、说明或新建档案。
        with QSignalBlocker(self._enabled):
            self._enabled.setChecked(bool(self._read_value("tiered_models", False)))
        with QSignalBlocker(self._unified):
            self._unified.setCurrentData(self._read_value("subagent_model", ""))
        legacy = {tier: self._read_value(f"model_{tier}", "") for tier in MODEL_TIERS}
        fresh = normalize_model_profiles(self._read_value("model_profiles", ""), legacy)
        existing = {p["id"] for p in self._profiles}
        for item in fresh:
            if item["id"] not in existing:
                self._profiles.append(item)
                self._insert_profile(item)
        models = {item["id"]: item["model"] for item in fresh}
        for item in self._profiles:
            if item["id"] in models:
                item["model"] = models[item["id"]]
        for row in self._rows_host.findChildren(_ProfileRow):
            if row._is_new or row._profile["id"] not in models:
                continue
            row._profile["model"] = models[row._profile["id"]]
            with QSignalBlocker(row._model):
                row._model.setCurrentData(row._profile["model"])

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
            widget = item.widget() if item is not None else None
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        self._editor = None
        self._error.hide()
        self._add_button.show()
        for profile in self._profiles:
            self._insert_profile(profile)
        self._empty.setVisible(not self._profiles)

    def _insert_profile(self, profile):
        row = _ProfileRow(profile, self._tree, parent=self._rows_host)
        row.changed.connect(self._on_row_changed)
        row.removed.connect(self._remove_profile)
        self._rows_layout.insertWidget(self._rows_layout.count() - int(self._editor is not None), row)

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
            self._tree,
            is_new=True,
            parent=self._rows_host,
        )
        self._editor.saved.connect(self._commit_new)
        self._editor.cancelled.connect(self._cancel_new)
        self._rows_layout.addWidget(self._editor)
        self._add_button.hide()
        self._editor._name.setFocus()
        # 外层设置页会在下一次布局时重新计算滚动范围，等范围更新再显示编辑行。
        QTimer.singleShot(50, self._reveal_editor)

    def _reveal_editor(self):
        if self._editor is None:
            return
        area = self.parentWidget()
        while area and not isinstance(area, QScrollArea):
            area = area.parentWidget()
        if area:
            area.ensureWidgetVisible(self._error if self._error.isVisible() else self._editor, 0, 24)

    def _commit_new(self, data: Dict[str, str]) -> None:
        profile_id = data["id"]
        if not _ID_RE.fullmatch(profile_id):
            self._show_error("档案 ID 最长 48 个字符，需用英文字母开头，可含数字、下划线和短横线。")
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
        self._add_button.show()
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
        if self._editor is not None and self._editor._id_edit is not None:
            self._editor._id_edit.setFocus()
            self._editor._id_edit.selectAll()
            QTimer.singleShot(50, self._reveal_editor)

    # ── 主题 ────────────────────────────────────────────

    def refresh_style(self) -> None:
        """插件详情页主题刷新入口：重放本子树登记的主题 QSS"""
        replay_theme_qss(self)
