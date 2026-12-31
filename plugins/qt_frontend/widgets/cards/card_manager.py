# -*- coding: utf-8 -*-
"""
中央卡片管理器 - 按窗口隔离管理所有卡片的显示状态

设计原则：
- 每个窗口独立管理自己的卡片（通过 window_id 隔离）
- 系统卡片组窗口内互斥：同一窗口内所有标记为 system 的卡片，一次只能显示一张
- 非系统卡片同容器互斥：Tool/SubAgent 等同容器内互斥
- 不同容器可共存（如 Top 的 Todo + Bottom 的 Tool）
- Question 强制覆盖所有
- 系统卡片活跃时（question 除外）：压制所有非系统卡片

优先级层级：
  1. Question（强制覆盖一切）
  2. 命令卡片（压制 tool/sub_agent）
  3. 系统卡片（settings/history/memory 等）
  4. 实时卡片（todo/tool/sub_agent）—— 系统卡片存在时被压制
"""

from enum import Enum
from typing import Any, Callable, Dict, List, Optional
from weakref import WeakMethod

from loguru import logger


def _animate_card_popup(widget) -> None:
    """浮动卡弹入过渡：淡入（ENTER_MS / EASE_ENTER），消灭「凭空弹出」。

    仅在「从隐藏到可见」时调用（show_card 已可见路径早退，天然幂等）。
    动画结束摘除 opacity effect，不给卡留常驻离屏合成开销（I4 同则）。
    预置 opacity=0 后再 fade：fade_widget 复用现有 effect 的实测值起步，
    不预置则 current=1.0、差值为 0，retarget 直接置终值无动画。
    """
    try:
        from PyQt5.QtWidgets import QGraphicsOpacityEffect, QWidget

        from ...utils.design_tokens import Animations
        from ...utils.motion import fade_widget

        # QWidget 只能有一种特效，替换会直接销毁插件的阴影或上一次仍在运行的淡入。
        if not isinstance(widget, QWidget) or widget.graphicsEffect() is not None or not Animations.motion_enabled():
            return
        effect = QGraphicsOpacityEffect(widget)
        effect.setOpacity(0.0)
        widget.setGraphicsEffect(effect)
        widget._fade_effect = effect  # 预置给 fade_widget 复用（含动画对象）

        def _cleanup() -> None:
            try:
                if widget.graphicsEffect() is effect:
                    widget.setGraphicsEffect(None)
            except RuntimeError:
                pass  # C++ 对象已销毁（动画期内卡被关/卸载）
            # effect 已随 setGraphicsEffect(None) 销毁：引用与动画对象一并失效，
            # 残留会让下一次弹出复用 target 已死的动画（整卡透明，见 fade_widget）。
            anim = getattr(widget, "_fade_anim", None)
            if anim is not None:
                try:
                    anim.deleteLater()
                except RuntimeError:
                    pass
            widget._fade_effect = None
            widget._fade_anim = None

        fade_widget(widget, 1.0, duration=Animations.ENTER_MS, curve=Animations.EASE_ENTER, on_finished=_cleanup)
    except RuntimeError:
        raise
    except Exception as e:  # noqa: BLE001 — 过渡失败不影响弹出本身
        logger.debug(f"[CardManager] 弹出过渡跳过: {e}")


class ContainerType(Enum):
    """卡片容器类型（全项目唯一权威定义）

    ⚠️ 任何模块都必须从本处导入，不要再定义第二份同名枚举：Enum 成员按 `is`
    比较，两份枚举的同名成员互不相等，而 CardManager 内部用容器类型作 dict 键
    —— 混用时注册与查询会静默落在不同桶里（详见 plugins/qt_frontend/widgets/cards/__init__.py）。
    """

    TOP = "top"  # chatscroll 上方
    BOTTOM = "bottom"  # chatscroll 下方
    # 输入补全浮层（命令卡片 / 文件提及卡片）——紧贴输入框上方、位于 BOTTOM 之下。
    # 与 BOTTOM 分离的理由：补全卡是"输入的延伸"（跟光标绑定），而 BOTTOM 里的
    # 是"系统状态"（子智能体/排队/撤销）与"系统模态"。同容器时两者争抢同一段
    # 高度预算，实测排队卡会被压在命令卡参数行上重叠；拆层后互不干扰。
    COMPLETION = "completion"
    LEFT = "left"  # 内容区左侧停靠区（Tab 级全局卡片 / UI 插件卡片）
    RIGHT = "right"  # 内容区右侧停靠区（Tab 级全局卡片 / UI 插件卡片）


