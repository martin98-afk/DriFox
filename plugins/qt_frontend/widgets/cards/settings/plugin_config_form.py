# -*- coding: utf-8 -*-
"""插件声明式配置表单（schema → 控件 + 即时保存 + 状态判定）。

从 PluginConfigCard 抽出的纯表单层：卡片（折叠壳）与插件详情页（常驻表单）
共用同一套字段渲染与保存逻辑，避免两处各写一份。

字段类型渲染映射：
    text/password → LineEdit / PasswordLineEdit
    textarea      → TextEdit（focusOut 触发 editingFinished）
    bool          → SwitchButton
    select        → SelectComboRow（ComboBox）
    number        → SpinBox
    model         → ModelPickerRow（服务商 + 模型两级下拉，provider.list × model.enumerate 动态填充）
    link          → HyperlinkButton
    action        → PrimaryPushButton（ToolActionDialog 声明式编排）

语义：每个字段 editingFinished / checkedChanged 即时保存，无「保存」按钮；
空文本 = 清除（回 schema 默认或环境变量）。
"""

from __future__ import annotations

from typing import Dict, Tuple
from weakref import WeakSet

from PyQt5 import sip

from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget
from ....qt.controls import (
    BodyLabel,
    CaptionLabel,
    ComboBox,
    HyperlinkButton,
    LineEdit,
    PasswordLineEdit,
    PrimaryPushButton,
    SpinBox,
    SwitchButton,
    TextEdit,
    TransparentToolButton,
)
from ....utils.app_icon import AppIcon

from loguru import logger

from ....dependencies import plugin_config_store
from ....dependencies import config_schemas
from .model_picker import FOLLOW_LABEL, ModelPickerRow, build_model_tree


class _PlainEdit(TextEdit):
    """带 editingFinished 信号的多行输入（focus 离开时触发，与 LineEdit 语义一致）。

    继承 TextEdit（QSS 随深浅主题），而非 Qt 原生 QPlainTextEdit。
    """

    editingFinished = pyqtSignal()

    def focusOutEvent(self, e):
        super().focusOutEvent(e)
        self.editingFinished.emit()


class SelectComboRow(QWidget):
    """select 字段下拉选择控件（ComboBox，随主题自适配）。

    API 兼容旧版胶囊/单选实现：currentData()/setCurrentData() 读写当前值，
    valueChanged 信号仅在用户切换时发射；setCurrentData 内部阻断信号，
    回显不会造成循环写盘。
    """

    valueChanged = pyqtSignal(object)

    def __init__(self, options, parent=None):
        """options: List[(value, label)]，保持 schema 声明顺序"""
        super().__init__(parent)
        self._options = list(options or [])
        self._values = [v for v, _ in self._options]
        self._current = None

        self._combo = ComboBox(self)
        for value, label in self._options:
            self._combo.addItem(text=str(label), userData=value)
        self._combo.currentIndexChanged.connect(self._on_index_changed)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        # 下拉撑满控件列（与输入框左右边缘对齐；不撑开时只有一个 sizeHint 宽度）
        layout.addWidget(self._combo, 1)

    def _on_index_changed(self, index: int) -> None:
        value = self._combo.itemData(index)
        if value != self._current:
            self._current = value
            self.valueChanged.emit(value)

    def currentData(self):
        return self._current

    def setCurrentData(self, value) -> None:
        if value not in self._values and self._values:
            value = self._values[0]
        self._current = value
        self._combo.blockSignals(True)
        self._combo.setCurrentIndex(self._values.index(value))
        self._combo.blockSignals(False)


class _FieldRow(QWidget):
    """兼容旧配置卡导出的固定列宽字段行。"""

    def __init__(
        self,
        label_text: str,
        control: QWidget,
        parent=None,
        required: bool = False,
        label_width: int = 140,
        stretch_control: bool = True,
    ):
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 2, 0, 2)
        layout.setSpacing(20)

        # 必填星号拼进 label 文本：BodyLabel 走样式表配色，单独控件会丢主题色
        # label 右对齐：字段名长短不一时控件左边缘仍能对齐成一条竖线
        self._label = BodyLabel(f"{label_text} *" if required else label_text, self)
        self._label.setObjectName("fieldLabel")
        self._label.setFixedWidth(label_width)
        layout.addWidget(self._label, 0, Qt.AlignRight | Qt.AlignVCenter)
        if stretch_control:
            # 说明文字：占满控件列剩余宽度，超出换行
            layout.addWidget(control, 1)
        else:
            # 输入控件：紧跟 label，剩余空白放到最右（否则控件被 stretch 推到最右）
            layout.addWidget(control, 0, Qt.AlignLeft | Qt.AlignVCenter)
            layout.addStretch(1)


