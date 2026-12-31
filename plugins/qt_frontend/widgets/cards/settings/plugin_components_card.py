# -*- coding: utf-8 -*-
"""插件组件开关卡 — 按插件分组控制插件内部子项启停（D9）+ 细项（D10）

数据源：PluginManager 的组件/细项禁用集（Settings.disabled_plugin_components）
- 组件级（D9）：整个 tools / hooks / team_templates … 一起开关
- 细项级（D10）：组件下的单个条目（某个工具、某条 hook、某个模板）

## 性能设计

本卡曾让设置页卡到几乎不可用，根因是「176 个已启用插件 × 400+ 个
SwitchButton 每次打开设置全量销毁重建」。现在的策略：

- **池化 + 分页**：插件小节按插件名池化复用，默认只挂载前 `_PAGE_SIZE`
  个；剩余部分用「显示更多」按需扩页。仅在卸载或清单变更时释放对应控件。
- **懒展开**：组件下的细项在用户点开时才枚举并构建，首屏零成本。
- **脏检查**：`refresh_components()` 先比对签名（插件清单 + 禁用集），
  未变化则直接返回——设置面板每次打开都会调用它。
- **搜索去抖**：输入停止 220ms 后才重建列表。
- **计数增量维护**：摘要统计在重建时算一次，切换开关时 ±1，
  不再每次 toggle 都遍历全部插件。
"""

import json
from typing import Dict, List, Optional, Set

from loguru import logger

# estimate_tokens 内部有 lru_cache：同一段文本重复估算几乎零成本
from ....dependencies import base_tokens

from PyQt5 import sip
from PyQt5.QtCore import Qt, QTimer, pyqtSignal
from PyQt5.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QVBoxLayout,
    QWidget,
)
from ....qt.cards import CardWidget, ExpandSettingCard
from ....qt.controls import PushButton, SearchLineEdit, SwitchButton, TransparentToolButton
from ....utils.app_icon import AppIcon

from ....dependencies import component_items
from drifox_zero.kernel import COMPONENT_ORDER
from .expand_height_mixin import DynamicHeightExpandCardMixin
from ....utils.design_tokens import Colors, SwitchStyles, font_size_css, scale_font_size, set_style_sheet_if_changed
from ....utils.appearance import get_font_family_css, get_icon
from ...elided_label import _ElidedLabel

# 只对这些组件提供开关。
#
# 其余组件（hooks / mcp / lsp / ui / providers …）整类关掉后要么感知不到差别，
# 要么本来就有各自的专用设置页，列在这里只是让设置页变长、构建变慢。
# 需要重新开放某一类时，往这个元组里加即可——下面的过滤、统计、搜索全部按它走。
#
# context_tiers / budget_resolvers：上下文管理（截断 / 落盘 / 压缩层）。
# 这些层直接决定「发给模型的上下文长什么样」，用户需要能逐项开关 ——
# 尤其破坏 prompt cache 前缀的压缩层（见用户插件 context-compaction）。
_MANAGED_COMPONENTS = ("tools", "agents", "context_tiers", "budget_resolvers")

# 组件中文名（KNOWN_COMPONENTS 全集；未知组件回退显示原名）
_COMPONENT_CN = {
    "agents": "智能体",
    "hooks": "Hooks",
    "commands": "命令",
    "themes": "主题",
    "skills": "技能",
    "mcp": "MCP",
    "lsp": "LSP",
    "ui": "界面扩展",
    "tools": "工具",
    "providers": "供应商",
    "team_templates": "团队模板",
    "model_adapters": "模型适配器",
    "loop_policies": "循环策略",
    "agent_runtimes": "主智能体运行时",
    "storages": "会话存储",
    "serializers": "消息序列化",
    "gateways": "通讯网关",
    "transports": "传输协议",
    "stream_sinks": "流式接收",
    "engines": "存储引擎",
    "context_tiers": "上下文层",
    "budget_resolvers": "预算解析",
    "startup_animation": "启动动画",
}

# 组件来源标签样式（对齐 tool_control_card：system 红 / user 绿）
_SOURCE_TAG_STYLE = (
    "background-color: {color}; color: white; "
    "{font_size} {font_family} font-weight: bold; padding: 1px 6px; border-radius: 4px;"
)

_TEXT_LABEL_STYLE = "color: {color}; background: transparent; border: none; {weight}{font_size} {font_family}"
# 零工具组件行：只标注不提供开关（见 ComponentRow.set_side_effect_only）
_SIDE_EFFECT_ONLY_TEXT = "未注册工具 · 加载期副作用"
_SIDE_EFFECT_ONLY_TIP = (
    "该插件的 tools 组件不注册可调用工具，只在加载期执行副作用"
    "（例如把随包的运行时注入 PATH）。\n"
    "关闭它会让该副作用一并失效，因此这里不提供开关。"
)
# 未搜索时挂载的小节数（首个插件清单可能上百个，全挂载会拖垮设置页）
_PAGE_SIZE = 40
# 搜索后结果通常很少，放宽上限但仍保留天花板
_SEARCH_PAGE_SIZE = 120
# 每次「显示更多」扩充的小节数
_PAGE_STEP = 40
# 首帧立即构建的小节数——先让用户看到内容并能交互，其余分批补齐。
# 实测整卡构建 ~250ms（65 插件 / 104 组件），首帧只做 6 个可把阻塞压到几十毫秒。
# 现在只对 tools / agents 提供开关，实际条目通常不到 20 个，首帧一次性建完即可，
# 免得列表在用户眼前「一点点长出来」；条目变多时分批机制仍会自动接管。
_FIRST_BATCH = 20
# 后续每批构建的小节数（singleShot(0) 之间让出事件循环，滚动/点击不被饿死）
_BATCH_SIZE = 12
# 搜索输入去抖
_SEARCH_DEBOUNCE_MS = 220
# 细项搜索的最小关键词长度（1 个字符命中过多，构建索引不划算）
_ITEM_SEARCH_MIN_LEN = 2


# ── token 占用估算 ──────────────────────────────────
#
# 组件开着是有成本的：工具把 schema 塞进每轮请求。
# 设置页要能看出「这个插件占了多少」，所以按**实际注入的内容**来估，
# 而不是按文件行数之类的代理指标。
#
# 注：实现内联在本模块而非 component_items，是因为 component_items 会被
# 外部进程反复还原，内联后这层依赖不会拖垮整张卡。

_tokens_cache: Dict[tuple, tuple] = {}


def invalidate_token_cache() -> None:
    """清空 token 估算缓存（工具/智能体增删或热重载后调用）"""
    _tokens_cache.clear()