# ── 停靠区容器 ──
# LEFT/RIGHT 作为独立停靠区：
# - 仅同容器互斥（同一侧一次显示一张卡片）
# - 不参与系统卡片的跨容器压制（打开设置卡片不会关掉左右停靠面板）
# - 不被 question 卡片强制关闭
#
# BOTTOM 在 Tab 模式下通过 mark_coexist_containers() 加入共存集合，
# 与 LEFT/RIGHT 共存（TabManagerWindow._setup_ui 中配置）。
# 覆盖层（TOP）通过 QStackedWidget 仅替换对话区，与 LEFT/RIGHT/BOTTOM
# 无互斥关系：四向区域可同时存在、互不关闭。
DOCK_CONTAINER_TYPES = frozenset({ContainerType.LEFT, ContainerType.RIGHT})


# ── 全局卡片作用域 ──
# Tab 管理器级别的卡片（系统配置/服务商编辑/Hook 编辑/MCP 编辑等）
# 不再绑定单个对话窗口，统一注册在该保留 window_id 下。
# 对话级卡片（项目/会话/模型选择等）仍使用各窗口自己的 window_id。
GLOBAL_WINDOW_ID = "__global__"
# 统一会话架构：scope 是权威键名（session_id / GLOBAL_SCOPE）；旧 window_id 调用兼容。
GLOBAL_SCOPE = GLOBAL_WINDOW_ID


