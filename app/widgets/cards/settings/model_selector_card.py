# -*- coding: utf-8 -*-
"""
模型选择卡片内容 - 底部卡片形式展示所有服务商的模型列表
"""

from typing import List, Optional, Tuple

from PyQt5.QtCore import Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QFontMetrics
from PyQt5.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import IconWidget, ScrollArea

from app.utils.design_tokens import (
    Colors,
    font_size_css,
    get_unified_scrollbar_style,
    make_scroll_content_opaque,
)
from app.utils.scroll_tuning import install_fast_wheel
from app.utils.utils import get_font_family_css, get_icon
from app.widgets.capability_badges import (
    ALL_BADGES,
    BADGE_EFFORT,
    BADGE_THINKING,
    BADGE_VISION,
    ModelCapabilityBadges,
    build_capability_tooltip,
    effort_values_of,
)
from app.widgets.cards.settings.provider_setting_card import ProviderIconWidget


def _format_cost_number(value) -> str:
    """格式化成本数值：最多三位小数（0.41831 → 0.418，0.11952 → 0.12，3.0 → 3），非数字原样字符串。

    `:.3f` 再去尾零，避免 3.000 / 0.600 这类拖尾 0 撑宽列
    （用户实测 models.dev 长尾精度如 0.11952/0.41831 挤爆价格列，2026-10-21；
    2026-10-24 应用户要求放宽到最多三位小数）。
    """
    if value is None:
        return ""
    if isinstance(value, (int, float)):
        text = f"{value:.3f}".rstrip("0").rstrip(".")
        return text or "0"
    return str(value)


# 名称宽度测量缓存：{字体族, px} → (QLabel 探针, regular fm, bold fm, {name: width})。
# 探针与 fm 必须复用：原实现每个服务商组新建 QLabel + setStyleSheet 重设字体，
# 13 组 = 13 次 QSS polish + 字体回退链解析；用户字体在本机不存在时（macOS 上的
# 「楷体」）每次解析都要重走 font family alias 填充，实测 51 模型 / 13 组共 120ms，
# 是模型选择卡片首次打开卡顿的主因。复用后同一场景降到 5ms 量级。
_measure_probe: dict = {}


def _measure_probe_for(size: int = 15):
    """取测量探针（按字体族 + 字号缓存，字体或字号变更时重建）"""
    from app.utils.design_tokens import _get_global_font, scale_font_size

    key = (_get_global_font(), scale_font_size(size))
    if _measure_probe.get("key") != key:
        probe = QLabel()
        probe.setStyleSheet(f"font-family: '{key[0]}'; font-size: {key[1]}px;")
        probe.ensurePolished()
        fm = probe.fontMetrics()
        bold_font = probe.font()
        bold_font.setBold(True)
        _measure_probe.update(
            key=key,
            probe=probe,
            fm=fm,
            fm_bold=QFontMetrics(bold_font),
            widths={},
        )
    return _measure_probe["fm"], _measure_probe["fm_bold"], _measure_probe["widths"]


def _measure_name_width(names) -> int:
    """按 15px 字体（含 bold）测量模型名最大像素宽度，+12px 余量。

    用于服务商内对齐：模型名固定为组内最长名宽度，短名右侧留白，
    成本列从同一 x 位置开始，使同分组下各模型行纵向对齐比价。
    单名宽度按同字体缓存，跨组重名（同名模型挂多个服务商）不重复测量。
    """
    fm, fm_bold, widths = _measure_probe_for(15)
    measured = []
    for name in names:
        w = widths.get(name)
        if w is None:
            w = max(fm.horizontalAdvance(name), fm_bold.horizontalAdvance(name))
            widths[name] = w
        measured.append(w)
    return (max(measured) if measured else 0) + 12


# 能力徽章配色/组件已抽到 app/widgets/capability_badges.py（P2-13）。
# _format_cost_number 与成本逻辑**故意留在本模块**：main_widget 跨文件 import 它，
# 迁移会破坏既有引用（见设计卡 §6.17 红线）。


# item 高度常量
_HEADER_HEIGHT = 36  # ProviderHeader 高度

