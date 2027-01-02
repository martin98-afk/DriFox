# -*- coding: utf-8 -*-
"""bottom_toolbar 模块 — 工具栏条/模型按钮/capsule/光晕

源 main_widget.setup_ui 3417-3450 段（独立工具栏条 + 输入区光晕 + 尾调用）。
所有产物 setattr(host, <原属性名>, <widget>)，宿主其余代码靠属性访问。

属性契约（host.setattr）：
- _bottom_toolbar_strip _model_btn_container current_model_btn
- effort_btn _toolbar_capsule
- memory_btn history_btn new_session_btn _input_glow_underlay
- _model_btn_icon _model_btn_text _model_sep_name _model_sep_usage
- _settings_effort_label _bottom_toolbar_shadow
- _input_card_primary_shadow _input_card_ambient_shadow
- _current_provider_name _current_model_name _user_manually_selected_model
- _input_card_focused _input_area_collapsed _plugin_input_buttons
"""

from PyQt5.QtCore import QTimer

from ...contracts.ui_module import UIModule


class BottomToolbarModule(UIModule):
    """工具栏模块——独立 strip + 模型胶囊 + 右侧功能按钮 + 输入区光晕。

    尾段（underlay 抬升 / 事件过滤 / 绝对定位 / tooltip）均为宿主方法或
    容器操作，统一在 build 尾调用；宿主方法缺失时静默跳过（测试 stub 场景）。
    """

    module_id = "bottom_toolbar"

    def compose_toolbar(self, host, row) -> None:
        """排列已有控件。可在这里增减本行专属的小控件，热更新保留模型选择和插件按钮。"""
        row.addWidget(host._model_btn_container)
        row.addStretch(1)
        row.addWidget(host._toolbar_capsule)

    @staticmethod
    def _choose_attachments(host) -> None:
        from PyQt5.QtCore import QDir, QMimeData, QUrl
        from PyQt5.QtWidgets import QFileDialog

        draft = host._input_draft_key()
        paths, _ = QFileDialog.getOpenFileNames(host, "添加附件")
        if host._input_draft_key() != draft:
            return
        edit = host.input_area
        existing = {QDir.toNativeSeparators(path) for path in host._attachments}
        selected = dict.fromkeys(QDir.toNativeSeparators(path) for path in paths)
        urls = [QUrl.fromLocalFile(path) for path in selected if path not in existing]
        if urls:
            # 与粘贴共用整批撤销和重做。保留选中的正文，在选区末尾插入引用。
            cursor = edit.textCursor()
            cursor.setPosition(cursor.selectionEnd())
            edit.setTextCursor(cursor)
            mime = QMimeData()
            mime.setUrls(urls)
            edit.insertFromMimeData(mime)
        edit.setFocus()

    @staticmethod
    def _choose_attachment_folder(host) -> None:
        from PyQt5.QtCore import QDir, QMimeData, QUrl
        from PyQt5.QtWidgets import QFileDialog

        draft = host._input_draft_key()
        path = QFileDialog.getExistingDirectory(host, "添加文件夹")
        if host._input_draft_key() != draft:
            return
        if not path:
            return
        edit = host.input_area
        existing = {QDir.toNativeSeparators(p) for p in host._attachments}
        native = QDir.toNativeSeparators(path)
        if native in existing:
            return
        urls = [QUrl.fromLocalFile(native)]
        cursor = edit.textCursor()
        cursor.setPosition(cursor.selectionEnd())
        edit.setTextCursor(cursor)
        mime = QMimeData()
        mime.setUrls(urls)
        edit.insertFromMimeData(mime)
        edit.setFocus()

    def build(self, host) -> None:
        from PyQt5.QtCore import Qt
        from PyQt5.QtGui import QColor
        from PyQt5.QtWidgets import (
            QGraphicsDropShadowEffect,
            QHBoxLayout,
            QLabel,
            QSizePolicy,
            QWidget,
        )
        from ...utils.design_tokens import Colors
        from ...utils.appearance import get_icon
        from ..bottom_input_area import InputGlowUnderlay
        from ..button_warmup import ButtonWarmup
        from ..simple_hover_tooltip import batch_install_hover_tooltips
        from ..composer_buttons import AttachmentButton, ComposerButton, EffortButton
        from ..composer_surface import ComposerSurface
        from ..elided_label import _ElidedLabel
        from ..live_row import mount_row

        # bottom_layout 由 input_card 段创建并挂到 _bottom_input_container
        bottom_layout = host._bottom_input_container.layout()

        # ===== 独立工具栏条（钉在主窗口底部，不受 _input_card 缩放影响）=====
        # 关键：工具栏从 _input_card 中拆出，作为 _input_card 的 sibling
        # 放在主 layout 自己的容器里。这样 _input_card 缩小到 0 时，
        # 工具栏的窗口绝对坐标不变——按钮栏不出现视觉跳动。
        # 工具栏和输入卡共用表面色和外轮廓。输入卡完全收起后单独绘制四个圆角。
        # 工具栏作为 host 的直接子控件（不放在任何 layout 里），
        # 通过 resizeEvent 绝对定位到窗口底部。这样输入卡折叠/展开时
        # 工具栏的窗口绝对 Y 坐标完全不变，不再被 VBoxLayout 推上/推下。
        host._bottom_toolbar_strip = ComposerSurface(host, toolbar=True)
        host._bottom_toolbar_strip.setObjectName("bottomToolbarStrip")
        host._bottom_toolbar_strip.setFixedHeight(44)
        strip_layout = QHBoxLayout(host._bottom_toolbar_strip)
        # 左 7px / 右 7px 留白 + 30px 内容；右侧另留 44px 给溢出式圆钮
        # （发送按钮挂 strip 不进行行布局，见下方迁入段注释）
        strip_layout.setContentsMargins(10, 7, 54, 7)
        strip_layout.setSpacing(8)

        # ===== 工具栏（现在挂在独立 strip 上）=====
        toolbar_widget = QWidget(host._bottom_toolbar_strip)
        toolbar_widget.setObjectName("toolbarInner")
        # 30px 高度匹配 strip 内部 30px 内容区，配合 VCenter 完美居中
        toolbar_widget.setFixedHeight(30)
        # 聚合静态样式为一条容器级表。
        # 静态样式仅作用于内部控件，外层 ComposerSurface 单独绘制焦点和边框。
        # 硬纪律：容器级 QSS 一律 objectName 选择器，禁裸类选择器（避免误伤
        # 后代中同类型控件）。
        toolbar_widget.setStyleSheet(f"""
            QWidget#toolbarInner {{
                background: transparent;
                border: none;
            }}
            QWidget#toolTransparentBg {{
                background: transparent;
                border: none;
            }}
            QWidget#modelSepLine {{
                background: {Colors.BORDER};
            }}
        """)
        toolbar_layout = QHBoxLayout(toolbar_widget)
        toolbar_layout.setContentsMargins(0, 0, 0, 0)
        toolbar_layout.setSpacing(2)
        # 内部子项统一 28px 时无需对齐；当前 26/28/28 混用 → VCenter 兜底
        toolbar_layout.setAlignment(Qt.AlignVCenter)

        # 模型选择、思考强度与用量
        host._model_btn_container = QWidget(toolbar_widget)
        host._model_btn_container.setObjectName("toolTransparentBg")
        host._model_btn_container.setFixedHeight(28)
        Colors.refresh()
        # 一体化视觉：去背景胶囊（卡中卡），模型区直接落在输入卡底色上
        # （样式由 toolbar_widget 聚合 QSS 的 #toolTransparentBg 提供）
        model_layout = QHBoxLayout(host._model_btn_container)
        model_layout.setContentsMargins(2, 0, 2, 0)
        model_layout.setSpacing(0)
        # 模型胶囊内竖向分隔线：把 [模型名] | [思考强度+配置] | [用量上下文] 三组分开
        host._model_sep_name = QWidget(host._model_btn_container)
        host._model_sep_name.setObjectName("modelSepLine")
        host._model_sep_name.setFixedSize(1, 16)
        host._model_sep_name.setAttribute(Qt.WA_TransparentForMouseEvents)
        # 一体化视觉：去竖向分隔线，改用间距分组（保留控件供主题刷新链引用）
        host._model_sep_name.setVisible(False)
        host._model_sep_usage = QWidget(host._model_btn_container)
        host._model_sep_usage.setObjectName("modelSepLine")
        host._model_sep_usage.setFixedSize(1, 16)
        host._model_sep_usage.setAttribute(Qt.WA_TransparentForMouseEvents)
        host._model_sep_usage.setVisible(False)  # 同上：去分隔线
        host.current_model_btn = ComposerButton(host._model_btn_container, model=True)
        host.current_model_btn.setAccessibleName("选择模型")
        host.current_model_btn.clicked.connect(lambda: host._toggle_model_selector_card())
        if hasattr(host, "_prepare_model_selector"):
            ButtonWarmup(host.current_model_btn, host._prepare_model_selector)
        btn_layout = QHBoxLayout(host.current_model_btn)
        btn_layout.setContentsMargins(9, 0, 24, 0)
        btn_layout.setSpacing(6)
        host._model_btn_icon = QLabel(host.current_model_btn)
        host._model_btn_icon.setObjectName("toolTransparentBg")
        host._model_btn_icon.setFixedSize(15, 15)
        host._model_btn_icon.setAttribute(Qt.WA_TransparentForMouseEvents)
        host._model_btn_icon.setAlignment(Qt.AlignCenter)
        host._model_btn_icon.setPixmap(get_icon("大模型").pixmap(15, 15))
        btn_layout.addWidget(host._model_btn_icon)
        host._model_btn_text = _ElidedLabel("选择模型", host.current_model_btn)
        host._model_btn_text.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
        host._model_btn_text.setMinimumWidth(16)
        host._model_btn_text.setMaximumWidth(260)
        host._model_btn_text.setAttribute(Qt.WA_TransparentForMouseEvents)
        host._model_btn_text.setStyleSheet(host._get_model_btn_text_style())
        btn_layout.addWidget(host._model_btn_text)
        model_layout.addWidget(host.current_model_btn, 1)
        model_layout.addWidget(host._model_sep_name)
        model_layout.addSpacing(5)

        # 思考强度胶囊（独立控件，与配置卡片按钮分离）：模型支持 reasoning_effort
        # 且思考模式开启时显示当前等级；点击直接循环轮换等级（方便快速调强度）
        host.effort_btn = EffortButton(host._model_btn_container)
        host._settings_effort_label = host.effort_btn.label
        from ..live_component import bind_live_widget

        bind_live_widget(
            host,
            "effort_btn",
            connect=lambda owner, button: button.clicked.connect(owner._cycle_effort_level),
            aliases={"_settings_effort_label": "label"},
        )
        host.effort_btn.hide()
        model_layout.addWidget(host.effort_btn)
        model_layout.addWidget(host._model_sep_usage)

        # 余额/用量/上下文放入模型选择胶囊内
        model_layout.addSpacing(4)
        model_layout.addWidget(host.balance_display)
        model_layout.addWidget(host.coding_plan_ring)
        model_layout.addWidget(host.context_usage_ring)


        host._current_provider_name = ""
        host._current_model_name = ""
        host._user_manually_selected_model = False

        # 右侧功能按钮组（无边框，间距加宽）
        host._toolbar_capsule = QWidget(toolbar_widget)
        host._toolbar_capsule.setObjectName("toolTransparentBg")
        host._toolbar_capsule.setFixedHeight(30)
        Colors.refresh()
        # 一体化视觉：去右侧图标组背景胶囊（样式由聚合 QSS 提供）
        capsule_layout = QHBoxLayout(host._toolbar_capsule)
        capsule_layout.setContentsMargins(0, 1, 3, 1)
        capsule_layout.setSpacing(2)

        # 固定入口不加入插件重建列表，热重载后仍可使用。
        host.attachment_btn = AttachmentButton(host._toolbar_capsule)
        host.attachment_btn.clicked.connect(lambda: self._choose_attachments(host))
        host.attachment_btn.setContextMenuPolicy(Qt.CustomContextMenu)
        host.attachment_btn.customContextMenuRequested.connect(
            lambda: self._choose_attachment_folder(host)
        )
        capsule_layout.addWidget(host.attachment_btn)

        # 新建对话从侧栏进入。旧的宿主属性保留空值。
        host.memory_btn = None
        host.history_btn = None
        host.new_session_btn = None

        # Phase D：输入区插件按钮（_init_ui_plugins_deferred 加载插件后再构建一次）
        host._plugin_input_buttons = []
        host._build_plugin_input_buttons()

        mount_row(host, toolbar_layout, self.compose_toolbar)

        # 发送/停止按钮：条带最右端收尾，底部距条带底边界 6px
        # （一体舱设计：圆钮重心略高于工具行）。
        # ⚠️ parent 必须挂主窗口 host：Qt 会把子控件裁剪在父控件矩形内，
        # 挂 strip 的话探出条带的顶部会被切平；挂主窗口后跨两段完整可见。
        # 模式切换（发送↔停止呼吸）仍由 SendableTextEdit.toggle_send_button 驱动，
        # 点击信号链不变；迁出后输入框内 _position_send_button 自动进入 no-op 兼底。
        send_btn = getattr(getattr(host, "input_area", None), "send_btn", None)
        if send_btn is not None:
            send_btn.setParent(host)
            send_btn.setFixedSize(36, 36)
            send_btn.raise_()

        # 工具栏挂到独立 strip（不在 _input_card 里了）
        strip_layout.addWidget(toolbar_widget)

        host._bottom_input_container.setAttribute(Qt.WA_TranslucentBackground, True)
        # 统一胶囊光晕底层：跨越输入卡 + 工具栏整个胶囊，由 paintEvent 自绘连贯环绕光，
        # 避免两个独立 widget 各挂 QGraphicsDropShadowEffect 时光晕只走局部轮廓、
        # 接缝处互相遮挡导致"只上半弧形发光"的诡异观感。
        host._input_glow_underlay = InputGlowUnderlay(host)
        # 旧的 input_card 主光 / wrapper 环境光：对象保留作 setGraphicsEffect 钩子，
        # 但**不再挂载**。两者都是 blur=0 + 全透明色，不产生任何像素，发光已统一由
        # InputGlowUnderlay 提供；不挂载可让输入卡与工具条走同一条直绘路径
        # （挂载会把 widget 改为离屏 pixmap 重合成，属无收益的额外开销）。
        host._input_card_primary_shadow = QGraphicsDropShadowEffect(host._input_card)
        host._input_card_primary_shadow.setOffset(0, 0)
        host._input_card_primary_shadow.setBlurRadius(0)
        host._input_card_primary_shadow.setColor(QColor(0, 0, 0, 0))
        host._input_card_ambient_shadow = QGraphicsDropShadowEffect(host._input_card_wrapper)
        host._input_card_ambient_shadow.setOffset(0, 0)
        host._input_card_ambient_shadow.setBlurRadius(0)
        host._input_card_ambient_shadow.setColor(QColor(0, 0, 0, 0))
        # 工具栏下投影：**不挂载**。
        # strip 距窗口底仅 8px（_position_bottom_toolbar: toolbar_y = h-8-44），而
        # QGraphicsDropShadowEffect 的 blur 是四周对称扩散，offset 加大又会让阴影掉出
        # 窗口底被裁光 —— 无法只向下不向上。实测（截图垂直扫描）该阴影向上渗透进
        # _input_card 底部，在接缝画出 245→238 的暗带（比两侧暗 6-7 灰阶），就是
        # 「输入区与工具区有色差」的真因。胶囊光晕已由 InputGlowUnderlay 统一提供。
        host._bottom_toolbar_shadow = QGraphicsDropShadowEffect(host._bottom_toolbar_strip)
        host._bottom_toolbar_shadow.setOffset(0, 0)
        host._bottom_toolbar_shadow.setBlurRadius(0)
        host._bottom_toolbar_shadow.setColor(QColor(0, 0, 0, 0))
        host._input_card_focused = False
        host._input_area_collapsed = False
        host._apply_bottom_input_stack_style()

        bottom_layout.addWidget(host._input_card_wrapper)
        # 预留 44px 空间给工具栏（工具栏本身不在 layout 里，绝对定位）。
        # 输入卡 + 这 44px = 输入容器高度；工具栏钉死在窗口底部 44px，
        # 与输入容器底部对齐（输入卡隐藏时容器仍占 44px，工具栏位置不变）。
        bottom_layout.addSpacing(44)

        # 只绘制卡片外侧。覆盖透明容器背景，同时让鼠标事件穿透到原控件。
        host._input_glow_underlay.raise_()

        # 输入卡 wrapper / 容器尺寸变化 → 同步胶囊光晕底层几何
        # （输入框高度自适应、系统卡片折叠都会改它们的尺寸）
        try:
            host._input_card_wrapper.installEventFilter(host)
        except Exception:
            pass
        try:
            host._bottom_input_container.installEventFilter(host)
        except Exception:
            pass

        # 初始定位工具栏（resizeEvent 会持续更新）
        try:
            host._position_bottom_toolbar()
        except Exception:
            pass

        # 只补齐较早创建的提示。后续 setToolTip 直接按需安装，避免给布局容器挂事件过滤器。
        QTimer.singleShot(100, lambda: batch_install_hover_tooltips(host, only_with_text=True))
