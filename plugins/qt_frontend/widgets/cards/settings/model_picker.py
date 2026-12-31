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

from PyQt5.QtCore import QSignalBlocker, QStringListModel, Qt, pyqtSignal
from PyQt5.QtWidgets import QSizePolicy, QStyleOptionComboBox, QVBoxLayout, QWidget

from .settings_form_widgets import NoWheelComboBox

# 模型树：[(服务商显示名, [(模型名, 是否当前模型)])]
ModelTree = Sequence[Tuple[str, Sequence[Tuple[str, bool]]]]

FOLLOW_LABEL = "跟随当前会话模型"
# 下拉最多直接展示的项数（超出滚动查看）
_MAX_VISIBLE_ITEMS = 10
# 下拉最小宽度：低于此值文本区已无法辨读，且会挤掉左侧字段说明
_MIN_COMBO_WIDTH = 140


class _ModelChoices(QStringListModel):
    """直接读取服务商目录。回显同一目录里的选项时保留视图与行索引。"""

    def __init__(self, parent):
        super().__init__(parent)
        self._rows = ()
        self._positions = {}
        self._default = 0
        self._extra = None

    def select(self, rows, selected, provider):
        if rows is not self._rows:
            self._positions = {}
            self._default = next((i for i, (_, current) in enumerate(rows) if current), 0)
            for i, (name, _) in enumerate(rows):
                self._positions.setdefault(name, i)
        index = self._positions.get(selected) if selected else self._default
        # 旧值若没有服务商前缀就原样展示。被停用或移除的配置仅作临时回显。
        extra = None if index is not None else (selected, bool(provider))
        if rows is not self._rows or extra != self._extra:
            self._rows, self._extra = rows, extra
            labels = [f"{name}（当前）" if current else name for name, current in rows]
            if extra:
                labels.insert(0, f"{selected}（不在可用列表）" if provider else selected)
            self.setStringList(labels)
        return 0 if index is None else index

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if role != Qt.ItemDataRole.UserRole:
            return super().data(index, role)
        row = index.row()
        if self._extra:
            if row == 0:
                return self._extra[0]
            row -= 1
        return self._rows[row][0] if 0 <= row < len(self._rows) else None


class _ElidedComboBox(NoWheelComboBox):
    """原生组合框绘制省略文本，保留完整选择值和 tooltip。"""

    def __init__(self, parent):
        super().__init__(parent)
        self.setMaxVisibleItems(_MAX_VISIBLE_ITEMS)
        # 允许长模型名省略，避免把左栏字段说明挤成单字竖排。
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.setMinimumWidth(_MIN_COMBO_WIDTH)

    def fullText(self) -> str:
        return self.currentText()

    def text(self) -> str:
        option = QStyleOptionComboBox()
        self.initStyleOption(option)
        return self._elided_text(option)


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
        *,
        compact: bool = False,
    ):
        super().__init__(parent)
        self._compact = compact
        self._tree: Dict[str, List[Tuple[str, bool]]] = {}
        self._current = ""

        self.provider_combo = _ElidedComboBox(self)
        self.provider_combo.addItem(follow_label, userData="")
        for display, models in tree or []:
            if display in self._tree:
                continue
            self._tree[display] = list(models)
            self.provider_combo.addItem(display, userData=display)

        self.model_combo = _ElidedComboBox(self)
        self._choices = _ModelChoices(self.model_combo)
        self.model_combo.setModel(self._choices)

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
        if not self._choices._extra and text == self._current and text == self.currentData():
            return
        provider, model = text.split(":", 1) if ":" in text else ("", text)

        if provider != self.provider_combo.currentData():
            with QSignalBlocker(self.provider_combo):
                # 临时服务商放在「跟随」之前，新配置不应累积历史失效项。
                if self.provider_combo.itemData(0):
                    self.provider_combo.removeItem(0)
                index = self.provider_combo.findData(provider)
                if index < 0 and provider:
                    self.provider_combo.insertItem(0, provider, userData=provider)
                    index = 0
                self.provider_combo.setCurrentIndex(max(0, index))
        self._fill_models(provider, model)
        self._current = self.currentData()

    def _fill_models(self, provider: str, selected: str) -> None:
        combo = self.model_combo
        with QSignalBlocker(combo):
            index = self._choices.select(self._tree.get(provider, ()), selected, provider)
            populated = combo.count() > 0
            combo.setPlaceholderText("" if populated else ("暂无可用模型" if provider else "请先选择服务商"))
            combo.setCurrentIndex(index if populated else -1)
            combo.setEnabled(populated)
        if self._compact:
            combo.setVisible(bool(provider or selected))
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
        self._sync_model_tooltip()
        self._emit_changed()

    def _emit_changed(self) -> None:
        value = self.currentData()
        if value == self._current:
            return
        self._current = value
        self.valueChanged.emit(value)