def evaluate_config_status(plugin_name: str, schema=None) -> Tuple[str, list]:
    """配置完整度：('missing' | 'unconfigured' | 'ok' | 'none', 缺失字段 label 列表)

    - missing：schema 声明了 required 且当前生效值为空
    - unconfigured：未声明 required 的老插件，可填字段（text/password/textarea）全空
    - ok：其余情况

    设置页排序、卡片副标题、详情页状态都读这一处判定，避免多套口径漂移。
    一次读盘取全部生效值（effective_values），不逐字段 get()。
    """
    if schema is None:
        schema = config_schemas.get(plugin_name)
    if schema is None:
        return ("none", [])
    fields = schema.form_fields
    # bool/link/action 无「空值」语义。纯开关等表单无需读盘判断完整度。
    required = [f for f in fields if f.required and f.type not in ("bool", "link", "action")]
    checked = required or [f for f in fields if f.type in ("text", "password", "textarea")]
    if not checked:
        return ("ok", [])
    try:
        values = plugin_config_store.PluginConfigStore().effective_values(plugin_name)
    except Exception as e:  # noqa: BLE001 - 状态判定失败按正常处理，不阻断表单
        logger.debug(f"[PluginConfigForm] {plugin_name} 配置状态判定失败: {e}")
        return ("ok", [])
    # 数字默认值 0 有效，不能用真值判断空缺。
    missing = [f.label for f in checked if values.get(f.key) is None or not str(values[f.key]).strip()]
    if required and missing:
        return ("missing", missing)
    if len(missing) == len(checked):
        return ("unconfigured", [])
    return ("ok", [])


_forms = WeakSet()


def refresh_config_field(plugin, field, value):
    """同步已打开表单的单个控件，不重填其他编辑中的字段。"""
    for form in tuple(_forms):
        if sip.isdeleted(form) or form._plugin_name != plugin or field not in form._form_fields:
            continue
        control = form._rows.get(field.key)
        if control is None or (field.type == "text" and control.isModified()):
            continue
        form._echoing = True
        try:
            form._apply_value(control, field, value)
        finally:
            form._echoing = False
        form.valueChanged.emit(field.key)