# 成本金额：完整显示三项价格（不可裁剪）。等宽字体 + 名称等宽对齐实现起点一致，
# 金额自身不设窄固定宽（Minimum 自适应），保证 in/out/cache · $/M 全部可见。
_COST_MONO_FAMILY = "'Consolas', 'Segoe UI Mono', 'monospace'"




class ProviderHeader(QWidget):
    """服务商标题行

    display_name：给用户看到的标题（可能带 " #2" 后缀区分同名配置）
    icon_provider_name：用于在 PROVIDER_ICONS 中查找图标的 key（一般是 base 服务商名）
    """

    def __init__(self, display_name: str, icon_provider_name: str = None, parent=None):
        super().__init__(parent)
        self.display_name = display_name
        self.icon_provider_name = icon_provider_name or display_name
        self.setFixedHeight(36)
        self.setStyleSheet("background: transparent;")

        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 0, 8, 0)
        layout.setSpacing(8)

        # 服务商图标（按 icon_provider_name 查找，避免 " #2" 后缀让图标找不到）
        self.icon_widget = ProviderIconWidget(self.icon_provider_name, 20)
        layout.addWidget(self.icon_widget)

        # 服务商名称（显示用，含后缀）
        self.name_label = QLabel(self.display_name, self)
        self._apply_name_style()
        layout.addWidget(self.name_label)

        layout.addStretch(1)

    def _apply_name_style(self):
        Colors.refresh()
        self.name_label.setStyleSheet(
            f"color: {Colors.TEXT_SECONDARY}; {get_font_family_css()} {font_size_css(12)}; font-weight: bold;"
        )


