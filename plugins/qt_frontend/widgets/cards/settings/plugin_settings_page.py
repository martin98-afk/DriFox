# -*- coding: utf-8 -*-
"""插件设置主从页：左侧插件清单（全部插件，含无配置项）+ 右侧详情。

设计目标（2026-11-07）：
- 列表的原子单位是「插件」，不是「配置卡」。原来所有 config_schema 自动卡平铺在
  一列，插件多了只能靠滚动找，且不同插件的同名配置块无法区分。
- 无 config_schema 的插件也要出现：它们的权限（manifest.capabilities）与关于
  信息同样需要可查，只是配置 tab 显示空态。
- 详情三页签：配置 / 权限 / 关于。配置表单复用 PluginConfigForm，与折叠卡同一套
  渲染与保存逻辑。
- 搜索覆盖插件名、描述、配置字段 label、能力 id；待配置（必填缺失）置顶。

插件自行注册的一级设置大 tab（register_settings_tab）不在此页范围，保持原机制。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, List, Optional

from PyQt5.QtCore import QEvent, QSignalBlocker, QSize, Qt, QTimer, QUrl, pyqtSignal
from PyQt5.QtGui import QDesktopServices, QIcon, QPixmap
from PyQt5.QtWidgets import (
    QBoxLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from ....qt.controls import (
    BodyLabel,
    CaptionLabel,
    ComboBox,
    HyperlinkButton,
    PushButton,
    SearchLineEdit,
    SegmentedWidget,
    StrongBodyLabel,
)
from ....qt.config import isDarkTheme

from loguru import logger

from drifox_zero.capabilities.catalog import expand, get as capability_spec
from ....dependencies import plugin_display
from drifox_zero.kernel import COMPONENT_ORDER
from ....dependencies import config_schemas
from ....utils.design_tokens import Colors, set_style_sheet_if_changed
from ....utils.scroll_tuning import install_fast_wheel, scroll_wheel_to
from .plugin_config_form import PluginConfigForm, evaluate_config_status
from .plugin_components_card import _component_display_name

# 同一帧内的输入合并，连续键入时按最新条件刷新。
_SEARCH_DEBOUNCE_MS = 16
_LIST_WIDTH = 252
_STATUS_FILTERS = {
    "configured": "有配置", "todo": "待配置", "runtime": "运行异常", "model": "涉及模型", "none": "无配置", "all": "全部",
}
_RUNTIME_TEXT = {
    "discovered": "已发现，尚无加载回执", "loading": "加载中", "partial": "部分已确认",
    "active": "已加载", "retained": "仍用旧版", "degraded": "降级运行", "failed": "加载失败",
    "cleanup_failed": "清理未完成", "blocked": "已拦截", "stopped": "已停止",
    "stopping": "正在停止", "disabled": "组件已停用", "unknown": "未确认",
}
_ISSUE_NAMES = {
    "manifest": "插件清单", "dispatch": "宿主调度", "legacy_sdk": "旧版 SDK", "processes": "后台进程",
    "contributions": "贡献项", "capabilities": "能力订阅", "events": "事件订阅", "windows": "窗口服务",
    "executors": "执行器",
}
# 「涉及模型」判定：声明这些能力即视为运行期会取用大模型。
# model.metadata / model.schema 只是读元数据与工具 schema，不消耗 token，不计入。
_MODEL_USE_CAPS = frozenset(
    {"model.config", "model.config_for", "model.complete", "model.set", "provider.list", "model.enumerate"}
)
# 类型下拉最多直接可见的档位数，超出滚动（默认 -1 会按屏幕高度撑满）
_TYPE_COMBO_MAX_VISIBLE_ITEMS = 10
_STATE_RANK = {"missing": 0, "unconfigured": 1, "ok": 1, "none": 3}
_LEVEL_CN = {"low": "低", "medium": "中", "high": "高", "none": "无"}


# 面向用户的短标题。等级与完整说明仍由能力发布方提供。
_PERMISSION_TITLES = {
    "plugin.config.read": "读取这个插件的设置",
    "plugin.config.write": "修改这个插件的设置",
    "storage.data_dir": "获取插件数据目录的位置",
    "ui.notify": "在应用内显示通知",
    "ui.icons": "使用当前主题的图标",
    "ui.events": "接收和发送界面事件，例如切换主题或对话报错",
    "ui.card.show": "显示悬浮卡片",
    "file.open": "打开本地文件，或接管文件的打开方式",
    "task.background": "在后台运行任务",
    "window.workbench": "访问工作台页面，打开、更新或关闭插件的标签页",
    "window.host": "访问应用主窗口",
    "window.current": "获取当前窗口的会话、项目和工作目录等信息",
    "input.read": "读取输入框里的文字和附件列表",
    "input.write": "向输入框写入文字",
    "input.suggest": "在空输入框中显示可采纳的推荐",
    "provider.list": "查看供应商和模型数量，不含密钥和网址",
    "model.enumerate": "查看可选模型和支持的功能",
    "model.config": "读取完整模型配置，包括明文 API 密钥",
    "model.config_for": "查找并读取指定模型的配置，包括明文 API 密钥",
    "config.read": "读取应用的非敏感设置，不含密钥",
    "tool.read": "查看已注册工具的信息",
    "session.read": "读取会话编号和消息记录",
    "session.send": "发送消息并发起对话，可能产生模型费用",
    "engine.session": "创建对话，可能产生模型费用",
    "net.http": "向网络发送请求，可能将数据发往外部",
}


def _permission_description(cap: str) -> tuple[str, str]:
    """按宿主目录解析服务声明和通配符，未登记的权限不能等同于无风险。"""
    spec = capability_spec(cap)
    if spec is not None:
        return spec.level.value, spec.summary
    if cap == "*" or cap.endswith(".*"):
        names = expand([cap])
        if names:
            levels = {spec.level.value for name in names if (spec := capability_spec(name)) is not None}
            highest = next((level for level in ("high", "medium", "low", "none") if level in levels), "unknown")
            return highest, f"包含 {len(names)} 项能力，标记显示其中最高的风险等级。"
    return "unknown", "在当前版本的能力目录中找不到这项权限。"


@dataclass
class PluginEntry:
    """列表条目：插件快照 + 配置状态（构建时算一次，避免每帧读盘）"""

    info: Any
    enabled: bool
    state: str = "none"
    missing: List[str] = field(default_factory=list)
    has_schema: bool = False
    components: List[str] = field(default_factory=list)
    # 插件通过 register_settings_card 注册的自定义设置卡（非 config_schema 自动卡）。
    # 它们比自动表单更贴合插件语义（如 git-panel 的多行提示词编辑器），详情页优先渲染。
    custom_cards: List[Any] = field(default_factory=list)
    # 运行期是否取用大模型（按 manifest capabilities 推断，见 _MODEL_USE_CAPS）
    uses_model: bool = False
    runtime: dict = field(default_factory=dict)
    schema: Any = None
    _search_text: str | None = field(default=None, init=False, repr=False, compare=False)

    @property
    def runtime_problem(self) -> bool:
        return self.runtime.get("state") in ("failed", "degraded", "blocked", "cleanup_failed")

    @property
    def status_text(self) -> str:
        intent = "已启用" if self.enabled else "已停用"
        state = self.runtime.get("state")
        if not state or (not self.enabled and state == "stopped"):
            return intent
        return f"{intent} · {_RUNTIME_TEXT[state]}"

    @property
    def needs_config(self) -> bool:
        # 旧插件的文本字段全空只能说明尚未填写，不能据此判定缺少必填项。
        return self.state == "missing"

    @property
    def list_status(self) -> str:
        status = self.status_text
        if self.runtime_problem:
            status += " · 运行异常"
        if self.needs_config:
            status += " · 待配置"
            if self.missing:
                status += "（缺少" + "、".join(self.missing) + "）"
        elif self.state == "unconfigured":
            status += " · 文本项未填写"
        return status

    @property
    def has_config(self) -> bool:
        return self.has_schema or bool(self.custom_cards)

    @property
    def sections(self) -> list[str]:
        routes = []
        if self.has_config:
            routes.append("config")
        if self.info.manifest.get("capabilities"):
            routes.append("perms")
        return [*routes, "about"]

    def matches(self, keyword: str) -> bool:
        if not keyword:
            return True
        # 一轮刷新只索引静态展示字段。状态按当前值匹配，配置值不进索引。
        if self._search_text is None:
            self._search_text = self._build_search_text()
        index = self._search_text
        if keyword in index:
            return True
        status = self.list_status.casefold()
        return all(word in index or word in status for word in keyword.split())

    def _build_search_text(self) -> str:
        info = self.info
        terms = [plugin_display.plugin_display_name(info.manifest), info.name, info.description, *self.components]
        keywords = info.manifest.get("keywords")
        if isinstance(keywords, list):
            terms.extend(word for word in keywords if isinstance(word, str))
        if self.runtime.get("state") == "blocked":
            terms.append(self.runtime.get("reason"))
        terms.extend(info.manifest.get("capabilities") or [])
        terms.extend(card.title for card in self.custom_cards)
        schema = self.schema
        if schema is not None:
            terms.append(schema.title)
            for item in schema.form_fields:
                terms.extend((item.label, item.key, item.description, item.collapsed_group))
        # 可把插件名、字段名分开输入，例如「语音 Key」。不索引用户填写的值。
        return "\n".join(str(text).casefold() for text in terms if text)


class _PluginListRow(QWidget):
    """插件列表行：状态点 + 图标 + 名称（单行，参考服务商列表）；点击切换右侧详情。

    红点提示缺少必填项或运行异常，灰点表示停用。悬停或使用读屏可查看具体原因。
    """

    clicked = pyqtSignal(str)  # plugin_name
    navigate = pyqtSignal(str, int)

    def __init__(self, entry: PluginEntry, parent=None):
        super().__init__(parent)
        self._entry = entry
        self.setObjectName("pluginListRow")
        # QWidget 子类默认不绘制样式表背景：不设 WA_StyledBackground 时
        # #pluginListRow 的 background/border-left 全部不生效（选中态看不见）
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        title = plugin_display.plugin_display_name(entry.info.manifest)
        self.setAccessibleName(title)
        self.setMinimumHeight(40)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 4, 10, 4)
        layout.setSpacing(10)

        self._dot = QLabel(self)
        self._dot.setFixedSize(8, 8)
        policy = self._dot.sizePolicy()
        policy.setRetainSizeWhenHidden(True)
        self._dot.setSizePolicy(policy)
        layout.addWidget(self._dot, 0, Qt.AlignVCenter)

        self._icon = QLabel(self)
        self._icon.setFixedSize(24, 24)
        self.refresh_icon()
        layout.addWidget(self._icon, 0, Qt.AlignVCenter)

        self._name = BodyLabel(title, self)
        self._name.setObjectName("pluginRowName")
        layout.addWidget(self._name, 1)

        _font_px(self._name, 0)
        self.update_entry(entry.state, entry.missing)
        self._apply_style()

    def _apply_style(self) -> None:
        # 选中底色由列表共用的主题指示器绘制，切换时不再刷新子控件样式。
        set_style_sheet_if_changed(
            self,
            "#pluginListRow { background: transparent; border: 1px solid transparent;"
            " border-radius: 10px; }"
            f"#pluginListRow:hover {{ background: {Colors.HOVER_BG}; }}"
            f"#pluginListRow:focus {{ border-color: {Colors.TEXT_ACCENT}; }}"
        )

    def refresh_icon(self) -> None:
        """主题深浅切换后按对应侧重解码图标（构造时烧死的 pixmap 不跟主题）"""
        # 配色或字号变化时，同一图标沿用标签中的像素。重载或换屏后重新解码。
        path = _plugin_icon_path(self._entry.info)
        key = (path, self._icon.devicePixelRatioF())
        if path and self.__dict__.get("_icon_source") == key:
            return
        pix = _plugin_icon(self._entry.info, 24)
        self._icon_source = key if pix is not None else None
        if pix is not None:
            self._icon.setPixmap(pix)
        else:
            self._icon.clear()

    def bind_entry(self, entry: PluginEntry) -> None:
        self._entry = entry
        self._icon_source = None  # 热更新可能原地替换同名图标
        title = plugin_display.plugin_display_name(entry.info.manifest)
        if self._name.text() != title:
            self._name.setText(title)
            self.setAccessibleName(title)
        self.update_entry(entry.state, entry.missing)

    def update_entry(self, state: str, missing: list) -> None:
        """配置保存后刷新状态点（不重建行，避免搜索框丢焦点）"""
        self._entry.state = state
        self._entry.missing = missing
        style = f"background: {_state_color(self._entry)}; border-radius: 4px;"
        if self._dot.styleSheet() != style:
            self._dot.setStyleSheet(style)
        self._dot.setVisible(self._entry.needs_config or not self._entry.enabled or self._entry.runtime_problem)

        status = self._entry.list_status
        self.setAccessibleDescription(status)
        self.setToolTip(f"{self._name.text()} · {status}")

    def keyPressEvent(self, event) -> None:
        if event.modifiers() == Qt.NoModifier and event.key() in (Qt.Key_Up, Qt.Key_Down, Qt.Key_Home, Qt.Key_End):
            self.navigate.emit(self._entry.info.name, event.key())
            event.accept()
            return
        if event.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
            self.clicked.emit(self._entry.info.name)
            event.accept()
            return
        super().keyPressEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self.clicked.emit(self._entry.info.name)
        super().mouseReleaseEvent(event)


class _KeyValueRow(QWidget):
    """关于页键值行：label 次要色定宽，值可选中复制"""

    def __init__(self, key: str, value: str, parent=None):
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 5, 0, 5)
        layout.setSpacing(16)
        label = CaptionLabel(key, self)
        label.setObjectName("kvLabel")
        label.setFixedWidth(104)
        label.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        val = BodyLabel(value or "-", self)
        val.setTextFormat(Qt.PlainText)
        val.setObjectName("kvValue")
        val.setWordWrap(True)
        val.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(label, 0, Qt.AlignLeft | Qt.AlignTop)
        layout.addWidget(val, 1)


class _SectionTitle(QLabel):
    """关于页分组小标题：小字号 + 次要色 + 上方留白"""

    def __init__(self, text: str, parent=None):
        super().__init__(text, parent)
        self.setObjectName("sectionTitle")
        _font_px(self, 0)
        self.setStyleSheet(self.styleSheet() + "font-weight: 600; padding: 12px 0 4px 0;")


def _h_line(parent: QWidget) -> QFrame:
    """1px 分隔线（关于页分组之间）"""
    line = QFrame(parent)
    line.setFixedHeight(1)
    line.setObjectName("pluginSectionDivider")
    return line


class _EmptyHint(QWidget):
    """空态提示：一句结论 + 一句操作建议。"""

    def __init__(self, title: str, detail: str = "", parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 32, 24, 32)
        layout.setSpacing(6)
        title_label = BodyLabel(title, self)
        title_label.setObjectName("emptyTitle")
        layout.addWidget(title_label, 0, Qt.AlignCenter)
        if detail:
            hint = CaptionLabel(detail, self)
            hint.setObjectName("emptyDetail")
            hint.setWordWrap(True)
            hint.setAlignment(Qt.AlignCenter)
            layout.addWidget(hint, 0, Qt.AlignCenter)
        layout.addStretch(1)


def _apply_font(widget: QWidget) -> None:
    """对齐设置页全局字号（新构造的表单不在启动期 apply 范围内）"""
    try:
        from ....utils.design_tokens import apply_font_size_to_widget, get_ui_font_size

        apply_font_size_to_widget(widget, get_ui_font_size())
    except Exception:
        pass


def _font_px(widget: QWidget, delta: int) -> None:
    """在全局字号基础上偏移（层级用：标题放大、辅助文字缩小）

    若局部 QSS 指定了 font-size，setFont 会被覆盖，只能写 stylesheet。
    """
    try:
        from ....utils.design_tokens import get_ui_font_size, scale_font_size

        px = scale_font_size(max(9, get_ui_font_size() + delta))
        # 颜色与字号一次写入，避免主题刷新中先清空文字色、随后再逐行补色。
        role = _PAINT_RULES.get(widget.objectName())
        color = Colors.TEXT_PRIMARY if role == "primary" else Colors.TEXT_SECONDARY if role == "secondary" else ""
        prefix = f"color: {color};" if color else ""
        set_style_sheet_if_changed(widget, f"{prefix}font-size: {px}px;")
    except Exception:
        pass


# 标签 objectName → 主题色角色（只处理登记过的标签，避免误伤徽章/链接）
_PAINT_RULES = {
    "pluginRowName": "primary",
    "detailTitle": "primary",
    "detailMeta": "secondary",
    "detailBlocked": "error",
    "fieldLabel": "primary",
    "missingConfig": "error",
    "kvLabel": "secondary",
    "kvValue": "primary",
    "sectionTitle": "primary",
    "aboutDescription": "secondary",
    "resultCount": "secondary",
    "emptyTitle": "primary",
    "emptyDetail": "secondary",
    "permCap": "secondary",
    "permSummary": "primary",
}


def _detail_frame_css() -> str:
    """详情面板背景/边框：每次调用重读 Colors token（主题切换后重算）"""
    return (
        f"#pluginDetailFrame {{ background: {Colors.CARD_BG.format(alpha=140)};"
        f" border: none; border-radius: 0; }}"
        f"QFrame#pluginSectionDivider {{ background: {Colors.DIVIDER_COLOR}; border: none; }}"
    )

def _paint_theme_colors(root: QWidget) -> None:
    """把页面内文字统一成当前主题色

    按 objectName 显式设置主次文字色，并保留各标签已有字号（分组标题固定 12px）。
    """
    try:
        from ....utils.design_tokens import Colors

        palette = {
            "primary": Colors.TEXT_PRIMARY,
            "secondary": Colors.TEXT_SECONDARY,
            "muted": Colors.TEXT_MUTED,
            "error": Colors.ERROR,
        }
        import re

        hint_css = PluginConfigForm.hint_style_sheet()
        for label in root.findChildren(QLabel):
            name = label.objectName()
            if name == "configHint":
                set_style_sheet_if_changed(label, hint_css)
                continue
            if name == "permBadge":
                color = getattr(Colors, label.property("colorToken"))
                set_style_sheet_if_changed(label, f"color: {color}; border: 1px solid {color}; border-radius: 4px;")
                continue
            role = _PAINT_RULES.get(name)
            if not role:
                continue
            # 已写好颜色的标题和列表行不用重复拼接样式。
            css = label.styleSheet()
            prefix = f"color: {palette[role]};"
            if not css.startswith(prefix):
                label.setStyleSheet(prefix + re.sub(r"color:\s*[^;]+;", "", css))
    except Exception:
        pass


def _plugin_icon_path(info):
    try:
        cfg = getattr(info, "icon_config", None)
        return cfg.get("dark" if isDarkTheme() else "light") if cfg else None
    except Exception:
        return None


def _plugin_icon(info: Any, size: int) -> Optional[QPixmap]:
    """插件图标 → 指定尺寸 pixmap；缺失/解析失败返回 None（不留空图标框）"""
    try:
        path = _plugin_icon_path(info)
        if not path:
            return None
        pix = QIcon(str(path)).pixmap(size, size)
        return pix if not pix.isNull() else None
    except Exception:
        return None


def _state_color(entry: PluginEntry) -> str:
    if entry.runtime_problem or entry.needs_config:
        return Colors.ERROR
    if not entry.enabled:
        return Colors.TEXT_MUTED
    return Colors.SUCCESS


class _FlexSegmented(SegmentedWidget):
    """详情页页签：默认按每项 _ITEM_PREF_W 排布，空间不足时回落到文字宽被压缩。

    Pivot 默认 sizeHint = item 文字宽之和，三个两字页签挤成窄条；
    这里抬高 sizeHint 让默认更宽松，最小尺寸仍是文字宽（外层布局可压到该下限）。
    """

    _ITEM_PREF_W = 58

    def sizeHint(self):
        s = super().sizeHint()
        preferred = self._ITEM_PREF_W * max(1, len(self.items))
        return QSize(max(s.width(), preferred), s.height())


class _PluginDetailView(QWidget):
    """右侧详情：插件头部 + 配置 / 权限 / 关于 三页签。"""

    configChanged = pyqtSignal(object)  # PluginEntry：字段保存后状态变化
    retryRequested = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._entry: Optional[PluginEntry] = None
        self._form: Optional[PluginConfigForm] = None

        layout = QVBoxLayout(self)
        # 顶部不留空白：详情图标与左栏标题行同一水平线（顶到顶）
        layout.setContentsMargins(24, 3, 18, 14)
        layout.setSpacing(20)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(10)
        self._icon = QLabel(self)
        self._icon.setFixedSize(32, 32)
        header.addWidget(self._icon, 0, Qt.AlignVCenter)
        title_box = QVBoxLayout()
        title_box.setContentsMargins(0, 0, 0, 0)
        title_box.setSpacing(1)
        self._title = StrongBodyLabel("", self)
        self._title.setObjectName("detailTitle")
        self._title.setWordWrap(True)
        self._meta = CaptionLabel("", self)
        self._meta.setObjectName("detailMeta")
        self._meta.setWordWrap(True)
        title_box.addWidget(self._title)
        title_box.addWidget(self._meta)
        header.addLayout(title_box, 1)

        self._seg = _FlexSegmented(self)
        self._seg.addItem("config", "配置")
        self._seg.addItem("perms", "权限")
        self._seg.addItem("about", "关于")
        self._seg.currentItemChanged.connect(self._on_segment_changed)
        header.addWidget(self._seg, 0, Qt.AlignRight | Qt.AlignVCenter)
        layout.addLayout(header)

        self._blocked = CaptionLabel("", self)
        self._blocked.setObjectName("detailBlocked")
        self._blocked.setTextFormat(Qt.PlainText)
        self._blocked.setWordWrap(True)
        self._blocked.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self._blocked.hide()
        layout.addWidget(self._blocked)

        self._stack = QStackedWidget(self)
        self._stack.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        layout.addWidget(self._stack, 1)

        self._pages = {
            "config": self._make_scroll_page(),
            "perms": self._make_scroll_page(),
            "about": self._make_scroll_page(),
        }
        for page in self._pages.values():
            self._stack.addWidget(page)

    @staticmethod
    def _make_scroll_page() -> QScrollArea:
        area = QScrollArea()
        area.setWidgetResizable(True)
        install_fast_wheel(area)
        area.setFrameShape(QFrame.NoFrame)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        area.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        return area

    def show_entry(self, entry: PluginEntry) -> None:
        self._entry = entry
        info = entry.info
        self._title.setText(plugin_display.plugin_display_name(info.manifest))
        source = "内置" if info.is_system else "用户"
        if getattr(info, "overridden_by", "") == "system":
            source += "（覆盖内置版）"
        self._meta.setText(f"v{info.version} · {source} · {entry.status_text}")
        reason = entry.runtime.get("reason", "") if entry.runtime.get("state") == "blocked" else ""
        self._blocked.setToolTip(reason)
        # 头部只给摘要，避免多条冲突挤占配置区。「关于」保留完整诊断。
        if len(reason) > 100:
            reason = reason[:96] + "… 详见「关于」。"
        elif reason and reason == getattr(info, "deps_conflict_reason", ""):
            reason += "请到插件市场检查更新。"
        self._blocked.setText(reason)
        self._blocked.setVisible(bool(reason))
        _font_px(self._title, 3)
        _font_px(self._meta, -1)
        pix = _plugin_icon(info, 32)
        self._icon.clear()
        if pix is not None:
            self._icon.setPixmap(pix)

        self._set_page("config", self._build_config_page(entry))
        self._set_page("perms", self._build_perms_page(entry))
        self._set_page("about", self._build_about_page(entry))
        self._rebuild_segments(entry.sections)
        _apply_font(self)
        _paint_theme_colors(self)

    def refresh_theme(self) -> None:
        from ....utils.theme_style import refresh_page_theme

        if self._entry and self._entry.custom_cards:
            body = self._pages["config"].widget()
            if body is not None:
                for card in body.findChildren(QWidget, options=Qt.FindChildOption.FindDirectChildrenOnly):
                    refresh_page_theme(card)
        self.refresh_icon()

    def refresh_icon(self) -> None:
        """主题深浅切换后按对应侧重解码头部图标"""
        if self._entry is None:
            return
        pix = _plugin_icon(self._entry.info, 32)
        if pix is not None:
            self._icon.setPixmap(pix)
        else:
            self._icon.clear()

    def _rebuild_segments(self, routes: list[str]) -> None:
        if list(self._seg.items) != routes:
            self._seg.clear()
            for key, text in (("config", "配置"), ("perms", "权限"), ("about", "关于")):
                if key in routes:
                    self._seg.addItem(key, text)
        first = routes[0]
        self._seg.setCurrentItem(first)
        self._stack.setCurrentWidget(self._pages[first])
        # sizeHint 随页签数量变化，需让父布局重算（否则沿用旧宽度）
        self._seg.updateGeometry()

    def clear_entry(self) -> None:
        """当前插件卸载后，即使没有后续选中项也要释放其设置卡。"""
        self._entry = self._form = self._missing_hint = None
        self._search_cards = {}
        self._icon.clear()
        for key in self._pages:
            self._set_page(key, None)

    def _set_page(self, key: str, widget: QWidget | None) -> None:
        area = self._pages[key]
        old = area.takeWidget()
        if old is not None:
            old.deleteLater()
        if widget is not None:
            area.setWidget(widget)
            # setWidget 会自动开启系统底色，遮住详情面板的主题背景。
            widget.setAutoFillBackground(False)

    def _on_segment_changed(self, key: str) -> None:
        area = self._pages.get(key)
        if area is not None:
            self._stack.setCurrentWidget(area)

    def current_scroll(self) -> QScrollArea:
        """当前页签的滚动区（详情头部空白处的滚轮要转给它）。"""
        return self._stack.currentWidget()

    # ── 配置页 ────────────────────────────────────────────

    def _build_config_page(self, entry: PluginEntry) -> QWidget:
        self._form = self._missing_hint = None
        self._search_cards = {}
        if entry.custom_cards:
            return self._build_custom_cards_page(entry)
        schema = config_schemas.get(entry.info.name)
        if schema is None:
            return _EmptyHint(
                "此插件没有可配置项",
                "插件可在 manifest 的 config_schema 里声明字段，宿主会自动生成配置表单。",
            )
        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setContentsMargins(2, 4, 8, 12)
        layout.setSpacing(6)
        self._missing_hint = CaptionLabel(body)
        self._missing_hint.setWordWrap(True)
        self._missing_hint.setObjectName("missingConfig")
        layout.addWidget(self._missing_hint)
        self._update_missing_hint(entry)
        form = PluginConfigForm(entry.info.name, body)
        form.valueChanged.connect(lambda _k, _e=entry: self._on_value_changed(_e))
        self._form = form
        layout.addWidget(form)
        layout.addWidget(CaptionLabel("自动保存", body))
        layout.addStretch(1)
        return body

    def _build_custom_cards_page(self, entry: PluginEntry) -> QWidget:
        """插件自带设置卡：按注册顺序实例化，默认展开（详情页即配置面）"""
        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setContentsMargins(2, 4, 8, 12)
        layout.setSpacing(8)
        for info in entry.custom_cards:
            try:
                card = info.widget_class(parent=body)
                _apply_font(card)
            except Exception as e:  # noqa: BLE001 - 单卡失败不拖垮详情页
                logger.warning(f"[PluginSettingsPage] 自定义设置卡构建失败 {info.card_id}: {e}")
                continue
            # ExpandSettingCard 默认折叠；详情页里展开，避免「点开插件还要再点一次」
            try:
                if hasattr(card, "setExpand") and not getattr(card, "isExpand", False):
                    card.setExpand(True)
            except Exception:
                pass
            self._search_cards[info.card_id] = card
            layout.addWidget(card)
            # SystemCardFrame 基类构造时 setVisible(False)（平时由 CardManager 管显隐）；
            # 详情页内嵌没有 CardManager，不显式显示就会整页空白。
            if not card.isVisible():
                card.show()
        if layout.count() == 0:
            layout.addWidget(_EmptyHint("此插件的自定义设置卡加载失败", "可尝试重载插件或查看日志。"))
        layout.addStretch(1)
        return body

    def _on_value_changed(self, entry: PluginEntry) -> None:
        """字段保存后刷新条目状态（列表行不重建，避免焦点丢失）"""
        state, missing = evaluate_config_status(entry.info.name)
        entry.state = state
        entry.missing = missing
        if self._entry is entry:
            self._update_missing_hint(entry)
        self.configChanged.emit(entry)

    def _update_missing_hint(self, entry: PluginEntry) -> None:
        if self._missing_hint is not None:
            self._missing_hint.setText(f"待填写：{'、'.join(entry.missing)}")
            self._missing_hint.setVisible(bool(entry.missing))

    # ── 权限页 ────────────────────────────────────────────

    def _build_perms_page(self, entry: PluginEntry) -> QWidget:
        caps = [str(c) for c in (entry.info.manifest.get("capabilities") or [])]
        if not caps:
            return _EmptyHint(
                "此插件未声明任何能力",
                "此插件没有申请使用 DriFox 提供的能力。",
            )
        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setContentsMargins(2, 4, 8, 12)
        layout.setSpacing(6)
        header = CaptionLabel(f"插件声明了 {len(caps)} 项权限，左侧标记表示风险等级。", body)
        header.setWordWrap(True)
        layout.addWidget(header)
        for cap in caps:
            level, summary = _permission_description(cap)
            level_cn = _LEVEL_CN.get(level, "未知")
            color_token = {"high": "ERROR", "medium": "WARNING", "low": "SUCCESS"}.get(str(level).lower(), "TEXT_MUTED")
            row = QWidget(body)
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(0, 3, 0, 3)
            row_layout.setSpacing(10)
            badge = CaptionLabel(level_cn, row)
            badge.setMinimumWidth(max(34, badge.sizeHint().width() + 10))
            badge.setAccessibleName(f"风险等级：{level_cn}")
            badge.setAlignment(Qt.AlignCenter)
            badge.setObjectName("permBadge")
            badge.setProperty("colorToken", color_token)
            row_layout.addWidget(badge, 0, Qt.AlignTop)
            text_box = QVBoxLayout()
            text_box.setContentsMargins(0, 0, 0, 0)
            text_box.setSpacing(1)
            hint = BodyLabel(_PERMISSION_TITLES.get(cap, summary), row)
            hint.setObjectName("permSummary")
            hint.setTextFormat(Qt.PlainText)
            hint.setWordWrap(True)
            hint.setToolTip(summary)
            text_box.addWidget(hint)
            cap_label = CaptionLabel(cap, row)
            cap_label.setObjectName("permCap")
            cap_label.setTextFormat(Qt.PlainText)
            cap_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
            cap_label.setWordWrap(True)
            text_box.addWidget(cap_label)
            row_layout.addLayout(text_box, 1)
            layout.addWidget(row)
        layout.addStretch(1)
        return body

    # ── 关于页 ────────────────────────────────────────────

    def _build_about_page(self, entry: PluginEntry) -> QWidget:
        info = entry.info
        manifest = info.manifest
        author = manifest.get("author") or {}
        if isinstance(author, dict):
            author_name = str(author.get("name") or "")
            author_url = str(author.get("url") or "")
        else:
            author_name, author_url = str(author), ""
        home = author_url or str(manifest.get("homepage") or manifest.get("repository") or "")

        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setContentsMargins(0, 4, 12, 16)
        layout.setSpacing(3)

        # 描述独立成段：不塞进键值行，避免长描述把两列撑歪
        desc = BodyLabel(info.description or "此插件未提供描述", body)
        desc.setObjectName("aboutDescription")
        desc.setWordWrap(True)
        layout.addWidget(desc)

        layout.addWidget(_SectionTitle("基本信息", body))
        layout.addWidget(_h_line(body))
        layout.addWidget(_KeyValueRow("许可证", str(manifest.get("license") or "未声明"), body))
        if entry.components:
            components = "、".join(_component_display_name(comp) for comp in entry.components)
            layout.addWidget(_KeyValueRow("组件", components, body))

        if entry.runtime:
            status = entry.runtime
            if status.get("reason"):
                layout.addWidget(_KeyValueRow("运行说明", status["reason"], body))
            groups: dict[str, list[str]] = {}
            for key, state in status["components"].items():
                groups.setdefault(state, []).append(_component_display_name(key))
            for state, names in groups.items():
                layout.addWidget(_KeyValueRow(_RUNTIME_TEXT[state], "、".join(names), body))
            for key, reason in status["issues"].items():
                title = _ISSUE_NAMES.get(key) or _component_display_name(key)
                layout.addWidget(_KeyValueRow("异常原因", f"{title}：{reason}", body))
            if status["state"] in ("failed", "degraded", "cleanup_failed"):
                cleanup = status["state"] == "cleanup_failed"
                retry = PushButton("重试清理" if cleanup else "重试加载", body)
                retry.clicked.connect(lambda: self.retryRequested.emit(info.name))
                layout.addWidget(retry, 0, Qt.AlignLeft)

        if author_name or home:
            layout.addWidget(_SectionTitle("作者与来源", body))
            layout.addWidget(_h_line(body))
            if author_name:
                layout.addWidget(_KeyValueRow("作者", author_name, body))
            if home:
                home_row = QWidget(body)
                hh = QHBoxLayout(home_row)
                hh.setContentsMargins(0, 3, 0, 3)
                hh.setSpacing(16)
                home_lbl = CaptionLabel("主页", home_row)
                home_lbl.setFixedWidth(104)
                home_lbl.setObjectName("kvLabel")
                hh.addWidget(home_lbl, 0, Qt.AlignTop)
                link = HyperlinkButton(home, "访问主页", home_row)
                link.setToolTip(home)
                hh.addWidget(link, 0, Qt.AlignLeft)
                hh.addStretch(1)
                layout.addWidget(home_row)

        layout.addWidget(_SectionTitle("兼容性", body))
        layout.addWidget(_h_line(body))
        layout.addWidget(_KeyValueRow("API 版本", str(manifest.get("api_version", "-")), body))
        layout.addWidget(_KeyValueRow("最低宿主", str(manifest.get("min_host_version", "-")), body))

        layout.addWidget(_SectionTitle("本地位置", body))
        layout.addWidget(_h_line(body))
        layout.addWidget(_KeyValueRow("插件目录", str(getattr(info, "path", "")), body))

        btn_row = QHBoxLayout()
        btn_row.setContentsMargins(0, 14, 0, 0)
        btn_row.setSpacing(8)
        open_btn = PushButton("打开插件目录", body)
        open_btn.clicked.connect(lambda: self._open_dir(info))
        copy_btn = PushButton("复制路径", body)
        copy_btn.clicked.connect(lambda: self._copy_path(info))
        btn_row.addWidget(open_btn)
        btn_row.addWidget(copy_btn)
        btn_row.addStretch(1)
        layout.addLayout(btn_row)
        layout.addStretch(1)
        return body

    @staticmethod
    def _copy_path(info: Any) -> None:
        try:
            from PyQt5.QtWidgets import QApplication

            QApplication.clipboard().setText(str(getattr(info, "path", "")))
        except Exception as e:  # noqa: BLE001 - 复制失败不影响页面
            logger.warning(f"[PluginSettingsPage] 复制插件路径失败: {e}")

    @staticmethod
    def _open_dir(info: Any) -> None:
        try:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(info.path)))
        except Exception as e:
            logger.warning(f"[PluginSettingsPage] 打开插件目录失败: {e}")


class PluginSettingsPage(QWidget):
    """插件设置页：搜索 + 类型/状态筛选 + 插件列表 + 详情。"""

    # 搜索行和两栏需要在旧父对象内交接，由 refresh_live 负责结构迁移。
    live_ui_managed_layouts = ("_build_ui",)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._entries: List[PluginEntry] = []
        self._rows: List[_PluginListRow] = []
        self._keyword = ""
        self._excluded_matches = 0
        self._filter = "configured"
        self._current: Optional[str] = None
        self._reveal_name = None
        # 类型筛选（组件能力维度）：None=全部类型，否则为组件键（tools/skills…）
        self._type_keys: List[Optional[str]] = [None]
        self._type_filter: Optional[str] = None
        self._visible_names: set[str] = set()
        self._row_timer = QTimer(self)
        self._row_timer.timeout.connect(self._append_rows)
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        self._sidebar = QWidget(self)
        sidebar_layout = QVBoxLayout(self._sidebar)
        sidebar_layout.setContentsMargins(4, 4, 4, 4)
        sidebar_layout.setSpacing(8)
        self._sidebar_layout = sidebar_layout
        # 页标题行挂载点（全宽模式下设置卡把「显示设置导航 + 插件设置」搬进来）：
        # 标题与右侧详情头部同处一行，右栏从页面最顶端开始。
        self._header_row: Optional[QWidget] = None
        self._header_layout: Optional[QHBoxLayout] = None
        self._header_widgets: tuple = ()
        self._search = SearchLineEdit(self._sidebar)
        self._search.setPlaceholderText("搜索插件")
        self._search.setToolTip("搜索插件、配置字段、能力或状态，如「待配置」「未填写」「运行异常」")
        self._search.setClearButtonEnabled(True)
        self._search.setMinimumHeight(32)
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(_SEARCH_DEBOUNCE_MS)
        self._search_timer.timeout.connect(self._apply_filter)
        self._search.textChanged.connect(self._on_search_text_changed)
        self._search.searchSignal.connect(self._apply_filter)

        self._monitor = None
        self._monitor_button = PushButton("运行监控", self._sidebar)
        self._monitor_button.clicked.connect(self._open_monitor)
        search = QHBoxLayout()
        search.setSpacing(6)
        search.addWidget(self._search, 1)
        search.addWidget(self._monitor_button)
        sidebar_layout.addLayout(search)
        self._status_combo = ComboBox(self._sidebar)
        # 下限 32 对齐搜索框；上限不锁，字号调大时按 sizeHint 长高，避免裁字
        self._status_combo.setMinimumHeight(32)
        self._status_combo.setAccessibleName("配置状态")
        for key, title in _STATUS_FILTERS.items():
            self._status_combo.addItem(title, userData=key)
        self._status_combo.currentIndexChanged.connect(self._on_status_changed)
        self._type_combo = ComboBox(self)
        self._type_combo.setMinimumHeight(32)
        self._type_combo.setAccessibleName("组件类型")
        self._type_combo.setMaxVisibleItems(_TYPE_COMBO_MAX_VISIBLE_ITEMS)
        self._type_combo.addItem("全部类型")
        self._type_combo.currentIndexChanged.connect(self._on_type_changed)
        search_row = QHBoxLayout()
        search_row.setContentsMargins(0, 0, 0, 0)
        search_row.setSpacing(8)
        search_row.addWidget(self._status_combo, 1)
        search_row.addWidget(self._type_combo, 1)
        sidebar_layout.addLayout(search_row)
        self._result_count = CaptionLabel(self._sidebar)
        self._result_count.setObjectName("resultCount")
        sidebar_layout.addWidget(self._result_count)

        self._settings_body = QWidget(self)
        body = QHBoxLayout(self._settings_body)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(10)
        self._panes = body

        self._list_area = QScrollArea(self)
        self._list_area.setWidgetResizable(True)
        install_fast_wheel(self._list_area)
        self._list_area.setFrameShape(QFrame.NoFrame)
        self._sidebar.setFixedWidth(_LIST_WIDTH)
        self._list_area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._list_area.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        from ....utils.design_tokens import ControlMetrics
        from ...custom_title_bar import TabIndicatorController

        list_body = QWidget()
        self._selection = TabIndicatorController(list_body, self, self._active_geometry)
        self._selection.indicator.set_accent_tint(True)
        self._selection.indicator.set_radius(ControlMetrics.RADIUS)
        self._selection.reset()
        self._list_layout = QVBoxLayout(list_body)
        self._list_layout.setContentsMargins(0, 0, 4, 0)
        self._list_layout.setSpacing(2)
        self._list_layout.addStretch(1)
        self._list_area.setWidget(list_body)
        list_body.setAutoFillBackground(False)
        sidebar_layout.addWidget(self._list_area, 1)
        body.addWidget(self._sidebar)

        self._detail_frame = QFrame(self)
        self._detail_frame.setObjectName("pluginDetailFrame")
        self._detail_frame.setStyleSheet(_detail_frame_css())
        detail_layout = QVBoxLayout(self._detail_frame)
        detail_layout.setContentsMargins(0, 0, 0, 0)
        self._empty = QWidget(self._detail_frame)
        empty_layout = QVBoxLayout(self._empty)
        empty_layout.addStretch()
        self._empty_text = BodyLabel(self._empty)
        self._empty_text.setObjectName("emptyTitle")
        empty_layout.addWidget(self._empty_text, 0, Qt.AlignCenter)
        self._reset = PushButton("清除筛选", self._empty)
        self._reset.clicked.connect(self._recover_empty_search)
        empty_layout.addWidget(self._reset, 0, Qt.AlignCenter)
        empty_layout.addStretch()
        self._detail = _PluginDetailView(self._detail_frame)
        self._detail.configChanged.connect(self.refresh_entry_state)
        self._detail.retryRequested.connect(self._retry_plugin)
        self._detail.hide()
        detail_layout.addWidget(self._empty)
        detail_layout.addWidget(self._detail)
        body.addWidget(self._detail_frame, 1)

        layout.addWidget(self._settings_body, 1)
        # 两栏外的空白（标题行/搜索框/详情头部）滚轮交给各自的滚动区，
        # 否则滚不动：外层已禁滚，事件到这里就断了。
        self._sidebar.installEventFilter(self)
        self._detail.installEventFilter(self)
        _apply_font(self)

    def eventFilter(self, obj, event):  # noqa: N802 - Qt 回调
        """两栏空白处的滚轮转给当前滚动区（外层已禁滚，不转就没人接）。"""
        if event.type() == QEvent.Wheel:
            if obj is self._sidebar:
                area = self._list_area
            elif obj is self._detail:
                area = self._detail.current_scroll()
            else:
                area = None
            if area is not None and scroll_wheel_to(area, event):
                event.accept()
                return True
        return super().eventFilter(obj, event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._size_sidebar()

    def set_list_visible(self, visible: bool) -> None:
        if "_monitor_list_visible" in vars(self):
            self._monitor_list_visible = visible
        else:
            self._sidebar.setVisible(visible)

    def list_hidden(self) -> bool:
        if "_monitor_list_visible" in vars(self):
            return not self._monitor_list_visible
        return self._sidebar.isHidden()

    def adopt_page_header(self, back_btn: QWidget, title: QWidget) -> None:
        """把设置卡顶部条收进左栏顶部（幂等）。

        全宽模式下左侧导航已收起，那条只剩「显示设置导航 + 插件设置」；
        搬进左栏后右侧详情头部能与标题同处一行，两栏都顶到页面最上端。
        控件只是换父容器，信号与样式跟随实例，不重建。
        """
        widgets = (back_btn, title)
        if self._header_row is None:
            row = QWidget(self._sidebar)
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(4, 4, 4, 4)
            row_layout.setSpacing(12)
            self._sidebar_layout.insertWidget(0, row)
            self._header_row = row
            self._header_layout = row_layout
        if self._header_widgets == widgets:
            self._header_row.setVisible(True)
            return
        row_layout = self._header_layout
        if row_layout is None:
            return
        row_layout.addWidget(back_btn, 0)
        row_layout.addWidget(title, 1)
        self._header_widgets = widgets
        self._header_row.setVisible(True)
        for widget in widgets:
            widget.setVisible(True)
        self._size_sidebar()

    def release_page_header(self) -> tuple:
        """交出顶部条控件（由设置卡搬回自己的容器），返回当初托管的控件对。"""
        widgets = self._header_widgets
        self._header_widgets = ()
        if self._header_row is not None:
            self._header_row.setVisible(False)
        return widgets

    def _size_sidebar(self) -> None:
        # 数量、组件名与字体都会变化；为文字与下拉箭头分别留出空间。
        filter_width = 16
        for combo in (self._status_combo, self._type_combo):
            text_width = combo.fontMetrics().horizontalAdvance(combo.currentText())
            width = max(combo.sizeHint().width(), text_width + 50)
            combo.setMinimumWidth(width)
            filter_width += width
        header_width = 0
        header_layout = self._header_layout
        if self._header_widgets and header_layout is not None:
            # 按控件自身尺寸算：header_row.sizeHint() 会跟着被拉伸后的实际宽度变大，
            # 拿它当输入会自激（越窄→判定越宽→越早切上下布局）
            header_width = (
                sum(w.sizeHint().width() for w in self._header_widgets)
                + header_layout.spacing()
                + 8
            )
        sidebar_width = max(_LIST_WIDTH, filter_width, header_width)
        compact = self.width() < sidebar_width + 398
        if compact:
            self._sidebar.setMinimumWidth(0)
            self._sidebar.setMaximumWidth(16777215)
            self._list_area.setFixedHeight(110)
        else:
            self._sidebar.setFixedWidth(sidebar_width)
            self._list_area.setMinimumHeight(0)
            self._list_area.setMaximumHeight(16777215)
        self._panes.setDirection(QBoxLayout.TopToBottom if compact else QBoxLayout.LeftToRight)

    # ── 数据与刷新 ────────────────────────────────────────

    def refresh_live(self, *, undo) -> None:
        """迁移旧布局，不重跑构造器，不销毁正在编辑的设置卡。"""
        if "_settings_body" not in self.__dict__:
            # 旧版的两栏直接挂在本页。改父控件会让全部设置卡重新计算样式和安装事件过滤器。
            if self.layout().indexOf(self._panes) < 0:
                raise RuntimeError("插件设置主体不在原布局中")
            self._settings_body = None
            undo.callback(delattr, self, "_settings_body")
        if "_monitor_button" not in self.__dict__:
            sidebar = self._sidebar_layout
            position = sidebar.indexOf(self._search)
            if position < 0:
                raise RuntimeError("插件搜索框不在原布局中")
            button = PushButton("运行监控", self._sidebar)
            button.clicked.connect(self._open_monitor)
            row = QHBoxLayout()
            row.setSpacing(6)

            def restore_search():
                row.removeWidget(self._search)
                sidebar.removeItem(row)
                sidebar.insertWidget(position, self._search)
                button.hide()
                button.deleteLater()
                row.deleteLater()
                del self._monitor_button, self._monitor

            self._monitor = None
            self._monitor_button = button
            undo.callback(restore_search)
            sidebar.removeWidget(self._search)
            row.addWidget(self._search, 1)
            row.addWidget(button)
            sidebar.insertLayout(position, row)
        self._size_sidebar()

    def _open_monitor(self) -> None:
        if self._monitor is None:
            from .plugin_runtime_monitor import PluginRuntimeMonitor

            self._monitor = PluginRuntimeMonitor(self)
            self._monitor.back.connect(self._close_monitor)
            self._monitor.openPlugin.connect(lambda name: self.select_plugin(name, "about"))
            self.layout().addWidget(self._monitor, 1)
        if self._settings_body is not None:
            self._settings_body.hide()
        elif "_monitor_list_visible" not in vars(self):
            self._monitor_list_visible = not self._sidebar.isHidden()
            self._sidebar.hide()
            self._detail_frame.hide()
            self.layout().setStretchFactor(self._panes, 0)
        self._monitor.show()
        self._monitor._search.setFocus()

    def _close_monitor(self) -> None:
        if self._monitor is not None and not self._monitor.isHidden():
            self._monitor.hide()
            if self._settings_body is not None:
                self._settings_body.show()
            else:
                self.layout().setStretchFactor(self._panes, 1)
                self._detail_frame.show()
                self._sidebar.setVisible(vars(self).pop("_monitor_list_visible"))
            self._monitor_button.setFocus()

    def _retry_plugin(self, name: str) -> None:
        from ....dependencies import ui_control

        try:
            ui_control.retry_plugin(name)
        except Exception as exc:
            logger.warning(f"[PluginSettingsPage] 重试 {name} 失败: {exc}")
        self.reload()

    def reload(self, force: bool = False, *, preferred_plugin: str = "") -> None:
        """重建条目与列表（插件装卸 / 热重载 / 设置页打开时调用）"""
        if self._monitor is not None and self._monitor.isVisible():
            self._monitor.refresh()
        entries = self._collect_entries()
        signature = self._signature(entries)
        if not force and signature == getattr(self, "_sig", None):
            return
        # 仅其他插件变化时，保留当前同一代插件的未完成编辑和滚动位置。
        selected = self._detail._entry
        if selected is not None:
            for index, entry in enumerate(entries):
                if entry.info is selected.info:
                    if not force and signature[index] in self._sig:
                        entries[index] = selected
                    break
            else:
                if self._detail._form is not None:
                    self._detail._form.detach()
        self._sig = signature
        self._entries = entries
        self._rebuild_type_options()
        self._rebuild_rows()
        # 全局搜索首次跳转时直接构造目标详情，避免短暂加载列表首项及其插件。
        if preferred_plugin:
            self._current = preferred_plugin
            if self._filter == "configured" and any(
                e.info.name == preferred_plugin and not e.has_config for e in entries
            ):
                self._filter = "all"
                with QSignalBlocker(self._status_combo):
                    self._status_combo.setCurrentIndex(self._status_combo.findData("all"))
        self._update_counts()
        self._apply_filter(refresh_detail=force)

    @staticmethod
    def _signature(entries: List[PluginEntry]) -> tuple:
        """清单骨架 + 设置内容指纹

        只比 (name, enabled, state, 组件数) 会漏掉热重载最常改的东西：
        manifest 版本/描述/能力、config_schema 字段、自定义设置卡实现。
        这些不变时非 force reload 会把「插件设置没刷新」误判成「无变化」。
        """
        # 清单中的字典和列表可能原地更新，只记录页面读取的公开展示字段。
        display_keys = (
            "display_name",
            "keywords",
            "version",
            "description",
            "capabilities",
            "icon",
            "license",
            "author",
            "homepage",
            "repository",
            "api_version",
            "min_host_version",
        )
        signature = []
        for e in entries:
            manifest = e.info.manifest or {}
            signature.append(
                (
                    e.info.name,
                    id(e.info),  # 同版本重新装载也要换掉旧实例的表单和图标。
                    e.enabled,
                    e.runtime,
                    str(e.info.path),
                    getattr(e.info, "overridden_by", ""),
                    e.info.is_system,
                    e.state,
                    tuple(e.missing),
                    tuple(e.components),
                    e.uses_model,
                    tuple(str(manifest.get(key, "")) for key in display_keys),
                    e.schema,
                    # 类对象按身份比较：热重载换了新类 → 不等 → 强制重建
                    tuple(
                        (getattr(card, "card_id", ""), getattr(card, "title", ""), getattr(card, "widget_class", None))
                        for card in e.custom_cards
                    ),
                )
            )
        return tuple(signature)

    def _collect_entries(self) -> List[PluginEntry]:
        try:
            from ....dependencies import plugin_catalog

            pm = plugin_catalog
            if not pm.is_initialized():
                return []
            plugins = pm.list_plugins()
        except Exception as e:
            logger.warning(f"[PluginSettingsPage] 读取插件清单失败: {e}")
            return []
        custom_map: dict = {}
        try:
            from ....ui_plugin_registry import UIPluginRegistry

            for card_info in UIPluginRegistry.get_instance().get_settings_cards():
                if (card_info.metadata or {}).get("auto_config_card"):
                    continue
                custom_map.setdefault(card_info.plugin_name, []).append(card_info)
            for cards in custom_map.values():
                cards.sort(key=lambda c: -getattr(c, "priority", 0))
        except Exception as e:  # noqa: BLE001 - 注册表不可用时按无自定义卡处理
            logger.warning(f"[PluginSettingsPage] 读取插件自定义设置卡失败: {e}")

        entries: List[PluginEntry] = []
        snapshots = pm.runtime_snapshots(plugins)
        schemas = {s.plugin_name: s for s in config_schemas.list_schemas()}
        for p in plugins:
            schema = schemas.get(p.name)
            state, missing = evaluate_config_status(p.name, schema) if schema is not None else ("none", [])
            comps = sorted(k for k, v in (p.components or {}).items() if v)
            # expand 展开通配（`model.*` / `*`），否则通配声明会被字符串比对漏掉
            caps = expand(p.manifest.get("capabilities") or [])
            runtime = snapshots.get(p.name) or {}
            entries.append(
                PluginEntry(
                    info=p,
                    enabled=runtime["enabled"] if runtime else pm.is_enabled(p.name),
                    runtime=runtime,
                    state=state,
                    missing=missing,
                    has_schema=schema is not None,
                    schema=schema,
                    components=comps,
                    custom_cards=list(custom_map.get(p.name, [])),
                    uses_model=bool(caps & _MODEL_USE_CAPS),
                )
            )
        entries.sort(key=lambda e: (_STATE_RANK.get(e.state, 3), not e.info.is_system, e.info.name.lower()))
        return entries

    def _rebuild_rows(self) -> None:
        self._row_timer.stop()
        # 已有行按稳定标识复用，只对新增项分批创建控件。旧图标仍按批刷新。
        by_name = {row._entry.info.name: row for row in self._rows}
        rows, pending = [], []
        for index, entry in enumerate(self._entries):
            row = by_name.pop(entry.info.name, None)
            if row is None:
                pending.append((index, entry))
            else:
                row.bind_entry(entry)
                rows.append(row)
        for row in by_name.values():
            self._list_layout.removeWidget(row)
            row.hide()
            row.deleteLater()
        if rows != self._rows or pending:
            self._selection.reset()
            for index, row in enumerate(rows):
                item = self._list_layout.itemAt(index)
                if item is None or item.widget() is not row:
                    self._list_layout.removeWidget(row)
                    self._list_layout.insertWidget(index, row)
        self._rows = rows
        self._pending_rows = iter(pending)
        self._pending_icons = iter(rows.copy())
        self._row_timer.start(0)

    def _append_rows(self) -> None:
        for _ in range(4):
            pending = next(self._pending_rows, None)
            if pending is None:
                # 旧版页面热更新时可能仍在追加首批行。
                icon_row = next(self._pending_icons, None) if hasattr(self, "_pending_icons") else None
                if icon_row is not None:
                    icon_row.refresh_icon()
                    continue
                self._row_timer.stop()
                if self._reveal_name:
                    QTimer.singleShot(0, self._reveal_selected_row)
                return
            index, entry = pending
            row = _PluginListRow(entry, self._list_area.widget())
            row.clicked.connect(self._select)
            row.navigate.connect(self._navigate)
            row.setVisible(entry.info.name in self._visible_names)
            self._list_layout.insertWidget(index, row)
            self._rows.insert(index, row)
            _apply_font(row)

    # ── 筛选与搜索 ────────────────────────────────────────

    def _on_search_text_changed(self, _text: str) -> None:
        self._search_timer.start()

    def _on_type_changed(self, index: int) -> None:
        if 0 <= index < len(self._type_keys):
            self._type_filter = self._type_keys[index]
            self._apply_filter()

    def _rebuild_type_options(self) -> None:
        """按当前插件清单重建类型下拉档位：只列实际出现的组件，避免选了空档"""
        present = {c for e in self._entries for c in e.components}
        order = {k: i for i, k in enumerate(COMPONENT_ORDER)}
        keys: List[Optional[str]] = [None] + sorted(present, key=lambda k: order.get(k, len(order)))
        if keys == self._type_keys:
            return
        self._type_keys = keys
        self._type_combo.blockSignals(True)
        self._type_combo.clear()
        for key in keys:
            self._type_combo.addItem("全部类型" if key is None else _component_display_name(key))
        # 当前选中档已消失（插件卸载/组件移除）时回退「全部类型」
        if self._type_filter not in keys:
            self._type_filter = None
        self._type_combo.setCurrentIndex(keys.index(self._type_filter))
        self._type_combo.blockSignals(False)

    def show_search_results(self, query: str) -> None:
        """从系统设置进入多个匹配项时，复用列表搜索并显示被过滤的结果。"""
        self._close_monitor()
        self._search.setText(query)
        self._reset_filters(keep_query=True)

    def _recover_empty_search(self) -> None:
        # 有匹配却被条件挡住时只解除筛选，避免用户必须重新输入。
        self._reset_filters(keep_query=self._excluded_matches > 0)

    def _reset_filters(self, *, keep_query: bool = False) -> None:
        if not keep_query:
            self._search.clear()
        with QSignalBlocker(self._type_combo), QSignalBlocker(self._status_combo):
            self._type_combo.setCurrentIndex(0)
            self._status_combo.setCurrentIndex(self._status_combo.findData("all"))
        self._filter = "all"
        self._type_filter = None
        self._apply_filter()
        self._search.setFocus()

    def _apply_filter(self, *, refresh_detail: bool = False) -> None:
        self._search_timer.stop()  # 回车、清空和切换筛选已包含最新输入
        self._keyword = self._search.text().strip().casefold()
        candidates = [e for e in self._entries if e.matches(self._keyword)] if self._keyword else self._entries
        matches = [e.info.name for e in candidates if self._match_filter(e)]
        self._excluded_matches = len(candidates) - len(matches) if self._keyword else 0
        self._visible_names = set(matches)
        for row in self._rows:
            row.setVisible(row._entry.info.name in self._visible_names)
        count = f"{len(matches)} 个结果"
        if self._excluded_matches:
            count = f"显示 {len(matches)} / {len(candidates)} 个匹配项"
        self._result_count.setText(count)
        self._result_count.setVisible(bool(self._keyword or self._type_filter))
        if matches:
            self._select(self._current if self._current in self._visible_names else matches[0], force=refresh_detail)
        else:
            self._current = None
            self._selection.reset()
            self._detail.hide()
            old = self._detail._entry
            if old is not None and not any(entry is old for entry in self._entries):
                self._detail.clear_entry()
            if self._excluded_matches:
                self._empty_text.setText(f"有 {self._excluded_matches} 个匹配的插件被筛选条件隐藏")
                self._reset.setText("显示匹配的插件")
            else:
                self._empty_text.setText("没有匹配的插件" if self._entries else "尚未加载插件")
                self._reset.setText("清除筛选")
            self._reset.setVisible(bool(self._entries))
            self._empty.show()
        self._size_sidebar()

    def _match_filter(self, entry: PluginEntry) -> bool:
        if self._type_filter is not None and self._type_filter not in entry.components:
            return False
        if self._filter == "configured":
            return entry.has_config
        if self._filter == "none":
            return not entry.has_config
        if self._filter == "todo":
            return entry.needs_config
        if self._filter == "runtime":
            return entry.runtime_problem
        if self._filter == "model":
            # 无配置项的插件（如只注册浮动卡的 cron-tasks）筛进来也没东西可看
            return entry.uses_model and entry.has_config
        return True

    def _on_status_changed(self, index: int) -> None:
        self._filter = self._status_combo.itemData(index)
        self._apply_filter()

    def _update_counts(self) -> None:
        total = len(self._entries)
        todo = sum(1 for e in self._entries if e.needs_config)
        configured = sum(1 for e in self._entries if e.has_config)
        counts = {
            "configured": configured,
            "todo": todo,
            "runtime": sum(1 for e in self._entries if e.runtime_problem),
            "model": sum(1 for e in self._entries if e.uses_model and e.has_config),
            "none": total - configured,
            "all": total,
        }
        for index, (key, title) in enumerate(_STATUS_FILTERS.items()):
            text = f"{title} {counts[key]}"
            if self._status_combo.itemText(index) != text:
                self._status_combo.setItemText(index, text)

    # ── 选中与详情 ────────────────────────────────────────

    def selected_plugin(self) -> Optional[str]:
        return self._current

    def select_plugin(self, name: str, section: str = "auto") -> bool:
        """按稳定插件名定位；仅在过滤条件挡住目标时清空筛选。"""
        entry = next((e for e in self._entries if e.info.name == name), None)
        if entry is None:
            return False
        routes = entry.sections
        target = routes[0] if section == "auto" else section
        if target not in routes:
            return False

        self._close_monitor()
        if self._search_timer.isActive() or name not in self._visible_names:
            # 先指定目标再应用待处理的筛选，避免顺带实例化其他插件的设置卡。
            self._current = name
            if self._match_filter(entry) and entry.matches(self._search.text().strip().casefold()):
                self._apply_filter()
            else:
                self._reset_filters()
        else:
            self._select(name)
        self._detail._seg.setCurrentItem(target)
        self._detail._on_segment_changed(target)
        self._reveal_name = name
        # 行由定时器分批挂载，末批完成后可得到真实滚动范围。
        if not self._row_timer.isActive():
            QTimer.singleShot(0, self._reveal_selected_row)
        return True

    def reveal_setting(self, item) -> bool:
        from .setting_results import reveal_control, reveal_custom

        detail = self._detail
        if self._current != item.plugin:
            return False
        if item.section == "auto":
            return True
        if item.section != "config":
            return reveal_control(detail, detail._seg)
        if detail._form is not None:
            form = detail._form
            return reveal_control(form, form.search_target(item.key, item.title))
        return any(
            reveal_custom(panel, item)
            for card_id, panel in detail._search_cards.items()
            if not item.card or item.card == card_id
        )

    def _reveal_selected_row(self) -> None:
        name, self._reveal_name = self._reveal_name, None
        if not name or name != self._current:
            return
        row = next((r for r in self._rows if r._entry.info.name == name), None)
        if row is not None:
            self._list_layout.activate()
            self._list_area.ensureWidgetVisible(row, 0, 4)

    def _navigate(self, name: str, key: int) -> None:
        rows = [row for row in self._rows if not row.isHidden() and row.isEnabled()]
        current = next((i for i, row in enumerate(rows) if row._entry.info.name == name), None)
        if current is None:
            return
        index = {Qt.Key_Home: 0, Qt.Key_End: len(rows) - 1, Qt.Key_Up: current - 1, Qt.Key_Down: current + 1}[key]
        if 0 <= index < len(rows):
            target = rows[index]
            target.setFocus(Qt.TabFocusReason)
            self._list_area.ensureWidgetVisible(target, 0, 4)
            self._select(target._entry.info.name)

    def _active_geometry(self):
        for row in self._rows:
            if row._entry.info.name == self._current and not row.isHidden():
                return row.geometry()
        return None

    def _select(self, name: str, force: bool = False) -> None:
        entry = next((e for e in self._entries if e.info.name == name), None)
        if entry is None:
            return
        rebuild = force or entry is not self._detail._entry
        animate = self._current in self._visible_names and not force
        self._current = name
        if rebuild or self._detail.isHidden():
            target = self._active_geometry()
            if target is None:
                self._selection.reset()
            else:
                # 跳至首尾、筛选重排时，选中背景不横穿整列。
                distance = abs(self._selection.indicator.y() - target.y())
                self._selection.move_to(target, animate=animate and distance <= 3 * target.height())
            self._empty.hide()
            self._detail.show()
            if rebuild:
                self._detail.show_entry(entry)
        if self._detail._form:
            self._detail._form.reveal_matches(self._keyword)

    def refresh_style(self) -> None:
        """主题/字号切换后刷新行样式、文字色、图标与字号（设置面板统一调用）

        字号链路：部分标签和输入框在 QSS 中指定字号，setFont 不生效；
        _font_px 级控件只在构建时写入，字号变更后必须逐个重写 stylesheet。
        """
        from ....qt.controls import refresh_field_styles

        for row in self._rows:
            row._apply_style()
            row.refresh_icon()
            row.update_entry(row._entry.state, row._entry.missing)
            _font_px(row._name, 0)
        refresh_field_styles(self)
        self._detail.refresh_theme()
        _font_px(self._detail._title, 3)
        _font_px(self._detail._meta, -1)
        set_style_sheet_if_changed(self._detail_frame, _detail_frame_css())
        if self._monitor is not None:
            self._monitor.refresh_style()
            self._monitor.refresh()
        _apply_font(self)
        self._size_sidebar()
        _paint_theme_colors(self)

    def refresh_entry_state(self, entry: PluginEntry) -> None:
        """字段保存后同步列表行、排序签名与筛选计数（详情页信号回调）"""
        # 热重载前的表单可能在失焦时发出最后一次保存，不能覆盖同名新条目。
        old_index = next((i for i, current in enumerate(self._entries) if current is entry), None)
        if old_index is None:
            return
        row = next((r for r in self._rows if r._entry is entry), None)
        if row is not None:
            row.update_entry(entry.state, entry.missing)
        self._entries.sort(key=lambda e: (_STATE_RANK.get(e.state, 3), not e.info.is_system, e.info.name.lower()))
        new_index = next(i for i, current in enumerate(self._entries) if current is entry)
        if old_index != new_index:
            # 一次保存只会移动当前行。未挂载的行按新序号补齐，不拆掉已有输入和焦点。
            mounted = {r._entry.info.name for r in self._rows}
            if row is not None:
                self._list_layout.takeAt(self._rows.index(row))
                self._rows.remove(row)
                index = sum(e.info.name in mounted for e in self._entries[:new_index])
                self._rows.insert(index, row)
                self._list_layout.insertWidget(index, row)
            if self._row_timer.isActive():
                self._pending_rows = ((i, e) for i, e in enumerate(self._entries) if e.info.name not in mounted)
        self._sig = self._signature(self._entries)
        self._update_counts()
        self._apply_filter()