def _tool_counts(plugin_names: set[str]) -> dict[str, tuple[int, int, int]]:
    """同一批统计共享注册表和投影，只保存计数，不持有工具对象或 schema。"""
    from ....dependencies import schemas as _schemas_service
    from ....dependencies import tools_registry

    _schemas_service.ensure_plugin_tools_loaded()
    entries = tools_registry().list()
    names_by_source = {f"plugin:{name}": set() for name in plugin_names}
    for entry in entries:
        names = names_by_source.get(entry.source)
        if names is not None:
            names.add(entry.name)
    schemas = _schemas_service.compact_tool_schemas([entry.schema for entry in entries])
    wanted = set().union(*names_by_source.values())
    counts = {}
    for schema in schemas:
        name = schema["function"]["name"]
        if name in wanted:
            tokens, visible = counts.get(name, (0, 0))
            size = base_tokens.estimate_tokens(json.dumps(schema, ensure_ascii=False, sort_keys=True))
            counts[name] = tokens + size, visible + 1
    results = {}
    for plugin in plugin_names:
        names = names_by_source[f"plugin:{plugin}"]
        tokens = visible = 0
        for name in names:
            size, count = counts.get(name, (0, 0))
            tokens += size
            visible += count
        results[plugin] = tokens, len(names), visible
    return results


def _estimate_tools_tokens(plugin_name: str) -> tuple:
    return _tool_counts({plugin_name})[plugin_name]


def _prime_tool_counts(entries, enabled):
    missing = {
        name
        for name, _, _, comps in entries
        if "tools" in comps and (name, "tools") not in _tokens_cache and enabled(name)
    }
    if len(missing) < 2:
        return
    try:
        results = _tool_counts(missing)
    except Exception:
        # 单个异常 schema 仍由原有逐插件路径隔离和记录。
        return
    for name, result in results.items():
        _tokens_cache[(name, "tools")] = result


def estimate_component_tokens(plugin_name: str, component: str) -> tuple:
    """估算该插件某类组件注入 prompt 的 token 占用

    Returns:
        (估计 token 数, 注册条目数, 默认主对话条目数)。
    """
    key = (plugin_name, component)
    cached = _tokens_cache.get(key)
    if cached is not None:
        return cached
    try:
        if component == "tools":
            result = _estimate_tools_tokens(plugin_name)
        else:
            result = (0, 0, 0)
    except Exception as e:
        logger.warning(f"[PluginComponentsCard] token 估算失败 {plugin_name}:{component}: {e}")
        result = (0, 0, 0)
    _tokens_cache[key] = result
    return result


def _component_display_name(component: str) -> str:
    """组件显示名：中文映射优先，未知组件回退原名"""
    return _COMPONENT_CN.get(component, component)


def _order_key(comp: str) -> int:
    """组件排序键：按 COMPONENT_ORDER，未知组件排最后"""
    try:
        return COMPONENT_ORDER.index(comp)
    except ValueError:
        return len(COMPONENT_ORDER)


def _item_text(item):
    return f"{item.id} {item.display_label} {item.description}".lower()


def _style_labels(name, secondary, *, size=12, bold=False):
    family = get_font_family_css()
    title = _TEXT_LABEL_STYLE.format(
        color=Colors.TEXT_PRIMARY,
        weight="font-weight: 600; " if bold else "",
        font_size=font_size_css(size),
        font_family=family,
    )
    set_style_sheet_if_changed(name, title)
    set_style_sheet_if_changed(
        secondary, f"color: {Colors.TEXT_MUTED}; background: transparent; {family} {font_size_css(11)}"
    )


class ItemRow(QWidget):
    """细项行 — 单个工具 / 单个智能体的开关 + 描述

    列布局对齐「技能启用」卡（名称 / 描述 / 开关），描述超长自动省略。

    位于 ComponentRow 卡片内部，故自身不再套 CardWidget（避免卡片嵌套），
    只做缩进与行内对齐。
    """

    toggled = pyqtSignal(str, bool)  # (item_id, enabled)

    def __init__(self, item: component_items.ComponentItem, enabled: bool, parent=None):
        super().__init__(parent)
        self._item_id = item.id
        self._match_text = _item_text(item)
        self._building = True

        layout = QHBoxLayout(self)
        layout.setContentsMargins(24, 2, 12, 2)
        layout.setSpacing(8)

        self._name_label = QLabel(item.display_label)
        self._name_label.setFixedWidth(150)
        layout.addWidget(self._name_label)

        # 描述（超长自动省略）：与技能卡同款 muted 副标题
        self._desc_label = _ElidedLabel(item.description)
        _style_labels(self._name_label, self._desc_label, size=11)
        self._desc_label.setMinimumWidth(40)
        layout.addWidget(self._desc_label, 1)

        self.switch = SwitchButton()
        SwitchStyles.configure(self.switch)
        self.switch.setChecked(enabled)
        self.switch.checkedChanged.connect(self._on_switch_changed)
        layout.addWidget(self.switch)
        self._building = False

    @property
    def item_id(self) -> str:
        return self._item_id

    def matches(self, keyword: str) -> bool:
        return not keyword or keyword in self._match_text

    def _on_switch_changed(self, checked: bool):
        if self._building:
            return
        self.toggled.emit(self._item_id, checked)

    def set_checked_silent(self, checked: bool):
        self._building = True
        self.switch.setChecked(checked)
        self._building = False

    def refresh_style(self):
        Colors.refresh()
        _style_labels(self._name_label, self._desc_label, size=11)