class ModelItem(QWidget):
    """单个模型项 - 可点击，模型名同行显示能力徽章、成本与描述"""

    clicked = pyqtSignal(str, str)  # provider_name, model_name

    # 能力徽章（文字胶囊：推理-琥珀 / 多模态-青靛 / 思考强度-紫）已抽到
    # app/widgets/capability_badges.py（P2-13）；配色随主题明暗动态计算在组件内。

    def __init__(
        self,
        provider_name: str,
        model_name: str,
        is_active: bool = False,
        note: str = "",
        name_width: int = None,
        parent=None,
        caps_provider: str = "",
    ):
        super().__init__(parent)
        self.provider_name = provider_name
        self.model_name = model_name
        # 能力查询 / 声明覆盖键用的 ProviderDef.name：provider_name 是 display_name
        # （可含 " #2" 后缀、可为用户改过的名），拿它查插件层与 ModelOverrides 均落空
        self._caps_provider = str(caps_provider or provider_name or "")
        self.is_active = is_active
        self._note = note
        self._name_width = name_width
        self.setFixedHeight(34)
        self.setCursor(Qt.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        # 查询模型能力
        self._caps = self._get_caps()
        self._setup_ui()

    def _get_caps(self):
        """查询模型能力（声明层 + 自动链；带 provider 走插件 per-model 层）"""
        from app.core.modelmeta.model_capabilities import resolve_capabilities_for_model

        return resolve_capabilities_for_model(self.model_name, self._caps_provider)

    def _effort_values(self) -> list:
        """思考强度可选值（models.dev reasoning_effort values，如 ["high","max"]）"""
        return effort_values_of(self._caps)

    def _cost_text(self) -> str:
        """组装成本文本：{in}/{out}/{cache_read} · $/M。三值全无返回空串。"""
        cost = self._caps.get("cost") or {}
        vals = [cost.get("input"), cost.get("output"), cost.get("cache_read")]
        if not any(v is not None for v in vals):
            return ""
        parts = [_format_cost_number(v) if v is not None else "-" for v in vals]
        return f"{'/'.join(parts)} ·"

    def _cost_tooltip(self) -> str:
        """组装成本 tooltip 明细（含 cache_write）。无数据返回空串。"""
        cost = self._caps.get("cost") or {}
        rows = []
        for label, key in (
            ("输入价格", "input"),
            ("输出价格", "output"),
            ("缓存读取价格", "cache_read"),
            ("缓存写入价格", "cache_write"),
        ):
            v = cost.get(key)
            if v is not None:
                rows.append(f"{label}: ${_format_cost_number(v)}/M")
        return "\n".join(rows) if rows else ""

    def _model_tooltip(self) -> str:
        """组装模型名 tooltip：模型名 + 费用 + 能力，单行简要显示。"""
        parts = [self.model_name]
        # 费用信息：in/out/cache，无单位
        cost = self._caps.get("cost") or {}
        key_labels = (("input", "in"), ("output", "out"), ("cache_read", "cache"))
        for key, label in key_labels:
            v = cost.get(key)
            if v is not None:
                parts.append(f"{label}: {_format_cost_number(v)}")
        # 能力信息（共用纯函数，与 main_widget 模型按钮 tooltip 同源）
        cap_text = build_capability_tooltip(self._caps)
        if cap_text:
            parts.append(cap_text)
        return "  ".join(parts)

    def _setup_ui(self):
        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 0, 12, 0)
        layout.setSpacing(6)

        # 选中态小圆点（U+2022，active 显示主题色；非 active 透明占位，保持列对齐）
        self.dot = QLabel("•", self)
        self.dot.setFixedWidth(14)
        layout.addWidget(self.dot)

        # 模型名（第一位的文本；组内有 trailing 信息时固定宽度 = 组内最长名，成本列对齐）
        self.name_label = QLabel(self.model_name, self)
        # ⚠ 掩码必须与下方 ModelCapabilityBadges 的 show 一致：此处判定「有无 trailing」
        # 决定名称列是否定宽，算错会让整列对齐错乱（当前掩码 = ALL_BADGES 全显）
        badges_shown = ALL_BADGES
        has_trailing = bool(
            self._cost_text()
            or (BADGE_THINKING in badges_shown and self._caps.get("supports_thinking"))
            or (BADGE_EFFORT in badges_shown and self._effort_values())
            or (BADGE_VISION in badges_shown and self._caps.get("supports_vision"))
            or self._note
        )
        if has_trailing and self._name_width:
            self.name_label.setFixedWidth(self._name_width)
            self.name_label.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Preferred)
        else:
            self.name_label.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Preferred)
        self._apply_name_style()
        # 给模型名添加 tooltip，显示费用和多模态信息
        model_tooltip = self._model_tooltip()
        if model_tooltip and model_tooltip != self.model_name:
            self.name_label.setToolTip(model_tooltip)
        layout.addWidget(self.name_label, 0)

        # 金额（对齐到组内最长模型名之后，跨模型比价）
        cost_text = self._cost_text()
        if cost_text:
            self.cost_label = QLabel(cost_text, self)
            self._apply_cost_style(active=self.is_active)
            self.cost_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            cost_tooltip = self._cost_tooltip()
            if cost_tooltip:
                self.cost_label.setToolTip(cost_tooltip)
            layout.addWidget(self.cost_label, 0)

        # 能力徽章（交互：思考 / 多模态 / 思考强度），替换 emoji
        # 颜色随主题明暗动态调整的逻辑在组件内（capability_badges.cap_badge_colors）
        self.cap_badges = ModelCapabilityBadges(self._caps, badges_shown, self)
        layout.addWidget(self.cap_badges, 0)
        # 兼容既有属性访问（测试/外部若按名字取徽章标签）
        self.think_label = getattr(self.cap_badges, "think_label", None)
        self.effort_label = getattr(self.cap_badges, "effort_label", None)
        self.vision_label = getattr(self.cap_badges, "vision_label", None)

        # 描述 info（SVG question 图标，紧跟内容区，悬停显示完整描述）
        if self._note:
            self.info_icon = IconWidget(self)
            self.info_icon.setIcon(get_icon("question"))
            self.info_icon.setFixedSize(20, 20)
            self.info_icon.setToolTip(self._note)
            layout.addWidget(self.info_icon, 0)

        # 剩余空间推到最后（内容靠左自然排布，无右对齐顶行尾）
        layout.addStretch(1)

        # 应用选中态样式（dot + 名称，无整行填充）
        self._apply_dot_style()

    def _apply_cost_style(self, active: bool = None):
        """成本样式：完整显示三项金额（不得裁剪）。

        - 等宽字体保证各模型行金额起点/末位大致对齐比价
        - 不设窄 fixedWidth：Minimum 自适应展开，in/out/cache_read · $/M 全部可见
        active=True 时金额提亮为 TEXT_ACCENT，否则 TEXT_MUTED。
        建时/切换选中/主题刷新统一经此收敛。
        """
        if not hasattr(self, "cost_label"):  # 无成本模型不创建 cost_label，直接返回
            return
        Colors.refresh()
        active = self.is_active if active is None else active
        color = Colors.TEXT_ACCENT if active else Colors.TEXT_MUTED
        self.cost_label.setStyleSheet(f"color: {color};font-family: {_COST_MONO_FAMILY};{font_size_css(11)};")
        # 不设固定宽：让文本按内容自然展开，避免三项金额被裁剪
        self.cost_label.setMinimumWidth(0)
        self.cost_label.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Preferred)

    def _apply_dot_style(self):
        Colors.refresh()
        # 选中行才显示圆点；未选中行透明占位（不显示但不使列位移）
        color = Colors.TEXT_ACCENT if self.is_active else "transparent"
        self.dot.setStyleSheet(f"color: {color}; {get_font_family_css()} {font_size_css(18)}; font-weight: bold;")

    def _apply_name_style(self, state: str = None):
        """应用名称样式（默认按选中态）。

        样式串未变化时跳过 setStyleSheet：滚动期间鼠标下的行持续变化，
        enter/leave 若无条件 setStyleSheet 会触发 QSS 重解析 + polish +
        relayout，叠加平滑滚动的每帧重绘造成掉帧。
        """
        if state is None:
            state = "active" if self.is_active else "normal"
        ff = get_font_family_css()
        fs = font_size_css(15)
        if state == "active":
            ss = f"color: {Colors.TEXT_ACCENT}; font-weight: bold; {ff} {fs};"
        elif state == "hover":
            ss = f"color: {Colors.TEXT_PRIMARY}; {ff} {fs};"
        else:
            ss = f"color: {Colors.TEXT_SECONDARY}; {ff} {fs};"
        if self.name_label.styleSheet() != ss:
            self.name_label.setStyleSheet(ss)

    def refresh_style(self):
        """主题切换后重刷 dot/名称/金额色（不重建 widget）。"""
        Colors.refresh()
        self._apply_dot_style()
        self._apply_name_style()
        self._apply_cost_style()

    def set_active(self, active: bool):
        self.is_active = active
        self._apply_dot_style()
        self._apply_name_style()
        self._apply_cost_style()

    def mousePressEvent(self, event):
        self.clicked.emit(self.provider_name, self.model_name)
        super().mousePressEvent(event)

    def enterEvent(self, event):
        if not self.is_active:
            self._apply_name_style("hover")
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._apply_name_style()
        super().leaveEvent(event)


