# -*- coding: utf-8 -*-
from typing import Dict, Optional

from PyQt5.QtCore import Qt, QEasingCurve, QEvent, QPropertyAnimation, QRect, QTimer, pyqtSignal
from PyQt5.QtWidgets import QSizePolicy, QVBoxLayout, QWidget

from ...utils.design_tokens import Animations, Colors
from .card_manager import CardManager, ContainerType


TRANSPARENT_OVERLAY_PROP = "transparentOverlay"


class _BottomRevealLayout(QVBoxLayout):
    """展开时只改变外框的可见高度，让网页、长列表和按钮保持最终排版。"""

    reveal_height = 0

    def setGeometry(self, rect):
        if rect.height() < self.reveal_height:
            rect = QRect(rect)
            rect.setHeight(self.reveal_height)
        super().setGeometry(rect)

    def finish_reveal(self):
        if self.reveal_height:
            self.reveal_height = 0
            self.invalidate()
            self.activate()


class CardContainer(QWidget):
    """通用卡片容器 - 每个容器只管理一个位置的卡片

    功能：
    - 管理同位置多张卡片的显示/隐藏
    - 单卡片互斥：同一时间只显示一张
    - 动态展开/收起容器（放开/限制最大高度，让 Qt 自然布局）
    - 只响应自己容器内的卡片事件
    """

    # 展开时放开最大高度限制，让 Qt 布局系统自动计算合适高度
    _EXPAND_MAX = 16777215

    # 停靠区展开后的轴向最小尺寸：
    # 展开动画结束后释放轴向 max 并锁定此最小尺寸，
    # 使外层 QSplitter 可自由拖拽调整占比，且不会被拖成 1px 细条。
    # 保留拖窄后的尺寸，卡片硬下限由 _visible_cards_min_axis 另行计算。
    _DOCK_MIN_H = 40  # 横向停靠区（LEFT/RIGHT）最小宽（每张卡片自身 minimumWidth 仍受尊重）
    _DOCK_MIN_V = 80  # 纵向停靠区（TOP/BOTTOM in splitter）最小高
    # 横向停靠区（LEFT/RIGHT）无记忆首开的默认宽下限：首开时卡片内容常未
    # 完成测量/异步加载，sizeHint 偏小（嵌入侧边栏的新一代面板卡尤甚），
    # 直接信 sizeHint 会首开过窄；用户拖宽后按卡片记忆，不再走此下限。
    _DOCK_DEFAULT_W = 360
    # 纵向停靠区（TOP/BOTTOM）首次展开时强制占对话区（vdock splitter）的
    # 最小比例，避免卡片天然尺寸过小（内容未测量 / 空卡片 / 异步加载）时
    # 容器被压成极矮细条。用户已手动拖拽调过比例（按卡片记忆 >0）后
    # 不再覆盖其设定。左右栏为横向轴、卡片天然较宽，沿用最小宽即可。
    _DOCK_DEFAULT_RATIO_V = 0.30
    # 展开/收起动画参数（按方向分离，与 TabManagerWindow._start_wb_anim 对齐）
    # 走全局动效 token：进入 ENTER_MS/EASE_ENTER、离场 EXIT_MS/EASE_EXIT
    _EXPAND_ANIM_MS = Animations.ENTER_MS
    _COLLAPSE_ANIM_MS = Animations.EXIT_MS

    # 卡片可通过 setProperty(NO_ANIMATION_PROP, True) 声明不参与容器的展开/折叠动画
    # 适用场景：卡片自带 resize / 拖拽 等会持续触发 heightChanged 的交互，
    # 容器动画会与这些交互产生约一个动画时长的高度延迟 / 抖动。
    # 声明后，容器高度会直接 snap 到目标值，不再走 QPropertyAnimation。
    NO_ANIMATION_PROP = "noContainerAnimation"

    # 隐藏期主题刷新补刷协议标记（见 refresh_style / showEvent）。
    # 类级默认值必需：门控读写此属性，实例首次赋值前 getattr 默认 False
    # 会让「隐藏期置脏」判定失效（同类教训见 LLMSettingsCard._theme_needs_refresh）。
    _theme_needs_refresh: bool = False

    # 卡片可通过 setProperty(FOLLOW_CONTENT_PROP, True) 声明"高度必须严格跟随内容"：
    # 即使容器处于停靠（dock）模式（高度由 QSplitter 分配、默认不随内容收缩，
    # 且首次展开套 30% 对话区下限 / 二次展开恢复记忆高度），也会锁定容器高度 =
    # 卡片 sizeHint，杜绝"容器比内容高 → 卡片内部/底部出现空白"。
    # 适用场景：Question 等短时模态卡片——用户关注内容本身，容器不应被撑大。
    FOLLOW_CONTENT_PROP = "followContent"

    # 卡片可通过 setProperty(TRANSPARENT_OVERLAY_PROP, True) 声明覆盖层透明：
    # 覆盖层模式下不再画容器面板背景/边框，透出宿主窗口背景，由卡片自绘表面。
    # 适用场景：助手中心等整页卡片——需要与主窗口视觉无缝衔接。
    TRANSPARENT_OVERLAY_PROP = "transparentOverlay"

    # ── 覆盖层模式信号 ──
    # 当容器处于覆盖层模式（overlay_mode）且卡片显隐状态变化时发射，
    # 携带 bool 参数：True=有可见卡片（需展示覆盖层），False=无可见卡片（需隐藏覆盖层）
    overlayStateChanged = pyqtSignal(bool)

    def __init__(self, container_type: ContainerType):
        super().__init__()
        self._container_type = container_type
        # 横向容器（LEFT/RIGHT 停靠区）：沿宽度轴折叠/展开；纵向容器沿高度轴
        self._horizontal = container_type in (ContainerType.LEFT, ContainerType.RIGHT)
        self._cards: Dict[str, QWidget] = {}
        self._card_manager: Optional[CardManager] = None
        self._window_id: Optional[str] = None  # 多窗口隔离
        self._expand_timer: Optional[QTimer] = None  # 防抖展开定时器
        self._expand_animation: Optional[QPropertyAnimation] = None  # 展开/折叠动画
        self._host_animates = False
        self._expand_retry_count = 0  # 实例变量：防止 _do_expand 无限重试（每个容器独立计数）
        # 最近一次展开算出的目标轴向尺寸（已含首次最小占比）。
        # 停靠模式下 splitter 按 sizeHint 分配空间（可能远小于目标），
        # 展开完成时由 _restore_dock_size 用此值显式 setSizes，避免占比被丢弃。
        self._last_expand_target = 0
        # ── 停靠模式（enable_dock_mode 开启）──
        # 容器位于 QSplitter 中：展开后释放轴向 max、占比交给 splitter 拖拽；
        # 折叠时记忆当前尺寸并显式归还空间；重开时恢复上次拖出的占比。
        self._dock_splitter = None  # 宿主 QSplitter（None = 普通布局模式）
        # 按卡片独立记忆的轴向尺寸（重开恢复用）。dock 容器内多卡片共享一个
        # splitter 槽位，容器级单值会让不同卡片（如 tab 切换投影的不同插件
        # 卡片）互相覆盖宽度记忆；改为每张卡片记忆自己的最后拖拽尺寸。
        self._dock_card_sizes: Dict[str, int] = {}
        # 折叠前最后一张可见卡片 id（折叠时卡片已 hidden，记忆归属用）
        self._last_visible_dock_card: Optional[str] = None
        # ── 覆盖层模式 ──
        # 容器不在 splitter 中展开/折叠，而是作为 QStackedWidget 的覆盖层。
        # 卡片显隐时直接 show/hide 容器，发射 overlayStateChanged 信号供外部切换 stack。
        self._overlay_mode = False
        # 上一次已发射的覆盖层可见状态（None = 尚未发射）；_do_expand 据此去重，
        # 避免状态未变的 resize 反复驱动宿主切页。
        self._overlay_state_last: Optional[bool] = None
        # 同侧堆叠卡兄弟容器（仅 DOCK LEFT/RIGHT 容器装配；非 dock 容器为 None）：
        # add_card 时把堆叠声明卡转交它托管；本容器折叠时若它仍可见则保留停靠位。
        self._stack_sibling: "Optional[CardStackContainer]" = None
        self._setup_ui()

    # ── 轴向抽象：纵向容器操作高度，横向容器操作宽度 ──

    def _axis_max(self) -> int:
        return self.maximumWidth() if self._horizontal else self.maximumHeight()

    def _set_axis_max(self, value: int):
        if self._horizontal:
            self.setMaximumWidth(value)
        else:
            self.setMaximumHeight(value)

    def _set_axis_min(self, value: int):
        if self._horizontal:
            self.setMinimumWidth(value)
        else:
            self.setMinimumHeight(value)

    def _axis_current(self) -> int:
        return self.width() if self._horizontal else self.height()

    def _axis_natural(self) -> int:
        """layout 计算出的自然尺寸（轴向）"""
        if self._horizontal:
            return max(self._layout.sizeHint().width(), self._layout.minimumSize().width())
        return max(self._layout.sizeHint().height(), self._layout.minimumSize().height())

    def _axis_property(self) -> bytes:
        return b"maximumWidth" if self._horizontal else b"maximumHeight"

    def _setup_ui(self):
        """初始化UI"""
        if self._horizontal:
            self.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Expanding)
            self.setMinimumWidth(0)
            self.setMaximumWidth(0)  # 默认折叠
        else:
            self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)
            self.setMinimumHeight(0)
            self.setMaximumHeight(0)  # 默认折叠

        self._layout = _BottomRevealLayout(self) if self._container_type == ContainerType.BOTTOM else QVBoxLayout(self)
        if self._horizontal:
            self._layout.setContentsMargins(4, 0, 4, 0)  # 左右停靠区：横向 padding
        else:
            self._layout.setContentsMargins(0, 0, 8, 0)  # 右 padding 8px，让卡片内容不贴右边缘
        self._layout.setSpacing(0)

        # 应用主题背景
        self._apply_background_style()

    def _has_transparent_card(self) -> bool:
        """任一可见卡片声明了 TRANSPARENT_OVERLAY_PROP → 容器不画面板背景。"""
        for w in self._cards.values():
            if w.property(TRANSPARENT_OVERLAY_PROP) and not w.isHidden():
                return True
        return False

    def _set_style_sheet_cached(self, css: str):
        """setStyleSheet 的同串短路

        ★ Qt5 的 setStyleSheet 对**完全相同**的样式串也不会短路：每次调用都会
        让 QStyleSheetStyle 重建并 repolish 整棵子树。实测 1200 控件的子树
        单次约 26ms；系统设置卡子树控件数以千计，而容器 showEvent 每次显示都
        调 _apply_background_style → 每次打开卡片都白付一次百毫秒级 repolish
        （线上 toggle_card 170~270ms，离屏不 paint 所以复现不出来）。

        串未变则直接跳过。无需额外失效逻辑：主题切换会改变颜色 token、透明
        卡片集合变化会切换分支——两种情况都会让串内容不同，届时自然应用。
        """
        if css != self.styleSheet():
            self.setStyleSheet(css)

    def _apply_background_style(self):
        """容器面板背景（当前为**空实现**）

        ★ 2026-10-30 实证：本类是 QWidget 且从未设 ``Qt.WA_StyledBackground``，
        ``CardContainer {{ background: ... }}`` 这类 QSS 背景**从未被绘制**
        （offscreen grab 实测：有父窗口时角落像素=父窗口底色，裸 QWidget 设同类
        QSS 也不画；无父窗口的顶层窗口特例才会画）。真机上各卡片表面均由卡片
        自身绘制（CardStyles.floating / SystemCardFrame.paintEvent / _ThemedPanel），
        容器只做透明承托。

        保留 QSS 的唯一后果：每轮主题切换白付一次整子树 repolish（实测
        TabManagerWindow 三个全局容器合计 535~699ms）。故清空 —— 主题切换对
        容器零成本，视觉零变化。

        若将来确实需要容器底色，用 paintEvent 自绘 + update()，不要回到 QSS。
        """
        Colors.refresh()  # 幂等（同主题 dict 直接返回），供 showEvent 单调用路径兼容
        self._set_style_sheet_cached("")

    def refresh_style(self):
        """响应主题切换：刷新容器背景 + 边框

        主题切换时由 main_widget 的全局 refresh 链调用。

        [PERF] 隐藏容器门控：本方法成本 ∝ 容器卡片子树规模（设置弹窗宿主
        容器 1088 控件，实测单次 241ms）。容器隐藏时用户看不见，刷新纯属
        白付；置 _theme_needs_refresh 后由显示路径补刷自愈。
        仅门控隐藏态；可见态行为完全不变。

        ⚠️ 补刷不能只挂 showEvent：覆盖层模式的容器由 QStackedWidget 切页
        显隐（叠放化改造，不触发 showEvent），实际补刷点是
        TabManagerWindow._on_overlay_state_changed。非 overlay 的 dock/普通
        容器仍走 showEvent。
        """
        try:
            if not self.isVisible():
                self._theme_needs_refresh = True
                return
        except RuntimeError:
            return  # C++ 对象已销毁
        self._theme_needs_refresh = False
        self._apply_background_style()

    @property
    def container_type(self) -> ContainerType:
        return self._container_type

    def bind_card_manager(self, card_manager: CardManager, window_id: str):
        """绑定 CardManager（多窗口隔离）"""
        self._card_manager = card_manager
        self._window_id = window_id

    # ── 停靠模式（QSplitter 协作协议） ──

    def enable_dock_mode(self, splitter, *, host_animates: bool = False):
        """启用停靠模式：容器位于 QSplitter 中，占比可拖拽调整

        host_animates 仅用于左侧栏，容器给出期望宽度，由宿主统一调整内外分隔条。
        协作协议（与 _do_expand / 折叠路径配合）：
        1. 展开动画结束 → 释放轴向 max、锁定停靠最小尺寸，宽/高交给 splitter；
        2. 用户拖拽 → splitterMoved 实时把当前尺寸记忆到可见卡片（per-card）；
        3. 折叠 → 兜底记忆当前尺寸到最后可见卡片，动画收到 0 后 hide()
           并显式把空间归还给 splitter 邻居（_release_dock_space）；
        4. 重新展开 → show() 后动画展开，完成时按当前可见卡片的记忆恢复占比。
        """
        self._dock_splitter = splitter
        self._host_animates = host_animates
        if not host_animates:
            self._fit_timer = QTimer(self)
            self._fit_timer.setSingleShot(True)
            self._fit_timer.timeout.connect(self._ensure_splitter_fits)
            splitter.installEventFilter(self)
            # 侧栏由宿主同时监听内外把手，其余容器直接记忆自己的 splitter。
            splitter.splitterMoved.connect(self._on_dock_splitter_moved)
        # 停靠面板样式（四角圆角独立面板，与对话区边界更清晰）
        self._apply_background_style()
        # 折叠态直接隐藏：让 splitter handle 一并消失，避免 0 宽容器留下拖拽缝
        if self._axis_max() == 0:
            self.hide()

    def set_stack_sibling(self, stack: "CardStackContainer") -> None:
        """设置同侧堆叠卡兄弟容器（DOCK LEFT/RIGHT 容器装配时调用）"""
        self._stack_sibling = stack

    def set_overlay_mode(self, enabled: bool):
        """启用覆盖层模式：容器作为 QStackedWidget 覆盖层，不参与 splitter 展开/折叠

        覆盖模式下：
        - 卡片显示时容器直接 show() 并放开轴向 max（填满覆盖层空间）
        - 卡片全部隐藏时容器 hide() 并锁定轴向 max=0
        - 发射 overlayStateChanged 信号供外部（TabManagerWindow）切换 QStackedWidget 页面
        """
        self._overlay_mode = enabled
        if enabled:
            self._set_axis_max(0)
            self._set_axis_min(0)
            self.hide()
            # 覆盖模式使用四角圆角独立面板样式
            self._apply_background_style()
            # 覆盖层模式：水平居中（full 卡片可能自身限宽，需在容器内居中）
            # 仅作用于非横向容器：横向（LEFT/RIGHT）一般不进入 overlay_mode
            if not self._horizontal:
                self._layout.setAlignment(Qt.AlignHCenter)

    def set_overlay_content_centered(self, centered: bool) -> None:
        """覆盖层卡片在容器内的水平对齐：True=按自身宽度居中，False=铺满容器宽度。

        布局级 AlignHCenter 会让卡片宽度按自身 sizeHint 收缩：配置类卡片靠它
        限宽居中；内容型 full 卡片（如整页 WebView，sizeHint 为 0）会被压成 0 宽。
        """
        if self._horizontal or not self._overlay_mode:
            return
        alignment = Qt.AlignHCenter if centered else Qt.Alignment()
        if self._layout.alignment() != alignment:
            self._layout.setAlignment(alignment)
            self._layout.invalidate()
            self._layout.activate()

    def _dock_min(self) -> int:
        return self._DOCK_MIN_H if self._horizontal else self._DOCK_MIN_V

    def _visible_cards_min_axis(self) -> int:
        """当前可见卡片的最小轴向尺寸（横向取宽、纵向取高），至少 0

        停靠模式展开时用于提升 min 锁：窗口缩小时 QSplitter 优先保证
        卡片内容完整可见的最小尺寸，对话区最后被压缩（可被遮挡）。
        与 _schedule_expand 一致用 not isHidden() 判定可见性。

        同时取 minimumSizeHint() 与 minimumSize() 的轴向最大值：两者是
        独立属性——硬编码 setMinimumWidth/Height 的卡片（如 context-usage-
        stats setMinimumWidth(300)、tool_control setMinimumHeight(250)）
        只有 minimumSize 生效，minimumSizeHint 可能是布局算出的更小值；
        minimumSizeHint 无布局时返回无效尺寸 (-1,-1)，max() 自然兜底。
        """
        axis_min = 0
        for w in self._cards.values():
            if w.isHidden():
                continue
            hint = w.minimumSizeHint()
            if self._horizontal:
                value = max(hint.width(), w.minimumWidth())
            else:
                value = max(hint.height(), w.minimumHeight())
            if value > axis_min:
                axis_min = value
        return axis_min

    def _visible_cards_follow_content(self) -> bool:
        """当前可见卡片是否存在声明了"高度严格跟随内容"（FOLLOW_CONTENT_PROP）的卡

        判定用 any 而非 all：BOTTOM 是共存容器，question 强制清场对 L2 状态卡
        豁免（_hide_same_container_cards 默认 exempt_stackable=True），提问卡与
        状态卡（sub_agent_compact / message_queue / undo_delete）可同容器共存。
        若按 all 判定，任一未声明 followContent 的状态卡都会让判定失效 →
        _do_expand 走 dock 通用分支（30% 占比地板 + 记忆高度 + 布局 sizeHint
        的 wordWrap 高估）→ 容器槽位远大于提问卡内容 → 卡片下方出现大块空白；
        状态卡 visible_when 谓词翻转时 follow / 非 follow 分支交替 → 空白反复
        出现消失。any 语义下只要 followContent 卡可见就走内容跟随分支，
        _follow_content_natural_h 本就逐卡累加所有可见卡的内容高度（含状态卡），
        共存时容器 = 各卡内容之和，既无空白也不裁切。
        无 followContent 卡可见时（纯状态卡 / dock 卡）返回 False，维持
        30% 占比地板 / 记忆恢复的原有行为不变。
        """
        visible = [w for w in self._cards.values() if not w.isHidden()]
        return bool(visible) and any(w.property(self.FOLLOW_CONTENT_PROP) for w in visible)

    def _follow_content_natural_h(self) -> int:
        """followContent 卡片：用卡片 heightForWidth(卡片可用宽度) 计算真实内容高度

        不能直接用布局 sizeHint：QVBoxLayout::sizeHint()（C++）内部遍历
        QWidgetItem 时**不会**调用 Python 覆写的 sizeHint()，而 wordWrap QLabel
        的 C++ sizeHint() 用固定（较窄）宽度估算换行高度——卡片实际越宽，
        高估越明显（如 desc 单行却按 2-3 行算），逐级放大到卡片 sizeHint →
        容器锁高 → 卡片底部大段空白。
        heightForWidth() 按真实宽度换行，是 Qt 原生正确实现，从 Python 侧
        显式调用可拿到真实内容高度。

        ★ 测量宽度必须等于卡片真实排版宽度：容器左右各有 8px margin
        （BottomCardContainer margins 8/6/8/6）。早期版本传「容器宽」测量，
        等于按比真实排版宽 16px 的假宽度算换行；文本换行数一旦落在这 16px
        窗口内就少算一行（实测 hfw(容器宽)=362 vs 真实 384）→ 容器锁高低于
        卡片布局最小需求 → Qt 布局无解 → 重排 → Resize → heightChanged →
        _do_expand（仍用错宽度）→ 无限循环，表现为卡内元素每帧上下位移
        （实测 _do_expand 323 次、footer_y 在 327↔349 往复 22px）；窗口
        resize 跳出该宽度窗口后才收敛。

        故测量宽度取「容器内容区宽度」（= 卡片将获得的排版宽度，实测与
        card.width() 一致）。不可用 card.width()：它随滚动条出现/消失跳
        20px，而测量结果又反过来决定滚动条状态 → 反馈环 → 自激循环；
        容器内容区宽度只依赖父布局分配，是稳定输入。
        """
        _m = self._layout.contentsMargins()
        w = self.width() - _m.left() - _m.right()
        if w <= 0:
            # 容器宽度未分配（如首次展开时容器尚在折叠态）：
            # 用可见卡片的布局理想宽度兜底，避免 fallback 到受 wordWrap
            # 高估影响的布局 sizeHint。
            for card in self._cards.values():
                if not card.isHidden():
                    cl = card.layout()
                    iw = cl.sizeHint().width() if cl is not None else 0
                    if iw > 0:
                        w = max(w, iw)
            if w <= 0:
                return self._axis_natural()
        # 多卡共存（L1 补全层 / L2 状态层）：逐卡累加，含布局 spacing。
        # 只算第一张会让容器高度不足、其余卡被裁切 —— 实测表现为「排队卡被压在
        # 命令卡参数行上重叠 24px」。
        #
        # ★ 不能只统计实现了 heightForWidth 的卡片：未实现该接口的卡（如排队消息卡
        #   —— 内部全是定高行、无 wordWrap 文本）会被整卡漏掉，容器据此锁高后
        #   该卡只能被压缩/重叠。这类卡的 C++ sizeHint 不存在"wordWrap 高估"问题
        #   （见本方法 docstring），是正确口径。
        total = 0
        counted = 0
        for card in self._cards.values():
            if card.isHidden():
                continue
            h = 0
            if card.hasHeightForWidth():
                # 测量宽度 = 容器内容区宽度（= 卡片将获得的排版宽度）。
                # 不用 card.width()：滚动条出现/消失会让它跳 20px，
                # 而高度测量结果又反过来决定滚动条状态 → 反馈环 → 自激循环。
                # 容器内容区宽度只依赖容器自身宽度（父布局分配），是稳定输入。
                # 不可取 max(容器宽, 卡片宽)：容器宽比卡片宽一个 margins，
                # 按假宽度测量会在换行临界处少算一行 → 容器锁高低于卡片布局
                # 最小需求 → 布局无解 → 自激循环。
                cw = w
                if cw <= 0:
                    cl = card.layout()
                    cw = cl.sizeHint().width() if cl is not None else 0
                h = card.heightForWidth(cw)
            if h <= 0:
                # 未实现 heightForWidth（或尚未测量出目标高）：退回布局 sizeHint
                h = card.sizeHint().height()
            if h > 0:
                h = max(h, card.minimumHeight())  # 尊重 setMinimumHeight 硬下限
                total += h
                counted += 1
        if total <= 0:
            return self._axis_natural()
        m = self._layout.contentsMargins()
        spacing = self._layout.spacing() * max(0, counted - 1)
        return total + m.top() + m.bottom() + spacing

    def _splitter_index(self) -> int:
        if self._dock_splitter is None:
            return -1
        idx = self._dock_splitter.indexOf(self)
        if idx >= 0:
            return idx
        # 被 dock 侧 wrapper 包裹时（LEFT/RIGHT 并行挂 CardContainer + CardStackContainer），
        # 返回包含自身的 dock_splitter 直接子项（wrapper）索引。
        parent = self.parentWidget()
        if parent is not None:
            pidx = self._dock_splitter.indexOf(parent)
            if pidx >= 0:
                return pidx
        return -1

    def _dock_slot_size(self) -> int:
        """读宿主 splitter 分给本容器（或其 wrapper）的槽位尺寸

        不能用 _axis_current()（容器自身 width/height）：LEFT/RIGHT 容器经
        _DockSideWrapper 孙项化后，splitter 重排中间态下容器自身尺寸
        可能为 maximumWidth 解锁后的 _EXPAND_MAX（16777215），直接记忆会
        爆表 → _ensure_splitter_fits 误判溢出把槽位压到最小值。
        """
        sp = self._dock_splitter
        idx = self._splitter_index()
        if sp is None or idx < 0:
            return self._axis_current()
        sizes = sp.sizes()
        if idx >= len(sizes):
            return self._axis_current()
        return sizes[idx]

    def _remember_dock_size(self):
        """折叠前把当前轴向尺寸兜底记忆到最后可见卡片（per-card）

        主记忆来自 splitterMoved 实时拖拽回调；本方法覆盖非拖拽导致的
        尺寸变化（如 resize 压缩后关闭卡片）。折叠时卡片已全部 hidden，
        归属取 _on_card_shown 维护的最后可见卡片 id。
        读 splitter 槽位而非容器自身尺寸：折叠动画进行中容器自身尺寸
        已开始收缩，槽位仍是用户看到的真实占比。
        """
        cur = self._dock_slot_size()
        if cur < self._dock_min():
            return
        owner = self._last_visible_dock_card
        if owner is not None:
            self._dock_card_sizes[owner] = cur

    def _visible_dock_mem_size(self) -> int:
        """当前可见卡片记忆的轴向尺寸（共存多卡取最大），无记忆返回 0"""
        best = 0
        for card_id, w in self._cards.items():
            if not w.isHidden():
                m = self._dock_card_sizes.get(card_id, 0)
                if m > best:
                    best = m
        return best

    def prepare_dock_drag(self, splitter):
        """按下手柄时完成展开，避免动画的临时最大高度把手柄推离鼠标。"""
        if splitter is not self._dock_splitter:
            return
        anim = self._expand_animation
        if anim is not None and anim.state() == QPropertyAnimation.Running and anim.endValue() > 0:
            anim.setCurrentTime(anim.duration())

    def _on_dock_splitter_moved(self, *_args):
        """splitter 手动拖拽：把当前轴向尺寸实时记忆到可见卡片

        dock 容器内卡片互斥（LEFT/RIGHT）或共存（BOTTOM），共享同一
        splitter 槽位尺寸；写入每张可见卡片的记忆槽，重开时按当前
        可见卡片恢复其自己的最后尺寸（拖窄/拖宽均尊重记忆）。
        尺寸取 splitter 槽位而非容器自身 width/height：容器经 wrapper
        孙项化后，splitter 重排中间态容器自身尺寸可能为 _EXPAND_MAX
        解锁值，记忆爆表会连锁触发溢出压缩把槽位压成细条。
        """
        if self._dock_splitter is None or not self._is_expanded():
            return
        # [T33] 动画运行中的 splitterMoved 是动画自身级联副作用：动画逐帧改
        # maximumWidth → splitter 重排 → 发 splitterMoved。此时把中间值写入
        # 记忆会污染 _dock_card_sizes（下一轮 _do_expand 的 target 变成动画
        # 中间值 162/147 → 目标漂移，永不收敛）。用户真实拖拽发生在动画
        # 结束后（max 已放开），不受此守卫影响。
        if self._expand_animation is not None and self._expand_animation.state() == QPropertyAnimation.Running:
            return
        cur = self._dock_slot_size()
        if cur < self._dock_min() or cur >= self._EXPAND_MAX:
            return
        for card_id, w in self._cards.items():
            if not w.isHidden():
                self._dock_card_sizes[card_id] = cur

    def _restore_dock_size(self, target: int):
        """展开完成后：把占比交还给外层 QSplitter（显式 setSizes）

        target 已是含最小占比下限的最终目标尺寸。setSizes 是一次性覆盖，
        可能被后续异步布局重排冲掉；真正的稳定兜底来自 _release_to_splitter
        锁定的 minimumHeight（见下），此处仅做精确归位。
        """
        sp = self._dock_splitter
        idx = self._splitter_index()
        if sp is None or idx < 0:
            return
        if target < self._dock_min():
            return
        sizes = sp.sizes()
        if idx >= len(sizes):
            return
        delta = target - sizes[idx]
        if delta == 0:
            return
        # 从最大的邻居窗格里借空间，保持其余窗格不动
        donor = max(
            (i for i in range(len(sizes)) if i != idx),
            key=lambda i: sizes[i],
            default=-1,
        )
        if donor < 0 or sizes[donor] - delta < 0:
            return
        sizes[idx] = target
        sizes[donor] -= delta
        sp.setSizes(sizes)

    def _release_dock_space(self):
        """折叠完成后：hide + 显式把空间归还给 splitter 邻居

        QSplitter 不会因子控件 maximumWidth/Height 变 0 而自动重排，
        必须 setSizes 归还，否则内容区右侧留白（“关闭后不恢复”问题根因）。
        """
        self.hide()
        sp = self._dock_splitter
        idx = self._splitter_index()
        if sp is None or idx < 0:
            return
        # 堆叠卡兄弟仍可见：仅隐藏本普通卡容器，保留停靠位空间（不压零），
        # 避免堆叠组被普通卡关闭连带收起。
        if self._stack_sibling is not None and self._stack_sibling.isVisible():
            return
        sizes = sp.sizes()
        if idx >= len(sizes) or sizes[idx] == 0:
            return
        freed = sizes[idx]
        sizes[idx] = 0
        # 归还给最大的邻居（通常是内容区）
        donor = max(
            (i for i in range(len(sizes)) if i != idx),
            key=lambda i: sizes[i],
            default=-1,
        )
        if donor >= 0:
            sizes[donor] += freed
        sp.setSizes(sizes)

    def resizeEvent(self, event):
        """窗口缩小时联动宿主 splitter：溢出则把 dock 压回最小尺寸

        在停靠模式下覆盖：QSplitter 压缩空间时优先压 stretch 大的窗格
        （对话区），压到 0 后若仍溢出（如用户曾把 dock 拖大），QSplitter
        会保持 dock 当前尺寸宁可溢出——导致右侧 dock 超出窗口被裁切。
        此处延迟到 resize 完成后检查溢出，显式把各 dock 压回最小尺寸、
        对话区让位吸收剩余空间。
        """
        super().resizeEvent(event)
        if self._dock_splitter is not None and not self._overlay_mode:
            self._schedule_fit(event)

    def _schedule_fit(self, event):
        # 横向开合只改变底栏宽度，不影响纵向空间。隐藏容器没有需要恢复的槽位。
        if self._host_animates or self.isHidden():
            return
        old, new = event.oldSize(), event.size()
        changed = old.width() != new.width() if self._horizontal else old.height() != new.height()
        if changed:
            self._fit_timer.start(0)

    def _ensure_splitter_fits(self):
        """splitter 总尺寸溢出可视区时，把 dock 分项压回各自最小尺寸

        只处理展开态/可见 dock。非 dock 窗格（对话区）先压到其轴向最小值
        （外层已把 minimumWidth 让位为 0），再压 dock 到轴向最小值。
        QSplitter.sizes() 不包含 handle 宽度，可视区 = width - handle 总宽。
        """
        sp = self._dock_splitter
        if sp is None:
            return
        horizontal = sp.orientation() == Qt.Horizontal
        extent = sp.width() if horizontal else sp.height()
        if extent <= 0:
            return
        sizes = sp.sizes()
        # QSplitter 对 hidden 子项（如默认收起的 _DockSideWrapper）不显示
        # handle：avail 必须按「可见子项数」计 handle 占位，否则左展开 +
        # 右 hidden 时恒定假溢出一个 handleWidth → 每轮压 dock →
        # resizeEvent 再触发 → setSizes 永动循环（拖动卡死 / 卡片被压到
        # 最小宽度的根因）。
        visible_count = sum(1 for i in range(sp.count()) if sp.widget(i) is not None and not sp.widget(i).isHidden())
        handle_total = sp.handleWidth() * max(0, visible_count - 1)
        avail = extent - handle_total
        total = sum(sizes)
        if total <= avail:
            # 无溢出：空间富余（窗口变大 / 对话区让位吸收）。把展开中的 dock
            # 恢复到其记忆尺寸——reopen 时曾因空间不足 _restore_dock_size 借
            # 不到空间而静默失败，窗口变宽后在此补恢复，避免记忆视觉上永久丢失。
            self._restore_dock_memory_if_room()
            return
        overflow = total - avail

        new_sizes = list(sizes)

        # 1) 先压非 dock 窗格（对话区）到其最小轴
        for i in range(sp.count()):
            w = sp.widget(i)
            if w is None or isinstance(w, CardContainer):
                continue
            m = w.minimumWidth() if horizontal else w.minimumHeight()
            cut = min(new_sizes[i] - m, overflow)
            if cut > 0:
                new_sizes[i] -= cut
                overflow -= cut
        # 2) 再压 dock 窗格到各自轴向最小值（含自身：self 的 resize 传播链
        #    已完成，setSizes 触发的新 resize 由幂等检查与 singleShot 防抖）
        for i in range(sp.count()):
            w = sp.widget(i)
            if not isinstance(w, CardContainer):
                continue
            m = w.minimumWidth() if horizontal else w.minimumHeight()
            cut = min(new_sizes[i] - m, overflow)
            if cut > 0:
                new_sizes[i] -= cut
                overflow -= cut
        if new_sizes != sizes:
            sp.setSizes(new_sizes)
        # 溢出已完全消化（空间富余）：同样补恢复 dock 记忆尺寸，保持一致
        if overflow <= 0:
            self._restore_dock_memory_if_room()

    def _apply_visible_card_dock_size(self):
        """把槽位双向同步到当前可见卡片的记忆尺寸（切卡场景）

        与 _restore_dock_memory_if_room 的区别：那个仅在记忆 > 槽位时恢复
        （防与用户拖拽抢尺寸）；本方法在互斥切卡后把槽位精确切到新可见
        卡片自己的记忆（拖窄 380 / 拖宽 450 均恢复）。拖拽防抢仍成立：
        splitterMoved 已把记忆同步为拖拽值，mem == cur 不会重设。
        """
        if self._overlay_mode or self._dock_splitter is None:
            return
        if not self._is_expanded():
            return
        if self._visible_cards_follow_content():
            return
        if not any(not w.isHidden() for w in self._cards.values()):
            return
        mem = self._visible_dock_mem_size()
        cur = self._dock_slot_size()
        if mem <= 0 or mem == cur:
            return
        self._restore_dock_size(mem)

    def _restore_dock_memory_if_room(self):
        """空间富余时把展开中的 dock 恢复到记忆尺寸（窗口变大后补恢复记忆）

        仅对非 follow_content 的 dock 生效（follow_content 卡片高度严格跟随
        内容，不套记忆）。记忆取自当前可见卡片 _dock_card_sizes，仅当 > 当前
        槽位时才恢复，避免无谓 setSizes / 与用户拖拽抢尺寸（拖拽时 splitterMoved
        已先把记忆同步为拖拽值，故 mem == cur 不会触发恢复）。
        """
        if self._overlay_mode or self._dock_splitter is None:
            return
        if not self._is_expanded():
            return
        if self._visible_cards_follow_content():
            return
        if not any(not w.isHidden() for w in self._cards.values()):
            return
        mem = self._visible_dock_mem_size()
        if mem <= 0 or mem <= self._axis_current():
            return
        self._restore_dock_size(mem)

    def showEvent(self, event):
        """容器从隐藏变为可见时，如果有可见卡片则重新展开

        关键场景：Tab模式下，非活跃Tab触发了提问卡片后，切换到该Tab时
        容器需要重新展开（之前因父窗口隐藏，_do_expand 未正确展开）。
        """
        super().showEvent(event)
        # 覆盖层模式：按当前可见卡片重判透明/面板样式（透明卡片显隐会切换容器可见性）
        # [PERF] 同时承接隐藏期 refresh_style 门控的补刷（置脏语义）
        if self._overlay_mode or getattr(self, "_theme_needs_refresh", False):
            self._theme_needs_refresh = False
            self._apply_background_style()
        # 延迟到当前 show 事件处理完成后再展开（此时布局已激活）
        # not isHidden()：容器自身隐藏期间被 setVisible(True) 的卡片
        # isVisible()/WA_WState_Visible 均为 False，但 isHidden() 能正确反映意图
        if not self._host_animates and any(not w.isHidden() for w in self._cards.values()):
            self._schedule_expand(source="resize")

    def _is_expanded(self) -> bool:
        """容器是否已展开"""
        return self._axis_max() >= self._EXPAND_MAX

    def _should_skip_animation(self) -> bool:
        """当前可见卡片中是否存在声明跳过容器动画的卡片

        用于 resize 等高频高度变化场景，避免容器动画造成视觉延迟。

        判定用 isHidden()（意图语义）而非 isVisible()：容器折叠态（hide）
        时显示 followContent 卡片，isVisible() 因父链断开返回 False，
        会误判为"未声明跳过"→ 首次展开误启动 200ms 动画，随后被
        heightChanged 链取消转 snap → 出现瞬间高度多轮跳变（抖动根因）。
        与 has_visible / _visible_cards_follow_content 的 isHidden 语义对齐。
        """
        for w in self._cards.values():
            if not w.isHidden() and w.property(self.NO_ANIMATION_PROP):
                return True
        return False

    def _on_card_shown(self, card_id: str):
        """某张卡片被显示"""
        if card_id not in self._cards:
            return
        # dock 折叠记忆归属：折叠时卡片已 hidden，靠这里维护最后可见卡片
        self._last_visible_dock_card = card_id
        self._schedule_expand()

    def _on_card_hidden(self, card_id: str):
        """某张卡片被隐藏"""
        if card_id not in self._cards:
            return
        self._schedule_expand()

    def _on_card_height_changed(self, *_args):
        # 插件可能在 resizeEvent 内同步报告高度。此时 QSplitter 已分配新高度，
        # 但 splitterMoved 还没更新记忆，立即展开会把手柄拉回上一次的位置。
        # 普通停靠卡与 Resize 共用一次布局检查，内容定高卡仍即时响应。
        if self._dock_splitter is not None and not self._visible_cards_follow_content():
            self._schedule_expand(source="resize")
        else:
            self._schedule_expand()

    def _schedule_expand(self, source: str = ""):
        """防抖调度：有可见卡片则展开，否则折叠

        注意：不在"已展开"时早 return。
        子卡片（如 CommandCard 切 detail 模式）可能在已展开容器内
        通过 setFixedHeight 改变自身高度，需要容器重新跑 _do_expand
        以动画到新高度。_do_expand 内部会用 sizeHint 差异判断避免无谓动画。

        性能优化：source="resize" 时走 timer 路径防抖，避免布局级联中
        连续触发 _do_expand（每次都会 activate 布局 → 级联 Resize → 再触发）。
        卡片 show/hide 事件仍立即展开，防止父容器高度为 0 时卡片不可见。
        """
        # 移动窗口只节流连续的几何变化。显隐和卸载是一次性事件，
        # 松手不会再收到 Resize，丢弃它们会让停靠区永久占用空槽。
        try:
            from ...utils.window_drag_state import any_window_dragging

            if any_window_dragging and source == "resize":
                return
        except ImportError:
            pass
        # not isHidden()：兼容停靠模式下容器自身处于 hide() 状态的场景
        has_visible = any(not w.isHidden() for w in self._cards.values())
        # 取消上次未执行的防抖
        if self._expand_timer:
            self._expand_timer.stop()
        else:
            self._expand_timer = QTimer(self)
            self._expand_timer.setSingleShot(True)
            self._expand_timer.setInterval(0)
            self._expand_timer.timeout.connect(self._flush_expand)

        if has_visible:
            if source == "resize":
                # [T33] 动画运行中的 Resize 是动画自身的级联副作用（容器宽度
                # 逐帧变化），此时重启 _do_expand 会 stop 并重启动画，形成
                # "动画→Resize→打断→重启→Resize→..." 的自激循环：每轮都从
                # 动画中间值重新出发，永不收敛（拖窄恢复实测 width 卡在
                # 44/129/182，_do_expand 被调用 1867 次）。丢弃本次 resize
                # 驱动，让当前动画跑完（on_finished 的 _release_to_splitter
                # 做最终归位）。真实窗口缩放不受影响：下一帧 Resize 会在
                # 动画结束后正常触发。
                if self._expand_animation is not None and self._expand_animation.state() == QPropertyAnimation.Running:
                    return
                # Resize 事件防抖：走 timer 路径，连续 Resize 只触发一次展开
                self._expand_timer.start()
            else:
                # 卡片 show/hide：立即展开，防止父容器高度为 0 时卡片不可见
                self._do_expand()
        else:
            # 无可见卡片：通过 timer 折叠（延迟一点没关系）
            self._expand_timer.start()

    def _flush_expand(self):
        # setSizes 会同步触发 Resize，排队时动画可能尚未 start。
        # 到期时复查方向，否则每次都在第 0 帧重启动画，拖窄后重开会一直停在宽度 0。
        anim = self._expand_animation
        if anim is not None and anim.state() == QPropertyAnimation.Running:
            visible = any(not w.isHidden() for w in self._cards.values())
            if visible == (anim.endValue() > 0):
                return
        self._do_expand()

    def _sync_sidebar_content(self, visible: bool):
        """侧栏只上报内容宽度。两个 splitter 的尺寸和动画都由同一个宿主分配。"""
        if not visible:
            if not self.isHidden():
                # 宽度只在用户拖动内外把手时记忆，窗口过窄或动画中途关闭不能覆盖它。
                self.hide()
                self.setMinimumWidth(0)
                self.setMaximumWidth(0)
            return
        self.setMaximumWidth(self._EXPAND_MAX)
        floor = max(self._dock_min(), self._visible_cards_min_axis())
        self.setMinimumWidth(floor)
        remembered = self._visible_dock_mem_size()
        desired = remembered or max(self._DOCK_DEFAULT_W, self._axis_natural())
        self._last_expand_target = max(floor, desired)
        self.show()

    def _do_expand(self):
        """执行展开/折叠动画（200ms 缓动，OutCubic）

        若当前唯一可见卡片声明了 NO_ANIMATION_PROP（例如自带 resize 的 todo 卡片），
        则跳过动画、直接 snap 到目标高度，避免容器高度在拖拽过程中滞后于卡片内容。
        """
        has_visible = any(not w.isHidden() for w in self._cards.values())
        if self._host_animates:
            self._sync_sidebar_content(has_visible)
            return
        skip_anim = self._should_skip_animation()
        # 可见卡片是否要求高度严格跟随内容（dock 模式下按 sizeHint 收缩）
        follow_content = self._visible_cards_follow_content()

        # ── 覆盖层模式：不操作 splitter，直接 show/hide + 发射信号 ──
        if self._overlay_mode:
            if has_visible:
                self._set_axis_max(self._EXPAND_MAX)
                self._set_axis_min(0)
                self.show()
            else:
                self._set_axis_max(0)
                self._set_axis_min(0)
                self.hide()
            self._layout.activate()
            # ★ 只在可见状态**真变化**时发信号（2026-11-16）：本方法是 resize /
            #   卡片显隐等多条路径的共用收口（_schedule_expand 的 resize 分支、
            #   eventFilter 的 QEvent.Resize、heightChanged 都通向这里），无条件
            #   emit 会让「状态根本没变」的 resize 也驱动宿主 setCurrentIndex(1)。
            #   实测：打开 left 容器卡 → TabPanel 收窄、#tabFrame 加宽 → 对话区
            #   被挤窄 → 覆层卡片收到 Resize → 重发 overlayStateChanged(True)
            #   → 对话区被强切回卡片页，表现为在卡片页时开侧边栏卡「先滑回对话
            #   再滑回去」的来回切换。
            #   上面 show/hide/轴向约束仍无条件执行（容器自身状态必须正确）。
            if getattr(self, "_overlay_state_last", None) != has_visible:
                self._overlay_state_last = has_visible
                self.overlayStateChanged.emit(has_visible)
            return

        # 停靠模式：折叠态容器是 hide() 的，展开前必须先 show()
        # （否则动画属性变化对不可见 widget 无视觉效果，splitter 也不给它分配空间）
        if has_visible and self._dock_splitter is not None and self.isHidden():
            self.show()

        # 取消进行中的动画，避免叠加造成跳变
        if self._expand_animation is not None and self._expand_animation.state() == QPropertyAnimation.Running:
            self._expand_animation.stop()
            if isinstance(self._layout, _BottomRevealLayout):
                self._layout.finish_reveal()
            try:
                self._expand_animation.finished.disconnect()
            except (TypeError, RuntimeError):
                pass

        if has_visible:
            # ── 停靠区已展开（轴向 max 已释放、尺寸由外层 QSplitter 控制）──
            # 卡片内容变化：仅恢复一个较小的绝对最小锁，保证不缩成 1px 细条，
            # 同时允许用户把槽位拖小（双向拖拽）。默认占比（30%）由"首次展开
            # 的 setSizes 归位"保证，不在此用 minimum 钳死，否则手柄只能单向拖。
            # 小窗口优先：锁 max(_dock_min, 可见卡片最小轴)，卡片内容变化后
            # 锁不降级，窗口缩小时仍优先保证卡片完整可见。
            # follow_content 卡片例外：不早退，继续走 sizeHint 收缩路径，
            # 让容器高度严格跟随内容（消除 dock 模式下的高度不匹配空白）。
            if (
                self._dock_splitter is not None
                and not follow_content
                and self._axis_max() >= self._EXPAND_MAX
                and self._axis_current() > 0
            ):
                self._set_axis_min(max(self._dock_min(), self._visible_cards_min_axis()))
                # 互斥切卡（旧卡 hide + 新卡 show 同 tick）：容器已展开直接
                # 早退，但新可见卡片有自己的记忆宽度，不恢复会停在旧插件
                # 位置，后续内容变化才二次弹跳。在此双向同步到新卡记忆。
                self._apply_visible_card_dock_size()
                return

            # 仅重新测量时解锁，拖动已展开的停靠区无需每帧清零再恢复下限。
            self._set_axis_min(0)
            # ── 展开：snap 或动画到 layout 算出的自然尺寸（轴向） ──
            # 先放开轴向 max，让 layout 算出"展开后该有多大"
            self._set_axis_max(self._EXPAND_MAX)
            # 强制激活布局：修复 setUpdatesEnabled(False) 期间填充内容后，
            # layout.sizeHint() 可能返回过期缓存值（输入框隐藏但卡片不显示，
            # resize 窗口后恢复正常）。activate() 确保子 widget 的最新内容
            # 被计入容器尺寸。
            self._layout.activate()

            natural_h = self._axis_natural()
            # followContent 卡片（如 Question）：用卡片 heightForWidth 计算
            # 真实内容高度，替代布局 sizeHint（受 wordWrap QLabel C++ sizeHint
            # 高估影响，见 _follow_content_natural_h 注释）。
            if follow_content:
                natural_h = self._follow_content_natural_h()
            elif self._dock_splitter is not None and natural_h <= 0:
                # 纯 Web 页面没有天然尺寸。继续走下方的停靠比例/记忆尺寸分配，
                # 避免等待 sizeHint 的重试提前返回，留下可见但高度为零的槽位。
                natural_h = self._dock_min()
            if natural_h <= 0:
                # 兜底：layout 没算出高度，尝试强制子控件 adjustSize + 父级布局激活后重测
                for w in self._cards.values():
                    if w.isVisible():
                        try:
                            w.adjustSize()
                        except RuntimeError:
                            pass
                self._layout.activate()
                # 🛠️ 父级布局强制激活（仅在此重测路径中），让容器 height()
                # 反映正确的分配；主展开路径不激活父级，以保留动画触发时机。
                p = self.parent()
                pl = p.layout() if hasattr(p, "layout") else None
                if pl is not None:
                    pl.invalidate()
                    pl.activate()
                natural_h = self._axis_natural()

                if natural_h <= 0:
                    # 仍然为 0：渐进重试，让 Qt 在下一轮事件循环完成测量
                    self._expand_retry_count += 1
                    if self._expand_retry_count >= 2:
                        # 重试 2 次仍为 0：不锁为 0，保留 EXPAND_MAX 让父级
                        # 在后续 layout pass 中通过 sizeHint 自行分配尺寸。
                        self._expand_retry_count = 0
                        self._set_axis_max(self._EXPAND_MAX)
                        return
                    # singleShot(1) 而非 0：给 Qt 一个完整事件循环完成测量
                    QTimer.singleShot(1, self._do_expand)
                    return

            self._expand_retry_count = 0
            # ⚡ 读 current_h 前不激活父级布局 — 父级此刻仍用过期尺寸（如 0），
            # current_h ≈ 0 而 natural_h ≈ 200，差值巨大 → 触发平滑展开动画。
            # 父级布局在动画中通过轴向 max 属性的 updateGeometry 级联刷新。
            current_h = self._axis_current()

            # 停靠模式：计算展开目标 + 最小占比下限（首次/二次都生效）
            on_expand_done = None
            if self._dock_splitter is not None and not follow_content:
                # 纵向停靠区（TOP/BOTTOM）强制至少占对话区 _DOCK_DEFAULT_RATIO_V：
                # ① 首次展开，卡片天然尺寸过小（内容未测量/空卡片/异步加载）会被压成细条；
                # ② 更关键：二次及以后，用户拖拽/折叠时记忆的占比（按卡片）也
                #    可能偏小，若不兜底就会缩回细条。因此无论是否拖拽过，都以下限
                #    max(记忆占比, 最小比) 钳制，保证不存在"小于最小占比"的细条。
                # 横向停靠区（LEFT/RIGHT）卡片天然较宽，沿用最小宽、尊重记忆占比即可。
                chat_h = self._dock_splitter.height()
                ratio_floor = int(chat_h * self._DOCK_DEFAULT_RATIO_V) if (not self._horizontal and chat_h > 0) else 0
                mem = self._visible_dock_mem_size()
                min_floor = max(self._dock_min(), self._visible_cards_min_axis())
                if self._horizontal:
                    # 记忆优先（含拖窄场景——旧逻辑"记忆<natural 用 natural"会把
                    # 用户拖窄丢弃，tab 切换折叠重开后恢复默认）；无记忆才用自然
                    # 尺寸；clamp 下限防细条。无记忆时叠加默认宽下限（同纵向
                    # ratio_floor 的对位兄底，防 sizeHint 未测量首开过窄）。
                    target = max(mem, min_floor) if mem > 0 else max(natural_h, self._DOCK_DEFAULT_W)
                else:
                    if mem > 0:
                        target = max(mem, ratio_floor)
                    else:
                        target = max(natural_h, ratio_floor)
                    # 持久下限用较小的绝对值（_dock_min），保证不缩成 1px 细条即可；
                    # 默认占比（30%）由 target 经 setSizes 一次性归位保证。若把
                    # minimum 钳到 30%，QSplitter 会禁止把手柄拖回更小，导致"单向拖"。
                    # 小窗口优先：min 锁再叠加可见卡片最小高，窗口缩小时卡片内容
                    # 不被压缩（对话区最后被压矮）。

                def _release_to_splitter():
                    # minimum 钳制是稳定兜底：splitter 按 sizeHint 分配空间，纵向卡片
                    # sizeHint 常因异步加载变化，单次 setSizes 会被后续重排冲掉；用
                    # minimum 锁死下限后，无论 sizeHint 怎么变，splitter 都必须给到
                    # 至少该高度，首次/二次及以后都不会缩回细条。
                    # [T33] 曾试「落位锁 max=target 不放开」（方向 A）：与
                    # TestDockMinLockUpgrade :150 的产品契约「展开完成 max 必须释放
                    # （>= _EXPAND_MAX）」冲突，且引发 TestDockMinLockUpgrade 两用例
                    # 失败/挂起，已回退。自激循环本体由两处动画守卫消除。
                    self._set_axis_min(min_floor)
                    self._set_axis_max(self._EXPAND_MAX)
                    self._restore_dock_size(target)
                    if isinstance(self._layout, _BottomRevealLayout) and self._layout.reveal_height:
                        # 槽位已到位时 setSizes 会早退，但外框可能还停在上一帧。
                        # 先同步实际几何再放开裁剪，避免网页在收尾时缩回一帧。
                        if self.height() != self._dock_slot_size():
                            self._dock_splitter.refresh()
                        self._layout.finish_reveal()

                if isinstance(self._layout, _BottomRevealLayout) and target > current_h:
                    # 停靠槽先分配到位，外框再从当前高度展开。直到最终分配完成才解锁子布局。
                    self._layout.reveal_height = min(target, chat_h)
                on_expand_done = _release_to_splitter
                # 记录本次展开目标（已含最小占比），供 _restore_dock_size 精确 setSizes
                self._last_expand_target = target
                # 预置槽位到最终目标：重开/切卡时槽位一步到位，消除
                # "先展开到默认/自然位置，动画结束再跳记忆位置"的双跳
                # （wrapper 联动与旧 _restore_dock_size-on-finished 都可能在
                # 动画后二次 setSizes，形成第二跳）。
                self._restore_dock_size(target)
                natural_h = target
            elif self._dock_splitter is not None:
                # follow_content（如 Question）：容器高度严格 = 卡片 sizeHint，
                # 不套 30% 下限 / 记忆高度。关键三连——全部命中才能消除
                # 「下一步下方空白」：
                # 1. max 锁到 natural_h：splitter 无法把容器撑高，否则容器内部
                #    余量会被 stretch/布局吃掉（导致内容错位 / 底栏下出现空白）；
                # 2. min 锁到 natural_h：splitter 给不到内容高度时强制撑开，保证
                #    首次展开 / 内容变大时容器不被压缩成细条；
                # 3. _restore_dock_size(natural_h)：显式叫 splitter 把当前分给
                #    该容器的尺寸同步为 natural_h，避开 splitter 缓存旧大尺寸
                #    （如下方曾装 SubAgent 等高卡片）把本容器撑大、
                #    addStretch 吞掉空白的 bug。三者缺一不可，仅锁 max/min 但
                #    不重分配 splitter 仍会留下槽位外空白。
                self._last_expand_target = natural_h
                # min 严格 = natural_h，不套 _dock_min 下限：follow_content
                # 语义是"容器高度 = 卡片内容"，内容小（如命令卡片过滤剩 1 项）
                # 时容器就该小；_dock_min 兜底会把容器撑高 → 卡片下方留白。
                min_floor = natural_h

                def _lock_to_content():
                    self._set_axis_max(natural_h)  # 显式锁 max，覆盖小差异路径
                    self._set_axis_min(min_floor)  # splitter 给不到时强制撑开
                    self._restore_dock_size(natural_h)  # splitter 实际分配同步
                    # 注意：max 留给 splitter 看（这是 natural_h），释放给 splitter
                    # 会导致内容再次被撑高。配合"卡片预期高度"语义使用。

                on_expand_done = _lock_to_content
            else:
                self._last_expand_target = natural_h
                # 非停靠（普通布局）展开：完成后锁 min=自然高度，窗口缩小时
                # 卡片内容不被压缩；下次 _do_expand 开头 _set_axis_min(0) 解锁，
                # 动态高度变化（heightChanged → _schedule_expand）不会被卡死。
                on_expand_done = lambda: self._set_axis_min(natural_h)

            # 尺寸差异 < 2px 跳过动画，避免列表过滤/模式切换时无谓抖动
            if abs(natural_h - current_h) < 2:
                if on_expand_done is not None:
                    on_expand_done()
                return
            if skip_anim:
                self._set_axis_max(natural_h)
                if on_expand_done is not None:
                    on_expand_done()
                return
            self._animate_height(current_h, natural_h, on_finished=on_expand_done)
        else:
            # ── 折叠：snap 或动画到 0，结束后锁定轴向 max=0 ──
            self._set_axis_min(0)
            # 停靠模式：折叠前记忆当前占比（重开时恢复）
            if self._dock_splitter is not None:
                self._remember_dock_size()

            def _on_collapsed():
                self._set_axis_max(0)
                if self._dock_splitter is not None:
                    self._release_dock_space()

            # 折叠前轴向 max 可能是 _EXPAND_MAX 或动画中间值，确保放开以读取真实尺寸
            if self._axis_max() < self._EXPAND_MAX:
                self._set_axis_max(self._EXPAND_MAX)
                # ★ 放开约束后必须让布局同步生效再读尺寸：Qt 不会在 setMaximum
                # 后立即重排，直接读 height() 拿到的是放开前的旧值（布局未刷
                # 新时甚至更旧）→ 折叠起手先「撑满」一下再收，肉眼可见闪跳。
                lay = self.layout()
                if lay is not None:
                    lay.activate()
            current_h = self._axis_current()
            if current_h <= 0 or skip_anim:
                _on_collapsed()
                return
            self._animate_height(current_h, 0, on_finished=_on_collapsed)

    def _animate_height(self, start_h: int, end_h: int, on_finished=None):
        """用 QPropertyAnimation 动画轴向 max 属性（纵向 maximumHeight / 横向 maximumWidth）

        ★ 曲线/时长按方向分离：展开 OutCubic 200ms（快速露出内容）；
        收起 OutQuad 160ms。OutCubic 的尾段拖尾在收起方向特别明显——
        轴向尺寸按 (1-t)^3 衰减，最后 12.5% 的距离要磨掉一半的时间，
        观感为"收到一半顿一下才收完"（工作台面板实测反馈的同款成因，
        已在 _start_wb_anim 修过，dock 容器此前未跟进）。OutQuad 把尾段
        压到 25% 的距离磨一半时间，配合更短的 160ms，收尾明显更利落。

        性能优化：复用 _expand_animation 对象，避免每次展开/折叠都创建新动画实例。
        动画已停止时：直接重置 start/end 值并 restart。
        动画运行中：stop 后被 _do_expand 截获并取消，不会进入此方法。
        """
        anim = self._expand_animation
        collapsing = end_h < start_h
        # 减少动态效果 / 未挂载父级：跳过动画直落终值（保留状态反馈，去掉运动）
        if not Animations.motion_enabled() or self.parentWidget() is None:
            self._set_axis_max(int(end_h))
            if on_finished is not None:
                on_finished()
            return
        if anim is None:
            # ★ T29：第三参 parent=self——全仓其余 QPropertyAnimation 均带 parent。
            # 缺 parent 时动画对象归 Python GC 管辖，container 销毁不级联销毁它，
            # 动画 running 中若访问已析构 target → 0xC0000409 fastfail（无取证）。
            anim = QPropertyAnimation(self, self._axis_property(), self)
            self._expand_animation = anim
        # 每次都重设：复用同一对象时方向可能反转
        anim.setDuration(self._COLLAPSE_ANIM_MS if collapsing else self._EXPAND_ANIM_MS)
        anim.setEasingCurve(QEasingCurve(Animations.EASE_EXIT if collapsing else Animations.EASE_ENTER))

        # 断开上次的 on_finished 回调（避免重复连接）
        try:
            anim.finished.disconnect()
        except (TypeError, RuntimeError):
            pass

        # ★ 设值期间屏蔽信号：QVariantAnimation 在 setStartValue/setEndValue
        # 后会以新值补发一次 valueChanged，动画尚未 start 就先把轴向 max 推到
        # 终值（收起时表现为起手闪一下）。起止值就绪后再解除屏蔽。
        anim.blockSignals(True)
        anim.setStartValue(start_h)
        anim.setEndValue(end_h)
        anim.blockSignals(False)

        if on_finished is not None:

            def _on_done():
                try:
                    on_finished()
                finally:
                    try:
                        if self._expand_animation is not None:
                            self._expand_animation.finished.disconnect(_on_done)
                    except (TypeError, RuntimeError):
                        pass

            anim.finished.connect(_on_done)
        anim.start()

    def add_card(self, card_id: str, card_widget: QWidget, *, host_layout=None):
        """添加卡片到容器，并注册专属回调

        整窗卡可直接挂到专用布局，仍由本容器统一处理注册、互斥和可见性。

        停靠区（LEFT/RIGHT）分流：堆叠声明卡（widget 属性 stackInDock 或注册
        元数据）转交同侧 CardStackContainer 托管，本容器只承载非堆叠互斥卡。
        """
        # 堆叠卡分流：交由同侧兄弟容器（由 host 通过 set_stack_sibling 装配）
        if (
            self._horizontal
            and self._stack_sibling is not None
            and self._card_manager is not None
            # 插件先 add_card 后 register_card，此时管理器还查不到控件。
            and card_widget.property("stackInDock") is True
        ):
            self._stack_sibling.attach_card(card_id, card_widget)
            return
        self._cards[card_id] = card_widget
        # 快速关页时，CardManager 可能先释放补全卡，再销毁容器。
        # 已排队的高度刷新不能继续遍历已失效的 C++ 对象。
        card_widget.destroyed.connect(self._forget_deleted_cards)
        layout = self._layout if host_layout is None else host_layout
        layout.addWidget(card_widget)
        # 纵向停靠区（TOP/BOTTOM）：让卡片纵向填满槽位，使"可见卡片高度 = 槽位高度"。
        # 否则 Fixed/Preferred 的卡片在放大后的槽位里只占天然高度，视觉上仍是"细条"。
        # 横向停靠区保持卡片自带策略。
        if not self._horizontal:
            sp = card_widget.sizePolicy()
            card_widget.setProperty("_dockVerticalPolicy", int(sp.verticalPolicy()))
            card_widget.setSizePolicy(sp.horizontalPolicy(), QSizePolicy.Minimum)
        card_widget.setVisible(False)
        card_widget.installEventFilter(self)

        # 注册此卡片专属的回调（传入 window_id 用于多窗口隔离）
        if self._card_manager and self._window_id:
            self._card_manager.on_card_shown(self._window_id, card_id, self._on_card_shown)
            self._card_manager.on_card_hidden(self._window_id, card_id, self._on_card_hidden)

        # 连接卡片内部高度变化信号 → 容器重新展开（支持拖拽、自适应等动态高度）
        if hasattr(card_widget, "heightChanged"):
            card_widget.heightChanged.connect(self._on_card_height_changed)

    def _forget_deleted_cards(self):
        from PyQt5 import sip

        for key, card in list(self._cards.items()):
            if sip.isdeleted(card):
                del self._cards[key]

    def remove_card(self, card_id: str):
        """从容器移除卡片"""
        if card_id not in self._cards:
            if self._stack_sibling is not None:
                self._stack_sibling.detach_card(card_id)
            return

        widget = self._cards[card_id]
        # 补全卡切回或插件换位后会重新 add_card，旧容器不再监听同一控件。
        widget.destroyed.disconnect(self._forget_deleted_cards)
        if hasattr(widget, "heightChanged"):
            widget.heightChanged.disconnect(self._on_card_height_changed)
        widget.removeEventFilter(self)
        self._layout.removeWidget(widget)
        if not self._horizontal:
            policy = widget.property("_dockVerticalPolicy")
            if policy is not None:
                widget.setSizePolicy(widget.sizePolicy().horizontalPolicy(), QSizePolicy.Policy(policy))
                widget.setProperty("_dockVerticalPolicy", None)
        del self._cards[card_id]

        # 移除后重算：无可见卡片则折叠（解锁 min 锁），仍有可见卡片则按新内容展开。
        # 修复：A3 展开后锁 min=natural_h，若移除卡片只锁 max=0 而不触发折叠路径，
        # min 锁残留 → 容器仍占 natural_h 空间 → 对话区不恢复。
        self._schedule_expand()

    def eventFilter(self, obj, event):
        # 先判事件类型再访问属性：__new__ 构造 / 未走完 __init__ 的容器
        # （测试或析构中）可能尚无 _dock_splitter / _cards 属性，用 getattr 防御。
        dock_sp = getattr(self, "_dock_splitter", None)
        if obj is dock_sp and event.type() == QEvent.Resize:
            # 宿主 splitter 几何变化（窗口缩放 / 对话区变化）。容器自身尺寸可能未
            # 变（空间被对话区吸收）故其 resizeEvent 不触发；此处对齐驱动
            # _ensure_splitter_fits：溢出压缩 + 空间富余时恢复 dock 记忆尺寸。
            self._schedule_fit(event)
            return False
        if obj in getattr(self, "_cards", {}).values():
            if event.type() == QEvent.Hide:
                # 卡片被隐藏（无论经 CardManager 与否，如 todo 关闭按钮/空列表
                # 直接 setVisible(False)）→ 触发重算：无可见卡片则折叠并释放
                # A3 min 锁，避免容器仍占 natural_h 空间、对话区不恢复。
                # 不能仅依赖 _on_card_hidden 回调：调用方可能未连接卡片
                # closed 信号（todo），CardManager 状态不同步时该回调不触发。
                # 延迟到下一事件循环执行：hide 事件传播链中同步调用 _schedule_expand
                # 可能在对象销毁阶段重入崩溃；延迟后由事件循环串行处理，
                # 且 QTimer 随容器销毁自动失效，不会在析构后回调。
                if self._host_animates:
                    # 与 CardManager 的隐藏通知合并，直接隐藏控件时仍能独立收起。
                    self._schedule_expand(source="resize")
                else:
                    QTimer.singleShot(0, self._schedule_expand)
                return False
            if event.type() == QEvent.Resize:
                if self._host_animates:
                    return False  # 宿主已按终宽分配，子卡几何变化不是新的展开请求
                # 动画运行时，卡片 Resize 是动画自身级联副作用（容器撑大 → 卡片撑大），
                # 若触发 _schedule_expand → _do_expand 会取消进行中的动画并重启，
                # 形成"动画→Resize→打断→重启→Resize→..."的自激循环，导致高度抖动。
                # 跳过 Resize，让当前动画完成后再处理最终的尺寸。
                if self._expand_animation is not None and self._expand_animation.state() == QPropertyAnimation.Running:
                    return False
                self._schedule_expand(source="resize")
        return super().eventFilter(obj, event)