class ComponentRow(CardWidget):
    """组件卡片 — 组件名 + token 占用 + 总开关 + 可展开的细项列表

    卡片式外观对齐「技能启用」卡（CardWidget + 内边距），细项行在卡片内部展开。
    每个插件的每个组件各自显示 token 占用（见 set_tokens）。
    """

    toggled = pyqtSignal(str, bool)  # (component, enabled)
    item_toggled = pyqtSignal(str, str, bool)  # (component, item_id, enabled)

    def __init__(self, component: str, enabled: bool, parent=None):
        super().__init__(parent)
        self._component = component
        self._building = True
        self._items_loaded = False
        self._loaded_items = ()
        self._items_stale = True  # 细项数据是否已过期（组件开关后为 True）
        self._item_rows: Dict[str, ItemRow] = {}
        # 零工具插件（tools/ 只在加载期做副作用）：不暴露整类开关
        self._side_effect_only = False
        self._last_tokens = 0
        self._last_count = 0
        self._visible_count = 0
        # 首次展开时由 PluginSectionWidget 注入（请求卡片现枚举细项）
        self.expand_requested_cb = None
        # 高度变化通知（细项展开/收起后由宿主卡片重算 fixedHeight）
        self.height_changed_cb = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 4, 12, 4)
        outer.setSpacing(2)

        header = QWidget(self)
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(0, 0, 0, 0)
        header_layout.setSpacing(8)

        self._name_label = QLabel(_component_display_name(component))
        self._name_label.setFixedWidth(80)
        header_layout.addWidget(self._name_label)

        # 只管 tools / agents 两类，中文名已足够，不再显示英文组件名
        header_layout.addStretch(1)

        # token 占用：工具 = 每轮请求带上的 function schema，
        self._token_label = QLabel("")
        _style_labels(self._name_label, self._token_label)
        self._token_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self._token_label.setMinimumWidth(140)
        header_layout.addWidget(self._token_label)

        # 展开细项（可单独关闭其中某一项）
        self._expand_btn = TransparentToolButton(AppIcon.CHEVRON_RIGHT_MED, self)
        self._expand_btn.setFixedSize(22, 22)
        self._expand_btn.setCheckable(True)
        self._expand_btn.setToolTip("展开细项（可单独开关其中某一项）")
        self._expand_btn.toggled.connect(self._on_expand_toggled)
        header_layout.addWidget(self._expand_btn)

        self.switch = SwitchButton()
        SwitchStyles.configure(self.switch)
        self.switch.setChecked(enabled)
        self._component_on = enabled  # 空态提示区分「已关闭」还是「本就没有细项」
        self.switch.checkedChanged.connect(self._on_switch_changed)
        header_layout.addWidget(self.switch)

        outer.addWidget(header)

        # 细项容器（默认隐藏，展开时才构建内容）
        self._items_widget = QWidget(self)
        self._items_layout = QVBoxLayout(self._items_widget)
        self._items_layout.setContentsMargins(0, 2, 0, 2)
        self._items_layout.setSpacing(0)
        self._items_widget.setVisible(False)
        outer.addWidget(self._items_widget)

        self._expand_btn.setVisible(component_items.supports_items(component))
        self._building = False
        # 整行可点：设置手型光标提示可交互（仅对支持细项的组件）
        if component_items.supports_items(component):
            self.setCursor(Qt.PointingHandCursor)

    # ── 整行点击展开 / 折叠 ──

    def _hit_interactive_child(self, pos) -> bool:
        """点击是否落在开关 / 展开按钮上（这些控件自己处理点击，不该再切换展开）"""
        child = self.childAt(pos)
        if child is None:
            return False
        for w in (self.switch, self._expand_btn):
            if child is w or w.isAncestorOf(child):
                return True
        return False

    def mouseReleaseEvent(self, e):
        """点击卡片任意位置切换细项展开（开关与展开按钮除外）"""
        if e.button() == Qt.LeftButton and component_items.supports_items(self._component) and not self._side_effect_only:
            if not self._hit_interactive_child(e.pos()):
                self._expand_btn.setChecked(not self._expand_btn.isChecked())
        super().mouseReleaseEvent(e)

    # ── 细项懒加载 ──

    def _on_expand_toggled(self, expanded: bool):
        self._set_chevron(expanded)
        self._items_widget.setVisible(expanded)
        # 每次展开都重新加载：细项可能因搜索过滤被隐藏、或因组件整类开关而状态
        # 变化，只在首次展开时加载的话，后续展开会停在过期/被过滤的空列表上
        if expanded and self.expand_requested_cb is not None:
            self.expand_requested_cb(self._component)
        self._notify_height_changed()

    def _notify_height_changed(self):
        if self.height_changed_cb is not None:
            self.height_changed_cb()

    def _set_chevron(self, expanded: bool):
        self._expand_btn.setIcon(AppIcon.CHEVRON_DOWN_MED if expanded else AppIcon.CHEVRON_RIGHT_MED)

    @property
    def is_expanded(self) -> bool:
        return self._expand_btn.isChecked()

    @property
    def is_loaded(self) -> bool:
        """细项行是否已构建（供宿主页判断是否只需同步状态而非重建）"""
        return self._items_loaded

    @property
    def is_stale(self) -> bool:
        """细项数据是否过期——组件整类开关会改变可枚举集合，需重新枚举"""
        return self._items_stale

    def mark_items_stale(self):
        """标记细项数据过期：下次展开强制重新枚举

        场景：组件在**折叠状态**下被整类开关。热重载后 registry 才恢复，
        而重建只在展开态执行，折叠态下拿不到——若不标记，用户之后展开
        会看到热重载前的空列表（工具的注册/注销发生在 loader 层）。
        """
        self._items_stale = True

    def load_items(self, items: List[component_items.ComponentItem], enabled_fn) -> None:
        """搜索输入连续命中相同细项时保留控件，清单变更时仍重新构建。"""
        self._items_stale = False
        snapshot = tuple(items)
        if items and self._loaded_items == snapshot:
            self.sync_item_states(enabled_fn)
            return
        self._loaded_items = snapshot
        while self._items_layout.count():
            item = self._items_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        self._item_rows.clear()

        if not items:
            # 组件整类关闭时 loader 不会注册它的工具/智能体，枚举必然为空——
            # 此时提示要说清原因，否则用户只看到一片空白
            text = (
                "组件已关闭，开启后可单独配置其中的条目" if not self._component_on else ("该组件没有可单独配置的细项")
            )
            empty = QLabel(text)
            empty.setStyleSheet(
                _TEXT_LABEL_STYLE.format(
                    color=Colors.TEXT_MUTED,
                    weight="",
                    font_size=font_size_css(11),
                    font_family=get_font_family_css(),
                )
            )
            empty.setContentsMargins(52, 2, 12, 2)
            self._items_layout.addWidget(empty)
            self._items_loaded = True
            return

        for it in items:
            row = ItemRow(it, enabled_fn(it.id), self)
            # 形参顺序必须匹配信号签名 (item_id, enabled)，按位置传参
            row.toggled.connect(
                lambda item_id, enabled, component=self._component: self.item_toggled.emit(component, item_id, enabled)
            )
            self._items_layout.addWidget(row)
            self._item_rows[it.id] = row
        self._items_loaded = True

    def reload_items(self, items: List[component_items.ComponentItem], enabled_fn) -> None:
        """整类开关后同步所有细项状态，再由调用方恢复搜索过滤。"""
        self.load_items(items, enabled_fn)
        self.set_all_items_visible()

    def set_all_items_visible(self):
        """恢复全部细项行可见（清空搜索 / 重建后调用，抵消上一次过滤的隐藏）"""
        for row in self._item_rows.values():
            row.setVisible(True)

    def set_expanded(self, expanded: bool, silent: bool = True):
        if expanded == self.is_expanded:
            return
        if silent:
            self._expand_btn.blockSignals(True)
        self._expand_btn.setChecked(expanded)
        self._set_chevron(expanded)
        if silent:
            self._expand_btn.blockSignals(False)
        self._items_widget.setVisible(expanded)
        self._notify_height_changed()

    def apply_item_filter(self, keyword: str, hits: Optional[Set[str]] = None):
        """按关键词过滤细项行；hits 为搜索命中的 item_id 集合（优先级更高）

        关键词为空时恢复全部行可见——否则上一次搜索隐藏的行会一直留着，
        表现为「清空搜索后列表刷新不出来」。
        """
        if not self._items_loaded:
            return
        for item_id, row in self._item_rows.items():
            if hits is not None:
                row.setVisible(item_id in hits)
            else:
                row.setVisible(row.matches(keyword))

    def sync_item_states(self, enabled_fn):
        for item_id, row in self._item_rows.items():
            row.set_checked_silent(enabled_fn(item_id))

    def set_tokens(self, tokens: int, count: int, visible_count: Optional[int] = None) -> None:
        """显示 token 占用；tokens<=0 表示该组件无上下文成本（留空）"""
        self._last_tokens = tokens
        self._last_count = count
        self._visible_count = count if visible_count is None else visible_count
        self._render_tokens()

    def _render_tokens(self) -> None:
        if self._side_effect_only:
            self._token_label.setText(_SIDE_EFFECT_ONLY_TEXT)
            return
        if self._visible_count != self._last_count:
            self._token_label.setText(
                f"已注册 {self._last_count} 项 · 默认主对话 {self._visible_count} 项 · ≈{self._last_tokens:,} tokens"
            )
            return
        if self._last_tokens <= 0:
            self._token_label.setText("")
            return
        self._token_label.setText(f"{self._last_count} 项 · ≈{self._last_tokens:,} tokens")

    def set_side_effect_only(self, side_effect_only: bool) -> None:
        """零工具插件只标注、不给整类开关。

        有些插件（node-runtime / python-runtime）的 tools/ 目录不注册任何可调用
        工具，register() 只在加载期做副作用（把随包运行时注入 PATH）。开关留着
        会被当成普通工具组误关，实际连带关掉注入——依赖 npx/uvx 的 MCP 全部
        起不来。这类行只保留提示，不提供关闭入口。
        """
        if self._side_effect_only == side_effect_only:
            return
        self._side_effect_only = side_effect_only
        self.switch.setVisible(not side_effect_only)
        self._expand_btn.setVisible(not side_effect_only and component_items.supports_items(self._component))
        self._token_label.setToolTip(_SIDE_EFFECT_ONLY_TIP if side_effect_only else "")
        self._render_tokens()
        if side_effect_only:
            self.setCursor(Qt.ArrowCursor)
        elif component_items.supports_items(self._component):
            self.setCursor(Qt.PointingHandCursor)
        else:
            self.setCursor(Qt.ArrowCursor)

    # ── 交互 ──

    def _on_switch_changed(self, checked: bool):
        if self._building:
            return
        self._component_on = checked
        self.toggled.emit(self._component, checked)

    def set_checked_silent(self, checked: bool):
        self._building = True
        self.switch.setChecked(checked)
        self._building = False
        # 静默回写也要更新内部状态：空态文案用它区分「组件已关闭」与「本就没有
        # 细项」。打开设置页时 _apply_state 走的就是这条路径，不回写会错报
        # 「该组件没有可单独配置的细项」（开关明明是关的）。
        self._component_on = checked

    def refresh_style(self):
        Colors.refresh()
        _style_labels(self._name_label, self._token_label)
        for row in self._item_rows.values():
            row.refresh_style()