class ModelSelectorCardContent(QWidget):
    """模型选择卡片内容"""

    modelSelected = pyqtSignal(str, str)  # provider_name, model_name
    stickyProviderChanged = pyqtSignal(str)  # 滚动时正在吸顶的服务商名（空字符串=无）

    def __init__(self, parent=None):
        super().__init__(parent)
        self._provider_models: List[Tuple[str, List[str]]] = []
        self._current_provider: str = ""
        self._current_model: str = ""
        self._model_widgets: List[ModelItem] = []
        self._all_model_items: List[Tuple[ModelItem, str, str]] = []
        self._active_model_item: Optional[ModelItem] = None
        self._provider_headers: List[Tuple[QWidget, str]] = []  # (header_widget, provider_name)
        self._search_text = ""  # 搜索过滤文本，由标题栏搜索框设置
        self._model_notes: dict = {}  # 模型名 → 描述文本，搜索刷新时保留
        self._display_to_provider_name: dict = {}  # display_name → icon provider_name，搜索重建时保留
        self._data_fingerprint = None  # 上次渲染数据的指纹（相同则跳过重建）
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(150)
        self._search_timer.timeout.connect(self._do_rebuild)
        self._pending_search_text = ""
        self._no_result_label: Optional[QLabel] = None  # 空态标签（建一次，过滤时只切显隐）
        self._setup_ui()

    def _setup_ui(self):
        Colors.refresh()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # 滚动区域
        self.scroll_area = ScrollArea(self)
        self.scroll_area.setWidgetResizable(True)
        install_fast_wheel(self.scroll_area)
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll_area.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.MinimumExpanding)
        self.scroll_area.setStyleSheet(f"""
            QScrollArea {{
                border: none;
                background: transparent;
            }}
            QScrollArea > QWidget > QWidget {{
                background: transparent;
            }}
            {get_unified_scrollbar_style(8)}
        """)

        self.content_widget = QWidget()
        self.content_widget.setStyleSheet("background: transparent;")
        self.content_layout = QVBoxLayout(self.content_widget)
        self.content_layout.setContentsMargins(0, 0, 0, 0)
        self.content_layout.setSpacing(0)
        # 空态标签：只建一次，搜索过滤时只切显隐（重建列表不重复创建）
        self._no_result_label = QLabel("", self.content_widget)
        self._no_result_label.setAlignment(Qt.AlignCenter)
        self._no_result_label.setStyleSheet(
            f"color: {Colors.TEXT_MUTED}; {get_font_family_css()} {font_size_css(12)}; padding: 20px;"
        )
        self._no_result_label.hide()
        self.content_layout.addWidget(self._no_result_label)
        # 底部弹性空间，让内容靠上
        self.content_layout.addStretch(1)

        self.scroll_area.setWidget(self.content_widget)

        # 内容层刷不透明实底（启用 Qt 滚动 blit，否则每步全视口重绘）。
        # 必须在 setWidget 之后设置。
        self._apply_content_surface()
        # 连接滚动事件，更新吸顶服务商
        self.scroll_area.verticalScrollBar().valueChanged.connect(self._on_scroll)

        layout.addWidget(self.scroll_area, 1)

    # ── 公有方法 ──────────────────────────────────────

    def set_search_filter(self, text: str):
        """外部设置搜索过滤文本（由标题栏搜索框调用）"""
        self._on_search_changed(text)

    def set_providers_data(
        self,
        provider_models: List[Tuple[str, List[str], bool]],  # (display_name, [models], is_current_provider)
        current_provider: str,
        current_model: str,
        display_to_provider_name: Optional[dict] = None,
        model_notes: Optional[dict] = None,  # 模型名 → 描述文本
    ):
        """设置服务商和模型数据

        provider_models 中的 provider_name 是 display_name（含 " #2" 后缀），
        用于显示和 ModelItem 内部 active 判定。
        display_to_provider_name: 可选映射，display_name → icon_provider_name，
        用于让 ProviderHeader 正确找到服务商图标（PROVIDER_ICONS 不识别后缀）。

        数据未变时直接返回：卡片每次打开都会全量灌一次数据，重建 13 组标题 +
        51 个 ModelItem（含 51 次能力解析与 QSS）实测 17~145ms，用户感知为
        「点开模型选择卡要等」。指纹只覆盖渲染相关输入，命中时重建无副作用。
        """
        fingerprint = (
            tuple((p, tuple(m)) for p, m, _ in provider_models),
            current_provider,
            current_model,
            tuple(sorted((display_to_provider_name or {}).items())),
            tuple(sorted((model_notes or {}).items())),
        )
        if fingerprint == self._data_fingerprint and self._all_model_items:
            # 数据未变不重建，但每次打开仍要回到当前选中模型：卡片是复用实例，
            # 用户上次可能手动滚走，重建被跳过时滚动不能再一起跳过。
            self._schedule_scroll_to_active()
            return
        self._data_fingerprint = fingerprint

        # 重置滚动位置，避免重建后旧滚动位置导致吸顶服务商计算错误
        self.scroll_area.verticalScrollBar().setValue(0)
        self._current_provider = current_provider
        self._current_model = current_model
        self._provider_models = [(p, m) for p, m, _ in provider_models]
        self._model_notes = model_notes or {}
        self._display_to_provider_name = display_to_provider_name or {}
        self._model_widgets.clear()
        self._all_model_items.clear()
        self._provider_headers.clear()
        self._active_model_item = None

        # 清空内容区域（空态标签与底部 stretch 只建一次，重建时复用）
        while self.content_layout.count() > 0:
            item = self.content_layout.takeAt(0)
            widget = item.widget()
            if widget is self._no_result_label:
                continue  # 空态标签复用，重建后重新加入布局
            if widget:
                widget.deleteLater()
            elif item.layout():
                self._clear_layout(item.layout())

        name_map = display_to_provider_name or {}

        for provider_name, models, is_current_provider in provider_models:
            # 去重（保留首次出现的顺序），防止内部数据积累重复
            seen = set()
            deduped = []
            for m in models:
                key = m.strip().lower()
                if key not in seen:
                    seen.add(key)
                    deduped.append(m)

            # 服务商标题：显示名是 display_name，图标查找用 icon_provider_name
            icon_name = name_map.get(provider_name, provider_name)
            header = ProviderHeader(provider_name, icon_name, self.content_widget)
            self.content_layout.addWidget(header)
            self._provider_headers.append((header, provider_name))

            # 该服务商内最长模型名宽度（模型名固定宽 → 金额列从同一 x 开始对齐比价）
            name_width = _measure_name_width(deduped)

            # 模型列表：一次建全量，搜索过滤只切 setVisible（不重建）
            for model_name in deduped:
                is_active = provider_name == current_provider and model_name == current_model
                note = (model_notes or {}).get(model_name, "") if model_notes else ""
                item = ModelItem(
                    provider_name,
                    model_name,
                    is_active,
                    note,
                    name_width,
                    self.content_widget,
                    caps_provider=name_map.get(provider_name, provider_name),
                )
                if is_active:
                    self._active_model_item = item
                item.clicked.connect(self._on_model_clicked)
                self.content_layout.addWidget(item)
                self._model_widgets.append(item)
                self._all_model_items.append((item, provider_name, model_name))

        # 空态标签与底部弹性空间（各只建一次，重建时复用）
        self.content_layout.addWidget(self._no_result_label)
        self.content_layout.addStretch(1)

        # 应用当前搜索词（只切显隐，不重建）
        self._apply_search_filter()

        self._schedule_scroll_to_active()

    def _schedule_scroll_to_active(self):
        """延迟滚动到当前选中模型（等待布局稳定后再计算位置）"""
        if self._active_model_item is None:
            return
        scroll_target_provider = self._current_provider
        scroll_target_model = self._current_model
        # 使用短名保存避免闭包捕获 self._current_xxx 引用变化
        # 第一次尝试：0延迟，利用下一轮事件循环
        QTimer.singleShot(0, lambda p=scroll_target_provider, m=scroll_target_model: self._deferred_scroll(p, m))
        # 第二次尝试：50ms后，确保布局已完全稳定（首次打开卡片时需要更长时间）
        QTimer.singleShot(50, lambda p=scroll_target_provider, m=scroll_target_model: self._deferred_scroll(p, m))

    def _apply_content_surface(self):
        """内容层不透明实底（滚动 blit 前置条件，视觉与透明时等价）"""
        make_scroll_content_opaque(
            self.content_widget,
            fg=Colors.CARD_BG.format(alpha=255),
            alpha=230,
            backdrop=Colors.CONTENT_BG,
        )

    def refresh_style(self):
        """刷新主题样式"""
        Colors.refresh()
        self._apply_content_surface()
        # 刷新滚动区域样式（含滚动条颜色）
        self.scroll_area.setStyleSheet(f"""
            QScrollArea {{
                border: none;
                background: transparent;
            }}
            QScrollArea > QWidget > QWidget {{
                background: transparent;
            }}
            {get_unified_scrollbar_style(8)}
        """)
        # 强制滚动条重新应用样式表（水平+垂直，确保主题切换后颜色即时生效）
        for sb in (self.scroll_area.verticalScrollBar(), self.scroll_area.horizontalScrollBar()):
            if sb is not None:
                sb_style = sb.style()
                if sb_style is not None:
                    sb_style.unpolish(sb)
                    sb_style.polish(sb)
        # 重刷每个 ModelItem（选中竖条/徽章/名称色跟随主题）
        for item in self._model_widgets:
            item.refresh_style()
        # 空态标签（建一次复用，主题切换时同步颜色）
        if self._no_result_label is not None:
            self._no_result_label.setStyleSheet(
                f"color: {Colors.TEXT_MUTED}; {get_font_family_css()} {font_size_css(12)}; padding: 20px;"
            )
        # 重新触发射信号，让标题栏标签更新颜色
        scroll_pos = self.scroll_area.verticalScrollBar().value()
        self._on_scroll(scroll_pos)

    # ── 内部方法 ──────────────────────────────────────

    def _clear_layout(self, layout):
        while layout.count():
            child = layout.takeAt(0)
            if child.widget():
                child.widget().deleteLater()
            elif child.layout():
                self._clear_layout(child.layout())

    def _scroll_to_item_center(self, item_widget: QWidget):
        """滚动滚动区域，使指定 item 居中显示"""
        scrollbar = self.scroll_area.verticalScrollBar()
        item_y = item_widget.pos().y()
        item_half = item_widget.height() // 2
        view_half = self.scroll_area.viewport().height() // 2
        target_scroll = item_y + item_half - view_half
        target_scroll = max(0, min(target_scroll, scrollbar.maximum()))
        scrollbar.setValue(target_scroll)

    def _deferred_scroll(self, provider_name: str, model_name: str):
        """延迟滚动：先处理事件确保布局稳定，再计算位置滚动"""
        # 先处理所有待处理的布局事件
        QApplication.processEvents()
        self._scroll_to_model(provider_name, model_name)

    def _scroll_to_model(self, provider_name: str, model_name: str):
        """根据服务商名和模型名找到对应 widget 并滚动居中（隐藏项不滚）"""
        for item, prov, model in self._all_model_items:
            if prov == provider_name and model == model_name:
                if item.isHidden():
                    return
                # 确保 item 已经有效布局（pos().y() 可能为 0，此时滚动无意义）
                if self.scroll_area.verticalScrollBar().maximum() > 0:
                    self._scroll_to_item_center(item)
                return

    def _on_scroll(self, value):
        """滚动条变化时更新吸顶服务商"""
        self._update_sticky_header()

    def _update_sticky_header(self):
        """根据当前滚动位置，发射当前吸顶服务商名称"""
        if not self._provider_headers:
            self.stickyProviderChanged.emit("")
            return

        scroll_pos = self.scroll_area.verticalScrollBar().value()

        # 找到最后一个被滚过顶部的服务商（隐藏标题不参与吸顶）
        sticky_name = None
        for header_widget, provider_name in self._provider_headers:
            if header_widget.isHidden():
                continue
            if header_widget.y() - scroll_pos <= 0:
                sticky_name = provider_name
            else:
                break

        self.stickyProviderChanged.emit(sticky_name or "")

    def _on_search_changed(self, text: str):
        """搜索文本变化时刷新列表（150ms 防抖）"""
        self._pending_search_text = text.strip().lower()
        self._search_timer.start()

    def _do_rebuild(self):
        """防抖到期后应用搜索过滤（不重建列表：widget 一次建好，只切显隐）"""
        new_text = self._pending_search_text
        if new_text == self._search_text:
            return  # 同词重复不重刷
        self._search_text = new_text
        self._apply_search_filter()

    def _apply_search_filter(self):
        """按当前 ``_search_text`` 过滤已建好的条目（不重建 widget）

        - 模型项：匹配则 setVisible，不匹配隐藏；
        - 服务商标题：该组有可见项才显示；
        - 空态标签：仅搜索词非空且总可见数为 0 时显示；
        - 过滤后滚动条归零，并重算吸顶服务商。
        """
        q = self._search_text
        visible_by_provider = {}
        total_visible = 0
        for item, provider_name, model_name in self._all_model_items:
            matched = (not q) or (q in model_name.lower())
            item.setVisible(matched)
            if matched:
                visible_by_provider[provider_name] = visible_by_provider.get(provider_name, 0) + 1
                total_visible += 1

        for header, provider_name in self._provider_headers:
            header.setVisible(visible_by_provider.get(provider_name, 0) > 0)

        if self._no_result_label is not None:
            show_empty = bool(q) and total_visible == 0
            self._no_result_label.setText(f'未找到匹配 "{q}" 的模型')
            self._no_result_label.setVisible(show_empty)

        self.scroll_area.verticalScrollBar().setValue(0)
        self._update_sticky_header()

    def _on_model_clicked(self, provider_name: str, model_name: str):
        """模型被点击"""
        self.modelSelected.emit(provider_name, model_name)