class TopCardContainer(CardContainer):
    def __init__(self):
        super().__init__(ContainerType.TOP)


class CompletionCardContainer(CardContainer):
    """输入补全卡片容器（L1）—— 紧贴输入框上方，只承托不画表面

    与 BottomCardContainer 的两点区别：

    1. **不画背景/边框**：命令卡与文件提及卡自带表面
       （``CommandCard._apply_self_style``），容器再画一圈就是"框套框"；
    2. **不写 ``bottomCard`` 属性**：该属性把卡片底部圆角改成直角以"与输入框
       融合"，对自带完整圆角的补全浮层不适用。

    为什么需要独立容器（而不是继续放 BOTTOM）：

    补全卡是"输入的延伸"（跟光标绑定，用户主动触发），BOTTOM 里住的是
    "系统状态"（子智能体/排队/撤销，系统被动触发）与"系统模态"。同容器时
    两者争抢同一段高度预算，实测排队卡会被压在命令卡参数行上（重叠 24px）。
    拆层后 L2 状态层永远在 L1 之上，补全浮层始终紧贴输入框。
    """

    def __init__(self):
        super().__init__(ContainerType.COMPLETION)
        # 与 BottomCardContainer 一致的左右留白：保证两层卡片的左右边缘对齐
        self._layout.setContentsMargins(8, 6, 8, 6)
        self._layout.setSpacing(6)
        self._home_view = None
        self._composer = None
        self._open = False
        self._progress = 0.0
        self._fade = None
        self._motion = None
        self._plugin_id = None

    def anchor_home(self, composer, viewer):
        """首页悬在输入区上方，退出首页后归还布局，让状态卡照常堆叠。"""
        if viewer is self._home_view:
            return
        from PyQt5.QtCore import QVariantAnimation

        layout = self.parentWidget().layout()
        if self._home_view is not None:
            self._motion.stop()
            self._step(0.0)
            self._open = False
            self._composer.removeEventFilter(self)
            self._home_view = None
            for card in self._cards.values():
                if hasattr(card, "set_completion_budget"):
                    card.set_completion_budget(None)
            self._layout.setContentsMargins(8, 6, 8, 6)
            layout.insertWidget(self._index, self)
            self.setMaximumHeight(0)
            self.show()
        if viewer is not None:
            self._index = layout.indexOf(self)
            layout.removeWidget(self)
            if self._expand_animation is not None:
                self._expand_animation.stop()
            self._layout.setContentsMargins(0, 0, 0, 0)
            self._composer = composer
            composer.installEventFilter(self)
            self._home_view = viewer
            for card in self._cards.values():
                if hasattr(card, "set_completion_budget"):
                    card.set_completion_budget(max(0, composer.y() - 24))
            if self._motion is None:
                self._motion = QVariantAnimation(self)
                self._motion.valueChanged.connect(self._step)
        self._do_expand()

    def _step(self, progress):
        from PyQt5 import sip
        from PyQt5.QtWidgets import QGraphicsOpacityEffect

        self._progress = progress
        viewer = self._home_view
        if viewer is not None and not sip.isdeleted(viewer):
            if progress > 0 and viewer.graphicsEffect() is None:
                self._fade = QGraphicsOpacityEffect(viewer)
                viewer.setGraphicsEffect(self._fade)
            if self._fade is not None and viewer.graphicsEffect() is self._fade:
                self._fade.setOpacity(max(0.0, 1.0 - 1.5 * progress))
                if progress == 0:
                    viewer.setGraphicsEffect(None)
                    self._fade = None
        if self._open:
            self.move(self.x(), self._composer.y() - self.height() - round(8 * progress))

    def _do_expand(self):
        if self._home_view is None:
            return super()._do_expand()
        from ...utils.motion import retarget

        card = next((w for w in self._cards.values() if not w.isHidden()), None)
        if card is not None:
            self._position(card)
        opened = card is not None and self.height() > 0
        self.setVisible(opened)
        if opened:
            self.raise_()
        if self._open != opened:
            self._open = opened
            target = float(opened)
            if not retarget(self._motion, self._progress, target, epsilon=0.005, duration=155):
                self._step(target)

    def _plugin_height(self, card):
        # 工作台和纯 Web 页面常常没有 sizeHint，换到输入框上方后也要留出可操作的高度。
        height = max(card.minimumHeight(), card.sizeHint().height())
        if height <= 0 and self._plugin_id:
            height = min(240, max(self._DOCK_MIN_V, self.parentWidget().height() // 3))
        return min(height, card.maximumHeight())

    def _axis_natural(self):
        height = super()._axis_natural()
        card = self._cards.get(self._plugin_id)
        if card is None or card.isHidden():
            return height
        margins = self._layout.contentsMargins()
        return max(height, self._plugin_height(card) + margins.top() + margins.bottom())

    def _position(self, card):
        composer = self._composer
        rect = composer.contentsRect().marginsRemoved(composer.layout().contentsMargins())
        budget = max(0, composer.y() - 24)
        if hasattr(card, "set_completion_budget"):
            card.set_completion_budget(budget)
        height = min(budget, self._plugin_height(card))
        self.setMaximumHeight(budget)
        self.setGeometry(
            composer.x() + rect.x(), composer.y() - height - round(8 * self._progress), rect.width(), height
        )

    def eventFilter(self, obj, event):
        if (
            event.type() == QEvent.KeyPress
            and event.key() == Qt.Key_Escape
            and self._plugin_id
            and obj is self.parentWidget().input_area
        ):
            self._close_plugin()
            return True
        if obj is getattr(self, "_composer", None) and event.type() in (QEvent.Move, QEvent.Resize):
            if self._open or any(not card.isHidden() for card in self._cards.values()):
                self._do_expand()
        return super().eventFilter(obj, event)

    def _on_card_shown(self, card_id):
        if card_id not in ("command", "file_mention"):
            self._plugin_id = card_id
            self.parentWidget().input_area.installEventFilter(self)
        super()._on_card_shown(card_id)

    def _on_card_hidden(self, card_id):
        if self._plugin_id == card_id:
            self._plugin_id = None
            self.parentWidget().input_area.removeEventFilter(self)
        super()._on_card_hidden(card_id)

    def keyPressEvent(self, event):
        # 插件编辑器、下拉框优先处理自己的 Esc，未消费时再收起整张卡片。
        if self._plugin_id and event.key() == Qt.Key_Escape:
            self._close_plugin()
            event.accept()
            return
        super().keyPressEvent(event)

    def _close_plugin(self):
        if self._plugin_id and self._card_manager:
            self._card_manager.hide_card(self._plugin_id, self._window_id)
            self.parentWidget().input_area.setFocus()

    def remove_card(self, card_id):
        if self._plugin_id == card_id:
            self._on_card_hidden(card_id)
        super().remove_card(card_id)

    def _apply_background_style(self):
        """透明承托：面板表面由卡片自绘（见类 docstring）

        同基类：QSS 背景在本类（无 WA_StyledBackground 的 QWidget）上从未
        生效，保留只会白付 repolish。见 CardContainer._apply_background_style。
        """
        self._set_style_sheet_cached("")

    def add_card(self, card_id: str, card_widget: QWidget):
        """添加入容器（不做 bottomCard 圆角修正：补全卡自带完整圆角）"""
        CardContainer.add_card(self, card_id, card_widget)
        if hasattr(card_widget, "set_completion_budget"):
            card_widget.set_completion_budget(max(0, self._composer.y() - 24) if self._home_view is not None else None)


class BottomCardContainer(CardContainer):
    """下方卡片容器 - 底部直角设计，与输入框视觉融合"""

    # L2 状态卡（message_queue / undo_delete / sub_agent_compact）可同时可见，
    # 需要可见的垂直间距把彼此分开，否则两张卡边框直接贴合。
    STACK_SPACING = 6

    def __init__(self):
        super().__init__(ContainerType.BOTTOM)
        # 基类给的是单侧 padding（左 0 / 右 8，"让卡片内容不贴右边缘"）。
        # 卡片改为自绘表面后，单侧 padding 会让卡片边框左右明显不对称
        # （左边框贴容器边、右边框悬空 8px），故改为左右对称 + 上下留白。
        self._layout.setContentsMargins(8, 6, 8, 6)
        self._layout.setSpacing(self.STACK_SPACING)

    def _apply_background_style(self):
        """底部容器：透明承托，不画面板背景与边框。

        L2 状态卡（子智能体/排队/撤销）与系统模态卡可堆叠共存，每张卡已由
        CardStyles.floating 自绘完整表面；容器再画一圈 CARD_BG+BORDER 就是双层
        边框嵌套（两层之间只隔 8px padding）。故容器只保留 padding 与卡间距，
        边界交给卡片自己表达。

        同基类：QSS 背景在本类（无 WA_StyledBackground 的 QWidget）上从未
        生效，保留只会白付 repolish。见 CardContainer._apply_background_style。
        """
        self._set_style_sheet_cached("")

    def add_card(self, card_id: str, card_widget: QWidget):
        """添加卡片并修正底部圆角，使其与下方输入框视觉融合"""
        # 修正卡片底部圆角为直角
        card_widget.setProperty("bottomCard", True)
        card_widget.style().unpolish(card_widget)
        card_widget.style().polish(card_widget)
        super().add_card(card_id, card_widget)