class PluginConfigForm(QWidget):
    """schema 驱动的配置表单：字段控件 + 回显 + 即时保存 + 状态判定。"""

    valueChanged = pyqtSignal(str)  # 字段 key（保存成功后发射，供外层刷新状态）

    def __init__(self, plugin_name: str, parent=None):
        super().__init__(parent)
        self._plugin_name = plugin_name
        self._rows: Dict[str, QWidget] = {}
        self._search_controls: dict[str, QWidget] = {}
        self._model_tree = None
        self._groups: Dict[str, Tuple[TransparentToolButton, QVBoxLayout]] = {}
        self._search_expanded: set[str] = set()
        # 文本字段回显基线：记录最近一次 setText 的值，用于判断"内容是否真正变化"
        self._echoed: Dict[str, str] = {}
        # 回显/程序化设值期间置位，阻断信号触发 _on_field_changed（防循环写盘）
        self._echoing = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)  # 字段块间距由 _add_field_row 显式控制
        self._layout = layout

        schema = config_schemas.get(plugin_name)
        self._form_fields = schema.form_fields if schema else []
        for f in self._form_fields:
            self._build_field(f)
        self.echo()
        _forms.add(self)

    def _group_layout(self, title: str) -> QVBoxLayout:
        if not title:
            return self._layout
        if title in self._groups:
            return self._groups[title][1]

        toggle = TransparentToolButton(self)
        toggle.setText(title)
        toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        toggle.setCheckable(True)
        toggle.setArrowType(Qt.ArrowType.RightArrow)
        panel = QWidget(self)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(16, 0, 0, 6)
        layout.setSpacing(0)
        panel.hide()

        def expand(opened: bool) -> None:
            toggle.setArrowType(Qt.ArrowType.DownArrow if opened else Qt.ArrowType.RightArrow)
            panel.setVisible(opened)

        toggle.toggled.connect(expand)
        toggle.clicked.connect(lambda: self._search_expanded.discard(title))
        self._layout.addWidget(toggle, 0, Qt.AlignmentFlag.AlignLeft)
        self._layout.addWidget(panel)
        self._groups[title] = (toggle, layout)
        return layout

    def search_target(self, key: str, title: str):
        """按稳定字段名定位，组合搜索词和同名字段不会影响展开结果。"""
        field = next((f for f in self._form_fields if f.key == key), None) if key else None
        group = field.collapsed_group if field else title
        toggle = None
        if group in self._groups:
            toggle = self._groups[group][0]
            if not toggle.isChecked():
                toggle.setChecked(True)
                self._search_expanded.add(group)
        return self._search_controls.get(key) if field else toggle

    def reveal_matches(self, keyword: str) -> None:
        """搜索时临时展开命中组，清空后保留用户手动展开的组。"""
        if not self._groups:
            return
        matched = set()
        if keyword:
            matched = {
                f.collapsed_group
                for f in self._form_fields
                if f.collapsed_group
                and any(
                    keyword in text.casefold() for text in (f.collapsed_group, f.key, f.label, f.description)
                )
            }
        for title, (toggle, _) in self._groups.items():
            if title in matched and not toggle.isChecked():
                toggle.setChecked(True)
                self._search_expanded.add(title)
            elif title not in matched and title in self._search_expanded:
                toggle.setChecked(False)
                self._search_expanded.discard(title)

    # ── 字段构建 ──────────────────────────────────────────

    def _build_field(self, f) -> None:
        if f.type == "bool":
            switch = SwitchButton(self)
            self._rows[f.key] = switch
            switch.setOnText("")
            switch.setOffText("")
            switch.checkedChanged.connect(lambda _checked, _k=f.key: self._on_field_changed(_k))
            self._add_field_row(f, switch)
        elif f.type == "select":
            # 下拉选择：点击选中即保存（SelectComboRow）
            combo = SelectComboRow(f.options, self)
            combo.valueChanged.connect(lambda _v, _k=f.key: self._on_field_changed(_k))
            self._rows[f.key] = combo
            self._add_field_row(f, combo)
        elif f.type == "model":
            # 模型选择：服务商 + 模型两级下拉，选项走 provider.list × model.enumerate
            # 能力动态填充；服务商首项「跟随当前会话模型」= 空值（f.placeholder 可改名）
            if self._model_tree is None:
                self._model_tree = self._load_model_tree()
            picker = ModelPickerRow(
                self._model_tree, follow_label=f.placeholder or FOLLOW_LABEL, parent=self, compact=f.compact
            )
            picker.valueChanged.connect(lambda _v, _k=f.key: self._on_field_changed(_k))
            self._rows[f.key] = picker
            self._add_field_row(f, picker)
        elif f.type == "number":
            spin = SpinBox(self)
            # Qt 的范围、步长和值均为有符号 32 位整数。
            lower = 0 if f.min is None else min(2147483647, max(-2147483648, f.min))
            upper = 2147483647 if f.max is None else min(2147483647, max(-2147483648, f.max))
            spin.setRange(lower, upper)
            spin.setSingleStep(min(2147483647, max(1, f.step)))
            spin.valueChanged.connect(lambda *_a, _k=f.key: self._on_field_changed(_k))
            self._rows[f.key] = spin
            self._add_field_row(f, spin)
        elif f.type == "link":
            # 外链按钮：HyperlinkButton（主题色 + 链接图标），点击用系统浏览器打开。
            link_text = f.placeholder or f.url
            link = HyperlinkButton(f.url, link_text, self, AppIcon.LINK)
            self._add_field_row(f, link)
        elif f.type == "action":
            # 动作按钮：点击弹窗执行声明式工具编排（通用机制，见 ToolActionDialog），
            # 无存储值不参与保存/回显
            btn = PrimaryPushButton(f.placeholder or f.label, self)
            from .plugin_config_card import ToolActionDialog

            btn.clicked.connect(
                lambda: ToolActionDialog.open_for(self, self._plugin_name, f.label, f.action, config_card=self)
            )
            self._add_field_row(f, btn)
        elif f.type == "textarea":
            edit = _PlainEdit(self)
            if f.placeholder:
                edit.setPlaceholderText(f.placeholder)
            edit.setFixedHeight(max(2, f.rows) * 22 + 8)
            edit.editingFinished.connect(lambda _k=f.key: self._on_field_changed(_k))
            self._rows[f.key] = edit
            self._add_field_row(f, edit)
        else:
            edit = PasswordLineEdit() if f.type == "password" else LineEdit()
            edit.setClearButtonEnabled(True)
            if f.placeholder:
                edit.setPlaceholderText(f.placeholder)
            self._rows[f.key] = edit
            edit.editingFinished.connect(lambda _k=f.key: self._on_field_changed(_k))
            self._add_field_row(f, edit)

    def _load_model_tree(self) -> list:
        """两级下拉的服务商树：provider.list × model.enumerate（按本插件 manifest 授权）。

        能力不可用（旧宿主 / 无活跃窗口 / 未声明能力）时为空树，下拉仍可用
        （存空值 = 跟随会话模型）。
        """
        try:
            from ....dependencies import extensions_capabilities

            # 设置卡代表目标插件读取它自己的授权，窗口和能力声明均由扩展宿主解析。
            pool = extensions_capabilities.pool_for_caller(self._plugin_name, "ui", {})
            list_providers = pool.get("provider.list")
            enumerate_models = pool.get("model.enumerate")
            if not callable(list_providers) or not callable(enumerate_models):
                return []
            return build_model_tree(list_providers, enumerate_models)
        except Exception as e:  # noqa: BLE001 - 选项加载失败不阻断卡构建
            logger.debug(f"[PluginConfigForm] 模型选项加载失败: {e}")
            return []

    @staticmethod
    def hint_style_sheet() -> str:
        """初次构建与主题刷新使用同一份说明文字样式。"""
        from ....utils.design_tokens import Colors, get_ui_font_size, scale_font_size

        px = scale_font_size(max(11, get_ui_font_size() - 3))
        return f"color: {Colors.TEXT_SECONDARY}; font-size: {px}px;"

    def _add_field_row(self, f, control: QWidget) -> None:
        """同一字段的名称和说明共用左列，编辑控件靠右；长文本编辑器占整行。"""
        block = QWidget(self)
        box = QVBoxLayout(block)
        box.setContentsMargins(0, 6, 0, 6)
        box.setSpacing(6)
        row = QHBoxLayout()
        row.setSpacing(16)
        box.addLayout(row)
        text = QVBoxLayout()
        text.setSpacing(3)
        row.addLayout(text, 3)
        label = BodyLabel(f"{f.label} *" if f.required else f.label, block)
        label.setObjectName("fieldLabel")
        label.setWordWrap(True)
        text.addWidget(label)
        if f.description:
            hint = CaptionLabel(f.description, block)
            hint.setWordWrap(True)
            hint.setObjectName("configHint")
            hint.setStyleSheet(self.hint_style_sheet())
            hint.setMaximumWidth(760)
            text.addWidget(hint)
        self._search_controls[f.key] = control
        control.setAccessibleName(f.label)
        if f.type == "textarea":
            box.addWidget(control)
        elif f.type in ("bool", "link", "action"):
            row.addWidget(control, 0, Qt.AlignRight | Qt.AlignVCenter)
        else:
            row.addWidget(control, 2)
        self._group_layout(f.collapsed_group).addWidget(block)

    # ── 回显与保存 ────────────────────────────────────────

    def detach(self) -> None:
        """实例已卸载，先解绑编辑器再触发失焦，避免旧值写入同名新插件。"""
        _forms.discard(self)
        self._rows.clear()
        self.setEnabled(False)

    def _echo(self):
        """工具动作可能一次改写多个字段。空键通知外层重新判断完整度。"""
        self.echo()
        self.valueChanged.emit("")

    def echo(self) -> None:
        """整张表单共享当前配置快照，避免逐字段读盘和重复查找 schema。"""
        schema = config_schemas.get(self._plugin_name)
        if not self._rows or schema is None or schema.form_fields != self._form_fields:
            return
        values = plugin_config_store.PluginConfigStore().effective_values(self._plugin_name)
        self._echoing = True
        try:
            for field in self._form_fields:
                if field.key in self._rows and field.key in values:
                    self._apply_value(self._rows[field.key], field, values[field.key])
        finally:
            self._echoing = False

    def _apply_value(self, control: QWidget, f, val) -> None:
        """按字段类型把存储值设置到控件 + 记录回显基线（_echoing 置位期间调用）"""
        if f.type == "bool":
            control.setChecked(bool(val))
        elif f.type in ("select", "model"):
            control.setCurrentData(val)
        elif f.type == "number":
            try:
                control.setValue(min(control.maximum(), max(control.minimum(), int(val))))
            except TypeError, ValueError, OverflowError:
                control.setValue(control.minimum())
        elif f.type == "textarea":
            text = str(val if val is not None else "")
            control.setPlainText(text)
            # Qt 将 CRLF 等换行规范化为 LF，基线必须与控件回读值一致。
            self._echoed[f.key] = control.toPlainText()
        else:
            text = str(val if val is not None else "")
            control.setText(text)
            self._echoed[f.key] = control.text()

    def _on_field_changed(self, key: str) -> None:
        """单字段即时保存：空文本=清除（回默认），保存后刷新回显。

        用 editingFinished / checkedChanged / currentIndexChanged / valueChanged 触发，
        自动持久化，无需底部"保存配置"按钮。
        仅当内容真正变化时才写盘：editingFinished 在聚焦→失焦（未修改）时
        也会触发，若此时无脑写回输入框回显值，会覆盖用户手动编辑 config.json
        或其他实例的修改（双实例共享配置场景）。
        """
        if self._echoing:
            return
        schema = config_schemas.get(self._plugin_name)
        target_field = schema.get_field(key) if schema else None
        control = self._rows.get(key)
        # 换代后旧控件可能在失焦时发信号，禁止写入已经变更的字段。
        if control is None or target_field is None or target_field not in self._form_fields:
            return
        if target_field.type == "bool":
            value: object = control.isChecked()
        elif target_field.type in ("select", "model"):
            value = control.currentData()
        elif target_field.type == "number":
            value = str(control.value())
        else:
            text = control.toPlainText() if target_field.type == "textarea" else control.text()
            # 先比较实际显示的原文。未编辑就失焦时，保留外部改动和原有空白。
            if text == self._echoed.get(key, ""):
                return
            value = text.strip()
        store = plugin_config_store.PluginConfigStore()
        saved = store.set_values(self._plugin_name, {key: value})
        # 包括开关在内，写入失败或环境变量覆盖时恢复实际生效值。
        self._echoing = True
        try:
            self._apply_value(control, target_field, store.get(self._plugin_name, key))
        finally:
            self._echoing = False
        if not saved:
            return
        from ....dependencies import event_bus

        event_bus().publish("plugin.config.changed", plugin_name=self._plugin_name, key=key)
        self.valueChanged.emit(key)

    # ── 状态判定与搜索 ────────────────────────────────────

    def config_status(self) -> Tuple[str, list]:
        """配置完整度判定（委托模块级 evaluate_config_status，与插件页同一口径）"""
        return evaluate_config_status(self._plugin_name)

    def matches(self, keyword: str) -> bool:
        """搜索命中：插件名 / 配置块标题 / 字段 label、key、说明（空关键字全命中）"""
        kw = (keyword or "").strip().lower()
        if not kw:
            return True
        schema = config_schemas.get(self._plugin_name)
        haystack = [self._plugin_name, schema.title if schema else ""]
        if schema is not None:
            for f in schema.form_fields:
                haystack.extend((f.label, f.key, f.description, f.collapsed_group))
        return any(kw in str(text).lower() for text in haystack if text)
