# -*- coding: utf-8 -*-
"""
服务商编辑卡片 - 将弹窗改为卡片形式（保留文字标签）
"""

import requests as requests
from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLineEdit,
    QVBoxLayout,
    QWidget,
)

from ....dependencies import constants, provider_catalog, provider_models, provider_profiles
from ....qt.controls import BodyLabel, LineEdit, PrimaryPushButton
from ....utils.appearance import get_font_family_css
from ....utils.design_tokens import Colors, font_size_css
from ....utils.provider_icons import get_provider_icon
from ....utils.provider_ui_meta import get_auth_type, get_preset_urls
from ...model_list_edit_dialog import ModelListEditorWidget
from ...searchable_editable_combobox import SearchableEditableComboBox
from .provider_form import ProviderForm
from .provider_setting_card import ProviderIconWidget

_is_text_chat_model = provider_models.is_text_chat_model
filter_fetched_models = provider_models.filter_fetched_models
fetch_provider_models = provider_models.fetch_provider_models


class ProviderEditCard(ProviderForm):
    """服务商编辑卡片 - 紧凑设计"""

    def __init__(
        self,
        provider_name: str = "",
        provider_info: dict | None = None,
        is_new: bool = True,
        parent=None,
        preset_provider: str = "",
    ):
        super().__init__(provider_name, provider_info, is_new, parent, preset_provider)
        self._auto_config_name = ""
        # 收集 SearchableEditableComboBox 引用用于刷新
        self._searchable_combos = []
        self._init_ui()

        self.apiKeyEdit.textChanged.connect(self._connection_changed)
        self.apiUrlCombo.currentTextChanged.connect(self._connection_changed)
        self.capabilityCombo.currentTextChanged.connect(self._invalidate_fetch)

    def dispose(self):
        if not self._disposed:
            timer = self.modelListEditor._row_build_timer
            if timer is not None:
                timer.stop()
        super().dispose()

    def _static_provider_row(self, provider_name: str) -> QWidget:
        """预置态的静态服务商展示行：图标 + 加粗名 + 「预置服务商」小标。

        对齐卡片墙 tile 与列表卡的 icon+文字语言（用户反馈：禁用灰下拉观感差）。
        """
        box = QWidget(self)
        box.setStyleSheet("background: transparent;")
        row = QHBoxLayout(box)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)

        row.addWidget(self._icon_boxed(provider_name, 28), 0, Qt.AlignVCenter)

        name = BodyLabel(provider_name)
        name.setStyleSheet(
            f"color: {Colors.TEXT_PRIMARY}; {font_size_css(14)} font-weight: 600; {get_font_family_css()}"
        )
        row.addWidget(name, 0, Qt.AlignVCenter)

        tag = BodyLabel("预置供应商")
        tag.setStyleSheet(f"color: {Colors.TEXT_MUTED}; {font_size_css(11)}; {get_font_family_css()}")
        row.addWidget(tag, 0, Qt.AlignVCenter)
        return box

    def _icon_boxed(self, provider_name: str, icon_size: int) -> QWidget:
        """服务商图标衬底：浅底圆角托盘，治深色填充图标黑块（对齐卡片墙 _IconBox）。

        样式走 self QSS 的 #iconTray 选择器，主题刷新随 _apply_style 重建。
        """
        box = QWidget(self)
        box.setObjectName("iconTray")
        side = icon_size + 12
        box.setFixedSize(side, side)
        layout = QHBoxLayout(box)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(ProviderIconWidget(provider_name, icon_size), 0, Qt.AlignCenter)
        return box

    def _section_header(self, title: str) -> QWidget:
        """节头：小标题 + 分隔线（对齐 DriFox 设置卡分组语言）"""
        box = QWidget(self)
        v = QVBoxLayout(box)
        v.setContentsMargins(0, 6, 0, 2)
        v.setSpacing(4)
        label = BodyLabel(title, box)
        label.setObjectName("sectionHeader")
        v.addWidget(label)
        line = QFrame(box)
        line.setObjectName("sectionLine")
        line.setFrameShape(QFrame.HLine)
        line.setFixedHeight(1)
        v.addWidget(line)
        return box

    def _provider_def_name(self) -> str:
        """模型能力查询 / 声明覆盖键用的 ProviderDef.name（不是 config_id 哈希）。

        saved_providers 条目由 apply_provider_save 写入 provider_name（服务商类型名，
        如 "CodeBuddy"）；新建卡取下拉框当前值；缺字段的旧数据回退 config_id。
        """
        if self.is_new:
            combo = getattr(self, "nameCombo", None)
            return str(combo.currentText() or "") if combo is not None else ""
        return str(self.provider_info.get("provider_name") or self.provider_name or "")

    def _init_ui(self):
        self._apply_style()

        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(4, 6, 4, 6)
        main_layout.setSpacing(10)

        # ── 节一：基础连接 ──
        main_layout.addWidget(self._section_header("基础连接"))

        # 连接配置区域
        # 服务商名称行
        template_url = ""
        if self.is_new:
            name_row = QHBoxLayout()
            # 服务商名称标签 - 固定宽度右对齐
            name_label = BodyLabel("供应商:")
            name_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            name_label.setFixedWidth(88)
            name_row.addWidget(name_label)
            self.nameCombo = SearchableEditableComboBox()
            self._searchable_combos.append(self.nameCombo)
            self.nameCombo.setMaxVisibleItems(10)
            for provider_name in provider_catalog.names():
                icon = get_provider_icon(provider_name)
                self.nameCombo.addItem(provider_name, icon=icon)
            self.nameCombo.setDisabled(False)
            # ⚠ blockSignals 包裹：预置态下 setCurrentIndex 会触发 _on_provider_changed，
            # 而它内部会把 configNameEdit 重写成「服务商名」并重载预设 URL，把预填洗掉
            # （本项最大的翻车点，改动前先想清楚信号链）。
            self.nameCombo.blockSignals(True)
            if self.preset_provider:
                idx = self.nameCombo.findText(self.preset_provider)
                self.nameCombo.setCurrentIndex(idx if idx >= 0 else 0)
            else:
                self.nameCombo.setCurrentIndex(0)
            self.nameCombo.blockSignals(False)
            self.nameCombo.currentTextChanged.connect(self._on_provider_changed)

            if self.preset_provider:
                # 预置态：**静态展示行**替代禁用灰下拉（用户反馈 disabled combo
                # 无法点击、无 icon，观感像坏掉的控件）。
                # combo 保留但隐藏 —— 保存链（_on_save / _sync_login_btn /
                # _update_extra_config_visibility）都要读 currentText()，删控件会断链。
                self.nameCombo.setVisible(False)
                name_row.addWidget(self._static_provider_row(self.preset_provider))
                name_row.addStretch(1)
            else:
                name_row.addWidget(self.nameCombo, 1)

            main_layout.addLayout(name_row)
            first_provider = self.nameCombo.currentText()
            if self.preset_provider:
                # 预置态：预填 URL / 认证方式 / 默认模型，仅 API_KEY 可编辑
                from .provider_picker_card import preset_provider_summary

                summary = preset_provider_summary(self.preset_provider) or {}
                self.provider_info = {
                    "API_URL": summary.get("API_URL", ""),
                    "API_KEY": self.provider_info.get("API_KEY", ""),
                    "模型名称": summary.get("模型名称", ""),
                    "认证方式": summary.get("认证方式", ""),
                }
                template = dict(self.provider_info)
                template_url = summary.get("API_URL", "")
            else:
                template = constants.provider_default_config(first_provider) or {}
                template_url = template.get("API_URL", "")
            current_provider = first_provider
        else:
            current_provider = self._provider_def_name()
            template = constants.provider_default_config(current_provider) or self.provider_info
            template_url = template.get("API_URL", "")
            name_row = QHBoxLayout()
            name_row.addWidget(BodyLabel("供应商:"))
            name_row.addWidget(self._icon_boxed(current_provider, 24))
            name_row.addWidget(BodyLabel(current_provider))
            name_row.addStretch(1)
            main_layout.addLayout(name_row)

        # 配置名称行（紧跟服务商名称行）
        config_name_row = QHBoxLayout()
        config_name_label = BodyLabel("配置名称:")
        config_name_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        config_name_label.setFixedWidth(88)
        config_name_row.addWidget(config_name_label)
        self.configNameEdit = LineEdit()
        # 如果是编辑模式，且 provider_info 中有 name 字段，则填充
        if not self.is_new and "name" in self.provider_info:
            self.configNameEdit.setText(self.provider_info["name"])
        else:
            # 新建时，默认使用服务商名称
            if self.is_new:
                self._auto_config_name = self.nameCombo.currentText()
                self.configNameEdit.setText(self._auto_config_name)
            else:
                self.configNameEdit.setText(self.provider_name)
        config_name_row.addWidget(self.configNameEdit, 1)
        main_layout.addLayout(config_name_row)

        # API URL 行
        url_row = QHBoxLayout()
        url_label = BodyLabel("API URL:")
        url_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        url_label.setFixedWidth(88)
        url_row.addWidget(url_label)
        self.apiUrlCombo = SearchableEditableComboBox()
        self._searchable_combos.append(self.apiUrlCombo)
        # 传入当前服务商名称和模板URL，加载预设URL列表
        self._load_preset_urls(provider_name=current_provider, template_url=template_url)
        current_url = self.provider_info.get("API_URL", template_url)
        if current_url:
            existing_items = [self.apiUrlCombo.itemText(i) for i in range(self.apiUrlCombo.count())]
            if current_url not in existing_items:
                self.apiUrlCombo.addItem(current_url)
            idx = self.apiUrlCombo.findText(current_url)
            if idx >= 0:
                self.apiUrlCombo.setCurrentIndex(idx)
            else:
                self.apiUrlCombo.setCurrentText(current_url)
        if self.is_new and self.preset_provider:
            # 预置态：URL 由插件声明给定，禁改（避免用户误改 endpoint 后无法调用）。
            # ⚠ 必须限 is_new：编辑态 preset_provider 无意义，若也走只读会把
            # 用户编辑既有配置的 URL 锁死（R6-4 发现的真 bug）。
            self.apiUrlCombo.setDisabled(True)
        url_row.addWidget(self.apiUrlCombo, 1)
        main_layout.addLayout(url_row)

        # API Key 行
        key_row = QHBoxLayout()
        key_label = BodyLabel("API Key:")
        key_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        key_label.setFixedWidth(88)
        key_row.addWidget(key_label)
        self.apiKeyEdit = LineEdit()
        self.apiKeyEdit.setEchoMode(QLineEdit.Password)
        current_key = self.provider_info.get("API_KEY", template.get("API_KEY", ""))
        if current_key:
            self.apiKeyEdit.setText(current_key)
        key_row.addWidget(self.apiKeyEdit, 1)
        # 「获取 API KEY」（打开注册页）与「登录」（OAuth 类）互斥显示，同在 Key 行。
        # 按钮层级：次级样式（PushButton），强调色留给壳标题栏的「保存」（P2 美化）
        from ....qt.controls import PushButton

        self.getKeyBtn = PushButton("获取 API KEY")
        self.getKeyBtn.clicked.connect(self._open_register_url)
        key_row.addWidget(self.getKeyBtn)
        self.loginBtn = PushButton("登录")
        self.loginBtn.clicked.connect(self._on_auto_login)
        self.loginBtn.setVisible(False)
        key_row.addWidget(self.loginBtn)
        main_layout.addLayout(key_row)
        self._login_status = BodyLabel("")
        self._login_status.setTextFormat(Qt.PlainText)
        self._login_status.setWordWrap(True)
        self._login_status.hide()
        main_layout.addWidget(self._login_status)
        self.apiKeyEdit.textEdited.connect(self._login_status.hide)

        # 能力类型行（仅自定义服务商可见；预置服务商的类型由插件 ProviderDef 锁定）。
        # 候选 = chat 内置 + 注册表动态收集（开放枚举：插件新声明的能力自动入列）
        cap_types = ["chat"] + provider_catalog.capability_types()
        cap_row = QHBoxLayout()
        cap_label = BodyLabel("能力类型:")
        cap_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        cap_label.setFixedWidth(88)
        cap_row.addWidget(cap_label)
        self.capabilityCombo = SearchableEditableComboBox()
        self.capabilityCombo.addItems(cap_types)
        saved_cap = str(self.provider_info.get("capability_type", "") or "")
        self.capabilityCombo.setCurrentText(saved_cap or "chat")
        cap_row.addWidget(self.capabilityCombo, 1)
        # ★ 必须带父构造：无父 QWidget 在入布局前 isWindow()=True，
        # setVisible(True) 会把它当成独立顶层窗口显示，出现一闪而过的空窗（幽灵弹窗）。
        # 且可见性须在 addWidget 之后设置（先入布局再显隐）。
        cap_row_widget = QWidget(self)
        cap_row_widget.setLayout(cap_row)
        main_layout.addWidget(cap_row_widget)
        cap_row_widget.setVisible(not self.preset_provider)

        # ── 套餐用量查询额外配置（可选）— 由 providers 插件声明（ProviderDef.extra_quota_fields）。
        # 默认折叠（节头点击展开）；放在基础连接末尾，模型节前不据版面（用户要求）
        self._extra_expanded = False
        self._extra_config_section = QWidget()
        extra_layout = QVBoxLayout(self._extra_config_section)
        extra_layout.setContentsMargins(4, 2, 0, 4)
        extra_layout.setSpacing(6)

        # 可点击节头（▾ 展开 / ▸ 收起）
        self._extra_section_title = BodyLabel("▸ 套餐用量查询（可选）")
        self._extra_section_title.setObjectName("sectionHeader")
        self._extra_section_title.setCursor(Qt.PointingHandCursor)
        self._extra_section_title.mousePressEvent = lambda _e: self._toggle_extra_section()
        extra_layout.addWidget(self._extra_section_title)

        # 字段行容器（折叠时整块隐藏；编辑器仍在对象树，保存链不受影响）
        self._extra_rows_widget = QWidget(self._extra_config_section)
        extra_rows_layout = QVBoxLayout(self._extra_rows_widget)
        extra_rows_layout.setContentsMargins(0, 0, 0, 0)
        extra_rows_layout.setSpacing(6)

        # (provider_name, config_key) -> row widget；字段定义全部来自插件
        self._extra_field_rows: dict = {}

        registry = provider_catalog
        for provider in registry.all():
            for field in provider.extra_quota_fields:
                config_key = field.key
                row_widget = QWidget()
                row_layout = QHBoxLayout(row_widget)
                row_layout.setContentsMargins(0, 0, 0, 0)
                lbl = BodyLabel(field.label)
                lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
                row_layout.addWidget(lbl)
                editor = LineEdit()
                editor.setPlaceholderText(field.placeholder)
                existing = self.provider_info.get(config_key, "")
                if existing:
                    editor.setText(existing)
                edit_attr = f"quota_edit_{provider.name}_{config_key}"
                setattr(self, edit_attr, editor)
                row_layout.addWidget(editor, 1)
                extra_rows_layout.addWidget(row_widget)
                self._extra_field_rows[(provider.name, config_key)] = (row_widget, edit_attr)

        extra_layout.addWidget(self._extra_rows_widget)

        main_layout.addWidget(self._extra_config_section)

        # 初始可见性由当前服务商决定
        self._update_extra_config_visibility()

        # ── 模型管理区（波8 重构：combo + 「编辑列表」按钮 → 常驻列表编辑器）──
        # 旧形态是「下拉选一个默认模型 + 点按钮展开列表编辑器」，两处割裂；
        # 新形态只留一个常驻编辑器：行首★=默认模型，列表即「模型列表」。
        # 保存链：models = get_models()、关闭 = get_disabled_models()；
        # 「模型名称」由 plan 自动维护（见 provider_save_plan，P1-9）
        current_model = self.provider_info.get("模型名称", template.get("模型名称", ""))
        saved_models = self.provider_info.get("模型列表", [])
        initial_models: list = list(saved_models) if isinstance(saved_models, list) else []
        if not initial_models:
            # 无存档列表 → 取词典（插件声明 + models.dev），与旧 combo 行为一致
            merged_provider_models = constants.get_merged_provider_models()
            key = self._provider_def_name()
            if key in merged_provider_models:
                initial_models = list(merged_provider_models[key])
            elif not self.is_new and template.get("模型名称"):
                initial_models = [template["模型名称"]]
        if current_model and current_model not in initial_models:
            initial_models.append(current_model)
        initial_models = provider_profiles.recent_models(
            initial_models, self.provider_info.get("模型名称"), self.provider_info.get("模型关闭列表")
        )

        # ── 节二：模型 ──
        main_layout.addWidget(self._section_header("模型"))
        # 单行：模型管理 | stretch | 自动刷新模型 | 健康检查 | 获取模型列表
        # 双开关放按钮前面同行（用户要求）；⚠ 红线：开关值走 build_provider_save_plan
        # 的 form_values（bool 直传），**绝不进 extra_fields** —— collect_extra_fields
        # 读取的是编辑器文字，原生开关的文字不能表达选中状态。

        model_row = QHBoxLayout()
        model_row.addWidget(BodyLabel("模型管理:"))
        model_row.addStretch(1)

        # 两列开关使用相同的无文字行控件。
        from ...model_list_edit_dialog import _RowSwitch

        auto_label = BodyLabel("自动刷新模型")
        model_row.addWidget(auto_label)
        self.autoRefreshSwitch = _RowSwitch()
        self.autoRefreshSwitch.setChecked(bool(self.provider_info.get("自动刷新模型", False)))
        self.autoRefreshSwitch.setToolTip("每 24 小时拉取一次模型列表；默认模型仍可用时静默更新")
        model_row.addWidget(self.autoRefreshSwitch)
        model_row.addSpacing(16)

        health_label = BodyLabel("健康检查")
        model_row.addWidget(health_label)
        self.healthCheckSwitch = _RowSwitch()
        self.healthCheckSwitch.setChecked(bool(self.provider_info.get("健康检查", False)))
        self.healthCheckSwitch.setToolTip(
            "每 1 小时对聊天端点发一次真实请求探测可用性；对话请求失败时立即更新状态。只更新状态，不修改模型列表"
        )
        model_row.addWidget(self.healthCheckSwitch)
        model_row.addSpacing(16)

        self.fetchBtn = PushButton("获取模型列表")
        self.fetchBtn.clicked.connect(self._on_fetch_models)
        model_row.addWidget(self.fetchBtn)
        main_layout.addLayout(model_row)

        # 模型列表编辑器（常驻可见；旧代码是点「编辑列表」才显示）。
        # provider_name：能力查询走插件 per-model 层（服务商私有模型 ID
        # 在 models.dev 不存在，不带 provider 查会能力列全 "-"）；
        # 必须是 ProviderDef.name 而非 config_id 哈希，否则插件声明与
        # models.dev 分区索引都命中不了，也拼不对能力声明的覆盖键。
        self.modelListEditor = ModelListEditorWidget(
            initial_models,
            parent=self,
            default_model=str(current_model or ""),
            provider_name=self._provider_def_name(),
        )
        # P1-9：存量「模型关闭列表」回显（与选择器过滤链同口径；键缺失 = 全部启用）。
        # 行构造读编辑器 _disabled，不灌这里重开编辑卡开关会全部回显 On。
        self.modelListEditor.set_disabled_models(list(self.provider_info.get("模型关闭列表") or []))
        self.modelListEditor.setVisible(True)
        main_layout.addWidget(self.modelListEditor)

        # 底部弹性空间：将所有内容推到上方
        main_layout.addStretch(1)

        # 保存按钮已移到 BaseSettingsCard 标题栏，信号由外部连接

        # 新建时调用一次初始化
        if self.is_new:
            self._configured_provider = self.nameCombo.currentText()
            self._on_provider_changed(self._configured_provider)
        else:
            # 编辑模式无 provider 切换，直接按当前服务商联动三按钮显隐
            self._sync_login_btn()

    def _apply_style(self):
        """应用主题感知的基础样式"""
        Colors.refresh()
        self.setStyleSheet(f"""
            QWidget {{
                background: transparent;
            }}
            QLineEdit {{
                background-color: {Colors.CONTENT_BG};
                color: {Colors.TEXT_PRIMARY};
                border: 1px solid {Colors.BORDER};
                border-radius: 4px;
                padding: 4px 8px;
                {get_font_family_css()}
                font-size: {font_size_css(12)};
            }}
            QLineEdit:focus {{
                border-color: {Colors.INPUT_FOCUS_BORDER};
            }}
            /* P2 美化：节头小标题 / 分隔线 / 图标衬盘（主题 token 随 refresh 重建） */
            BodyLabel#sectionHeader {{
                color: {Colors.TEXT_SECONDARY};
                {font_size_css(12)} font-weight: 600;
                {get_font_family_css()} background: transparent; border: none;
            }}
            QFrame#sectionLine {{
                background-color: {Colors.BORDER};
                border: none;
                max-height: 1px;
            }}
            QWidget#iconTray {{
                background-color: {Colors.HOVER_BG};
                border-radius: 6px;
            }}
        """)

    def refresh_style(self):
        """主题切换时刷新编辑卡片样式 + 子 SearchableEditableComboBox"""
        self._apply_style()
        for combo in self._searchable_combos:
            try:
                combo.refresh_style()
            except RuntimeError:
                pass
        editor = getattr(self, "modelListEditor", None)
        if editor is not None:
            try:
                editor.refresh_style()
            except RuntimeError:
                pass

    def _load_preset_urls(self, provider_name: str | None = None, template_url: str = ""):
        """加载预设的 API URL 端点

        候选来源单一化：全部走 plugins.qt_frontend.utils.provider_ui_meta.get_preset_urls
        （插件 preset_urls 声明 → api_url → 默认配置兜底）。原先的 10 个
        elif 硬编码链已删除——它与插件声明双源且已漂移（火山插件声明
        api/coding/v3，硬编码只给 api/v3；阿里云/智谱各 2 个 URL 也只在一处）。
        """
        preset_urls = get_preset_urls(provider_name) if provider_name else []

        all_urls = list(dict.fromkeys(preset_urls + [template_url]))

        self.apiUrlCombo.blockSignals(True)
        self.apiUrlCombo.clear()
        self.apiUrlCombo.addItems(all_urls)
        self.apiUrlCombo.blockSignals(False)

    def _on_provider_changed(self, name: str):
        """服务商变化时更新预设值"""
        if self._login_running:
            self._abort_login()
        self._login_status.hide()
        self._invalidate_fetch()
        if self.is_new and name != self._configured_provider:
            self._configured_provider = name
            self.apiKeyEdit.clear()
        if self.is_new and hasattr(self, "configNameEdit"):
            current_config_name = self.configNameEdit.text()
            if not current_config_name.strip() or current_config_name == self._auto_config_name:
                self.configNameEdit.setText(name)
                self._auto_config_name = name
        if constants.provider_default_config(name) is not None:
            template = constants.provider_default_config(name) or {}
            template_url = template.get("API_URL", "")
            self._load_preset_urls(name, template_url)

            # 新建卡切服务商：能力查询跟随切换（须在 set_models 重建行之前）
            if self.is_new:
                self.modelListEditor.set_provider_name(name)

            preset_url = template.get("API_URL", "")
            existing_items = [self.apiUrlCombo.itemText(i) for i in range(self.apiUrlCombo.count())]
            if preset_url and preset_url in existing_items:
                idx = self.apiUrlCombo.findText(preset_url)
                self.apiUrlCombo.setCurrentIndex(idx)
            else:
                self.apiUrlCombo.setCurrentText(preset_url)

            merged_provider_models = constants.get_merged_provider_models()
            # 切服务商 → 主列表重建为该服务商词典，候选区跟随刷新。
            # （旧实现是刷 combo 下拉；现在是「主列表 + 候选区」双区模型。
            #   P1-9：「模型名称」由保存链自动维护，编辑器不再持有默认模型。）
            models = list(merged_provider_models.get(name, []))
            default_model = template.get("模型名称", "")
            if default_model and default_model not in models:
                models.append(default_model)
            self.modelListEditor.set_models(provider_profiles.recent_models(models))
        # 候选区跟随当前服务商（词典 ∪ 已拉取 ∪ 残留，排除主列表已有的）
        # provider 用 ProviderDef.name：词典 key 与能力查询同源，传 config_id 查不到
        try:
            self.modelListEditor.refresh_candidates(self._provider_def_name(), self._fetched_models)
        except Exception:
            pass
        self._update_extra_config_visibility()

    def _update_extra_config_visibility(self):
        """根据当前服务商名称显示/隐藏套餐配置区（字段由插件声明）"""
        if not hasattr(self, "_extra_config_section"):
            return
        provider = self._provider_def_name()

        # 当前服务商的额外字段定义（providers 插件）
        current_fields = {}
        registry = provider_catalog
        p = registry.get(provider)
        if p is not None:
            current_fields = {f.key for f in p.extra_quota_fields}

        # 先全部隐藏
        for row_widget, _ in self._extra_field_rows.values():
            row_widget.setVisible(False)

        # 只显示当前服务商声明的字段行
        shown = 0
        for (pname, config_key), (row_widget, _) in self._extra_field_rows.items():
            if pname == provider and config_key in current_fields:
                row_widget.setVisible(True)
                shown += 1

        self._extra_config_section.setVisible(shown > 0)
        # 折叠态：有字段也只显节头（P2 可选区折叠；编辑器在对象树，保存链不受影响）
        if hasattr(self, "_extra_rows_widget"):
            self._extra_rows_widget.setVisible(shown > 0 and self._extra_expanded)
            self._extra_section_title.setText(("▾" if self._extra_expanded else "▸") + " 套餐用量查询（可选）")
        self._sync_login_btn()

    def _toggle_extra_section(self):
        """点击节头：展开/收起套餐字段区（不改保存链；编辑器始终在对象树）"""
        self._extra_expanded = not self._extra_expanded
        self._update_extra_config_visibility()

    def _sync_login_btn(self):
        """按服务商 capabilities 联动三按钮：OAuth 类（有 login_hook）只显「登录」并
        隐藏「获取模型列表」（无 /models REST，用内置模型表）；普通类只显「获取 API KEY」"""
        if not hasattr(self, "loginBtn"):
            return
        provider = self._provider_def_name()
        p = provider_catalog.get(provider)
        has_login = bool(p and p.capabilities.get("login_hook"))
        self.loginBtn.setVisible(has_login)
        self.getKeyBtn.setVisible(not has_login)
        # 有专属 models_hook 的 OAuth 类（如 CodeBuddy）仍可获取；纯内置表则隐藏。
        # fetchBtn 在 loginBtn 之后创建，构造期触发本函数时可能尚未存在
        fetch_btn = getattr(self, "fetchBtn", None)
        if fetch_btn is not None:
            has_models_hook = bool(p and p.capabilities.get("models_hook"))
            fetch_btn.setVisible(has_models_hook or not has_login)

    def _set_login_busy(self, busy: bool):
        self.loginBtn.setText("中止" if busy else "登录")
        self.loginBtn.setToolTip("正在等待浏览器授权，点击中止" if busy else "")
        self.loginBtn.setEnabled(True)

    def _set_login_result(self, text: str):
        self._login_status.setText(text)
        self._login_status.show()

    def _fill_login_key(self, api_key: str):
        self.apiKeyEdit.setText(api_key)

    def _current_capability_type(self) -> str:
        """当前生效的能力类型（保存与拉取共用同一取值策略）。

        预置服务商（preset_provider 非空）无下拉，类型由插件声明 ProviderDef.capability_type
        锁定；自定义服务商取下拉文本，空回落 "chat"。
        """
        if self.preset_provider:
            p = provider_catalog.get(self.preset_provider)
            return str((p.capability_type if p else "") or "chat").strip()
        combo = getattr(self, "capabilityCombo", None)
        return (combo.currentText().strip() if combo is not None else "") or "chat"

    def _on_fetch_models(self):
        """在主线程取齐本次请求使用的连接与能力类型。"""
        provider = self._provider_def_name()
        self._request_models(
            provider,
            self.apiUrlCombo.currentText().strip(),
            self.apiKeyEdit.text().strip(),
            get_auth_type(provider, self.provider_info.get("认证方式", "")),
            self._current_capability_type(),
        )

    def _missing_fetch_field(self, field):
        self._notify("warning", "提示", f"请先填写 {field}", 2000)

    def _set_fetch_running(self, busy):
        if self._fetch_running == busy:
            return
        self._fetch_running = busy
        self.fetchBtn.setEnabled(not busy)
        if busy:
            self._notify("info", "获取中", "正在获取模型列表...", 3000)

    def _on_fetch_success(self, models: list):
        """获取成功后直接合入主列表，保留已有模型和开关状态。"""
        if self._disposed:
            return
        fetched = [str(m) for m in (models or []) if m]
        existing = self.modelListEditor.get_models()
        keep = set(
            provider_profiles.recent_models(
                existing + fetched, self.provider_info.get("模型名称"), self.modelListEditor.get_disabled_models()
            )
        )
        if any(m not in keep for m in existing):
            self.modelListEditor.set_models([m for m in existing if m in keep])
        self._fetched_models = [m for m in fetched if m in keep]

        # 拉取结果直接并入主列表头部（新模型默认启用）——不再走候选区逐个加回；
        # 不想要的模型用行内开关关闭即可（opencode 同款流程，用户反馈候选区太绕）
        added = self.modelListEditor.add_models(self._fetched_models)

        # 波7 状态元数据：在列表合并完成之后写（与刷新服务同键）
        from ....dependencies import model_discovery

        self._fetch_meta = {"ts": model_discovery.now_ts_str(), "status": model_discovery.STATUS_OK}

        if not self._fetched_models:
            self._notify("info", "未获取到模型", "接口返回为空，请检查供应商配置", 3000)
        else:
            detail = f"新增 {added} 个模型，已置顶" if added else "列表中已有全部模型"
            self._notify("success", "已获取", detail, 3000)

    def _apply_fetched(self, models: list, mode: str = "replace"):
        """兼容入口：把拉取结果写入主列表（旧三选弹窗的合并/替换语义）。

        默认路径走 `_on_fetch_success` → 主列表头部；本方法保留供测试与
        插件/外部直接调用（合并 = 现有在前去重追加；替换 = 覆盖）。
        """
        new_list = list(models or [])
        if mode == "merge":
            existing = self.modelListEditor.get_models()
            new_list = list(dict.fromkeys(existing + new_list))
        self.modelListEditor.set_models(provider_profiles.recent_models(new_list, self.provider_info.get("模型名称")))

    def _on_fetch_failed(self, reason: str = ""):
        """获取失败（主线程）；reason 为插件抛出的原因，空串走通用提示"""
        if self._disposed:
            return
        # 失败状态同样随保存携带（供列表行状态点显示红/灰点）
        from ....dependencies import model_discovery

        self._fetch_meta = {"ts": model_discovery.now_ts_str(), "status": model_discovery.STATUS_UNREACHABLE}
        self._notify("error", "失败", reason[:150] if reason else "获取模型列表失败，请检查配置", 5000)

    def _on_manage_models(self):
        """（已废弃）旧「编辑列表」按钮的展开/收起逻辑。

        波8 起编辑器**常驻可见**，不再需要显式切换；方法保留为空壳以防外部
        （插件/旧代码）仍有引用，调用无副作用。
        """

    def _on_save(self):
        """保存。

        不再手工保留 config_id——config_id 现在由 main_widget 端基于 apikey
        的稳定 hash 计算（见 plugins.model_backend.core.modelmeta.provider_profile.apply_provider_save），
        编辑同 apikey 始终命中同一条目，不会再产生重复。

        取值 / 判空 / 组字典 三段已抽到 provider_save_plan（纯函数可单测），
        本方法只负责 UI 交互（确认框）与发信号。
        """
        from ....dependencies import provider_save_plan

        if self._fetch_running:
            self._notify("info", "尚未保存", "正在获取模型列表，请等列表更新后再保存。", 3000)
            return
        if self._login_running:
            self._set_login_result("尚未收到授权结果，未保存。请等待授权成功，或点击「中止」。")
            return

        provider_name = self._provider_def_name()
        # 单一数据源：编辑器（「模型列表」= 全部行；「模型关闭列表」= 关开关的行）
        current_models = self.modelListEditor.get_models()
        disabled_models = self.modelListEditor.get_disabled_models()

        # 套餐用量额外字段：显式管理键恒写入（含空串），详见 collect_extra_fields
        extra_fields = provider_save_plan.collect_extra_fields(
            provider_name,
            self._extra_field_rows.items(),
            lambda attr: getattr(self, attr, None),
        )

        plan = provider_save_plan.build_provider_save_plan(
            form_values={
                "api_url": self.apiUrlCombo.currentText(),
                "api_key": self.apiKeyEdit.text(),
                # 「模型名称」由 plan 自动维护三态（在启用列表保持/不在切首项/空置空）
                "model": str(self.provider_info.get("模型名称", "") or "").strip(),
                # 认证方式问插件声明（bce/none/anthropic…）；未注册的服务商回落到
                # 存档值，再兜底 bearer——写死 bearer 会覆盖百度千帆的 bce 签名
                "auth_type": get_auth_type(provider_name, self.provider_info.get("认证方式", "")),
                # 能力类型恒写入（含缺省 "chat"）：磁盘老配置首次保存后即带上该键
                "capability_type": self._current_capability_type(),
                "name": self.configNameEdit.text(),
                "models": current_models,
                # 双开关按选中状态保存，独立于文本字段。
                "auto_refresh": self.autoRefreshSwitch.isChecked(),
                "health_check": self.healthCheckSwitch.isChecked(),
                # 手动刷新的状态元数据（有则随保存落盘）
                "fetch_meta": self._fetch_meta,
            },
            old_info=self.provider_info,
            extra_fields=extra_fields,
            disabled_models=disabled_models,
        )

        self._save_plan(provider_name, plan)

    def _on_cancel(self):
        """取消"""
        self.closed.emit()
