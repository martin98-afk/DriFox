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

import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from loguru import logger
from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtGui import QColor, QPixmap
from PyQt5.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import BodyLabel, ComboBox, InfoBar, InfoBarPosition, LineEdit, MaskDialogBase

from app.plugins.sdk import Colors, font_size_css, get_font_family_css

from .overlays import _dialog_btn
from .sections import _btn_style, _host_window as _dialog_parent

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


def _persona_choices() -> List[str]:
    """可用人格 id（内置 + 用户自建）。

    走 manager 的 ``_core_persona()``：那里已带上自定义人格目录，
    直接 ``PersonaRegistry.get_instance()`` 会丢掉用户自建人格。
    """
    try:
        mod = sys.modules.get(_MANAGER_MODULE_NAME)
        if mod is None:
            raise RuntimeError("manager 未加载")
        mgr = mod.AssistantManager.get_instance()
        reg = mgr._core_persona().PersonaRegistry.get_instance()
        return [p.id for p in reg.list_all()]
    except Exception as e:
        logger.debug(f"[subagent_page] 人格列表回落默认: {e}")
        return ["none", "butter", "hanako", "ming", "viper", "build"]


def _toast(parent, text: str, ok: bool = True) -> None:
    try:
        fn = InfoBar.success if ok else InfoBar.warning
        fn("" if ok else "操作失败", text, duration=2500, position=InfoBarPosition.TOP_RIGHT, parent=parent)
    except Exception:
        pass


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
        color = sa.color or "#7C3AED"
        initial = (sa.name or "?")[:1].upper()
        self.setText(initial)
        self.setStyleSheet(
            f"background: {color}22; color: {color}; border: 1px solid {color}55;"
            f"border-radius: {self._size // 2}px; font-weight: 600;"
        )


class _Row(QFrame):
    """单条子代理行。"""

    editRequested = pyqtSignal(str)
    deleteRequested = pyqtSignal(str)
    runRequested = pyqtSignal(str)

    def __init__(self, store, core, sa, parent=None):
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
            desc.setWordWrap(True)
            desc.setStyleSheet(
                f"color: {Colors.TEXT_SECONDARY}; background: transparent; border: none;"
                f"{get_font_family_css()} {font_size_css(12)};"
            )
            v.addWidget(desc)

        meta_bits = [f"人格 {sa.yuan}"]
        if sa.model:
            meta_bits.append(f"模型 {sa.model}")
        if sa.executor:
            meta_bits.append(f"外部执行器 {sa.executor.get('kind', '')}")
        meta = QLabel(" · ".join(meta_bits))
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

        def _field(label: str, control: QWidget) -> QWidget:
            lab = QLabel(label, self.widget)
            lab.setStyleSheet(
                f"color: {Colors.TEXT_PRIMARY}; background: transparent; border: none;"
                f"{get_font_family_css()} {font_size_css(12)};"
            )
            v.addWidget(lab)
            v.addWidget(control)
            return control

        self.ed_name = LineEdit(self.widget)
        self.ed_name.setText(existing.name if existing else "")
        self.ed_name.setPlaceholderText("名字，如「代码审查员」")
        self.ed_name.setFixedHeight(34)
        self.ed_name.setStyleSheet(input_qss)
        _field("名字", self.ed_name)

        self.ed_desc = LineEdit(self.widget)
        self.ed_desc.setText(existing.description if existing else "")
        self.ed_desc.setPlaceholderText("它擅长什么、什么时候该找它（模型据此挑选）")
        self.ed_desc.setFixedHeight(34)
        self.ed_desc.setStyleSheet(input_qss)
        _field("描述", self.ed_desc)

        self.cb_persona = ComboBox(self.widget)
        self.cb_persona.addItems(_persona_choices())
        if existing:
            idx = self.cb_persona.findText(existing.yuan)
            if idx >= 0:
                self.cb_persona.setCurrentIndex(idx)
        self.cb_persona.setFixedHeight(32)
        _field("人格", self.cb_persona)

        self.ed_model = LineEdit(self.widget)
        self.ed_model.setText(existing.model if existing else "")
        self.ed_model.setPlaceholderText("模型 provider/id，留空跟随「子代理默认模型」设置")
        self.ed_model.setFixedHeight(34)
        self.ed_model.setStyleSheet(input_qss)
        _field("模型", self.ed_model)

        self.cb_perm = ComboBox(self.widget)
        for key, label in _PERMISSION_LABELS:
            self.cb_perm.addItem(label, userData=key)
        if existing:
            for i in range(self.cb_perm.count()):
                preset = self._core.PERMISSION_PRESETS.get(self.cb_perm.itemData(i)) or {}
                if preset == (existing.permission or {}):
                    self.cb_perm.setCurrentIndex(i)
                    break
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
            f"color: {Colors.ERROR}; background: transparent; border: none;"
            f"{get_font_family_css()} {font_size_css(11)};"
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
        self.widget.setFixedHeight(self.widget.sizeHint().height() + 24)
        self._hBoxLayout.addWidget(self.widget, 0, Qt.AlignCenter)

    def _pick_avatar(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "选择头像", "", "图片 (*.png *.jpg *.jpeg *.webp *.svg)"
        )
        if not path:
            return
        try:
            data = Path(path).read_bytes()
        except OSError as e:
            _toast(self, f"读取失败：{e}", ok=False)
            return
        self._avatar_bytes = data
        self._avatar_ext = Path(path).suffix.lstrip(".").lower()
        self.lb_av.setText(Path(path).name)

    def _save(self) -> None:
        name = self.ed_name.text().strip()
        desc = self.ed_desc.text().strip()
        if not name:
            self._show_error("名字必填")
            return
        if not desc:
            self._show_error("描述必填：模型靠它决定何时用这个子代理")
            return
        self._show_error("")

        preset_key = self.cb_perm.currentData()
        permission = dict(self._core.PERMISSION_PRESETS.get(preset_key) or {})

        try:
            if self._existing is None:
                sa = self._store.create(
                    name=name,
                    description=desc,
                    yuan=self.cb_persona.currentText(),
                    model=self.ed_model.text().strip(),
                    permission=permission,
                )
            else:
                sa = self._existing
                sa.name = name
                sa.description = desc
                sa.yuan = self.cb_persona.currentText()
                sa.model = self.ed_model.text().strip()
                sa.permission = permission
                self._store.save(sa)
        except Exception as e:
            self._show_error(f"保存失败：{e}")
            return

        if self._avatar_bytes and self._avatar_ext:
            self._store.save_avatar_bytes(sa.id, self._avatar_bytes, self._avatar_ext)

        self.saved.emit()
        self.accept()

    def _show_error(self, message: str) -> None:
        """行内错误提示（与记忆分区弹窗同一做法，不靠 toast 漂浮）。"""
        self._err.setText(message)
        self._err.setVisible(bool(message))