class CardManager:
    """每个窗口独立管理弹层、状态卡与停靠页。"""

    _instance = None

    @classmethod
    def get_instance(cls) -> "CardManager":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    @classmethod
    def reset_instance(cls):
        """重置单例（主要用于测试）。

        ★ T29：不能只置空引用——旧实例的 _window_data 里存着各窗口注册的卡片
        widget（含 CardContainer）。单例引用丢失后这些 Qt C++ 对象仍挂在原
        父级上，若测试随即构造新实例并触发卡片动画，残留的 QPropertyAnimation
        可能访问半销毁的旧卡片 → 0xC0000409 fastfail（无 Python 取证）。
        与 unregister_window 同款清理：逐卡 deleteLater，另显式 stop 卡容器
        的展开动画（即使动画已带 parent，显式停更稳妥）。
        """
        old = cls._instance
        cls._instance = None
        if old is None:
            return
        try:
            for window_id in list(getattr(old, "_window_data", {}) or {}):
                old.unregister_window(window_id)
        except (RuntimeError, TypeError, AttributeError):
            pass

    def __init__(self):
        self._window_data: Dict[str, Dict[str, Any]] = {}
        self._external_cards: Dict[str, Dict[str, dict]] = {}
        # 共存容器：同一窗口内仅同容器互斥、不跨容器互斥的容器类型集合
        # （如 Tab 模式下 LEFT/RIGHT/BOTTOM 可同时显示、互不关闭）
        self._coexist_containers: Dict[str, "frozenset[ContainerType]"] = {}

    def _ensure_window_initialized(self, window_id: str):
        """确保窗口数据已初始化"""
        if window_id not in self._window_data:
            self._window_data[window_id] = {
                "cards": {ct: {} for ct in ContainerType},
                "containers": {},  # card_id -> ContainerType
                "system_cards": set(),
                "visible_cards": {ct: None for ct in ContainerType},
                "shown_callbacks": {},
                "hidden_callbacks": {},
                "suppress_others_map": {},  # card_id -> set of suppressed card_ids
                "active_modal": None,  # 仅当前系统弹层压制状态卡，独立停靠页不参与。
                "layers": {},  # layer -> 按注册顺序保存的可堆叠卡片 id
                # 分层通道模型元数据：card_id -> {
                #     "layer": 语义层标识（"completion"/"status"/"system"/"default"）,
                #     "stackable": 层内是否允许多卡共存,
                #     "visible_when": 状态谓词 Callable[[], bool] | None,
                #     "order_hint": 层内排序权重（小值靠前）,
                # }
                "card_meta": {},
                # 多卡共存可见集：ContainerType -> list[card_id]（按 order_hint 排序）
                # ★ 与 visible_cards（单值/栈顶）并存：栈顶写单值兼容旧调用，
                #   完整可见集写这里，避免"同层非栈顶卡无法被 is_card_visible 识别"。
                "multi_visible": {},
                # Phase G：dock（LEFT/RIGHT）多卡堆叠数据模型
                "dock_listeners": {},  # 每侧一个弱引用，不持有已关窗口
                "dock_visible_cards": {ct: [] for ct in DOCK_CONTAINER_TYPES},  # list[card_id]
                "dock_active_cards": {ct: None for ct in DOCK_CONTAINER_TYPES},  # 栈顶 card_id
            }

    def mark_coexist_containers(self, window_id: str, containers: "frozenset[ContainerType]"):
        """标记指定窗口中可共存的容器类型

        共存容器之间仅同容器互斥（同一侧一次显示一张卡片），不同容器可同时显示。
        覆盖层（TOP 容器）与共存容器无互斥关系：四向区域可同时存在、互不关闭。
        覆盖层通过 QStackedWidget 仅替换对话区，LEFT/RIGHT/BOTTOM 不受影响。

        Args:
            window_id: 窗口标识
            containers: 共存容器类型集合（如 frozenset({LEFT, RIGHT, BOTTOM})）
        """
        self._ensure_window_initialized(window_id)
        self._coexist_containers[window_id] = containers

    def register_window(self, window_id: str):
        """注册窗口到管理器（窗口创建时调用）"""
        self._ensure_window_initialized(window_id)

    def unregister_window(self, window_id: str):
        """注销窗口及其所有卡片数据（窗口关闭时调用）"""
        # ★ 泄漏修复（P1-E）：先 pop 出窗口数据，再显式 deleteLater 仍存活的
        # 卡片 widget，释放 C++ 对象树——否则卡片 widget 易被全局单例 / 回调
        # 残留引用长期持有，反复开关窗口时对象树堆积。
        # ★ T29：清理前显式 stop 卡片容器上的展开/折叠动画——动画 running 中
        # 随容器销毁会访问已析构 target（0xC0000409 fastfail，无 Python 现场）。
        # 容器分两类形态：CardContainer 自带 _expand_animation 属性；
        # 其他卡片若有 _expand_animation / _anim 一并按属性探测处理，缺则跳过。
        self._external_cards.pop(window_id, None)
        win_data = self._window_data.pop(window_id, None)
        if win_data is not None:
            for _ct_cards in win_data.get("cards", {}).values():
                for _card_widget in _ct_cards.values():
                    if _card_widget is None:
                        continue
                    self._stop_card_animations(_card_widget)
                    try:
                        _card_widget.deleteLater()
                    except (RuntimeError, TypeError):
                        pass
        self._coexist_containers.pop(window_id, None)

    @staticmethod
    def _stop_card_animations(card_widget) -> None:
        """显式停止卡片上的高度/几何动画（T29）。

        仅处理属性名已知的动画对象；对象已销毁（RuntimeError / TypeError）
        或属性缺失一律跳过——本方法只做加法，失败不得影响清理主流程。
        """
        for _anim_attr in ("_expand_animation", "_anim"):
            try:
                _anim = getattr(card_widget, _anim_attr, None)
                if _anim is not None:
                    _anim.stop()
            except (RuntimeError, TypeError, AttributeError):
                continue

    def register_card(
        self,
        window_id: str,
        container_type: ContainerType,
        card_id: str,
        card_widget,
        system_card: bool = False,
        suppress_others: list = None,
        layer: str = "default",
        stackable: bool = False,
        visible_when: Callable[[], bool] = None,
        order_hint: int = 100,
        preserve_state: bool = False,
    ):
        """注册卡片到管理器

        Args:
            window_id: 窗口标识
            container_type: 容器类型
            card_id: 卡片标识
            card_widget: 控件
            system_card: 是否为系统卡片（系统卡片窗口内互斥）
            suppress_others: 该卡片显示时需要压制的其他卡片 ID 列表
            layer: 语义层标识（"completion"/"status"/"system"/"default"）。
                同层卡片由 refresh_layer() 统一重算可见集。
            stackable: 层内是否允许多卡共存。为 True 时该卡
                ① 豁免同容器互斥（不被普通卡片挤掉）、
                ② 豁免其他卡片的 suppress_others 压制、
                ③ 显隐改由 visible_when 谓词驱动（见 refresh_layer）。
            visible_when: 状态谓词，返回该卡是否"应该可见"。为 None 表示
                仅由显式 show_card/hide_card 驱动，不参与谓词重算。
            order_hint: 层内排序权重，小值靠前
            preserve_state: 已从其他宿主接管的页面只变更 Qt 显隐，禁止重跑插件初始化或清空草稿。
        """
        self._ensure_window_initialized(window_id)

        win_data = self._window_data[window_id]
        if container_type not in win_data["cards"]:
            win_data["cards"][container_type] = {}

        if card_id in win_data["containers"]:
            logger.warning(f"[CardManager] 窗口 {window_id} 的卡片 {card_id} 已注册，将被覆盖")
            self.unregister_card(card_id, window_id)

        win_data["cards"][container_type][card_id] = card_widget
        win_data["containers"][card_id] = container_type
        win_data["card_meta"][card_id] = {
            "layer": layer,
            "stackable": bool(stackable),
            "visible_when": visible_when,
            "order_hint": order_hint,
            "preserve_state": preserve_state,
        }
        if system_card:
            win_data["system_cards"].add(card_id)
        if stackable:
            win_data["layers"].setdefault(layer, {})[card_id] = None

        # 处理压制关系：注册时记录该卡片会压制哪些其他卡片
        if suppress_others:
            win_data["suppress_others_map"][card_id] = set(suppress_others)

    def unregister_card(self, card_id: str, window_id: str, *, expected_widget=None):
        """注销单张卡片（卡片销毁重建前调用）

        清理 cards/containers/system_cards/visible_cards/压制关系中的所有痕迹，
        使同名 card_id 可被重新 register_card 而不触发覆盖警告。
        """
        win_data = self._window_data.get(window_id)
        if win_data is None:
            return
        if expected_widget is not None:
            # 热重载后，旧页面的延迟销毁信号不能卸载同名的新页面。
            side = win_data["containers"].get(card_id)
            if win_data["cards"].get(side, {}).get(card_id) is not expected_widget:
                return
        container_type = win_data["containers"].pop(card_id, None)
        if container_type is not None:
            win_data["cards"].get(container_type, {}).pop(card_id, None)
            remaining = win_data["multi_visible"].get(container_type, [])
            if card_id in remaining:
                remaining.remove(card_id)
            self._hand_over_stack_top(win_data, container_type, card_id, remaining)
        win_data["system_cards"].discard(card_id)
        win_data["shown_callbacks"].pop(card_id, None)
        win_data["hidden_callbacks"].pop(card_id, None)
        meta = win_data["card_meta"].pop(card_id, None)
        if meta and meta["stackable"]:
            members = win_data["layers"][meta["layer"]]
            members.pop(card_id)
            if not members:
                del win_data["layers"][meta["layer"]]
        # 热重载会直接注销，可能已经摘掉了 containers 里的映射。
        for side, opened in win_data["dock_visible_cards"].items():
            if side == container_type or card_id in opened:
                self._remove_from_dock(win_data, side, card_id, unregister=True)
        win_data["suppress_others_map"].pop(card_id, None)
        self._release_system_suppression(win_data, window_id, card_id)

    @staticmethod
    def _show_widget(widget, resume: bool = False):
        # 部分插件的 show_card 只做业务初始化，容器注册时却统一隐藏控件，需兜底补显。
        if not resume and hasattr(widget, "show_card"):
            widget.show_card()
            if not hasattr(widget, "isHidden") or not widget.isHidden():
                return
        widget.setVisible(True)

    def _notify_visibility(self, win_data, card_id: str, window_id: str, visible: bool):
        callbacks = win_data["shown_callbacks" if visible else "hidden_callbacks"].get(card_id)
        if callbacks:
            for callback in tuple(callbacks):
                callback(card_id)
            if visible and not self.is_card_visible(card_id, window_id):
                return  # 同步回调已经关闭或卸载了本卡
        self._publish_card_visibility(card_id, window_id, visible)

    def show_card(self, card_id: str, window_id: str, *, resume: bool = False):
        """显示卡片。切回草稿或迁移已打开的插件时只恢复可见性，跳过业务初始化。"""
        card = self._live_card(window_id, card_id)
        if card is None:
            return
        win_data, container_type, card_widget = card

        # 栈顶卡可见时也要重算其他状态卡的谓词。
        meta = win_data["card_meta"].get(card_id, {})
        if meta.get("stackable"):
            self._refresh_layer(window_id, meta["layer"], explicit=card_id)
            return
        resume = resume or meta.get("preserve_state", False)

        # 如果卡片已经可见，不做任何事
        if win_data["visible_cards"].get(container_type) == card_id:
            return

        # ── 共存 / 停靠区卡片（LEFT/RIGHT/BOTTOM）：独立于系统卡片压制体系 ──
        # 仅同容器互斥，不受 question / 系统卡片 / 优先卡片影响
        # 与覆盖层（TOP）无互斥关系，四向区域可同时存在
        coexist_cts = self._coexist_containers.get(window_id, ())
        independent = container_type in DOCK_CONTAINER_TYPES or container_type in coexist_cts
        if independent:
            if container_type in DOCK_CONTAINER_TYPES:
                opened = win_data["dock_visible_cards"][container_type]
                active = win_data["dock_active_cards"][container_type]
                # 单页与多页互斥。先关后台页，最后关当前页，避免逐页唤醒。
                if active and not (
                    self.is_card_stackable(card_id, window_id) and self.is_card_stackable(active, window_id)
                ):
                    for other in list(opened):
                        if other != active:
                            self.hide_card(other, window_id)
                    self.hide_card(active, window_id)
                if card_id not in opened:
                    opened.append(card_id)
                self.set_active_card(card_id, window_id)
            else:
                self._hide_same_container_cards(window_id, container_type, exclude_card_id=card_id)
                win_data["visible_cards"][container_type] = card_id
        elif card_id != "question" and self.is_card_visible("question", window_id):
            return
        elif card_id in win_data["system_cards"]:
            # 先交接压制权。关闭旧弹层时不恢复又立即隐藏整层状态卡。
            win_data["active_modal"] = card_id
            self._hide_all_cards(window_id)
            if win_data["active_modal"] != card_id:
                return  # 关闭回调里已经打开了另一张系统卡
        elif card_id == "question":
            win_data["active_modal"] = None
            self._hide_all_cards(window_id)
        elif win_data["active_modal"] is not None:
            return
        else:
            self._hide_same_container_cards(window_id, container_type, exclude_card_id=card_id)
            for other in win_data["suppress_others_map"].get(card_id, ()):
                if not self._is_declared_stackable(other, window_id) and self.is_card_visible(other, window_id):
                    self.hide_card(other, window_id)

        # 旧卡关闭回调可能在本次显示前卸载目标插件或重建窗口。
        if (
            self._window_data.get(window_id) is not win_data
            or win_data["cards"][container_type].get(card_id) is not card_widget
            or (not independent and win_data["active_modal"] not in (None, card_id))
        ):
            return
        try:
            self._show_widget(card_widget, resume)
            # 整窗设置和停靠页由宿主裁剪，不能再叠加整卡透明度特效。
            if not independent and not resume and not getattr(card_widget, "manages_popup_transition", False):
                _animate_card_popup(card_widget)
        except RuntimeError:
            self._check_and_remove_deleted_card(window_id, card_id, card_widget)
            self._release_system_suppression(win_data, window_id, card_id)
            return
        if not independent:
            win_data["visible_cards"][container_type] = card_id
        self._notify_visibility(win_data, card_id, window_id, True)

    def hide_card(self, card_id: str, window_id: str, *, from_widget: bool = False):
        """隐藏指定卡片。响应控件自己的 closed 信号时不再回调其 hide_card。"""
        card = self._live_card(window_id, card_id)
        if card is None:
            return
        win_data, container_type, card_widget = card

        # 隐藏钩子可能同步发出 closed 或卸载本卡，先交接可见记录，避免重复通知。
        # 即使本卡不在栈顶也要执行隐藏，以便关闭刷新状态层后仍留在布局中的提问卡。
        multi = win_data["multi_visible"].get(container_type, [])
        if card_id in multi:
            multi.remove(card_id)
        self._hand_over_stack_top(win_data, container_type, card_id, multi)
        try:
            preserve = win_data["card_meta"].get(card_id, {}).get("preserve_state", False)
            if not from_widget and not preserve and hasattr(card_widget, "hide_card"):
                card_widget.hide_card()
            else:
                card_widget.setVisible(False)
        except RuntimeError:
            self._check_and_remove_deleted_card(window_id, card_id, card_widget)
            return

        if container_type in DOCK_CONTAINER_TYPES:
            self._remove_from_dock(win_data, container_type, card_id)

        self._release_system_suppression(win_data, window_id, card_id)
        self._notify_visibility(win_data, card_id, window_id, False)

    # ========== 兼容旧 API（使用默认窗口）==========
    # 这些方法保留用于向后兼容，但新代码应使用带 window_id 的版本

    def toggle_card(self, card_id: str, window_id: str = None):
        """切换卡片显示状态（兼容旧 API）"""
        if window_id is None:
            logger.warning("[CardManager] toggle_card 需要 window_id 参数")
            return
        if window_id not in self._window_data:
            return
        if self.is_card_visible(card_id, window_id):
            self.hide_card(card_id, window_id)
        else:
            self.show_card(card_id, window_id)

    # ========== 回调管理 ==========

    def on_card_shown(self, window_id: str, card_id: str, callback: Callable):
        if window_id not in self._window_data:
            return
        win_data = self._window_data[window_id]
        win_data["shown_callbacks"].setdefault(card_id, []).append(callback)

    def on_card_hidden(self, window_id: str, card_id: str, callback: Callable):
        if window_id not in self._window_data:
            return
        win_data = self._window_data[window_id]
        win_data["hidden_callbacks"].setdefault(card_id, []).append(callback)

    # ========== 内部辅助方法 ==========

    def _live_card(self, window_id: str, card_id: str):
        win_data = self._window_data.get(window_id)
        if win_data is None or (side := win_data["containers"].get(card_id)) is None:
            return None
        widget = win_data["cards"][side].get(card_id)
        if widget is None or self._check_and_remove_deleted_card(window_id, card_id, widget):
            return None
        return win_data, side, widget

    def _check_and_remove_deleted_card(self, window_id: str, card_id: str, card_widget) -> bool:
        """检查 widget 是否已删除，已删除则从管理器移除"""
        try:
            _ = card_widget.windowTitle()
            return False
        except RuntimeError:
            logger.warning(f"[CardManager] 窗口 {window_id} 的卡片 {card_id} 已被删除，从管理器移除")
            self.unregister_card(card_id, window_id, expected_widget=card_widget)
            return True

    def _hide_all_cards(self, window_id: str):
        """隐藏窗口内所有卡片（停靠区 LEFT/RIGHT 与共存容器豁免）

        Question 强制覆盖路径：L2 状态层一并压制（exempt_stackable=False），
        关闭后由宿主 refresh_layer 按谓词恢复。
        """
        win_data = self._window_data.get(window_id)
        if not win_data:
            return
        modal = win_data["active_modal"]
        coexist = self._coexist_containers.get(window_id, ())
        for side, current in win_data["visible_cards"].items():
            if side in DOCK_CONTAINER_TYPES or side in coexist:
                continue
            if current is not None or win_data["multi_visible"].get(side):
                self._hide_same_container_cards(window_id, side, exempt_stackable=False)
                if win_data["active_modal"] != modal:
                    return  # 旧卡的关闭回调已切换弹层，不能再关掉它

    def _hide_same_container_cards(
        self,
        window_id: str,
        container_type: ContainerType,
        exclude_card_id: str = None,
        exempt_stackable: bool = True,
    ):
        """隐藏同容器的所有卡片

        Args:
            exclude_card_id: 不隐藏的卡片 ID
            exempt_stackable: 是否豁免 L2 可堆叠状态卡。
                普通卡片显示引起的同容器互斥应为 True（状态层独立共存）；
                系统模态卡 / question 的强制覆盖应为 False（压制一切）。
        """
        if window_id not in self._window_data:
            return
        win_data = self._window_data[window_id]

        # 只处理本次切换前的栈顶，不能误关隐藏回调中新打开的卡。
        current = win_data["visible_cards"].get(container_type)
        if not exempt_stackable and win_data["multi_visible"].get(container_type):
            self._apply_visible_set(window_id, container_type, [])
            if win_data["visible_cards"].get(container_type) != current:
                return
        if current is None or current == exclude_card_id:
            return
        if not exempt_stackable or not self._is_declared_stackable(current, window_id):
            self.hide_card(current, window_id)

    def is_card_visible(self, card_id: str, window_id: str) -> bool:
        if window_id not in self._window_data:
            return False
        win_data = self._window_data[window_id]
        if card_id not in win_data["containers"]:
            return False
        container_type = win_data["containers"][card_id]
        # ★ 多卡共存容器：L2 卡在完整可见集里；普通卡仍走栈顶单值 ——
        #   两者都在同一容器中真实可见，故任一路命中即为可见。
        multi = win_data.get("multi_visible", {}).get(container_type)
        if multi and card_id in multi:
            return True
        return win_data["visible_cards"].get(container_type) == card_id

    # ── 分层通道：多卡共存可见集（L2 状态层）──

    def _is_declared_stackable(self, card_id: str, window_id: str) -> bool:
        """卡片是否在注册时声明了层内堆叠（L2 状态层）

        与 is_card_stackable 的区别：后者是停靠区（LEFT/RIGHT）分流语义，
        本方法服务于分层通道模型，不限容器类型。
        """
        win_data = self._window_data.get(window_id)
        if not win_data:
            return False
        return bool(win_data.get("card_meta", {}).get(card_id, {}).get("stackable"))

    def _release_system_suppression(self, win_data, window_id: str, card_id: str) -> None:
        """关闭或直接卸载最后的系统弹层时，按最新状态恢复排队、撤销与子智能体卡。"""
        if win_data["active_modal"] == card_id:
            win_data["active_modal"] = None
            for layer in tuple(win_data["layers"]):
                self.refresh_layer(window_id, layer)

    def refresh_layer(self, window_id: str, layer: str) -> None:
        """只重算本层谓词，分容器按 order_hint 排序，保留其他层的卡片。"""
        self._refresh_layer(window_id, layer)

    def _refresh_layer(self, window_id: str, layer: str, explicit: Optional[str] = None) -> None:
        win_data = self._window_data.get(window_id)
        if not win_data or not (members := win_data["layers"].get(layer)):
            return
        meta = win_data["card_meta"]
        modal = win_data["active_modal"]
        by_container = {}
        for cid in tuple(members):
            ct = win_data["containers"].get(cid)
            if ct is None or cid not in members:
                continue  # 前一个谓词可能卸载其他卡片
            if (
                win_data["active_modal"] is not None
                and ct not in DOCK_CONTAINER_TYPES
                and ct not in self._coexist_containers.get(window_id, ())
            ):
                continue
            desired = by_container.setdefault(ct, [])
            pred = meta[cid]["visible_when"]
            if pred is None:
                # 无谓词卡仅由显式 show/hide 驱动。
                if cid == explicit or cid in win_data["multi_visible"].get(ct, ()):
                    desired.append(cid)
                continue
            try:
                if pred():
                    desired.append(cid)
            except Exception as e:
                logger.debug(f"[CardManager] 层 {layer} 卡片 {cid} 谓词求值失败，按不可见处理: {e}")

        for ct, desired in by_container.items():
            if win_data["active_modal"] != modal or self._window_data.get(window_id) is not win_data:
                return  # 前一个容器的回调已切换弹层或销毁窗口
            desired = [cid for cid in desired if cid in members]
            desired.extend(cid for cid in win_data["multi_visible"].get(ct, ()) if cid not in members)
            desired.sort(key=lambda cid: meta[cid]["order_hint"])
            self._apply_visible_set(window_id, ct, desired)

    def _apply_visible_set(self, window_id: str, container_type: ContainerType, desired: List[str]) -> None:
        """只处理发生变化的卡片；同一批状态重复推送时不访问 Qt 布局。"""
        win_data = self._window_data.get(window_id)
        if not win_data:
            return
        current = win_data["multi_visible"].get(container_type, [])
        # 提问卡等普通卡占据栈顶时，状态层不能抢走它的关闭记录。
        top = win_data["visible_cards"].get(container_type)
        if top is None or top in current:
            win_data["visible_cards"][container_type] = desired[0] if desired else None
        if current == desired:
            return
        win_data["multi_visible"][container_type] = desired
        old, new = set(current), set(desired)
        for cid in current:
            if cid not in new:
                self.hide_card(cid, window_id)
                if win_data["multi_visible"][container_type] is not desired:
                    return
        for cid in tuple(desired):
            # 同步回调可以移除尚未显示的后续卡，只有发生删除才需要再查列表。
            if cid not in old and (len(desired) == len(new) or cid in desired):
                self._show_state_card(cid, window_id)
                if win_data["multi_visible"][container_type] is not desired:
                    return  # 回调已经切到另一组卡片
        self._reorder_in_layout(window_id, container_type, desired)

    @staticmethod
    def _hand_over_stack_top(
        win_data: Dict[str, Any], container_type: ContainerType, card_id: str, remaining: List[str]
    ) -> None:
        """卡片退出栈顶时的记账交接：栈顶确实属于本卡才改写

        Args:
            remaining: 该容器内仍有资格占据栈顶的卡片列表（可为空）
        """
        if win_data["visible_cards"].get(container_type) != card_id:
            return
        win_data["visible_cards"][container_type] = remaining[0] if remaining else None

    def _show_state_card(self, card_id: str, window_id: str) -> None:
        card = self._live_card(window_id, card_id)
        if card is None:
            return
        win_data, _, widget = card
        try:
            self._show_widget(widget, win_data["card_meta"][card_id]["preserve_state"])
        except RuntimeError:
            self._check_and_remove_deleted_card(window_id, card_id, widget)
            return
        self._notify_visibility(win_data, card_id, window_id, True)

    @staticmethod
    def _publish_card_visibility(card_id: str, window_id: str, visible: bool) -> None:
        """发布卡片显隐事件（Phase E）"""
        try:
            from ...dependencies import base_events, event_bus

            event_bus().publish(
                base_events.EV_CARD_VISIBILITY_CHANGED, card_id=card_id, window_id=window_id, visible=visible
            )
        except Exception:
            pass

    def _reorder_in_layout(self, window_id: str, container_type: ContainerType, ordered_ids: List[str]) -> None:
        """按 order_hint 顺序重排容器布局内的可见卡（仅调下标，不改 widget 归属）

        CardContainer.add_card 是注册期一次性 addWidget，布局顺序 = 注册顺序，
        与 order_hint 不一定一致；这里在每次可见集变化后校正。
        任何异常都静默放弃 —— 重排失败不应阻断显隐本身。
        """
        win_data = self._window_data.get(window_id)
        if not win_data or len(ordered_ids) < 2:
            return
        cards = win_data["cards"].get(container_type, {})
        widgets = [cards.get(cid) for cid in ordered_ids]
        widgets = [w for w in widgets if w is not None]
        if len(widgets) < 2:
            return
        try:
            # 同一逻辑层可以分布在输入框托盘和底部停靠区，只在各自的布局中排序。
            groups = {}
            for widget in widgets:
                groups.setdefault(widget.parentWidget(), []).append(widget)
            for parent, group in groups.items():
                if parent is None or len(group) < 2:
                    continue
                layout = parent.layout()
                if layout is None:
                    continue
                positions = [layout.indexOf(w) for w in group]
                if min(positions) < 0 or positions == sorted(positions):
                    continue
                for widget in group:
                    layout.removeWidget(widget)
                for index, widget in zip(sorted(positions), group):
                    layout.insertWidget(index, widget)
        except (RuntimeError, AttributeError, TypeError):
            pass

    # ── Phase G：dock 多卡堆叠 API ──

    def bind_dock_view(self, window_id: str, side: ContainerType, callback: Callable) -> None:
        """每个窗口的每一侧只同步自己的停靠容器。"""
        self._ensure_window_initialized(window_id)
        self._window_data[window_id]["dock_listeners"][side] = WeakMethod(callback)

    @staticmethod
    def _sync_dock(win_data, side, removed=None):
        listener = win_data["dock_listeners"].get(side)
        callback = listener() if listener else None
        if callback is not None:
            callback(removed)

    def _remove_from_dock(self, win_data, side, card_id, *, unregister=False):
        opened = win_data["dock_visible_cards"][side]
        if card_id in opened:
            opened.remove(card_id)
        if win_data["dock_active_cards"][side] == card_id:
            active = opened[-1] if opened else None
            win_data["dock_active_cards"][side] = active
            win_data["visible_cards"][side] = active
        self._sync_dock(win_data, side, card_id if unregister else None)

    def is_card_stackable(self, card_id: str, window_id: str) -> bool:
        """卡片是否声明停靠区堆叠（widget 属性 stackInDock 优先）"""
        win_data = self._window_data.get(window_id)
        if not win_data:
            return False
        ct = win_data["containers"].get(card_id)
        if ct is None or ct not in DOCK_CONTAINER_TYPES:
            return False
        widget = win_data["cards"].get(ct, {}).get(card_id)
        if widget is not None:
            try:
                val = widget.property("stackInDock")
                if val is True:
                    return True
            except Exception:
                pass
        return False

    def get_visible_cards(self, window_id: str, container_type: ContainerType) -> List[str]:
        """dock 容器可见卡列表（多卡堆叠）；非 dock 容器返回空列表"""
        win_data = self._window_data.get(window_id)
        if not win_data:
            return []
        if container_type not in DOCK_CONTAINER_TYPES:
            return []
        return list(win_data.get("dock_visible_cards", {}).get(container_type, []))

    def active_dock_card(self, window_id: str, side: ContainerType) -> Optional[str]:
        return self._window_data.get(window_id, {}).get("dock_active_cards", {}).get(side)

    def set_active_card(self, card_id: str, window_id: str) -> None:
        """切换栈顶并同步页面，不重复调用业务 show/hide。"""
        win_data = self._window_data.get(window_id)
        if not win_data:
            return
        ct = win_data["containers"].get(card_id)
        if ct is None or ct not in DOCK_CONTAINER_TYPES:
            return
        dock_list = win_data.get("dock_visible_cards", {}).get(ct, [])
        if card_id not in dock_list or win_data["dock_active_cards"][ct] == card_id:
            return
        win_data["dock_active_cards"][ct] = card_id
        win_data["visible_cards"][ct] = card_id
        self._sync_dock(win_data, ct)

    def get_all_windows(self) -> List[str]:
        """获取所有已注册的窗口ID（插件跨仓调用，勿删：480b039d 曾误删）"""
        return list(self._window_data.keys())

    # ============================================================
    # 外部卡片注册（由 UI 插件调用）
    # ============================================================

    def register_external_card(
        self,
        window_id: str,
        card_id: str,
        widget_class: type,
        container: "ContainerType",
        default_visible: bool = False,
    ) -> None:
        """注册外部卡片（由 UI 插件调用）

        Args:
            window_id: 窗口 ID（多窗口隔离）
            card_id: 卡片唯一 ID
            widget_class: QWidget 子类
            container: 容器位置
            default_visible: 默认是否可见
        """
        self._external_cards.setdefault(window_id, {})[card_id] = {
            "widget_class": widget_class,
            "container": container,
            "default_visible": default_visible,
        }

    def unregister_external_card(self, window_id: str, card_id: str) -> None:
        """注销外部卡片"""
        cards = self._external_cards.get(window_id)
        if cards:
            cards.pop(card_id, None)
            if not cards:
                del self._external_cards[window_id]

    def get_external_card(self, window_id: str, card_id: str) -> Optional[dict]:
        """获取外部卡片信息"""
        return self._external_cards.get(window_id, {}).get(card_id)
