# -*- coding: utf-8 -*-
"""
SystemCardFrame — QFrame 基类 + 标准头部布局 + 固定边框

用于所有系统设置卡片（settings/history/memory/model_config/provider_edit/hook_edit 等）
- 固定边框（无动画）
- 标准头部（图标 + 标题 + 标签/统计 + 关闭按钮）
- ScrollArea 内容区
"""

from PyQt5.QtCore import Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QFont
from PyQt5.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import PrimaryToolButton, ScrollArea, StrongBodyLabel, TransparentToolButton
from app.utils.app_icon import AppIcon

from app.utils.design_tokens import (
    CardStyles,
    Colors,
    TabStyles,
    font_size_css,
    get_unified_scrollbar_style,
    make_scroll_content_opaque,
    set_style_sheet_if_changed,
    scale_icon_size,
)
from app.utils.scroll_tuning import install_fast_wheel
from app.utils.utils import get_font_family_css, get_icon, get_unified_font


class SystemCardFrame(QFrame):
    """系统卡片基类 — 固定边框样式，无动画"""

    closed = pyqtSignal()
    tabChanged = pyqtSignal(str)

    # 高度模式：'proportional' = 随窗口缩放（默认），'content' = 按内容自适应
    _height_mode: str = "proportional"

    # proportional 期望高度的固定 UI 预留（标题栏 + 输入框 + 边距）。
    # 0.85 比例隐含“其余 15% 足够容纳窗口外固定 UI”，窗口矮时 15% 远不够，
    # 期望高度会顶破可用空间 → 卡片底部（含滚动条）被窗口裁掉。
    _PROPORTIONAL_RESERVED = 200
    # 窗口再矮也保底的卡片可见高度（头部 + 一两行内容，内容区滚动查看）
    _MIN_CARD_VISIBLE_H = 120

    # 头部 SVG 图标基准尺寸（随系统字体大小经 scale_icon_size 缩放）
    _ICON_SVG_BASE_SIZE = 20

    def __init__(self, parent=None):
        super().__init__(parent)
        # 构造期间即隐藏：系统卡片内容重（子卡片多），若构造时父窗口已可见
        # （如懒加载场景），可见但未布局定位的卡片会瞬间绘制在 (0,0) 造成残影。
        # 所有系统卡片均经 CardManager 切换显隐，默认隐藏不影响正常使用。
        self.setVisible(False)
        self._height_mode = SystemCardFrame._height_mode
        # 窗口 resize 后重算父容器高度的防抖定时器（懒创建，见 eventFilter）
        self._container_sync_timer: QTimer = None
        self._build_base_ui()

    def set_height_mode(self, mode: str):
        """设置高度模式

        'proportional': sizeHint 返回窗口高度的 85%（默认，适合有 ScrollArea 的卡片）
        'content':      sizeHint 返回内容自然高度（适合编辑器/配置表单等需完整展示的卡片）
        """
        if mode not in ("proportional", "content"):
            return
        self._height_mode = mode
        self.updateGeometry()

    # ── UI 构建 ──────────────────────────────────────────

    # ── UI 构建 ──────────────────────────────────────────

    def _build_base_ui(self):
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        # 自定义 QWidget 子类不设 WA_StyledBackground 时，_apply_base_style 写的
        # 背景/边框/圆角一行都不会绘制（见 CardStyles.floating 说明）。
        self.setAttribute(Qt.WA_StyledBackground, True)
        Colors.refresh()
        self._apply_base_style()

        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(6, 5, 6, 5)
        main_layout.setSpacing(4)

        # ── 头部 ──
        self._header_layout = QHBoxLayout()
        self._header_layout.setSpacing(4)

        self.icon_label = QLabel(self)
        self.icon_label.setFont(get_unified_font(11))
        # 当前 SVG 图标名（set_icon_svg 时记录，refresh_style 重刷 pixmap；None = 文字 emoji 模式）
        self._svg_icon_name: str | None = None

        self.title_label = StrongBodyLabel(self)
        self.title_label.setFont(get_unified_font(11, True))
        self.title_label.setStyleSheet(f"color: {Colors.TEXT_ACCENT};")

        self._header_layout.addWidget(self.icon_label)

        # ── 面包屑导航（默认隐藏；有面包屑时 title_label 互斥隐藏）──
        # 用途：卡内多级视图的方位指示 + 祖先级回退入口（服务商卡等）。
        # 容器独立成 widget 是必要的：QHBoxLayout 无法整体显隐。
        self._breadcrumb_widget = QWidget(self)
        self._breadcrumb_widget.setStyleSheet("background: transparent;")
        self._breadcrumb_layout = QHBoxLayout(self._breadcrumb_widget)
        self._breadcrumb_layout.setContentsMargins(0, 0, 0, 0)
        self._breadcrumb_layout.setSpacing(4)
        self._breadcrumb_widget.setVisible(False)
        # 已设置的层级项（refresh_style 时按此重建，保证颜色随主题）
        self._breadcrumb_items: list = []
        self._header_layout.addWidget(self._breadcrumb_widget)

        self._header_layout.addWidget(self.title_label)

        # 数量统计
        self._count_label = QLabel("", self)
        self._count_label.setFont(get_unified_font(10))
        self._count_label.setStyleSheet(f"color: {Colors.TEXT_SECONDARY}; padding-left: 2px;")
        self._count_label.setVisible(False)
        self._header_layout.addWidget(self._count_label)

        # 标题栏标签（如吸顶服务商名称，默认隐藏）
        self._header_sticky_label = QLabel("", self)
        self._header_sticky_label.setObjectName("headerStickyLabel")
        self._header_sticky_label.setVisible(False)
        self._header_layout.addWidget(self._header_sticky_label)

        # 模式切换按钮容器（如 JSON/表单）
        self._mode_buttons_container = QHBoxLayout()
        self._mode_buttons_container.setSpacing(4)
        self._header_layout.addLayout(self._mode_buttons_container)

        # 标签按钮容器
        self._tab_buttons_container = QHBoxLayout()
        self._tab_buttons_container.setSpacing(1)
        self._header_layout.addStretch()
        self._header_layout.addLayout(self._tab_buttons_container)

        # 搜索框容器（默认隐藏）
        self._search_container = QHBoxLayout()
        self._search_container.setSpacing(0)
        self._header_layout.addLayout(self._search_container)

        # 额外按钮容器
        self._extra_buttons_container = QHBoxLayout()
        self._extra_buttons_container.setSpacing(4)
        self._header_layout.addLayout(self._extra_buttons_container)

        # 关闭按钮
        self.close_btn = TransparentToolButton(AppIcon.CLOSE)
        self.close_btn.setFixedSize(24, 24)
        self.close_btn.mousePressEvent = lambda e: self._on_close()
        self._header_layout.addWidget(self.close_btn)

        main_layout.addLayout(self._header_layout)
        from app.widgets.title_drag import install_title_drag

        install_title_drag(
            self,
            excluded=(self.close_btn, self.scroll_area) if hasattr(self, 'scroll_area') else (self.close_btn,),
        )

        # ── 内容区 ──
        self.scroll_area = ScrollArea(self)
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setStyleSheet(self._scroll_style())
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        # 关掉 qfw 滚轮平滑动画（论据见 scroll_tuning 模块头）：接管器保留 qfw 的
        # 两级放大（1.5 倍基础 + 500ms 窗口内最多 +100%），但改成一次 setValue，
        # 不再 400ms/60fps 逐帧重绘。实测滚轮期 paint 1791→488、面积 156.8x→36.0x。
        install_fast_wheel(self.scroll_area)

        self.content_widget = QWidget()
        self.content_widget.setStyleSheet("background: transparent;")
        self._content_layout = QVBoxLayout(self.content_widget)
        self._content_layout.setContentsMargins(4, 2, 4, 2)
        self._content_layout.setSpacing(4)

        self.scroll_area.setWidget(self.content_widget)
        # 内容层刷不透明实底：启用 Qt 滚动位块传输（blit），否则每滚动一步
        # 全视口重绘（实测 200 行：30 次 paint/步 → 4 次）。
        # 底色取「卡片表面 CARD_BG alpha=230 叠在浮层承托底上」的预合成值，
        # 视觉与透明时完全一致。必须在 setWidget 之后设置。
        self._apply_content_surface()
        main_layout.addWidget(self.scroll_area, 1)

    @property
    def content_layout(self):
        return self._content_layout

    # ── 卡片表面自绘常量（与 CardStyles.floating 逐项等价）──
    _SURFACE_ALPHA = 230
    _SURFACE_RADIUS = CardStyles.FLOATING_RADIUS

    def paintEvent(self, event):  # noqa: N802 (Qt 命名)
        """自绘卡片表面：CARD_BG alpha=230 + BORDER 1px + 10px 圆角

        [PERF] 原实现把表面挂在 QSS 上（CardStyles.floating），主题一变串就变
        → setStyleSheet 触发**整卡** repolish。离线基准（tests/_bench_settings_
        popup_refresh.py，1216 控件）：切主题后单这一句 211.8ms，占该卡刷新
        全程的 92%（整体 230ms）。改 paintEvent 自绘后主题切换只 update()，
        与顶层容器 _ThemedPanel 同一手法。
        观感等价：底色/BORDER 1px/圆角值与原 QSS 逐项相同。
        """
        from PyQt5.QtCore import QRectF
        from PyQt5.QtGui import QPainter, QPen

        from app.utils.design_tokens import _rgba_to_qcolor

        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        # 内缩 0.5px：1px 描边落在像素中心，避免抗锯齿把边框糊成 2px 虚边
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        painter.setBrush(_rgba_to_qcolor(Colors.CARD_BG.format(alpha=self._SURFACE_ALPHA)))
        painter.setPen(QPen(_rgba_to_qcolor(Colors.BORDER), 1))
        painter.drawRoundedRect(rect, self._SURFACE_RADIUS, self._SURFACE_RADIUS)

    # ── 样式 ──────────────────────────────────────────

    def _apply_base_style(self):
        # 表面已由 paintEvent 自绘（见 paintEvent 的 [PERF] 注释），
        # 此处不再设 QSS —— 只标脏重绘，切主题零 repolish。
        self.update()

    def _apply_content_surface(self):
        """内容层不透明实底（滚动 blit 前置条件）

        卡片本体表面是 CARD_BG alpha=230（见 _apply_base_style），下层由
        覆盖层容器承托；这里把两者预合成成等价实色，避免改实底后观感变化。

        [PERF] palette 同色短路：setPalette 即使颜色完全不变也会向整棵子树
        投递 PaletteChange（设置弹窗 1087 控件逐个重新 polish，实测该段占
        LLMSettingsCard.refresh_style 的绝大部分）。颜色没变就一个字节都不动。
        """
        from app.utils.design_tokens import opaque_surface_color

        try:
            color = opaque_surface_color(
                fg=Colors.CARD_BG.format(alpha=255), alpha=230, backdrop=Colors.CONTENT_BG
            )
            cw = self.content_widget
            if cw.autoFillBackground() and cw.palette().color(cw.backgroundRole()) == color:
                return
        except RuntimeError:
            return  # widget 已销毁
        # fg 只取 CARD_BG 的 rgb 分量（工具内部忽略串自带 alpha，以 alpha 参数为准）
        make_scroll_content_opaque(
            self.content_widget,
            fg=Colors.CARD_BG.format(alpha=255),
            alpha=230,
            backdrop=Colors.CONTENT_BG,
        )

    def refresh_style(self):
        """刷新主题底色和边框 — 子控件样式各自独立更新，不依赖 Qt 级联

        设计理由（2026-07-29）：
        - 滚动区/搜索框/粘性标签的样式各自独立设置，不存在「清理→级联」中间态
        - 避免 QScrollArea 在样式表清空到父级重设之间的窗口期以默认 QFrame 样式绘制
        - setStyleSheet 本身已触发样式重评，不需要 unpolish/polish 暴力刷新
        """
        Colors.refresh()

        from app.utils.theme_refresh import ThemeRefreshCoordinator as _TRC

        # ── 卡片本体（背景 + 边框） ──
        _TRC.timer_start("scf_base")
        self._apply_base_style()
        self._apply_content_surface()
        _TRC.timer_end("scf_base")

        # ── 字体/图标 ──（[PERF] setFont 同字体短路：字体不变时 setFont 仍会
        # 走 fontChange + 布局失效重算，每张卡 3\u00d7 全量遍历时成本可观）
        _TRC.timer_start("scf_fonts")
        set_style_sheet_if_changed(self.title_label, f"color: {Colors.TEXT_ACCENT};")
        set_style_sheet_if_changed(self._count_label, f"color: {Colors.TEXT_SECONDARY}; padding-left: 2px;")
        _title_font = get_unified_font(12, True)
        if self.title_label.font() != _title_font:
            self.title_label.setFont(_title_font)
        if self.icon_label is not None:
            _icon_font = get_unified_font(12)
            if self.icon_label.font() != _icon_font:
                self.icon_label.setFont(_icon_font)
            if self._svg_icon_name:
                s = scale_icon_size(self._ICON_SVG_BASE_SIZE)
                self.icon_label.setPixmap(get_icon(self._svg_icon_name).pixmap(s, s))
        icon_widget = getattr(self, "_icon_widget", None)
        if icon_widget is not None:
            base_size = getattr(self, "_icon_base_size", 20)
            s = scale_icon_size(base_size)
            icon_widget.setFixedSize(s, s)
        _count_font = get_unified_font(10)
        if self._count_label.font() != _count_font:
            self._count_label.setFont(_count_font)
        _TRC.timer_end("scf_fonts")

        # ── Tab 按钮样式 ──
        _TRC.timer_start("scf_tabs")
        if hasattr(self, "_tab_buttons"):
            self._update_tab_styles()
        _TRC.timer_end("scf_tabs")

        # ── 搜索框（直接刷新自身样式） ──
        if hasattr(self, "_search_input") and self._search_input is not None:
            si = self._search_input
            set_style_sheet_if_changed(
                si,
                f"""
                QLineEdit {{
                    background: {Colors.HOVER_BG};
                    border: 1px solid {Colors.BORDER};
                    border-radius: 4px;
                    color: {Colors.TEXT_PRIMARY};
                    padding: 2px 8px;
                    {font_size_css(11)}
                    {get_font_family_css()}
                }}
                QLineEdit:focus {{
                    border: 1px solid {Colors.TEXT_ACCENT};
                }}
                QLineEdit::placeholder {{
                    color: {Colors.INPUT_PLACEHOLDER};
                }}
            """,
            )

        # ── 头部粘性标签（直接刷新自身样式） ──
        if hasattr(self, "_header_sticky_label"):
            set_style_sheet_if_changed(
                self._header_sticky_label,
                f"""
                color: {Colors.ACCENT_WARM};
                {font_size_css(11)}
                padding: 0 2px 0 6px;
                font-weight: bold;
            """,
            )

        # ── 面包屑（颜色 token 随主题重建） ──
        _TRC.timer_start("scf_breadcrumb")
        if hasattr(self, "_breadcrumb_items") and self._breadcrumb_items:
            self._apply_breadcrumb_styles()
        _TRC.timer_end("scf_breadcrumb")

        # ── 内容区子控件递归刷新（SettingCard 等子卡片） ──
        _TRC.timer_start("scf_children")
        self._refresh_content_children()
        _TRC.timer_end("scf_children")

        # ── 滚动区 QSS（滚动条颜色随主题） ──
        # [PERF] 只在滚动条**控件自身**上设 QSS：对 QScrollArea setStyleSheet 会
        # repolish 整个滚动区子树（设置页单页 1400+ 控件，实测主题切换 1.6s 级）。
        # 主题变化影响的只有滚动条颜色；QScrollArea / 内容通明那几条规则是静态的，
        # 构造期已设过，无需重刷。
        _TRC.timer_start("scf_scrollbar")
        if hasattr(self, "scroll_area") and getattr(self, "scroll_area", None) is not None:
            self._apply_scrollbar_style()
        _TRC.timer_end("scf_scrollbar")

    def _apply_scrollbar_style(self) -> None:
        """只给两个滚动条控件设 QSS（同串短路，repolish 范围缩到滑条自身）"""
        try:
            style = get_unified_scrollbar_style(8)
        except Exception:
            return
        for sb in (self.scroll_area.verticalScrollBar(), self.scroll_area.horizontalScrollBar()):
            if sb is not None:
                set_style_sheet_if_changed(sb, style)

    def _refresh_content_children(self):
        """递归刷新内容区子控件的主题样式"""
        for i in range(self._content_layout.count()):
            item = self._content_layout.itemAt(i)
            if item and item.widget():
                w = item.widget()
                if hasattr(w, "refresh_style"):
                    try:
                        w.refresh_style()
                    except Exception:
                        pass

    @staticmethod
    def _scroll_style() -> str:
        return (
            """
            QScrollArea {
                border: none;
                background: transparent;
            }
            QScrollArea > QWidget > QWidget {
                background: transparent;
            }
            """
            + get_unified_scrollbar_style(8)
            + """
        """
        )

    # ── 公开控制 ───────────────────────────────────────

    def set_icon(self, icon: str):
        self._svg_icon_name = None
        if self.icon_label is not None:
            # 撤销 set_icon_svg 留下的固定尺寸，恢复文字自适应布局
            self.icon_label.setMinimumSize(0, 0)
            self.icon_label.setMaximumSize(16777215, 16777215)  # QWIDGETSIZE_MAX
            self.icon_label.setText(icon)

    def set_icon_svg(self, name: str):
        """头部图标改用主题感知 SVG（qrc 资源，dark/light 自动适配）

        与 set_icon_widget 一致：基准 20px，随系统字体大小经 scale_icon_size 缩放。
        主题切换后由 refresh_style 重刷 pixmap（_ThemeIconEngine 按当前主题取图）。
        """
        if self.icon_label is None:
            return
        self._svg_icon_name = name
        s = scale_icon_size(self._ICON_SVG_BASE_SIZE)
        self.icon_label.setPixmap(get_icon(name).pixmap(s, s))
        self.icon_label.setFixedSize(s, s)

    def set_icon_widget(self, widget):
        """用自定义 widget 替换头部文字图标（如 ProviderIconWidget）

        图标大小随系统字体大小自适应。默认基准 20px，按 FONT_SIZE_OPTIONS.delta 缩放。
        子类如需使用其他基准尺寸，可在 set_icon_widget 之后手动 setFixedSize。
        """
        old = getattr(self, "_icon_widget", None)
        if old is not None:
            self._header_layout.replaceWidget(old, widget)
            old.deleteLater()
        else:
            idx = self._header_layout.indexOf(self.icon_label)
            if idx >= 0:
                self._header_layout.replaceWidget(self.icon_label, widget)
                self.icon_label.deleteLater()
                self.icon_label = None
        self._icon_widget = widget
        self._icon_base_size = 20
        s = scale_icon_size(self._icon_base_size)
        widget.setFixedSize(s, s)

    def set_title_text(self, text: str):
        self.title_label.setText(text)

    def set_count(self, count: int, limit: int = None):
        if limit and limit > 0:
            self._count_label.setText(f"({count}/{limit})")
        elif count > 0:
            self._count_label.setText(f"({count})")
        else:
            self._count_label.setText("")
        # bool(...) 必须显式：limit 为 None 时 (limit and limit > 0) 求值为 None，
        # `count > 0 or None` 在 count=0 时得到 None → setVisible(None) 抛
        # TypeError（工具与思考卡清空计数时踩中）。
        self._count_label.setVisible(bool(count > 0 or (limit and limit > 0)))

    def set_search_handler(self, placeholder: str, callback):
        """设置头部搜索框（在标签按钮右侧、额外按钮左侧）
        placeholder: 占位文本
        callback(text): 文本变化回调
        """
        self._search_input = QLineEdit(self)
        self._search_input.setPlaceholderText(placeholder)
        self._search_input.setMaximumWidth(200)
        self._search_input.setMinimumWidth(100)
        self._search_input.setFixedHeight(24)
        Colors.refresh()
        self._search_input.setStyleSheet(f"""
            QLineEdit {{
                background: {Colors.HOVER_BG};
                border: 1px solid {Colors.BORDER};
                border-radius: 4px;
                color: {Colors.TEXT_PRIMARY};
                padding: 2px 8px;
                {font_size_css(11)}
                {get_font_family_css()}
            }}
            QLineEdit:focus {{
                border: 1px solid {Colors.TEXT_ACCENT};
            }}
            QLineEdit::placeholder {{
                color: {Colors.INPUT_PLACEHOLDER};
            }}
        """)
        self._search_input.textChanged.connect(callback)
        self._search_container.addWidget(self._search_input)

    def set_breadcrumb(self, items) -> None:
        """设置头部面包屑导航（卡内多级视图的方位指示 + 祖先级回退入口）

        Args:
            items: [{"text": "服务商", "handler": callback},  # 有 handler 则可点
                    {"text": "添加 OpenCode Go"}]             # 无 handler = 当前项，不可点
                   传 None / [] → 清空并隐藏，恢复 title_label。
                   单项（如 [{"text": "服务商"}]）也显示——纯方位指示，无可点层级。

        样式全部走 Colors token，refresh_style 时重刷（主题切换跟随）。
        """
        # 清掉旧项
        while self._breadcrumb_layout.count():
            item = self._breadcrumb_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        # 分隔符用 ›，与项交替插入
        self._breadcrumb_items = list(items or [])
        if not self._breadcrumb_items:
            self._breadcrumb_widget.setVisible(False)
            self.title_label.setVisible(True)
            return

        for idx, spec in enumerate(self._breadcrumb_items):
            if idx:
                sep = QLabel("›", self._breadcrumb_widget)
                sep.setStyleSheet(f"color: {Colors.TEXT_MUTED}; {font_size_css(12)}; background: transparent;")
                self._breadcrumb_layout.addWidget(sep)
            label = StrongBodyLabel(str(spec.get("text", "")), self._breadcrumb_widget)
            handler = spec.get("handler")
            if callable(handler):
                label.setCursor(Qt.PointingHandCursor)
                label.mousePressEvent = lambda e, h=handler: h()
            self._breadcrumb_layout.addWidget(label)
        self._apply_breadcrumb_styles()
        self._breadcrumb_widget.setVisible(True)
        self.title_label.setVisible(False)

    def _apply_breadcrumb_styles(self) -> None:
        """面包屑配色（祖先项=强调色可点，当前项=正文色不可点；分隔符=弱化色）"""
        Colors.refresh()
        # 字号基准 = title_label 本尊：先把 title 规格化到当前档（refresh_style
        # 同款 12pt，消除「title 构造早期取档 / 面包屑打开时取档」的 delta 漂移
        # 差，用户实测面包屑比 title 大一点），再克隆同一 QFont 给每个项——
        # 无论档位何时变化，面包屑与 title 逐像素恒等。QSS 串禁写 font-size
        # （QSS 优先级高于 setFont，写了就覆盖）。
        self.title_label.setFont(get_unified_font(12, True))
        title_font = self.title_label.font()
        for idx, spec in enumerate(self._breadcrumb_items):
            # layout 中每项占 2 个槽位（除首项）：[item, sep, item, sep, ...]
            pos = 0 if idx == 0 else idx * 2
            item = self._breadcrumb_layout.itemAt(pos)
            label = item.widget() if item is not None else None
            if label is None:
                continue
            clickable = callable(spec.get("handler"))
            color = Colors.TEXT_ACCENT if clickable else Colors.TEXT_PRIMARY
            label.setFont(QFont(title_font))
            set_style_sheet_if_changed(label, f"color: {color}; background: transparent; border: none;")
        # 分隔符槽位：1, 3, 5, ...
        for i in range(1, self._breadcrumb_layout.count(), 2):
            item = self._breadcrumb_layout.itemAt(i)
            w = item.widget() if item is not None else None
            if w is not None:
                set_style_sheet_if_changed(
                    w,
                    f"color: {Colors.TEXT_MUTED}; {font_size_css(12)}; "
                    f"{get_font_family_css()}; background: transparent; border: none;",
                )

    def set_header_sticky(self, text: str):
        """在标题栏显示标签（如吸顶服务商名称），置于标题和搜索框之间

        样式由父级 SystemCardFrame 的 stylesheet 统一管理（通过 #headerStickyLabel 选择器），
        此处只设置文本和可见性，不单独 setStyleSheet。
        """
        if text:
            self._header_sticky_label.setText(f"❮{text}❯")
            self._header_sticky_label.setVisible(True)
        else:
            self._header_sticky_label.setVisible(False)
            self._header_sticky_label.setText("")

    def _on_tab_clicked(self, tab_id: str):
        if self._current_tab != tab_id:
            self._set_current_tab(tab_id)

    def set_current_tab(self, tab_id: str):
        """程序化切换当前标签（同时更新头部按钮状态并触发信号）"""
        if tab_id in self._tab_buttons and self._current_tab != tab_id:
            self._set_current_tab(tab_id)

    def _set_current_tab(self, tab_id: str):
        self._current_tab = tab_id
        self._update_tab_styles()
        self.tabChanged.emit(tab_id)

    def _update_tab_styles(self):
        for tab_id, btn in self._tab_buttons.items():
            set_style_sheet_if_changed(btn, TabStyles.active() if tab_id == self._current_tab else TabStyles.inactive())
            _f = get_unified_font(12)
            if btn.font() != _f:
                btn.setFont(_f)

    def set_extra_button_handler(self, handler, icon=None, tooltip=""):
        """设置标题栏额外按钮（通用方法）

        Args:
            handler: 按钮点击回调
            icon: 图标（AppIcon 或 QIcon，默认"导入"图标）
            tooltip: 悬浮提示文字
        """
        while self._extra_buttons_container.count():
            item = self._extra_buttons_container.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        if icon is None:
            icon = get_icon("导入")
        btn = TransparentToolButton(icon, self)
        btn.setFixedSize(26, 26)
        btn.setToolTip(tooltip or "导入会话")
        btn.clicked.connect(handler)
        self._extra_buttons_container.addWidget(btn)

    def add_header_button(self, icon, tooltip: str, callback) -> TransparentToolButton:
        """向标题栏右侧添加自定义操作按钮

        Args:
            icon: AppIcon 或 QIcon 图标
            tooltip: 按钮悬浮提示
            callback: 点击回调函数

        Returns:
            TransparentToolButton: 创建的按钮对象
        """
        btn = TransparentToolButton(icon, self)
        btn.setFixedSize(28, 28)
        btn.setToolTip(tooltip)
        btn.clicked.connect(callback)
        self._extra_buttons_container.addWidget(btn)
        return btn

    def set_mode_buttons(self, buttons: list):
        """
        设置头部模式切换按钮列表。
        buttons: [{"label": "显示文本", "active": bool, "handler": callable}, ...]
        """
        while self._mode_buttons_container.count():
            item = self._mode_buttons_container.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        for i, btn_data in enumerate(buttons):
            btn = QLabel(btn_data["label"], self)
            btn.setCursor(Qt.PointingHandCursor)
            active = btn_data.get("active", False)
            btn.setStyleSheet(TabStyles.active() if active else TabStyles.inactive())
            btn.mousePressEvent = lambda e, h=btn_data["handler"]: h()
            self._mode_buttons_container.addWidget(btn)

    def clear_save_button(self):
        """清空头部额外按钮区（卡内多视图切换用：非编辑视图无保存钮）"""
        while self._extra_buttons_container.count():
            item = self._extra_buttons_container.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

    def set_save_button_handler(self, handler):
        self.clear_save_button()

        btn = PrimaryToolButton(AppIcon.SAVE, self)
        btn.setFixedSize(30, 30)
        btn.clicked.connect(handler)
        self._extra_buttons_container.addWidget(btn)

    # ── 生命周期 ──────────────────────────────────────

    def _on_close(self):
        self.setVisible(False)
        self.closed.emit()

    def show(self):
        self.setVisible(True)
        self.raise_()

    def hide(self):
        self.setVisible(False)

    def sizeHint(self):
        """根据高度模式返回卡片期望高度

        'proportional': 窗口高度的 85%（默认）
        'content':      内容自然高度（直接计算 header + 内容区实际高度，
                        绕过 QScrollArea.sizeHint() 传播问题）。
                        内容超高时限制为窗口可视高度的 80%，溢出部分
                        交由 scroll_area 内部滚动（避免卡片撑出可视区）。

        CardContainer._do_expand() 读取此值进行展开动画。

        性能说明：不在 sizeHint() 中调用 layout().invalidate() + activate()，
        sizeHint 应基于当前有效布局缓存快速返回。布局失效由显式 updateGeometry()
        或 Qt 系统在 resize/layout pass 中统一处理。
        """
        from PyQt5.QtCore import QSize

        base = super().sizeHint()
        w = max(base.width(), 200)
        # content 模式：直接计算 header + 内容区实际高度
        if self._height_mode == "content":
            # header 高度 + 边距 + spacing
            h = self._header_layout.sizeHint().height()
            h += self.layout().contentsMargins().top() + self.layout().contentsMargins().bottom()
            h += self.layout().spacing()
            # scroll_area 内部内容实际高度
            if self.scroll_area and self.scroll_area.widget():
                cw = self.scroll_area.widget()
                if cw.layout():
                    content_h = cw.layout().sizeHint().height()
                    h += content_h + self.scroll_area.frameWidth() * 2
            # 高度上限：内容超高（如大量历史问题）时限制卡片高度，
            # 溢出部分由内部 scroll_area 滚动查看，卡片不会超出可视区域。
            win = self.window()
            if win and win.height() > 0:
                cap = max(self.minimumHeight(), int(win.height() * 0.80))
                h = min(h, cap)
            return QSize(w, max(h, self.minimumHeight()))
        # proportional 模式：按窗口比例缩放，但不超过「窗口高 - 固定 UI 预留」。
        # 窗口矮时 0.85 比例的期望高度会超过窗口实际可分配空间（标题栏 + 输入框
        # 固定占用 ~200px），硬下限也随之让位，保底 _MIN_CARD_VISIBLE_H；
        # 否则卡片底部（含滚动条）会被窗口边缘裁掉，内容无法触达。
        win = self.window()
        if win and win.height() > 0:
            target_h = max(self.minimumHeight(), int(win.height() * 0.85))
            ceiling = max(self._MIN_CARD_VISIBLE_H, win.height() - self._PROPORTIONAL_RESERVED)
            return QSize(w, min(target_h, ceiling))
        return base

    def showEvent(self, event):
        """显示时安装窗口 resize 事件过滤器，窗口缩放时通知容器重新展开"""
        super().showEvent(event)
        win = self.window()
        if win:
            win.installEventFilter(self)
            self.updateGeometry()

    def eventFilter(self, obj, event):
        """监听窗口 resize，触发 updateGeometry → CardContainer 重算高度"""
        from PyQt5.QtCore import QEvent

        if obj is self.window() and event.type() == QEvent.Resize:
            self.updateGeometry()
            self._schedule_container_sync()
        return super().eventFilter(obj, event)

    def _schedule_container_sync(self):
        """窗口高度变化后，防抖通知父容器按新 sizeHint 重新展开

        CardContainer._do_expand 展开完成后会锁 min=max=自然高度（setFixedHeight），
        之后窗口 resize 时布局无法压缩/拉伸容器，卡片高度冻结在旧值：
        窗口变小 → 卡片底部溢出窗口被裁（内容遮挡）。
        这里用自有定时器防抖（而非直接调容器 _schedule_expand）：Tab 窗口
        缩放走模态循环（any_window_dragging=True），容器会吞掉拖拽期间的
        调度且松手后无新事件补偿；自有定时器不依赖容器内部状态，松手后
        必然补发一次。
        """
        if self._container_sync_timer is None:
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.setInterval(200)
            timer.timeout.connect(self._sync_container_height)
            self._container_sync_timer = timer
        self._container_sync_timer.start()

    def _sync_container_height(self):
        """防抖到期：让父级 CardContainer 按新窗口尺寸重算展开高度"""
        parent = self.parentWidget()
        if parent is not None and hasattr(parent, "_schedule_expand"):
            parent._schedule_expand("resize")

    def set_opacity(self, opacity: float):
        pass