class SubAgentPage(QWidget):
    """子代理管理面板（嵌在助手中心卡内，与「助手」页签互斥切换）。

    宿主是 ``AssistantCardWidget``：外层已有滚动区，本控件不再自带
    QScrollArea，也不自带标题栏（页签本身就是标题）。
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
        self.hint = QLabel(
            "子代理可以被反复派发、续聊、关闭；这里建好的会出现在模型的可用清单里。"
        )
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

        self.list_box = QVBoxLayout()
        self.list_box.setSpacing(8)
        v.addLayout(self.list_box)

        self.empty = QLabel("还没有子代理。点「+ 新建」建一个，或让主代理在对话里用 subagent_create 建。")
        self.empty.setWordWrap(True)
        self.empty.setAlignment(Qt.AlignCenter)
        self.empty.setStyleSheet(
            f"color: {Colors.TEXT_MUTED}; background: transparent; border: none;"
            f"{get_font_family_css()} {font_size_css(12)}; padding: 20px 0;"
        )
        v.addWidget(self.empty)
        v.addStretch(1)

    # ── 数据 ──

    def rebuild_styles(self) -> None:
        """主题切换后重建行样式（Colors 是模块级快照，需重新取值）。"""
        self.reload()

    def reload(self) -> None:
        while self.list_box.count():
            item = self.list_box.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

        store, core = _store()
        if store is None or core is None:
            self.empty.setText("实体库不可用（助手中心未就绪）。")
            self.empty.setVisible(True)
            return

        items = store.list()
        self.empty.setVisible(not items)
        for sa in items:
            row = _Row(store, core, sa, self)
            row.editRequested.connect(lambda sid: self._on_edit(sid))
            row.deleteRequested.connect(lambda sid: self._on_delete(sid))
            self.list_box.addWidget(row)

    # ── 交互 ──

    def _on_create(self) -> None:
        store, core = _store()
        if store is None:
            _toast(self, "实体库不可用", ok=False)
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
            store.delete(sid)
        except OSError as exc:
            _toast(self, f"删除失败：{exc}", ok=False)
            return
        self.reload()
        _toast(self, "已删除")

    def _confirm(self, text: str) -> bool:
        """删除确认走宿主 ConfirmDialog（Mask 风格），不再用 QMessageBox 原生窗。"""
        from app.plugins.sdk import ConfirmDialog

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
