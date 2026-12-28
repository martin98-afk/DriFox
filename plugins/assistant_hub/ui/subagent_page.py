# -*- coding: utf-8 -*-
"""subagent_page.py — 子代理管理页（助手中心内的独立 tab）

一页管完所有子代理实体：看清单、建新的、改头像/人格/模型/权限、删掉不用的。
数据源是 ``core/subagents.py`` 的 ``SubAgentStore``（与工具面同一份），
所以这里改完，``subagent_list`` 与派发立刻生效，无需重启。

布局对齐助手页（同一套 ``SectionCard`` 语言）：

    ┌──────────────────────────────────────────┐
    │  子代理                    [+ 新建]      │
    │  ┌────────────────────────────────────┐  │
    │  │ 头像  名字 (id)          [编辑][×]  │  │
    │  │       描述                          │  │
    │  │       人格 · 模型 · 权限             │  │
    │  └────────────────────────────────────┘  │
    └──────────────────────────────────────────┘
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from drifox_zero.sdk import (
    MODEL_TIERS,
    BodyLabel,
    Colors,
    ComboBox,
    LineEdit,
    MaskDialogBase,
    SingleDirectionScrollArea,
    font_size_css,
    get_font_family_css,
    use,
)
from loguru import logger
from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtGui import QColor, QPixmap
from PyQt5.QtWidgets import (
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .overlays import _dialog_btn
from .sections import _btn_style
from .sections import _host_window as _dialog_parent

subagent_executor_registry = use("service.conversation_engine:subagent_executor_registry")

_MANAGER_MODULE_NAME = "assistant_hub_manager"

# 权限档位（与 core/subagents.py 的 PERMISSION_PRESETS 同键）
_PERMISSION_LABELS = [
    ("readonly", "只读（推荐）"),
    ("coding", "编码"),
    ("full", "完全权限"),
    ("minimal", "极简"),
    ("search", "仅搜索"),
    ("none", "无工具"),
]


def _store():
    """实体库（与工具面共享单例）。"""
    mod = sys.modules.get(_MANAGER_MODULE_NAME)
    if mod is None:
        return None, None
    try:
        mgr = mod.AssistantManager.get_instance()
        return mgr.subagent_store()
    except Exception as e:
        logger.warning(f"[subagent_page] 实体库不可用: {e}")
        return None, None


def _model_profile_choices() -> List[tuple[str, str]]:
    """服务不可用时保留内置档位，已保存的自定义 ID 由编辑器单独保留。"""
    from drifox_zero.sdk import caps_for

    choices = caps_for("service.system-subagent:profile_choices", surface="ui")
    if callable(choices):
        try:
            return [("", "使用默认设置"), *[(key, label) for key, label in choices()]]
        except Exception as exc:
            logger.debug(f"[subagent_page] 模型档案选项不可用: {exc}")
    return [("", "使用默认设置"), *MODEL_TIERS.items()]


def _persona_choices() -> dict[str, str]:
    """界面与助手中心使用相同的人格名称，存储仍用稳定 ID。"""
    try:
        mgr = sys.modules[_MANAGER_MODULE_NAME].AssistantManager.get_instance()
        personas = mgr.persona_registry().list_all()
        labels = {p.id: p.name or p.id for p in personas}
    except Exception as e:
        logger.debug(f"[subagent_page] 人格列表回落默认: {e}")
        labels = dict.fromkeys(("butter", "hanako", "ming", "viper", "build"), "")
    labels["none"] = "纯净助手"
    return {key: label or key for key, label in labels.items()}


class _Avatar(QLabel):
    """圆形头像：有图用图，无图用色块 + 首字。"""

    def __init__(self, size: int = 44, parent=None):
        super().__init__(parent)
        self._size = size
        self.setFixedSize(size, size)
        self.setAlignment(Qt.AlignCenter)

    def set_entity(self, store, sa) -> None:
        p: Optional[Path] = store.avatar_path(sa.id) if store is not None else None
        if p is not None:
            pm = QPixmap(str(p))
            if not pm.isNull():
                self.setPixmap(
                    pm.scaled(self._size, self._size, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
                )
                self.setStyleSheet(f"border-radius: {self._size // 2}px;")
                return
        color = QColor(sa.color or "#7C3AED")
        if not color.isValid():
            color = QColor("#7C3AED")
        red, green, blue, _ = color.getRgb()
        initial = (sa.name or "?")[:1].upper()
        self.setText(initial)
        self.setStyleSheet(
            f"background: rgba({red}, {green}, {blue}, 34); color: {color.name()};"
            f"border: 1px solid rgba({red}, {green}, {blue}, 85);"
            f"border-radius: {self._size // 2}px; font-weight: 600;"
        )


class _Row(QFrame):
    """单条子代理行。"""

    editRequested = pyqtSignal(str)
    deleteRequested = pyqtSignal(str)

    def __init__(self, store, core, sa, parent=None, *, personas):
        super().__init__(parent)
        self.setObjectName("saRow")
        self.setStyleSheet(
            f"""
            QFrame#saRow {{ background: {Colors.CARD_BG.format(alpha=140)};
                           border: 1px solid {Colors.BORDER}; border-radius: 10px; }}
            QFrame#saRow:hover {{ border-color: {Colors.TEXT_ACCENT}; }}
            QFrame#saRow QLabel {{ background: transparent; border: none; }}
            """
        )
        h = QHBoxLayout(self)
        h.setContentsMargins(12, 10, 12, 10)
        h.setSpacing(12)

        avatar = _Avatar(44)
        avatar.set_entity(store, sa)
        h.addWidget(avatar)

        v = QVBoxLayout()
        v.setSpacing(2)
        title = QLabel(f"{sa.name or sa.id}")
        title.setTextFormat(Qt.PlainText)
        title.setWordWrap(True)
        title.setStyleSheet("font-weight: 600; font-size: 14px;")
        v.addWidget(title)

        sub = QLabel(sa.id)
        sub.setStyleSheet(
            f"color: {Colors.TEXT_MUTED}; background: transparent; border: none;"
            f"{get_font_family_css()} {font_size_css(11)};"
        )
        v.addWidget(sub)

        if sa.description:
            desc = QLabel(sa.description)
            desc.setTextFormat(Qt.PlainText)
            desc.setWordWrap(True)
            desc.setStyleSheet(
                f"color: {Colors.TEXT_SECONDARY}; background: transparent; border: none;"
                f"{get_font_family_css()} {font_size_css(12)};"
            )
            v.addWidget(desc)

        meta_bits = [f"人格 {personas.get(sa.yuan, sa.yuan)}"]
        if sa.model:
            meta_bits.append(f"模型 {sa.model}")
        selected_profile = sa.model_profile or sa.model_tier
        if selected_profile and (sa.executor or {}).get("kind", "builtin") == "builtin":
            meta_bits.append(f"模型档案 {selected_profile}")
        if sa.executor and sa.executor.get("kind", "builtin") != "builtin":
            meta_bits.append(f"外部执行器 {sa.executor.get('kind', '')}")
        meta = QLabel(" · ".join(meta_bits))
        meta.setTextFormat(Qt.PlainText)
        meta.setWordWrap(True)
        meta.setStyleSheet(
            f"color: {Colors.TEXT_MUTED}; background: transparent; border: none;"
            f"{get_font_family_css()} {font_size_css(11)};"
        )
        v.addWidget(meta)

        h.addLayout(v, 1)

        # 行内按钮必须显式上样式：原生 QPushButton 在深色主题下走系统调色板，
        # 不做 QSS 就是一块纯黑方块（见 tab 截图）。
        for text, sig, danger in (("编辑", self.editRequested, False), ("删除", self.deleteRequested, True)):
            btn = QPushButton(text)
            btn.setFixedHeight(28)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setStyleSheet(_btn_style(danger=danger))
            btn.clicked.connect(lambda _checked=False, s=sig: s.emit(sa.id))
            h.addWidget(btn)


class _Editor(MaskDialogBase):
    """新建 / 编辑子代理。

    视觉对齐「助手」页的弹窗（rename_dialog / 记忆分区弹窗）：半透明遮罩 +
    内容底圆角卡片 + 主题色主按钮。所有控件都显式上 QSS——插件没有全局样式表，
    裸 QPushButton / QLineEdit 会走系统调色板，深色主题下渲染成纯黑块。
    """

    saved = pyqtSignal()

    _INPUT_QSS = """
        LineEdit {{
            background: {bg};
            border: 1px solid {border};
            color: {text};
            padding: 4px 10px;
            border-radius: 6px;
            {font}
        }}
        LineEdit:focus {{ border-color: {accent}; }}
    """

    def __init__(self, store, core, existing=None, parent=None):
        super().__init__(parent)
        self._store = store
        self._core = core
        self._existing = existing
        self._avatar_bytes: Optional[bytes] = None
        self._avatar_ext: str = ""

        self.setShadowEffect(60, (0, 10), QColor(0, 0, 0, 100))
        self.setClosableOnMaskClicked(True)
        self.setDraggable(True)
        self.setMaskColor(QColor(0, 0, 0, 76))
        self.widget.setObjectName("saEditor")
        self.widget.setStyleSheet(
            f"""
            #saEditor {{
                background: {Colors.CONTENT_BG};
                border: 1px solid {Colors.BORDER};
                border-radius: 8px;
            }}
            #saEditor QLabel {{ background: transparent; border: none; }}
        """
        )

        v = QVBoxLayout(self.widget)
        v.setContentsMargins(20, 18, 20, 18)
        v.setSpacing(10)

        head = BodyLabel("编辑子代理" if existing else "新建子代理", self.widget)
        head.setStyleSheet(
            f"color: {Colors.TEXT_PRIMARY}; background: transparent;"
            f"{get_font_family_css()} {font_size_css(14)}; font-weight: 600;"
        )
        v.addWidget(head)

        input_qss = self._INPUT_QSS.format(
            bg=Colors.INPUT_BG_START,
            border=Colors.INPUT_BORDER,
            text=Colors.INPUT_TEXT,
            accent=Colors.INFO,
            font=f"{get_font_family_css()} {font_size_css(13)}",
        )

        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        v.addLayout(form)

        def _field(label: str, control: QWidget) -> QLabel:
            lab = QLabel(label, self.widget)
            lab.setStyleSheet(
                f"color: {Colors.TEXT_PRIMARY}; background: transparent; border: none;"
                f"{get_font_family_css()} {font_size_css(12)};"
            )
            lab.setBuddy(control)
            form.addRow(lab, control)
            return lab

        self.ed_name = LineEdit(self.widget)
        self.ed_name.setText(existing.name if existing else "")
        self.ed_name.setPlaceholderText("名字，如「代码审查员」")
        self.ed_name.setFixedHeight(34)
        self.ed_name.setStyleSheet(input_qss)
        _field("名字 *", self.ed_name)

        self.ed_desc = LineEdit(self.widget)
        self.ed_desc.setText(existing.description if existing else "")
        self.ed_desc.setPlaceholderText("它擅长什么、什么时候该找它（模型据此挑选）")
        self.ed_desc.setFixedHeight(34)
        self.ed_desc.setStyleSheet(input_qss)
        _field("描述 *", self.ed_desc)

        self.cb_persona = ComboBox(self.widget)
        for key, label in _persona_choices().items():
            self.cb_persona.addItem(label, userData=key)
        persona = existing.yuan if existing else "none"
        if self.cb_persona.findData(persona) < 0:
            self.cb_persona.addItem(f"{persona}（未找到）", userData=persona)
        self.cb_persona.setCurrentIndex(self.cb_persona.findData(persona))
        self.cb_persona.setFixedHeight(32)
        _field("人格", self.cb_persona)

        spec = (existing.executor or {}) if existing else {}
        kind = str(spec.get("kind") or "builtin").strip().lower() or "builtin"
        self.cb_executor = ComboBox(self.widget)
        self.cb_executor.addItem("内置模型", userData="builtin")
        for registered in subagent_executor_registry.SubAgentExecutorRegistry.get_instance().kinds():
            self.cb_executor.addItem(registered, userData=registered)
        if self.cb_executor.findData(kind) < 0:
            self.cb_executor.addItem(f"{kind}（插件未启用）", userData=kind)
        self.cb_executor.setCurrentIndex(self.cb_executor.findData(kind))
        self.cb_executor.setToolTip("启用外部执行器插件后，可在这里选择。")
        _field("执行器", self.cb_executor)

        self.ed_options = LineEdit(self.widget)
        self.ed_options.setStyleSheet(input_qss)
        self.ed_options.setPlaceholderText('例如 {"provider": "demo"}')
        options_label = _field("插件参数 (JSON)", self.ed_options)
        self.cb_tier = ComboBox(self.widget)
        for profile_id, label in _model_profile_choices():
            self.cb_tier.addItem(label, userData=profile_id)
        selected_profile = (existing.model_profile or existing.model_tier) if existing else ""
        if selected_profile and self.cb_tier.findData(selected_profile) < 0:
            self.cb_tier.addItem(f"{selected_profile}（档案不可用）", userData=selected_profile)
        self.cb_tier.setCurrentIndex(max(0, self.cb_tier.findData(selected_profile)))
        tier_label = _field("模型档案", self.cb_tier)
        self.cb_tier.setToolTip("开启模型档案后生效，单次派发可以覆盖。")

        options = {k: v for k, v in spec.items() if k != "kind"}

        # 切换执行器时保留各自的未保存参数，包括尚在编辑的 JSON。
        drafts = {kind: json.dumps(options, ensure_ascii=False) if options else ""}
        previous = None

        def select_executor():
            nonlocal previous
            if previous is not None:
                drafts[previous] = self.ed_options.text()
            selected = self.cb_executor.currentData()
            previous = selected
            self.ed_options.setVisible(selected != "builtin")
            options_label.setVisible(selected != "builtin")
            self.cb_tier.setVisible(selected == "builtin")
            tier_label.setVisible(selected == "builtin")
            self.ed_options.setText(drafts.get(selected, ""))

        self.cb_executor.currentIndexChanged.connect(select_executor)
        select_executor()

        self.ed_model = LineEdit(self.widget)
        self.ed_model.setText(existing.model if existing else "")
        self.ed_model.setPlaceholderText("留空使用默认模型，或填入模型 ID")
        self.ed_model.setToolTip("内置模型填写 供应商:模型，外部执行器填写插件支持的模型 ID")
        self.ed_model.setFixedHeight(34)
        self.ed_model.setStyleSheet(input_qss)
        _field("模型", self.ed_model)

        self.ed_steps = LineEdit(self.widget)
        self.ed_steps.setStyleSheet(input_qss)
        self.ed_steps.setPlaceholderText("留空使用执行策略默认值")
        self.ed_steps.setText(str(existing.steps) if existing and existing.steps is not None else "")
        _field("最大轮数", self.ed_steps)

        self.cb_perm = ComboBox(self.widget)
        for key, label in _PERMISSION_LABELS:
            self.cb_perm.addItem(label, userData=key)
        if existing:
            for i in range(self.cb_perm.count()):
                preset = self._core.PERMISSION_PRESETS.get(self.cb_perm.itemData(i)) or {}
                if preset == (existing.permission or {}):
                    self.cb_perm.setCurrentIndex(i)
                    break
            else:
                self.cb_perm.addItem("保留自定义规则", userData="custom")
                self.cb_perm.setCurrentIndex(self.cb_perm.count() - 1)
        self.cb_perm.setFixedHeight(32)
        _field("权限", self.cb_perm)

        av_lab = QLabel("头像", self.widget)
        av_lab.setStyleSheet(
            f"color: {Colors.TEXT_PRIMARY}; background: transparent; border: none;"
            f"{get_font_family_css()} {font_size_css(12)};"
        )
        v.addWidget(av_lab)
        av_row = QHBoxLayout()
        av_row.setSpacing(10)
        btn_av = _dialog_btn("选择头像…")
        btn_av.clicked.connect(self._pick_avatar)
        av_row.addWidget(btn_av)
        self.lb_av = QLabel("未选（默认色块头像）", self.widget)
        self.lb_av.setWordWrap(True)
        self.lb_av.setStyleSheet(
            f"color: {Colors.TEXT_MUTED}; background: transparent; border: none;"
            f"{get_font_family_css()} {font_size_css(11)};"
        )
        if existing is not None:
            try:
                cur = store.avatar_path(existing.id)
            except Exception:
                cur = None
            if cur is not None:
                self.lb_av.setText(f"当前：{cur.name}")
        av_row.addWidget(self.lb_av, 1)
        v.addLayout(av_row)

        self._err = QLabel("", self.widget)
        self._err.setWordWrap(True)
        self._err.setVisible(False)
        self._err.setStyleSheet(
            f"color: {Colors.ERROR}; background: transparent; border: none;{get_font_family_css()} {font_size_css(11)};"
        )
        v.addWidget(self._err)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        actions.addStretch()
        btn_cancel = _dialog_btn("取消")
        btn_cancel.clicked.connect(self.reject)
        actions.addWidget(btn_cancel)
        btn_ok = _dialog_btn("保存", primary=True)
        btn_ok.setDefault(True)
        btn_ok.clicked.connect(self._save)
        actions.addWidget(btn_ok)
        v.addLayout(actions)

        # 定尺寸并交给 MaskDialogBase 的 _hBoxLayout 居中（探针实测：
        # 不在布局里的 widget 会被摆到 (0,0)，必须留一个布局项或手动 move）。
        self.widget.setFixedWidth(460)
        self.widget.ensurePolished()
        self.widget.adjustSize()
        self._hBoxLayout.addWidget(self.widget, 0, Qt.AlignCenter)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.ed_name.setFocus()
        self.ed_name.selectAll()

    def _pick_avatar(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "选择头像", "", "图片 (*.png *.jpg *.jpeg *.webp *.svg)")
        if not path:
            return
        try:
            data = Path(path).read_bytes()
        except OSError as e:
            self._show_error(f"读取失败：{e}")
            return
        self._avatar_bytes = data
        self._avatar_ext = Path(path).suffix.lstrip(".").lower()
        self.lb_av.setText(Path(path).name)

    def _save(self) -> None:
        name = self.ed_name.text().strip()
        desc = self.ed_desc.text().strip()
        if not name:
            self._show_error("请填写子代理的名字", self.ed_name)
            return
        if not desc:
            self._show_error("请描述子代理擅长什么，方便模型分配任务", self.ed_desc)
            return
        self._show_error("")

        preset_key = self.cb_perm.currentData()
        permission = (
            self._existing.permission
            if self._existing is not None and preset_key == "custom"
            else self._core.PERMISSION_PRESETS[preset_key]
        )
        try:
            kind = self.cb_executor.currentData()
            executor = None
            if kind != "builtin":
                try:
                    options = json.loads(self.ed_options.text().strip() or "{}")
                except json.JSONDecodeError as exc:
                    self._show_error(f"插件参数格式有误，请检查第 {exc.colno} 列附近的 JSON", self.ed_options)
                    return
                if not isinstance(options, dict) or "kind" in options:
                    self._show_error("插件参数须为 JSON 对象，执行器类型请在上方选择", self.ed_options)
                    return
                executor = {"kind": kind, **options}
            steps = self.ed_steps.text().strip()
            if steps and (not steps.isdecimal() or int(steps) < 1):
                self._show_error("最大轮数请填写正整数，或留空使用默认值", self.ed_steps)
                return
            profile = self.cb_tier.currentData() or ""
            fields = dict(
                name=name,
                description=desc,
                yuan=self.cb_persona.currentData(),
                model=self.ed_model.text().strip(),
                permission=permission,
                steps=int(steps) if steps else None,
                executor=executor,
                model_profile="" if profile in MODEL_TIERS else profile,
                model_tier=profile if profile in MODEL_TIERS else "",
                avatar=(self._avatar_bytes, self._avatar_ext) if self._avatar_bytes is not None else None,
            )
            if self._existing is None:
                self._store.create(**fields)
            else:
                self._store.update(self._existing, **fields)
        except Exception as e:
            self._show_error(f"保存失败：{e}")
            return

        self.saved.emit()
        self.accept()

    def _show_error(self, message: str, field: LineEdit | None = None) -> None:
        """行内错误提示（与记忆分区弹窗同一做法，不靠 toast 漂浮）。"""
        self._err.setText(message)
        self._err.setVisible(bool(message))
        if field is not None:
            field.setFocus()
            field.selectAll()


class SubAgentPage(QWidget):
    """子代理管理面板（嵌在助手中心卡内，与「助手」页签互斥切换）。

    页签本身不滚动，仅清单滚动，保留顶部的新建与刷新按钮。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setProperty("transparentOverlay", True)
        self.setAutoFillBackground(False)
        self.setStyleSheet("background: transparent;")
        self._build()

    # ── 构建 ──

    def _build(self) -> None:
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 4, 0, 0)
        v.setSpacing(10)

        head = QHBoxLayout()
        self.hint = QLabel("为常用任务设置专门的助手，之后可以重复使用。")
        self.hint.setWordWrap(True)
        self.hint.setStyleSheet(
            f"color: {Colors.TEXT_MUTED}; background: transparent; border: none;"
            f"{get_font_family_css()} {font_size_css(12)};"
        )
        head.addWidget(self.hint, 1)

        self.btn_new = QPushButton("+ 新建")
        self.btn_new.setFixedHeight(30)
        self.btn_new.setCursor(Qt.PointingHandCursor)
        self.btn_new.setStyleSheet(_btn_style())
        self.btn_new.clicked.connect(self._on_create)
        head.addWidget(self.btn_new)

        self.btn_refresh = QPushButton("刷新")
        self.btn_refresh.setFixedHeight(30)
        self.btn_refresh.setCursor(Qt.PointingHandCursor)
        self.btn_refresh.setStyleSheet(_btn_style())
        self.btn_refresh.clicked.connect(self.reload)
        head.addWidget(self.btn_refresh)
        v.addLayout(head)

        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setStyleSheet(self.hint.styleSheet())
        self.status.hide()
        v.addWidget(self.status)

        self._scroll = SingleDirectionScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        rows = QWidget()
        self.list_box = QVBoxLayout(rows)
        self.list_box.setContentsMargins(0, 0, 6, 0)
        self.list_box.setSpacing(8)
        self.list_box.setAlignment(Qt.AlignTop)
        self._scroll.setWidget(rows)
        v.addWidget(self._scroll, 1)

        self.empty = QLabel()
        self.empty.setWordWrap(True)
        self.empty.setAlignment(Qt.AlignCenter)
        self.empty.setStyleSheet(
            f"color: {Colors.TEXT_MUTED}; background: transparent; border: none;"
            f"{get_font_family_css()} {font_size_css(12)}; padding: 20px 0;"
        )
        v.addWidget(self.empty, 1, Qt.AlignTop)

    # ── 数据 ──

    def rebuild_styles(self) -> None:
        """主题切换后重建行样式（Colors 是模块级快照，需重新取值）。"""
        self.reload()

    def _show_status(self, text: str) -> None:
        self.status.setTextFormat(Qt.PlainText)
        self.status.setText(text)
        self.status.show()

    def reload(self) -> None:
        self.status.hide()
        while self.list_box.count():
            item = self.list_box.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.deleteLater()

        store, core = _store()
        if store is None or core is None:
            self._scroll.hide()
            self.empty.setText("助手中心正在准备子代理列表，请稍后点击刷新。")
            self.empty.setVisible(True)
            return

        items = store.list()
        self._scroll.setVisible(bool(items))
        self.hint.setVisible(bool(items))
        if not items:
            self.empty.setText("点击「+ 新建」，或在对话中让助手创建子代理。")
        self.empty.setVisible(not items)
        personas = _persona_choices() if items else {}
        for sa in items:
            row = _Row(store, core, sa, self, personas=personas)
            row.editRequested.connect(lambda sid: self._on_edit(sid))
            row.deleteRequested.connect(lambda sid: self._on_delete(sid))
            self.list_box.addWidget(row)

    # ── 交互 ──

    def _on_create(self) -> None:
        store, core = _store()
        if store is None:
            self._show_status("实体库不可用，请稍后刷新重试。")
            return
        dlg = _Editor(store, core, None, self._host_window())
        dlg.saved.connect(self.reload)
        dlg.exec_()

    def _on_edit(self, sid: str) -> None:
        store, core = _store()
        if store is None:
            return
        sa = store.get(sid)
        if sa is None:
            return
        dlg = _Editor(store, core, sa, self._host_window())
        dlg.saved.connect(self.reload)
        dlg.exec_()

    def _on_delete(self, sid: str) -> None:
        store, _ = _store()
        if store is None:
            return
        sa = store.get(sid)
        if sa is None:
            return
        if not self._confirm(f"删除子代理「{sa.name or sa.id}」？\n目录会一并删除，无法恢复。"):
            return
        try:
            if not store.delete(sid):
                self.reload()
                self._show_status("该子代理已删除。")
                return
        except OSError as exc:
            self._show_status(f"删除失败：{exc}")
            return
        self.reload()
        self._show_status(f"已删除子代理「{sa.name or sa.id}」。")

    def _confirm(self, text: str) -> bool:
        """删除确认走宿主 ConfirmDialog（Mask 风格），不再用 QMessageBox 原生窗。"""
        from drifox_zero.sdk import ConfirmDialog

        ok = False

        def _yes() -> None:
            nonlocal ok
            ok = True

        dlg = ConfirmDialog(
            "确认删除",
            text,
            confirm_text="删除",
            cancel_text="取消",
            parent=self._host_window(),
        )
        dlg.confirmed.connect(_yes)
        dlg.exec_()
        return ok

    def _host_window(self) -> Any:
        """弹窗 parent：与「助手」页完全同一实现（window.host 能力）。

        不能直接取 ``active_main_widget()``：那是标签页的**内容控件**，
        MaskDialogBase 用 parent 尺寸铺遮罩，传内容控件会把弹窗/遮罩定位到
        对话区而不是整个窗口（用户看到的「弹窗出现在对话页」）。
        """
        return _dialog_parent() or self.window()
