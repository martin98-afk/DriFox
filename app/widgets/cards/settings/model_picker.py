# -*- coding: utf-8 -*-
"""服务商 + 模型两级下拉（替代单行「服务商:模型」合并下拉）。

存储值仍是合并字符串「服务商显示名:模型名」，与 ``model.config_for`` 的五级
解析同语义；空串 = 跟随当前会话模型。换服务商时按该服务商的模型清单重填，
服务商选「跟随」时模型下拉置灰。

选项来源统一走能力层 ``provider.list`` × ``model.enumerate``：主程序直接传
``model_meta`` 的两个 provider，插件传 ``caps_for`` 得到的裁剪版，保证主程序
设置卡与插件设置卡看到同一份服务商/模型清单。
"""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Sequence, Tuple

from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtWidgets import QPushButton, QSizePolicy, QVBoxLayout, QWidget

from app.widgets.cards.settings.settings_form_widgets import NoWheelComboBox

# 模型树：[(服务商显示名, [(模型名, 是否当前模型)])]
ModelTree = Sequence[Tuple[str, Sequence[Tuple[str, bool]]]]

FOLLOW_LABEL = "跟随当前会话模型"
# 下拉最多直接展示的项数（超出滚动查看）
_MAX_VISIBLE_ITEMS = 10
# 下拉最小宽度：低于此值文本区已无法辨读，且会挤掉左侧字段说明
_MIN_COMBO_WIDTH = 140
# ComboBox 右侧箭头区 + 左右内边距（省略宽度按总宽扣除）
_COMBO_TEXT_INSET = 44


class _ElidedComboBox(NoWheelComboBox):
    """长文本省略显示的 ComboBox（宽度由布局分配，不被文本撑开）。

    qfluentwidgets 的 ``ComboBoxBase.setText`` 末尾会 ``adjustSize()``，长模型名
    （如 ``deepseek/deepseek-v4.1-flash``）会把控件撑到 490px 以上，进而挤掉
    左侧字段名/说明列。这里改为按当前可用宽度省略，完整值放 tooltip。
    """

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._full_text = ""

    def setText(self, text: str) -> None:  # noqa: N802 - Qt 命名
        self._full_text = text or ""
        self._apply_elided()

    def fullText(self) -> str:  # noqa: N802 - Qt 命名
        """未省略的完整文本（currentText 仍返回完整项文本，此处供 tooltip 用）。"""
        return self._full_text

    def resizeEvent(self, event):  # noqa: N802 - Qt 命名
        super().resizeEvent(event)
        self._apply_elided()

    def _apply_elided(self) -> None:
        avail = self.width() - _COMBO_TEXT_INSET
        text = self._full_text
        if avail > 0 and text:
            text = self.fontMetrics().elidedText(text, Qt.ElideRight, avail)
        # 绕过 ComboBoxBase.setText 的 adjustSize，宽度交回布局
        QPushButton.setText(self, text)


def build_model_tree(
    list_providers: Callable[[], Any],
    enumerate_models: Callable[[str], Any],
) -> List[Tuple[str, List[Tuple[str, bool]]]]:
    """把 provider.list × model.enumerate 收成两级下拉用的树。

    能力不可用 / 返回结构异常时跳过该项，不抛错（调用方按「暂无候选」降级，
    已存值由 :meth:`ModelPickerRow.setCurrentData` 保底插入）。
    """
    tree: List[Tuple[str, List[Tuple[str, bool]]]] = []
    seen: set = set()
    try:
        providers = list_providers() or []
    except Exception:  # noqa: BLE001 - 选项加载失败不阻断卡构建
        return tree
    for provider in providers:
        if not isinstance(provider, dict):
            continue
        display = str(provider.get("display_name") or provider.get("id") or "").strip()
        provider_id = str(provider.get("id") or "").strip()
        if not display or not provider_id or display in seen:
            continue
        seen.add(display)
        models: List[Tuple[str, bool]] = []
        try:
            items = enumerate_models(provider_id) or []
        except Exception:  # noqa: BLE001 - 单个服务商失败不影响其余
            items = []
        for item in items:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            if name:
                models.append((name, bool(item.get("is_current"))))
        tree.append((display, models))
    return tree