class PluginSectionWidget(QWidget):
    """插件小节 — 插件名 + 来源标签 + 组件行列表"""

    component_toggled = pyqtSignal(str, str, bool)  # (plugin_name, component, enabled)
    item_toggled = pyqtSignal(str, str, str, bool)  # (plugin_name, component, item_id, enabled)
    items_expanding = pyqtSignal(str, str)  # (plugin_name, component) 首次展开，请求加载细项
    size_changed = pyqtSignal()  # 内部高度变化（细项展开/收起）

    def __init__(self, plugin_name: str, description: str, is_system: bool, components: list, parent=None):
        super().__init__(parent)
        self._plugin_name = plugin_name

        section_layout = QVBoxLayout(self)
        section_layout.setContentsMargins(0, 2, 0, 2)
        section_layout.setSpacing(3)

        header = QWidget(self)
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(8, 6, 8, 2)
        header_layout.setSpacing(8)

        kind_color = "#e74c3c" if is_system else "#2ecc71"
        anchor = QWidget(header)
        anchor.setFixedSize(3, 14)
        anchor.setStyleSheet(f"background: {kind_color}; border: none; border-radius: 1px;")
        header_layout.addWidget(anchor)

        # 实例属性：refresh_style 主题刷新时需重建样式（构造时 Colors 为旧主题值）
        self._name_label = QLabel(plugin_name)
        header_layout.addWidget(self._name_label)

        kind_tag = QLabel("系统" if is_system else "用户")
        kind_tag.setStyleSheet(
            _SOURCE_TAG_STYLE.format(
                color=kind_color,
                font_size=font_size_css(10),
                font_family=get_font_family_css(),
            )
        )
        header_layout.addWidget(kind_tag)

        desc_label = _ElidedLabel(description or "")
        self._desc_label = desc_label
        _style_labels(self._name_label, self._desc_label, bold=True)
        header_layout.addWidget(desc_label, 1)
        section_layout.addWidget(header)

        self._rows: Dict[str, ComponentRow] = {}
        for comp in sorted(components, key=_order_key):
            row = ComponentRow(comp, True, self)
            # 信号签名是 (component, enabled)，按位置传参
            row.toggled.connect(
                lambda component, enabled, name=self._plugin_name: self.component_toggled.emit(name, component, enabled)
            )
            row.item_toggled.connect(
                lambda component, item_id, enabled: self.item_toggled.emit(
                    self._plugin_name, component, item_id, enabled
                )
            )
            row.expand_requested_cb = lambda component=comp: self.items_expanding.emit(self._plugin_name, component)
            row.height_changed_cb = self.size_changed.emit
            section_layout.addWidget(row)
            self._rows[comp] = row

    @property
    def plugin_name(self) -> str:
        return self._plugin_name

    def component_row(self, component: str) -> Optional[ComponentRow]:
        return self._rows.get(component)

    def load_component_items(self, component: str, items: List[component_items.ComponentItem], enabled_fn):
        row = self.component_row(component)
        if row is not None:
            row.load_items(items, enabled_fn)

    def reload_component_items(self, component: str, items: List[component_items.ComponentItem], enabled_fn):
        """重建细项行；只对已展开的组件做（未展开时构建几十行纯属浪费）"""
        row = self.component_row(component)
        if row is not None and row.is_expanded:
            row.reload_items(items, enabled_fn)

    def set_component_expanded(self, component: str, expanded: bool):
        row = self.component_row(component)
        if row is not None:
            row.set_expanded(expanded)

    def apply_item_filter(self, component: str, keyword: str, hits: Optional[Set[str]]):
        row = self.component_row(component)
        if row is not None:
            row.apply_item_filter(keyword, hits)

    def refresh_style(self):
        Colors.refresh()
        _style_labels(self._name_label, self._desc_label, bold=True)
        for row in self._rows.values():
            row.refresh_style()


