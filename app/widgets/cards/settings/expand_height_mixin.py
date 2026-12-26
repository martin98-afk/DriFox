# -*- coding: utf-8 -*-
"""ExpandSettingCard 动态高度接管 + 高度动画（mixin）

展开前先显示内容再测量，折叠时保留内容到动画结束。分批挂载、搜索过滤
和子行展开可能在动画期间改变布局，结束时按实测高度重新校正。

使用方只需保证：**任何改变内容的操作之后调一次 `_adjust_view_size()`**。

不在本包内的设置卡（如插件自带配置卡）可直接用模块级 `animate_expand_height()`
复用同一套高度动画。
"""

from loguru import logger
from PyQt5.QtCore import QTimer, QVariantAnimation
from PyQt5.QtWidgets import QLayout, QScrollArea

from app.utils.motion import Animations, retarget

# 高度校正的最大帧数。新挂载的行要等布局跑完才会被 sizeHint() 计入，
# 分批构建期间每批都会改变高度，因此校正到「连续两帧高度一致」为止。
_RESYNC_ROUNDS = 6

# 展开/折叠动画时长（ms）：走全局动效 token（进入档）。
# ⚠️ 模块级常量而非类属性：热重载对旧实例打补丁时类属性不一定存在（见 P005）。
_EXPAND_DURATION = Animations.ENTER_MS


class _CardHeightAnimation(QVariantAnimation):
    """高度和箭头共用一个动画时钟，改向时从当前帧继续。"""

    def __init__(self, card):
        super().__init__(card)
        self._card = card
        self._button = getattr(getattr(card, "card", None), "expandButton", None)
        self.valueChanged.connect(self._apply_frame)

    def move_to(self, target: int, on_finished) -> bool:
        start = self._card.height()
        opening = target > start
        self._initial = getattr(self._button, "progress", 0.0)
        self._goal = float(getattr(self._card, "isExpand", opening)) if hasattr(self._button, "setProgress") else None
        # 即使同一拍连点两次、目标高度已经相同，也必须先取消上一段动画。
        running = retarget(
            self,
            start,
            target,
            duration=_EXPAND_DURATION if opening else Animations.EXIT_MS,
            curve=Animations.EASE_ENTER if opening else Animations.EASE_EXIT,
            on_finished=on_finished,
        )
        if not running and self._goal is not None:
            self._button.setProgress(self._goal)
        return running

    def _apply_frame(self, value):
        height = round(value)
        if height != self._card.height():
            self._card.setFixedHeight(height)
        if self._goal is not None:
            start = self.startValue()
            fraction = (value - start) / (self.endValue() - start)
            self._button.setProgress(self._initial + (self._goal - self._initial) * fraction)


def animate_expand_height(card, target: int, on_finished=None) -> bool:
    """从实际高度过渡到目标。返回 False 时由调用方同步完成布局。"""
    animation = getattr(card, "_expand_height_ani", None)
    if animation is None:
        animation = _CardHeightAnimation(card)
        card._expand_height_ani = animation
    return animation.move_to(max(0, int(target)), on_finished)