class ModelPickerRow(QWidget):
    """服务商下拉 + 模型下拉，读写合并值「服务商显示名:模型名」。

    API 与 ``SelectComboRow`` 对齐（currentData / setCurrentData / valueChanged），
    可直接替换单下拉控件：``valueChanged`` 仅在用户切换时发射，
    ``setCurrentData`` 内部阻断信号，回显不会造成循环写盘。
    """

    valueChanged = pyqtSignal(object)

    def __init__(
        self,
        tree: ModelTree,
        follow_label: str = FOLLOW_LABEL,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._tree: Dict[str, List[Tuple[str, bool]]] = {}
        self._current = ""

        self.provider_combo = _ElidedComboBox(self)
        self.provider_combo.setMaxVisibleItems(_MAX_VISIBLE_ITEMS)
        # ComboBox 的 sizeHint/minimumSizeHint 按最长项文本算（长模型名可达 490px），
        # 不压住会顶掉左侧字段名/说明列。Ignored 让布局按分配宽度走。
        self.provider_combo.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.provider_combo.setMinimumWidth(_MIN_COMBO_WIDTH)
        self.provider_combo.addItem(follow_label, userData="")
        for display, models in tree or []:
            if display in self._tree:
                continue
            self._tree[display] = list(models)
            self.provider_combo.addItem(display, userData=display)

        self.model_combo = _ElidedComboBox(self)
        self.model_combo.setMaxVisibleItems(_MAX_VISIBLE_ITEMS)
        self.model_combo.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.model_combo.setMinimumWidth(_MIN_COMBO_WIDTH)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        layout.addWidget(self.provider_combo)
        layout.addWidget(self.model_combo)

        # 先填完再连信号：构建期的 addItem 不应触发保存
        self.provider_combo.currentIndexChanged.connect(self._on_provider_changed)
        self.model_combo.currentIndexChanged.connect(self._on_model_changed)
        self._fill_models("", "")

    # ── 读写 ────────────────────────────────────────────

    def currentData(self) -> str:
        provider = str(self.provider_combo.currentData() or "")
        model = str(self.model_combo.currentData() or "")
        if not provider:
            # 服务商为空时模型下拉只在「旧值无服务商前缀」时才有项
            return model
        return f"{provider}:{model}" if model else provider

    def setCurrentData(self, value: Any) -> None:
        """回显合并值；服务商/模型已不在清单里时插入首项保住配置。"""
        text = str(value or "")
        provider, model = "", text
        if ":" in text:
            provider, model = text.split(":", 1)

        self.provider_combo.blockSignals(True)
        index = self.provider_combo.findData(provider)
        if index < 0 and provider:
            self.provider_combo.insertItem(0, provider, userData=provider)
            index = 0
        self.provider_combo.setCurrentIndex(max(0, index))
        self.provider_combo.blockSignals(False)
        self._fill_models(provider, model)
        self._current = self.currentData()

    # ── 内部 ────────────────────────────────────────────

    def _fill_models(self, provider: str, selected: str) -> None:
        """按服务商重填模型下拉；服务商为空且无旧值时置灰。"""
        self.model_combo.blockSignals(True)
        self.model_combo.clear()
        if provider:
            for name, is_current in self._tree.get(provider, []):
                self.model_combo.addItem(f"{name}（当前）" if is_current else name, userData=name)
            index = self.model_combo.findData(selected)
            if index < 0 and selected:
                # 已存模型不在清单里（服务商模型变更 / 被用户关闭）：插到首位
                # 保住配置，但必须标注不可用，否则用户以为它仍可选
                self.model_combo.insertItem(0, f"{selected}（不在可用列表）", userData=selected)
                index = 0
            self.model_combo.setCurrentIndex(max(0, index))
            self.model_combo.setEnabled(self.model_combo.count() > 0)
        else:
            if selected:
                # 旧值只有模型名（无服务商前缀）：原样展示，避免回显丢失
                self.model_combo.addItem(selected, userData=selected)
                self.model_combo.setEnabled(True)
            else:
                self.model_combo.setEnabled(False)
        self.model_combo.blockSignals(False)
        self._sync_model_tooltip()

    def _sync_model_tooltip(self, *_args) -> None:
        """下拉 tooltip = 完整值（宽度被压缩时靠悬停看全）。"""
        model = str(self.model_combo.currentData() or "")
        self.model_combo.setToolTip(model)
        self.provider_combo.setToolTip(str(self.provider_combo.currentData() or ""))

    def _on_provider_changed(self, _index: int) -> None:
        provider = str(self.provider_combo.currentData() or "")
        # 换服务商后模型清单全变：默认取该服务商的当前模型（无则首项）
        self._fill_models(provider, "")
        self._emit_changed()

    def _on_model_changed(self, _index: int) -> None:
        self._emit_changed()

    def _emit_changed(self) -> None:
        value = self.currentData()
        if value == self._current:
            return
        self._current = value
        self.valueChanged.emit(value)