class PluginComponentsCard(DynamicHeightExpandCardMixin, ExpandSettingCard):
    """插件组件开关卡 — 按插件分组控制某一类组件（工具 / 智能体）的启停

    一张卡只管一类组件：设置页用两张卡分别承载「工具启用」与「智能体启用」。
    动态高度与滚轮行为由 DynamicHeightExpandCardMixin 接管。
    """

    def __init__(
        self,
        parent=None,
        components=("tools",),
        title: str = "工具启用",
        content: str = "按插件控制其工具的启停",
        icon=None,
    ):
        # 白名单收敛：调用方误传 hooks 等未开放的组件时静默忽略（不留死开关）。
        # 必须在 super().__init__ 之前——基类构造里就会走到 _collect_entries
        self._components = tuple(c for c in components if c in _MANAGED_COMPONENTS) or ("tools",)
        super().__init__(
            icon if icon is not None else get_icon("配置管理"),
            title,
            content,
            parent,
        )
        self._pool: Dict[str, PluginSectionWidget] = {}
        self._entries: List[tuple] = []  # [(name, is_system, description, [components])]
        self._visible: List[tuple] = []  # [(entry, matched_components | None)]
        self._item_hits: Dict[str, Dict[str, Set[str]]] = {}  # {plugin: {component: {item_id}}}
        self._keyword = ""
        self._page_limit = _PAGE_SIZE
        self._sig: Optional[tuple] = None
        self._total = 0
        self._component_off = 0
        self._tokens = 0  # 当前启用组件的 token 占用合计
        # ── 分批构建状态 ──
        self._pending: List[tuple] = []  # 待构建的 (entry, matched)
        self._built = 0  # 已构建并挂载的数量
        self._token = 0  # 重建令牌：用于作废过期的分批回调
        self._adjusting = False  # resizeEvent → _adjust_view_size 的重入保护
        self._height_resync_queued = False  # 下一帧高度校正是否已排队
        self._batch_timer = QTimer(self)
        self._batch_timer.setSingleShot(True)
        self._batch_timer.setInterval(0)
        self._batch_timer.timeout.connect(self._build_next_batch)
        # 复用的尾部控件（分页按钮 / 空态提示），避免每次重建堆积孤儿 widget
        self._more_btn: Optional[PushButton] = None
        self._empty_label: Optional[QLabel] = None
        # 尾部容器始终留在布局最后，包括没有匹配项时。
        self._tail_widget = QWidget(self)
        self._tail_layout = QVBoxLayout(self._tail_widget)
        self._tail_layout.setContentsMargins(0, 2, 0, 2)
        self._tail_layout.setSpacing(4)

        # 组件行直接进 viewLayout：外层分页自身是滚动区，内嵌滚动区会导高度塌缩
        self.viewLayout.setSpacing(4)
        self._body_layout = self.viewLayout

        self._build_search_bar()
        self._rebuild()

    # ── 构建 ──

    def _build_search_bar(self):
        kinds = "/".join(_component_display_name(c) for c in self._components)
        self._search_bar = SearchLineEdit(self)
        self._search_bar.setPlaceholderText(f"搜索插件名 / {kinds}名")
        self._search_bar.setClearButtonEnabled(True)
        self._search_bar.setFixedHeight(32)
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(_SEARCH_DEBOUNCE_MS)
        self._search_timer.timeout.connect(self._rebuild)
        self._search_bar.textChanged.connect(self._on_search_text_changed)

    def _pm(self):
        from ....dependencies import component_switches

        return component_switches

    def _collect_entries(self) -> List[tuple]:
        """[(name, is_system, description, [components])]，system 优先、同名按字母序

        只保留本卡负责的组件（self._components）；一个都不含的插件不出现。
        """
        pm = self._pm()
        plugins = sorted(pm.get_enabled_plugins(), key=lambda p: (not p.is_system, p.name.lower()))
        entries = []
        for plugin in plugins:
            comps = [c for c, v in plugin.components.items() if v and c in self._components]
            if not comps:
                continue
            entries.append(
                (plugin.name, plugin.is_system, plugin.description or "", tuple(sorted(comps, key=_order_key)))
            )
        return entries

    def _signature(self, entries=None) -> tuple:
        """复用本轮清单和不可变禁用集，显示来源和描述变更同样需要刷新。"""
        try:
            return tuple(self._entries if entries is None else entries), self._pm().disabled_keys()
        except Exception as exc:
            logger.warning(f"[PluginComponentsCard] 计算签名失败: {exc}")
            return ()

    # ── 过滤 ──

    def _on_search_text_changed(self, text: str):
        self._keyword = (text or "").strip()
        self._page_limit = _SEARCH_PAGE_SIZE if self._keyword else _PAGE_SIZE
        self._search_timer.start()

    def _match(self, keyword: str) -> tuple:
        """按关键词过滤条目

        Returns:
            (visible, item_hits)
            - visible: [(entry, matched_components | None)]，None 表示该插件全组件显示
            - item_hits: {plugin: {component: {item_id}}}，细项命中的集合
        """
        if not keyword:
            return [(e, None) for e in self._entries], {}

        kw = keyword.lower()
        visible: List[tuple] = []
        item_hits: Dict[str, Dict[str, Set[str]]] = {}
        # 只有关键词足够长才做细项匹配（否则命中过多且要付索引构建成本）
        index = component_items.build_item_index() if len(kw) >= _ITEM_SEARCH_MIN_LEN else {}
        disabled = {}
        if len(kw) >= _ITEM_SEARCH_MIN_LEN:
            # 被停用的工具不会注册，用户仍能通过稳定名称找到并重新打开它。
            for key in self._sig[1] if self._sig else ():
                if not isinstance(key, str):
                    continue
                parts = key.split(":", 2)
                if len(parts) == 3 and kw in parts[2].lower():
                    disabled.setdefault((parts[0], parts[1]), set()).add(parts[2])

        for entry in self._entries:
            name, _is_system, desc, comps = entry
            # 插件名/描述命中 → 整个插件显示
            if kw in name.lower() or kw in desc.lower():
                visible.append((entry, None))
                continue

            matched: List[str] = []
            hits: Dict[str, Set[str]] = {}
            for comp in comps:
                if kw in comp.lower() or kw in _component_display_name(comp).lower():
                    matched.append(comp)
                    continue
                # 细项命中
                ids = {it.id for it in index.get(name, {}).get(comp, ()) if kw in _item_text(it)}
                ids.update(disabled.get((name, comp), ()))
                if ids:
                    matched.append(comp)
                    hits[comp] = ids
            if matched:
                visible.append((entry, matched))
                if hits:
                    item_hits[name] = hits
        return visible, item_hits

    # ── 重建 / 挂载 ──

    def _rebuild(self, *, refresh=False, force=False):
        """重算过滤结果并**分批**挂载

        一次性挂载全部小节会阻塞主线程 ~250ms（65 插件 / 104 组件），
        表现为「打开设置面板卡一下」。这里首帧只构建 _FIRST_BATCH 个，
        剩余部分在后续事件循环里分批补齐，用户立刻就能滚动和点击。

        ★ 重建期开高度下限：清空旧小节 → 再挂回，中间帧高度偏小会把外层
        滚动条的 value 钳低（列表粘在中间位置不回弹）。内容最终高度不变，
        重建全程保持原高度即可；真变矮时由 _finish_mount 释放后收缩一次。
        """
        entries = self._collect_entries()
        signature = self._signature(entries)
        if refresh and not force and signature == self._sig:
            return
        self.begin_height_guard()
        self._batch_timer.stop()
        self._token += 1
        if force or signature != self._sig:
            if self._sig is not None:
                component_items.invalidate_item_index()
                invalidate_token_cache()
            old = {entry[0]: entry for entry in self._entries}
            current = {entry[0]: entry for entry in entries}
            for name, section in tuple(self._pool.items()):
                if name not in current or current[name] != old.get(name):
                    section.hide()
                    self._pool.pop(name).deleteLater()
                else:
                    for row in section._rows.values():
                        row.mark_items_stale()
        self._sig = signature
        self._entries = entries
        self._visible, self._item_hits = self._match(self._keyword)
        self._recompute_counts(signature[1] if signature else None)

        pending = self._visible[: self._page_limit]
        # 相邻搜索词常命中同一批插件。此时只改细项和开关，不反复隐藏、挂载整棵控件树。
        if not pending or pending != self._pending or self._built < len(pending):
            while self._body_layout.count():
                self._body_layout.takeAt(0)
            self._body_layout.addWidget(self._search_bar)
            self._body_layout.addWidget(self._tail_widget)
            for section in self._pool.values():
                section.hide()
        self._pending = pending
        self._built = 0
        self._build_next_batch(first=True)

    def _build_next_batch(self, first: bool = False):
        """构建下一批小节

        Args:
            first: 首帧批次，数量用 _FIRST_BATCH（更小，让首屏更快出现）
        """
        token = self._token
        # 折叠态不构建：内容不可见，没必要付这份开销（展开时会自动续上）
        if not self.isExpand:
            self._finish_mount()
            return
        if self._built >= len(self._pending):
            self._finish_mount()
            return

        batch = _FIRST_BATCH if first else _BATCH_SIZE
        target = min(self._built + batch, len(self._pending))
        pm = self._pm()

        mounting = self._pending[self._built : target]
        for entry, matched in mounting:
            if token != self._token:
                return  # 期间又发生了重建/搜索，本批次作废
            name = entry[0]
            section = self._pool.get(name)
            if section is None:
                section = self._create_section(entry)
                self._pool[name] = section
            self._apply_state(section, entry, matched, pm)
            if self._body_layout.indexOf(section) < 0:
                self._body_layout.insertWidget(self._body_layout.count() - 1, section)
                section.show()
        self._built = target
        if not self._keyword:
            # 每批都在布局重新挂好后恢复被搜索隐藏的细项，不能在 takeAt 期间改显隐。
            for entry, _ in mounting:
                for row in self._pool[entry[0]]._rows.values():
                    if row.is_expanded:
                        row.set_all_items_visible()

        self._finish_mount()
        if self._built < len(self._pending):
            self._batch_timer.start()

    def _finish_mount(self):
        """批次结束后的收尾：尾部控件 + 摘要 + 高度同步"""
        done = self._built >= len(self._pending)
        remaining = len(self._visible) - self._page_limit
        self._mount_more_button(remaining if done else 0)
        self._mount_empty_state(done and not self._visible)
        self._refresh_summary_text()
        # 全部批次挂完才释放高度下限：分批期间高度还在涨，提前释放会把
        # 外壳压到下批挂载前的高度，外层滚动值同样会被钳低。
        if done:
            self.end_height_guard()
        self._adjust_view_size()

    # ── 高度同步与滚轮：由 DynamicHeightExpandCardMixin 统一提供 ──

    def on_after_expand(self, is_expand: bool) -> None:
        """折叠期间会暂停分批构建（见 _build_next_batch），展开时接着做"""
        if is_expand and self._built < len(self._pending):
            self._batch_timer.start()

    def _create_section(self, entry: tuple) -> PluginSectionWidget:
        name, is_system, description, comps = entry
        section = PluginSectionWidget(name, description, is_system, comps, self)
        section.component_toggled.connect(self._on_component_toggled)
        section.item_toggled.connect(self._on_item_toggled)
        section.items_expanding.connect(self._on_items_expanding)
        section.size_changed.connect(self._adjust_view_size)
        return section

    @staticmethod
    def _sync_component(row, pm, name, comp):
        enabled = pm.is_component_enabled(name, comp)
        row.set_checked_silent(enabled)
        tokens, count, visible_count = estimate_component_tokens(name, comp)
        row.set_tokens(tokens, count, visible_count)
        # 仅启用且没有任何已注册或停用工具时才是纯加载副作用，其他情况须保留恢复开关。
        row.set_side_effect_only(comp == "tools" and enabled and not count and not pm.disabled_items(name, comp))
        return enabled

    def _apply_state(self, section: PluginSectionWidget, entry: tuple, matched: Optional[List[str]], pm):
        """回写开关状态、按匹配结果过滤、刷新 token 占用、处理搜索命中的自动展开"""
        name, _is_system, _desc, comps = entry
        keyword = self._keyword.lower()
        hits = self._item_hits.get(name, {})

        for comp in comps:
            visible = matched is None or comp in matched
            # 搜索会把插件内部的组件行一并过滤（只留命中的那些）
            row = section.component_row(comp)
            if row is None:
                continue
            row.setVisible(visible)
            if not visible:
                continue
            self._sync_component(row, pm, name, comp)

            # 搜索命中细项 → 自动展开并只显示命中的条目
            if comp in hits:
                self._ensure_items_loaded(section, name, comp, pm)
                section.set_component_expanded(comp, True)
                section.apply_item_filter(comp, keyword, hits[comp])
            elif keyword:
                section.set_component_expanded(comp, False)
            elif row.is_expanded and row.is_stale:
                self._ensure_items_loaded(section, name, comp, pm)

    def _component_items(self, plugin_name: str, component: str) -> List[component_items.ComponentItem]:
        """细项列表 + 被单独停用而枚举不到的那些项

        ⚠️ 后半段不能漏：工具的细项过滤发生在**注册期**（plugin_tool_loader 在
        register 时就跳过被停用的），被停用的工具根本不进 registry，自然也枚举
        不到。不把配置里记录的停用项补回来的话，用户关掉某个工具后它就从列表
        里蒸发了——想再打开只能手改配置文件。
        """

        items = list(component_items.list_component_items(plugin_name, component))
        try:
            disabled = self._pm().disabled_items(plugin_name, component)
        except Exception:
            disabled = []
        if disabled:
            have = {it.id for it in items}
            for name in disabled:
                if name not in have:
                    items.append(component_items.ComponentItem(id=name))
            items.sort(key=lambda it: it.id)
        return items

    def _ensure_items_loaded(self, section: PluginSectionWidget, plugin_name: str, component: str, pm):
        """现枚举细项并构建行（首次展开时调用）"""
        items = self._component_items(plugin_name, component)
        section.load_component_items(
            component, items, pm.item_filter(plugin_name, component)
        )

    def _on_items_expanding(self, plugin_name: str, component: str):
        """组件行每次展开：重建细项行（拿最新启用状态）并按当前搜索词过滤"""
        section = self._pool.get(plugin_name)
        if section is None:
            return
        pm = self._pm()
        row = section.component_row(component)
        if row is not None and row.is_loaded and not row.is_stale:
            # 已构建且数据未过期：同步启用状态 + 复位可见性即可（重建会频繁
            # deleteLater，且没必要——行集合只随组件开关变，那时会标 stale）
            row.sync_item_states(pm.item_filter(plugin_name, component))
        else:
            self._ensure_items_loaded(section, plugin_name, component, pm)
        hits = self._item_hits.get(plugin_name, {}).get(component)
        if hits is not None:
            section.apply_item_filter(component, self._keyword.lower(), hits)
        elif row is not None:
            row.set_all_items_visible()
        self._adjust_view_size()

    def _mount_more_button(self, remaining: int):
        """「显示更多」按钮复用同一个实例（每次新建会在卡片上堆积孤儿控件）"""
        if remaining <= 0:
            if self._more_btn is not None:
                self._more_btn.hide()
            return
        if self._more_btn is None:
            self._more_btn = PushButton(self._tail_widget)
            self._more_btn.clicked.connect(self._on_show_more)
            self._tail_layout.addWidget(self._more_btn)
        self._more_btn.setText(f"显示更多（还有 {remaining} 个插件）")
        self._more_btn.show()

    def _mount_empty_state(self, show: bool):
        if show:
            if self._empty_label is None:
                self._empty_label = QLabel(self._tail_widget)
                self._empty_label.setAlignment(Qt.AlignCenter)
                self._tail_layout.addWidget(self._empty_label)
            self._empty_label.setText("没有匹配的插件或组件")
            self._empty_label.setStyleSheet(
                f"color: {Colors.TEXT_MUTED}; background: transparent; "
                f"{get_font_family_css()} font-size: {scale_font_size(12)}px;"
            )
            self._empty_label.show()
        elif self._empty_label is not None:
            self._empty_label.hide()

    def _on_show_more(self):
        """扩页后继续分批——不重置已构建部分，视觉上连续补在下面"""
        self._page_limit += _PAGE_STEP
        self._pending = self._visible[: self._page_limit]
        self._batch_timer.start()

    # ── 统计 ──

    def _recompute_counts(self, keys=None):
        """重算摘要计数（仅在重建时执行，toggle 走增量）

        token 汇总只统计**当前启用**的组件——停用掉的不会进 prompt，
        算进来会让「这个插件到底占多少」失真。
        """
        try:
            if keys is None:
                keys = self._pm().disabled_keys()
            total = 0
            component_off = 0
            tokens = 0
            _prime_tool_counts(self._entries, lambda name: f"{name}:tools" not in keys)
            for name, _is_system, _desc, comps in self._entries:
                for comp in comps:
                    total += 1
                    if f"{name}:{comp}" in keys:
                        component_off += 1
                        continue
                    tokens += estimate_component_tokens(name, comp)[0]
            self._total = total
            self._component_off = component_off
            self._tokens = tokens
        except Exception as e:
            logger.warning(f"[PluginComponentsCard] 统计组件数量失败: {e}")

    def _refresh_summary_text(self):
        card = self.card
        if not hasattr(card, "contentLabel"):
            return
        if not self._total:
            card.contentLabel.setText("暂无组件")
            return
        text = f"共 {self._total} 个 · 停用 {self._component_off} 个"
        if self._tokens:
            text += f" · 启用中 ≈{self._tokens:,} tokens"
        if self._keyword:
            text += f" · 匹配 {len(self._visible)} 个插件"
        card.contentLabel.setText(text)

    # ── 交互 ──

    def _reload_toggled_items(self, section: PluginSectionWidget, component: str, pm):
        name = section.plugin_name
        items = self._component_items(name, component)
        section.reload_component_items(component, items, pm.item_filter(name, component))
        hits = self._item_hits.get(name, {}).get(component)
        if hits is not None:
            section.apply_item_filter(component, self._keyword.lower(), hits)

    def _on_component_toggled(self, plugin_name: str, component: str, enabled: bool):
        try:
            from ....dependencies import ui_control

            pm = self._pm()
            if pm.is_component_enabled(plugin_name, component) == enabled:
                return  # 幂等（重建后的陈旧信号）
            pm.set_component_enabled(plugin_name, component, enabled)
            # 停用后该组件不再进 prompt，token 汇总要跟着变
            tokens = estimate_component_tokens(plugin_name, component)[0]
            self._tokens += tokens if enabled else -tokens
            self._component_off += -1 if enabled else 1
            self._sig = self._signature()
            self._refresh_summary_text()
            # 组件整类开关后细项可用性会变。仅「关闭」方向在此同步重建——
            # 此刻热重载（singleShot(0)）尚未执行，registry 里该插件工具还在，
            # 枚举仍是全量。「开启」方向此刻 registry 还是空的（工具要等
            # 热重载才注册回来），同步重建只会得到空列表（用户看到的「开启
            # 总项后列表不全」）；开启方向交给 _run_hot_reload 完成后按
            # 各自的目标重建，届时枚举才正确。
            section = self._pool.get(plugin_name)
            if section is not None:
                # 两个方向都标 stale：开启方向要等热重载后 registry 才有数据，
                # 折叠态下拿不到——标记后用户展开时会重新枚举。
                row = section.component_row(component)
                if row is not None:
                    row.mark_items_stale()
                if not enabled:
                    self._reload_toggled_items(section, component, pm)
                    self._adjust_view_size()
            self._defer_hot_reload(
                ui_control.on_plugin_component_toggled,
                plugin_name,
                component,
                enabled,
                rebuild_items=(plugin_name, component),
            )
        except Exception as e:
            logger.error(f"[PluginComponentsCard] 切换 {plugin_name}:{component} 失败: {e}")

    def _on_item_toggled(self, plugin_name: str, component: str, item_id: str, enabled: bool):
        """单个工具 / 智能体的开关"""
        try:
            from ....dependencies import ui_control

            pm = self._pm()
            if pm.is_item_enabled(plugin_name, component, item_id) == enabled:
                return  # 幂等
            # 组件整类停用时打开细项 → 连带开启组件。用户点了开关就是想用；
            # 否则这次开启要等组件手动打开后才生效，表现为「开了没反应」。
            enabling_parent = enabled and not pm.is_component_enabled(plugin_name, component)
            if enabling_parent:
                pm.set_component_enabled(plugin_name, component, True)
                self._component_off -= 1
                section = self._pool.get(plugin_name)
                if section is not None:
                    row = section.component_row(component)
                    if row is not None:
                        row.set_checked_silent(True)
            pm.set_item_enabled(plugin_name, component, item_id, enabled)
            self._sig = self._signature()
            self._refresh_summary_text()
            # 连带开启整类时，热重载后要恢复其他细项的真实状态。
            self._defer_hot_reload(
                ui_control.on_plugin_item_toggled,
                plugin_name,
                component,
                item_id,
                enabled,
                rebuild_items=(plugin_name, component) if enabling_parent else None,
            )
        except Exception as e:
            logger.error(f"[PluginComponentsCard] 切换细项 {plugin_name}:{component}:{item_id} 失败: {e}")

    def _defer_hot_reload(self, fn, *args, rebuild_items=None):
        """把热重载挪到下一轮事件循环

        重载涉及写盘、模块导入与 registry 重建，同步做会卡住 SwitchButton
        的动画；延后一轮让开关先渲染出按下状态，再显示等待光标。

        Args:
            rebuild_items: 重载后需要重建细项行的 (plugin_name, component)。
                传 None 表示一行都不重建（只刷 token）——单个条目开关时用，
                否则用户会看到整片开关闪一下。
        """
        # 同一轮事件里可能连续切换多个组件，回调各自保存目标。
        QTimer.singleShot(0, lambda: self._run_hot_reload(fn, *args, rebuild_items=rebuild_items))

    def _run_hot_reload(self, fn, *args, rebuild_items=None):
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            result = fn(*args) or {}
            ok = any(bool(v) for v in result.values()) if isinstance(result, dict) else bool(result)
            if not ok:
                logger.warning(f"[PluginComponentsCard] {fn.__name__} 已保存，但热重载未执行（可能需重启生效）")
        except Exception as e:
            logger.error(f"[PluginComponentsCard] 热重载失败: {e}")
        finally:
            QApplication.restoreOverrideCursor()
            # 重载后工具/智能体集合可能变了，两套缓存都要失效
            component_items.invalidate_item_index()
            invalidate_token_cache()
            if not sip.isdeleted(self):
                self._refresh_after_reload(rebuild_items)

    def _refresh_after_reload(self, rebuild_items=None):
        """热重载后按实际状态刷新：token 汇总 + （按需）细项行

        Args:
            rebuild_items: (plugin_name, component)。只重建这一处的细项行；
                其余组件一律不动——重建是 deleteLater + 新建，用户会看到
                整片开关闪一下，代价太大。单个条目开关时传 None。
        """
        try:
            pm = self._pm()
            self._recompute_counts()
            for section in self._pool.values():
                for comp, row in section._rows.items():
                    if not row.isVisible():
                        if rebuild_items == (section.plugin_name, comp):
                            row.mark_items_stale()
                        continue
                    enabled = self._sync_component(row, pm, section.plugin_name, comp)
                    # 只重建目标组件：整类开关会改变该组件下细项的可用性。
                    # 单个条目开关时 rebuild_items 为 None，列表原样保留。
                    # ★ 且仅组件当前「启用」时重建：关闭方向的热重载会把工具
                    # 从 registry 注销，此刻枚举拿不到全量——重建会把 toggle
                    # 同步路径建好的全量列表冲成空列表。
                    if (section.plugin_name, comp) == rebuild_items and row.is_expanded and enabled:
                        self._reload_toggled_items(section, comp, pm)
            self._refresh_summary_text()
            self._adjust_view_size()
        except Exception as e:
            logger.warning(f"[PluginComponentsCard] 重载后刷新失败: {e}")

    # ── 外部刷新 ──

    def refresh_components(self, force: bool = False):
        """重建插件小节（设置卡打开 / 插件热重载后调用）

        Args:
            force: True 时忽略脏检查强制重建，并丢弃细项与 token 缓存
        """
        self._rebuild(refresh=True, force=force)

    def refresh_style(self):
        """主题变更刷新"""
        for section in self._pool.values():
            section.refresh_style()