class DynamicHeightExpandCardMixin:
    """动态内容的 ExpandSettingCard 高度接管 + 高度动画 + 滚轮冒泡

    必须与 `ExpandSettingCard`（或其子类）一起继承，且放在前面：

        class MyCard(DynamicHeightExpandCardMixin, ExpandSettingCard):
            ...
    """

    _adjusting = False  # resizeEvent → _adjust_view_size 的重入保护
    _height_resync_queued = False  # 下一帧高度校正是否已排队
    _resync_rounds = 0  # 剩余校正轮数（收敛式校正，见 _adjust_view_size）
    _expanding = False  # 高度动画进行中（期间不直接改高度，避免打断动画）
    _height_guard = None  # 高度下限（不为 None 时卡片不收缩，见 begin_height_guard）

    # ── 钩子（子类按需覆盖） ──

    def on_after_expand(self, is_expand: bool) -> None:
        """展开/折叠完成后的回调

        典型用途：折叠时暂停了分批构建，展开时在这里续上。
        """

    # ── 展开/折叠 ──

    def setExpand(self, isExpand: bool):  # noqa: N802 - 与基类同名
        if self.isExpand == isExpand:
            return
        self.isExpand = isExpand
        self.setProperty("isExpand", isExpand)
        # 表头自己绘制展开状态。重设整卡样式会让每个子控件重新解析样式表。
        self.card.expandButton.setExpand(isExpand)
        if isExpand:
            # 量高度前内容必须可见（QLayout.sizeHint 忽略隐藏控件）
            self.view.setVisible(True)
            self._animate_to(self._expanded_height())
        else:
            # 折叠方向内容保持可见到高度收完，否则内容会在收缩途中凭空消失
            self._animate_to(self.card.height())
        self.on_after_expand(isExpand)

    def toggleExpand(self):  # noqa: N802 - 与基类同名
        self.setExpand(not self.isExpand)

    # ── 高度动画 ──

    def _expanded_height(self) -> int:
        """展开态应有的总高度 = header + 内容实测高度

        重建保护期内取实测值与下限的较大者（见 begin_height_guard）。
        """
        self._invalidate_layouts()
        self.viewLayout.activate()
        height = self.card.height() + self.viewLayout.sizeHint().height()
        guard = self._height_guard
        if guard is not None and self.isExpand:
            return max(height, guard)
        return height

    # ── 重建期高度下限 ──

    def begin_height_guard(self) -> None:
        """开启高度下限：此后到 end_height_guard 之前卡片不低于当前高度

        内容重建要「清空旧行 → 再挂新行」，中间那一帧布局高度必然偏小。
        若此时按实测高度定格，外层滚动区的 maximum 随之缩小，Qt 会立刻把
        value 钳到新上限；内容挂回后高度复原，value 却没人写回 —— 用户视角
        是「滚轮没动，列表自己跳到了中间某处」。

        重建前后内容数量通常不变（停用的条目仍会补回列表），最终高度也
        不变，所以整个重建期维持原高度即可消除跳变；真正变少的情形（搜索
        过滤）由 end_height_guard 按实测高度收缩一次。

        折叠态不启用：内容不可见，高度本就该留在 header 高度；此时记录下限
        只会在后续 _finish_mount 里变成没人释放的残留值。
        """
        if self._height_guard is None and self.isExpand:
            self._height_guard = self.height()

    def end_height_guard(self) -> None:
        """结束保护并按当前实测高度定格"""
        self._height_guard = None
        self._sync_height_now()

    def _animate_to(self, target: int) -> None:
        """高度过渡到 target；高度已就位则直接定格"""
        self._expanding = True
        self._resync_rounds = 0  # 动画期间不做逐帧收敛校正
        # 表头和箭头在同一滚动区内。收起时若逐帧滚到底部，表头会移出视口，
        # 直到最后一帧才跳回，用户也无法在原位置连点反向展开。
        self.verticalScrollBar().setValue(0)
        if not animate_expand_height(self, target, self._finish_height_anim):
            self._finish_height_anim()

    def _finish_height_anim(self) -> None:
        """动画结束：折叠收尾 → 按实测高度定格 → 补一轮收敛校正

        内容分批构建时动画期间高度还在涨，故这里再走一次收敛校正补齐。
        """
        self._expanding = False
        if not self.isExpand:
            # 折叠完成才隐藏内容：QLayout.sizeHint() 会忽略隐藏控件，不隐藏的话
            # 搜索过滤留下的隐藏行仍会被算进高度
            self._height_guard = None  # 折叠后不再需要下限（内容已不可见）
            try:
                self.view.setVisible(False)
            except RuntimeError:
                return
        self._adjust_view_size()

    # ── 高度同步 ──

    def _adjust_view_size(self):
        """同步高度：立刻做一次，随后几帧继续校正直到高度稳定

        新挂载的行在**下一帧**布局完成后才会被 `sizeHint()` 计入——单次校正
        不够，分批构建期间每批都会让高度变化。故这里做「收敛式校正」：
        本帧同步一次，再排至多 `_RESYNC_ROUNDS` 帧，高度不再变化就停。
        """
        if self._expanding:
            return  # 动画结束统一按最终内容重新测量
        self._sync_height_now()
        self._resync_rounds = _RESYNC_ROUNDS
        if not self._height_resync_queued:
            self._height_resync_queued = True
            QTimer.singleShot(0, self._sync_height_deferred)

    def _sync_height_deferred(self):
        if getattr(self, "_expanding", False):
            # 动画进行中：高度归动画管，结束后由 _finish_height_anim 统一校正
            self._height_resync_queued = False
            return
        before = self.height()
        self._sync_height_now()
        self._resync_rounds -= 1
        if self._resync_rounds > 0 and self.height() != before:
            # 高度还在变（新行刚布局完）→ 再校一帧
            QTimer.singleShot(0, self._sync_height_deferred)
        else:
            self._height_resync_queued = False

    def _invalidate_layouts(self):
        """递归失效 view 下所有布局的 sizeHint 缓存

        ⚠️ 关键：只失效 `viewLayout` 是不够的。子控件隐藏不会同步清理**中间层**
        （分组小节 / 行容器）的布局缓存，读出来的 sizeHint 仍带着已隐藏行的
        高度——表现为「收起后残留一截空白」。
        """
        for layout in self.view.findChildren(QLayout):
            layout.invalidate()

    def _sync_height_now(self):
        if getattr(self, "_expanding", False):
            # 动画进行中：直接 setFixedHeight 会打断动画，交由结束回调校正
            return
        try:
            if not self.isExpand:
                self.verticalScrollBar().setValue(0)
                target = self.card.height()
            else:
                target = self._expanded_height()
            if target == self.height():
                return
            self.setFixedHeight(target)
            area = self._ancestor_scroll_area(self)
            if area is not None:
                inner = area.widget()
                if inner is not None:
                    inner.updateGeometry()
        except RuntimeError as e:
            # 卡片已被销毁（设置面板关闭）时 Qt 对象失效，忽略即可
            logger.debug(f"[ExpandHeightMixin] 高度同步跳过（控件已销毁）: {e}")

    def resizeEvent(self, e):
        """宽度变化会改变文本换行 → 内容高度跟着变，需重新同步"""
        super().resizeEvent(e)
        if self.isExpand and not self._expanding and not self._adjusting and e.oldSize().width() != e.size().width():
            self._adjusting = True
            try:
                self._adjust_view_size()
            finally:
                self._adjusting = False

    # ── 滚轮 ──

    @staticmethod
    def _ancestor_scroll_area(widget):
        """向上找最近的祖先 QScrollArea（本类自身就是，故从 parent 起找）"""
        node = widget.parentWidget()
        while node is not None:
            if isinstance(node, QScrollArea):
                return node
            node = node.parentWidget()
        return None

    def wheelEvent(self, e):
        """把滚轮事件交还给外层分页滚动区

        基类把 `wheelEvent` 空实现（它自身不开滚动条、滚轮对它无意义），但空实现
        不会 `ignore()` → 事件被吞掉，外层滚动区收不到 → 鼠标停在卡片上滚轮无反应。
        """
        e.ignore()
