# -*- coding: utf-8 -*-
"""assistant_card.py — 助手中心主页面（full 容器浮动卡 · 单列滚动版）

复刻 openhanako AgentTab 的单列结构（DriFox 化）：

    ┌────────────────────────────────────┐
    │        ArcCardStack 助手选择区     │
    │   名称 + ★主助手 + 操作行（重命名等）  │
    │   基本信息（昵称 / 称呼 / 用户头像）      │
    │   关于 Ta（人格 chips 切换）          │
    │   记忆（全局 + 项目 + 日志）           │
    │   经验（工具型，模型自主维护）          │
    │   专属技能                          │
    └────────────────────────────────────┘

宿主契约：widget_class=AssistantCardWidget、refresh_style()（主题切换回调）。
"""

from __future__ import annotations

import threading
import uuid
from typing import List

from PyQt5.QtCore import Qt, QTimer, pyqtSignal
from PyQt5.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from drifox_zero.sdk import (
    InfoBar,
    InfoBarPosition,
    MaskDialogBase,
    SegmentedWidget,
    SingleDirectionScrollArea,
)

from loguru import logger

from drifox_zero.sdk import Colors, font_size_css
from drifox_zero.sdk import get_font_family_css

from assistant_hub_manager import AssistantManager

from .arc_stack import ArcCardStack
from .assistant_avatar import RoundAvatar
from .overlays import TextViewOverlay, _dialog_btn

CARD_ID = "assistant_hub"
from .rename_dialog import RenameDialog
from .sections import (
    AboutSection,
    ExperienceSection,
    MemorySection,
    PinnedSection,
    ProfileSection,
    ProjectSection,
    ToolAccessSection,
    _btn_style,
    _host_window,
)
from .snapshot_dialog import SnapshotDialog


def _caps(cap_id):
    """取某能力（无 ctx 场景统一走 sdk 的 caps_for，host 由宿主解析）。"""
    from drifox_zero.sdk import caps_for

    return caps_for(cap_id)


def _open_dialog(dlg) -> int:
    """统一弹窗入口：直接 exec_（对齐 plugin-marketplace 模式，零几何干预）。

    ⚠ 不要对 MaskDialog 做 setGeometry / widget.move：MaskDialogBase 的
    _hBox 布局是卡片位置的权威，手动干预会与布局互相覆盖导致卡片漂移。
    """
    return dlg.exec_()


def _confirm_dialog(parent, title: str, text: str, *, accept: str = "确定") -> bool:
    """统一 Mask 风格确认弹窗（替代 QMessageBox，系统字体+主题色）。parent 传 _host_window()。"""
    from PyQt5.QtGui import QColor

    class _Dialog(MaskDialogBase):
        def __init__(self):
            super().__init__(parent)
            self._yes = False
            self.setShadowEffect(60, (0, 10), QColor(0, 0, 0, 100))
            self.setClosableOnMaskClicked(True)
            self.setDraggable(True)
            self.setMaskColor(QColor(0, 0, 0, 76))
            self.widget.setObjectName("hubConfirm")
            self.widget.setStyleSheet(
                f"#hubConfirm {{ background: {Colors.CARD_BG_SOLID}; border: 1px solid {Colors.BORDER};"
                f"border-radius: 12px; }}"
            )
            v = QVBoxLayout(self.widget)
            v.setContentsMargins(24, 20, 24, 18)
            v.setSpacing(10)
            t = QLabel(title)
            t.setStyleSheet(
                f"color: {Colors.TEXT_PRIMARY}; background: transparent; border: none;"
                f"{get_font_family_css()} {font_size_css(14)}; font-weight: 600;"
            )
            v.addWidget(t)
            body = QLabel(text)
            body.setWordWrap(True)
            body.setStyleSheet(
                f"color: {Colors.TEXT_MUTED}; background: transparent; border: none;"
                f"{get_font_family_css()} {font_size_css(12)};"
            )
            v.addWidget(body)
            v.addStretch()
            row = QHBoxLayout()
            row.addStretch()
            cancel = _dialog_btn("取消")
            cancel.clicked.connect(self.reject)
            ok = _dialog_btn(accept, primary=True)
            ok.clicked.connect(self._yes_accept)
            row.addWidget(cancel)
            row.addWidget(ok)
            v.addLayout(row)
            # ⚠ MaskDialogBase 默认 _hBoxLayout.addWidget 无对齐参数 → widget
            # 被拉伸至 dialog 全屏（此前 setFixedSize 只是硬钳制侥幸正常）。
            # 显式 AlignCenter 让卡片按内容自适应并居中；勿 removeWidget（钉左上角）。
            self._hBoxLayout.addWidget(self.widget, 0, Qt.AlignCenter)
            # 宽度固定 420；高度按内容自适应（调用点均为显式换行的 2-3 行短句，sizeHint 高度准确）
            self.widget.setFixedWidth(420)
            self.widget.setFixedHeight(self.widget.sizeHint().height() + 40)

        def _yes_accept(self):
            self._yes = True
            self.accept()

    dlg = _Dialog()
    _open_dialog(dlg)
    return dlg._yes


def fill_prompt(prompt: str, *, window_id: str = "", from_card: bool = False) -> bool:
    """已有草稿时才询问。对话框期间可能切换会话或收到其他插件的输入。"""
    read = _caps("input.read")
    write = _caps("input.write")
    if read is None or write is None:
        raise RuntimeError("暂时无法访问对话输入框")
    draft = read(with_scope=True)
    if not draft["available"] or (window_id and draft["window_id"] != window_id):
        return False
    if draft["text"] != prompt and (draft["text"].strip() or draft["attachments"]):
        if not _confirm_dialog(
            _host_window(),
            "替换当前草稿？",
            "替换后可以撤销。附件会保留，消息不会自动发送。",
            accept="替换草稿",
        ):
            return False
        if read(with_scope=True) != draft:
            return False
    if from_card:
        from . import _hide_assistant_card

        _hide_assistant_card()
    if draft["text"] == prompt:
        write("", focus_only=True)
    else:
        write(prompt, preserve_mentions=True)
    return True


class _AssistantName(QLabel):
    """保留操作区宽度，名称太长时可悬停查看全文。"""

    def __init__(self):
        super().__init__()
        self.setTextFormat(Qt.PlainText)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)

    def setText(self, text):  # noqa: N802
        self.setToolTip(text)
        self.setAccessibleName(text)
        self._fit()

    def _fit(self):
        super().setText(self.fontMetrics().elidedText(self.accessibleName(), Qt.ElideRight, self.width()))

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        self._fit()


class AssistantCardWidget(QWidget):
    """助手中心主卡片（单列滚动页）。"""

    # 后台线程 → 主线程调度的唯一通道。
    # ⚠️ 不能用 QTimer.singleShot(0, fn)：Qt 的 singleShot 会在**调用方线程**
    # 创建 QSingleShotTimer，而 后台任务跑在纯 Python daemon 线程里
    # （没有 Qt 事件循环）→ 计时器永不触发 → 回调永不执行。
    # 信号 + QueuedConnection 会把调用投递到本 widget 所在线程（主线程）的事件循环。
    _main_thread_call = pyqtSignal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._mgr = AssistantManager.get_instance()
        self._active_aid: str = ""
        self._pending_bind = None
        self._main_thread_call.connect(self._run_on_main_thread, Qt.QueuedConnection)
        # ── 插件背景完全透明（对齐主程序对话区做法）──
        # 不叠加任何背景层：Tab 内嵌时由 #chatFrame 半透明面板透出。
        # transparentOverlay：声明覆盖层容器（CardContainer）不画面板底。
        self.setProperty("transparentOverlay", True)
        self.setAutoFillBackground(False)
        self.setStyleSheet("")
        self._build_ui()
        self._reload_all()

    def _run_on_main_thread(self, fn) -> None:
        """执行后台线程投递过来的 UI 回调（异常不外溢到 Qt 事件循环）。"""
        try:
            if callable(fn):
                fn()
        except Exception as e:
            logger.warning(f"[assistant_hub] 主线程回调异常: {e}")

    def set_context_provider(self, provider) -> None:
        """宿主拉模型接口：卡片存住 provider，需要时实时拉最新上下文。

        宿主 _build_card_context 会解析正确的窗口（dock 卡=归属窗口，
        全局卡=当前选中 tab），ctx["capabilities"] 是唯一可信窗口信息来源；
        实时调用还顺带刷新宿主 note_host 登记，不再有滞后窗口。
        """
        self._context_provider = provider

    def _ctx_caps_pool(self):
        """实时拉宿主 ctx 取能力池（宿主已按正确窗口绑定+裁剪，失败返回 None）。"""
        provider = getattr(self, "_context_provider", None)
        if not callable(provider):
            return None
        try:
            pool = (provider() or {}).get("capabilities")
            if pool is not None and "window.current" in pool:
                return pool
        except Exception as e:
            logger.debug(f"[assistant_hub] 实时拉能力池失败: {e}")
        return None

    # ══════════════════════════════════════════════════
    #  UI 构建
    # ══════════════════════════════════════════════════

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        # 0. 页签：助手 / 子代理。两页共用同一张卡，子代理不单独占标题栏 tab。
        self._pivot = SegmentedWidget()
        self._pivot.addItem(
            routeKey="assistant",
            text="助手",
            onClick=lambda: self._switch_page("assistant"),
        )
        self._pivot.addItem(
            routeKey="subagents",
            text="子代理",
            onClick=lambda: self._switch_page("subagents"),
        )
        outer.addWidget(self._pivot)

        self._page_stack = QStackedWidget()
        outer.addWidget(self._page_stack, 1)

        # ── 助手页（原有全部内容）──
        assistant_page = QWidget()
        assistant_page.setStyleSheet("background: transparent;")
        aid_v = QVBoxLayout(assistant_page)
        aid_v.setContentsMargins(0, 0, 0, 0)
        aid_v.setSpacing(0)
        self._page_stack.addWidget(assistant_page)

        scroll = SingleDirectionScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)

        # 1. 助手选择区：置顶固定（不随下方分区滚动）
        self._stack = ArcCardStack()
        self._stack.selectionChanged.connect(self._on_select)
        self._stack.createRequested.connect(self._on_create)
        aid_v.addWidget(self._stack)

        aid_v.addWidget(scroll, 1)

        # 内容容器透明（对齐主程序对话区 chat_container 做法）
        content = QWidget()
        content.setStyleSheet("background: transparent;")
        self._content_v = QVBoxLayout(content)
        self._content_v.setContentsMargins(24, 8, 24, 20)
        self._content_v.setSpacing(12)

        inner = QWidget()
        # 内容最大宽度：主窗口够宽时展开到上限，不够宽则自适应（无横向滚动）
        inner.setMaximumWidth(1000)
        self._inner_v = QVBoxLayout(inner)
        self._inner_v.setContentsMargins(0, 0, 0, 0)
        self._inner_v.setSpacing(12)

        # 2. 名称行：头像/名字（左）· 设为主助手/删除（右）；改名走基本信息输入框
        name_row = QHBoxLayout()
        name_row.setSpacing(10)
        self._avatar = RoundAvatar(size=44, text="?", color="#7C3AED", parent=self)
        self._avatar.setToolTip("头像跟随人格，切换人格自动更换")
        name_row.addWidget(self._avatar)
        self._name_label = _AssistantName()
        self._name_label.setStyleSheet(
            f"color: {Colors.TEXT_PRIMARY}; background: transparent; border: none;"
            f"{get_font_family_css()} {font_size_css(20)}; font-weight: 700;"
        )
        name_row.addWidget(self._name_label, 1)
        # 主助手星标：仅色点+tooltip，不做胶囊徽章
        self._primary_badge = QLabel("★")
        self._primary_badge.setToolTip("主助手")
        self._primary_badge.setStyleSheet(
            f"color: {Colors.TEXT_ACCENT}; background: transparent; border: none;"
            f"{get_font_family_css()} {font_size_css(14)};"
        )
        self._primary_badge.hide()
        name_row.insertWidget(1, self._primary_badge)
        for text, handler, danger in (
            ("设为主助手", self._on_set_primary, False),
            ("删除此助手", self._on_delete, True),
        ):
            btn = QPushButton(text)
            btn.setFixedHeight(30)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setStyleSheet(_btn_style(danger=danger))
            btn.clicked.connect(handler)
            name_row.addWidget(btn)
            if text == "设为主助手":
                self._set_primary_btn = btn  # 已是主助手时隐藏
            else:
                self._delete_btn = btn  # 主助手时隐藏
        self._inner_v.addLayout(name_row)

        # 3-6. 分区
        self._profile = ProfileSection()
        self._profile.saveRequested.connect(self._on_profile_save)
        self._profile.userAvatarPicked.connect(self._on_user_avatar_picked)
        self._profile.userAvatarCleared.connect(self._on_user_avatar_cleared)
        self._inner_v.addWidget(self._profile)

        self._about = AboutSection(self._persona_items(), "")
        self._about.personaChangeRequested.connect(self._on_persona_change)
        self._about.createPersonaRequested.connect(self._on_create_persona)
        self._inner_v.addWidget(self._about)

        self._tool_access = ToolAccessSection()
        self._tool_access.modeChangeRequested.connect(self._on_tool_access_change)
        self._inner_v.addWidget(self._tool_access)

        self._project = ProjectSection()
        self._project.toggleNotes.connect(self._on_project_notes_toggle)
        self._project.toggleContext.connect(self._on_project_context_toggle)
        self._project.toggleSkills.connect(self._on_project_skills_toggle)
        self._inner_v.addWidget(self._project)

        self._pinned = PinnedSection()
        self._pinned.pinAddRequested.connect(self._on_pin_add)
        self._pinned.pinEdited.connect(self._on_pin_edit)
        self._pinned.pinDeleteRequested.connect(self._on_pin_delete)
        self._inner_v.addWidget(self._pinned)

        self._memory = MemorySection()
        self._memory.toggleMemory.connect(self._on_memory_toggle)
        self._memory.viewGlobal.connect(self._on_view_global)
        self._memory.viewProject.connect(self._on_view_project)
        self._memory.viewDaily.connect(self._on_view_daily)
        self._memory.searchRequested.connect(self._on_search_memory)
        self._memory.clearAll.connect(self._on_clear_all)
        self._memory.limitsChanged.connect(self._on_memory_limits)
        self._memory.sectionsChanged.connect(self._on_memory_sections_changed)
        self._memory.seedSectionsRequested.connect(self._on_memory_seed_sections)
        self._memory.toneRatioChanged.connect(self._on_memory_tone_changed)
        self._memory.organizeRequested.connect(self._on_memory_organize)
        self._memory.viewSection.connect(self._on_view_section)
        self._memory.restoreRequested.connect(self._on_restore_memory)
        self._memory.migrateRequested.connect(self._on_migrate_memory)
        self._memory.dismissDriftRequested.connect(self._on_dismiss_drift)
        self._inner_v.addWidget(self._memory)

        self._experience = ExperienceSection()
        self._experience.toggleExperience.connect(self._on_experience_toggle)
        self._experience.viewCategory.connect(self._on_view_experience)
        self._experience.deleteCategoryRequested.connect(self._on_experience_delete)
        self._experience.consolidateRequested.connect(self._on_experience_consolidate)
        self._experience.refreshRequested.connect(self._on_experience_refresh)
        self._inner_v.addWidget(self._experience)

        self._inner_v.addStretch(1)

        center = QHBoxLayout()
        # stretch=1：内容区优先吃满剩余宽度；被 maxW(1400) 钳制后
        # 剩余空间由布局两端均分 → 窗口够宽时内容区恰好 1400 且居中。
        # （旧写法 addStretch+addWidget(inner) 无 stretch：inner 只拿 sizeHint
        #   ~412px，maxW 永远够不到 —— 配置区"很窄"的根因）
        center.addWidget(inner, 1)
        self._content_v.addLayout(center, 1)
        scroll.setWidget(content)
        # 透明背景：scroll 与内容容器都显式透明（viewport palette 底是插件内
        # 白色面板的根因，原生 QScrollArea 的后代选择器盖不住它）
        scroll.viewport().setAutoFillBackground(False)
        content.setAutoFillBackground(False)
        scroll.setStyleSheet("background: transparent; border: none;")

        # ── 子代理页（与助手页同卡互斥，仅列表区域滚动）──
        try:
            from .subagent_page import SubAgentPage

            sub_page = QWidget()
            sub_page.setStyleSheet("background: transparent;")
            sub_v = QVBoxLayout(sub_page)
            sub_v.setContentsMargins(24, 8, 24, 20)
            sub_v.setSpacing(0)

            sub_inner = QWidget()
            sub_inner.setMaximumWidth(1000)
            sub_iv = QVBoxLayout(sub_inner)
            sub_iv.setContentsMargins(0, 0, 0, 0)
            sub_iv.setSpacing(0)
            self._subagent_page = SubAgentPage()
            sub_iv.addWidget(self._subagent_page, 1)

            sub_center = QHBoxLayout()
            sub_center.addWidget(sub_inner, 1)
            sub_v.addLayout(sub_center, 1)
            self._page_stack.addWidget(sub_page)
        except Exception as e:
            logger.warning(f"[assistant_hub] 子代理面板加载失败: {e}")
            self._subagent_page = None

        self._pivot.setCurrentItem("assistant")
        self._page_stack.setCurrentIndex(0)

    def _switch_page(self, key: str) -> None:
        """页签切换：助手(0) / 子代理(1)。"""
        self._pivot.setCurrentItem(key)
        if key == "subagents" and self._page_stack.count() > 1:
            self._page_stack.setCurrentIndex(1)
            page = getattr(self, "_subagent_page", None)
            if page is not None:
                try:
                    page.reload()
                except Exception as e:
                    logger.debug(f"[assistant_hub] 子代理页刷新失败: {e}")
        else:
            self._page_stack.setCurrentIndex(0)

    # ══════════════════════════════════════════════════
    #  数据绑定
    # ══════════════════════════════════════════════════

    def _persona_items(self) -> List[dict]:
        try:
            reg = self._mgr.persona_registry()
            items = []
            for p in reg.list_all():
                ap = reg.avatar_path(p.id)
                if p.id == "none":
                    # 「无」= 纯净助手，作为普通人格卡片参与选择（不再单独横幅）
                    items.append(
                        {
                            "id": "none",
                            "name": "纯净助手",
                            "description": "不附加人格底座",
                            "tag": "",
                            "avatar_path": str(ap or ""),
                        }
                    )
                    continue
                items.append(
                    {
                        "id": p.id,
                        "name": p.name,
                        "description": p.description,
                        "tag": p.tag,
                        "avatar_path": str(ap or ""),
                    }
                )
            return items
        except Exception:
            return []

    def refresh_personas_only(self) -> None:
        """人格热刷新（只刷 chips 行与 tag 渲染器，不动编辑器绑定）。

        persona-creator 技能写盘 personas/<id>/persona.md 后，切到
        助手中心（showEvent）即生效，无需重启；幂等可重复调用。
        """
        try:
            self._mgr.persona_registry().reload()
            from . import refresh_persona_tag_renderers

            refresh_persona_tag_renderers()
            self._about.rebuild_chips(self._persona_items())
            a = self._mgr.get(self._active_aid)
            if a:
                self._about.set_persona(a.yuan)
        except Exception:
            pass

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self.refresh_personas_only()
        # 全局卡切 tab 时宿主按 per-tab 可见性做 hide/show：唤出即刷新记忆
        # 状态行，workdir 跟随当前选中 tab（与「查看」按钮的实时语义一致）
        if self._active_aid and self._pending_bind is None:
            self._refresh_memory(self._active_aid)

    def _persona_save_dir(self) -> str:
        """用户自建人格落盘目录（<app_data>/assistant_hub/personas），拿不到返回空串。"""
        try:
            return str(self._mgr.persona_registry().user_dir)
        except Exception as e:
            logger.warning(f"[assistant_hub] 定位人格目录失败: {e}")
            return ""

    def _on_create_persona(self) -> None:
        """新建人格：关闭助手中心 → 跳回对话 → 输入框填入 /persona-creator。

        落盘目录作为技能参数一并传入：技能是 LLM 执行的，让它自己算 app_data
        路径在打包版（bash 里的 python 可能 import 不到 app）会算错，
        而这里拿到的 user_dir 恒为绝对路径。
        """
        target = self._persona_save_dir()
        prompt = f"/persona-creator 落盘目录：{target}" if target else "/persona-creator"
        self._offer_prompt(prompt)

    def _offer_prompt(self, prompt: str) -> None:
        try:
            fill_prompt(prompt, from_card=True)
        except Exception as e:
            self._notify_error(f"无法填入提示词：{e}")

    def _reload_all(self, select_aid: str = "") -> None:
        # 助手可能由技能直接写盘创建：先按根目录 mtime 增量重载
        self._mgr.ensure_fresh()
        self.refresh_personas_only()
        assistants = self._mgr.list_assistants()
        self._stack.set_assistants(
            [
                {
                    "id": a.id,
                    "name": a.name or a.id,
                    "color": a.color,
                    "avatar_path": str(self._mgr.assistant_avatar_path(a.id) or ""),
                }
                for a in assistants
            ]
        )
        primary = next((a.id for a in assistants if a.primary), "")
        self._stack.set_primary(primary)
        if select_aid and self._mgr.has(select_aid):
            self._bind_editor(select_aid)
        elif self._active_aid and self._mgr.has(self._active_aid):
            self._bind_editor(self._active_aid)
        elif assistants:
            self._bind_editor(assistants[0].id)
        else:
            self._show_empty()

    def _show_empty(self) -> None:
        self._pending_bind = None
        self._active_aid = ""
        self._name_label.setText("(无助手)")
        self._avatar.set_text("?")

    def _bind_editor(self, aid: str) -> None:
        # 保存信号按当前助手落盘，切换前先提交输入，避免延迟回调丢失改名或写到另一助手。
        self._profile.flush_pending_save()
        a = self._mgr.get(aid)
        if not a:
            return
        self._active_aid = aid
        self._profile.bind(a.name or a.id, a.user_addressing or self._mgr.user_name())
        # 选中仅加载编辑器（记忆/经验/置顶数据源均显式传 aid）；
        # 全局身份只看主助手，@提及是会话级临时切换
        ap = self._mgr.assistant_avatar_path(aid)
        self._avatar.set_text(a.name or a.id)
        self._avatar.set_color(a.color)
        self._avatar.set_image(str(ap) if ap else None)
        self._name_label.setText(a.name or a.id)
        self._primary_badge.setVisible(a.primary)
        self._set_primary_btn.setVisible(not a.primary)
        self._delete_btn.setVisible(not a.primary)
        self._stack.set_selected(aid)

        aid_capture = aid
        # 构造、主题补刷和连续切换助手可能在同一拍排队，只加载最后一次选择。
        self._pending_bind = token = object()

        def _do_bind() -> None:
            if self._pending_bind is not token:
                return
            self._pending_bind = None
            mgr = self._mgr
            shown = mgr.display_user_avatar_path(aid_capture)
            self._profile.set_user_avatar(shown, a.user_addressing or mgr.user_name())
            self._about.set_persona(a.yuan)
            self._project.set_notes(a.project_notes_enabled)
            self._project.set_context_enabled(a.project_context_enabled)
            self._project.set_skills(a.project_skills_enabled)
            self._memory.set_memory_enabled(a.memory_enabled)
            self._memory.set_limits(a.global_memory_max_chars, a.project_memory_max_chars)
            self._apply_memory_sections(aid_capture)
            self._memory.set_tone_ratio(mgr.memory_tone_ratio(aid_capture))
            self._memory.set_section_quotas(mgr.memory_section_quotas(aid_capture))
            self._pinned.reload_pins(mgr.read_pinned(aid_capture))
            self._refresh_memory(aid_capture)
            self._experience.set_enabled(a.experience_enabled)
            self._experience.reload_categories(mgr.experience_list(aid_capture))
            self._tool_access.set_mode(a.tool_access)

        QTimer.singleShot(0, _do_bind)

    def _memory_status(self, aid: str) -> str:
        """记忆用量摘要：上限内联（全局 1469/4000），不含健康段（后者单独给）。"""
        try:
            wd = self._mgr._current_workdir(self._ctx_caps_pool())
            lims = self._mgr.memory_max_chars(aid)
            g = len((self._mgr.read_global_memory(aid) or "").strip())
            p = len((self._mgr.read_project_memory(aid, wd) or "").strip()) if wd else 0
            days = len(self._mgr.list_daily(aid, wd, limit=999)) if wd else 0
            if not g and not p and not days:
                return "暂无记忆"
            parts = [f"全局 {g}/{lims['global']}", f"项目 {p}/{lims['project']}"]
            if days:
                parts.append(f"日志 {days} 天")
            return " · ".join(parts)
        except Exception:
            return "暂无记忆"

    def _refresh_memory(self, aid: str) -> None:
        """记忆状态 + 健康行统一刷新（状态字数 + 健康/漂移）。"""
        self._memory.set_status(self._memory_status(aid))
        try:
            self._memory.set_health(self._mgr.memory_health(aid, self._mgr._current_workdir(self._ctx_caps_pool())))
        except Exception:
            self._memory.set_health(None)

    def _on_restore_memory(self) -> None:
        if not self._active_aid:
            return
        dlg = SnapshotDialog(
            self._mgr,
            self._active_aid,
            self._mgr._current_workdir(self._ctx_caps_pool()),
            parent=_host_window() or self.window(),
        )
        dlg.restored.connect(lambda: self._refresh_memory(self._active_aid))
        _open_dialog(dlg)

    def _on_migrate_memory(self, old_wd: str) -> None:
        if not self._active_aid or not old_wd:
            return
        wd = self._mgr._current_workdir(self._ctx_caps_pool())
        if not wd:
            self._notify_error("当前没有设置工作目录")
            return
        r = self._mgr.migrate_project_memory(self._active_aid, old_wd, wd)
        if r.get("ok"):
            self._refresh_memory(self._active_aid)
            self._notify(f"已迁移 {len(r.get('moved') or [])} 个记忆文件")
        else:
            self._notify_error(f"迁移失败: {r.get('error')}")

    def _on_dismiss_drift(self, old_wd: str) -> None:
        if not self._active_aid or not old_wd:
            return
        self._mgr.dismiss_workdir_drift(self._active_aid, old_wd)
        self._refresh_memory(self._active_aid)

    # ══════════════════════════════════════════════════
    #  选择 / 创建 / 删除 / 主助手 / 重命名
    # ══════════════════════════════════════════════════

    def _on_select(self, aid: str) -> None:
        if aid and self._mgr.has(aid):
            self._bind_editor(aid)

    def _on_create(self) -> None:
        dlg = RenameDialog(
            title="新建助手",
            hint="输入助手名称（例如：小助手 / 翻译官 / 代码审查员）：",
            default="",
            parent=_host_window() or self.window(),
        )
        dlg.confirmed.connect(self._do_create)
        _open_dialog(dlg)

    def _do_create(self, name: str) -> None:
        a = self._mgr.create(name=name)
        self._reload_all(select_aid=a.id)
        self._notify(f"助手「{a.name}」已创建")

    def _on_delete(self) -> None:
        if not self._active_aid:
            return
        a = self._mgr.get(self._active_aid)
        if not a or a.primary:  # 主助手不可删除
            return
        ret = _confirm_dialog(
            _host_window() or self.window(),
            "删除助手",
            f"确定删除助手「{a.name}」？\n其身份、提示词、记忆、头像将一并删除。\n（该操作不可撤销）",
        )
        if not ret:
            return
        if self._mgr.delete(a.id):
            self._active_aid = ""
            self._reload_all()
            self._notify(f"助手「{a.name}」已删除")
        else:
            self._notify_error("至少保留一个助手，无法删除")

    def _on_set_primary(self) -> None:
        if not self._active_aid:
            return
        if self._mgr.set_primary(self._active_aid):
            self._reload_all(select_aid=self._active_aid)
            self._notify("已设为主助手（全会话生效）")

    # ══════════════════════════════════════════════════
    #  基本信息 / 关于 Ta
    # ══════════════════════════════════════════════════

    def _on_profile_save(self, name: str, addressing: str) -> None:
        """基本信息实时保存（对话模型跟随系统当前配置，不再持久化覆盖）。"""
        a = self._mgr.get(self._active_aid)
        if not a:
            return
        changed = False
        if name and name != a.name:
            a.name = name
            changed = True
        if a.model:  # 历史遗留的对话模型覆盖一并清除，避免旧值暗中生效
            a.model = ""
            changed = True
        if a.user_addressing != addressing:
            a.user_addressing = addressing
            changed = True
        if not changed:
            return
        self._mgr.update(a)
        self._mgr._invalidate_session_prompt_caches()
        self._clear_identity_cache()  # 称呼/名字变更后新消息立即用新身份（会话级缓存失效）
        # 轻量更新显示（不整页 reload，避免打断节流保存中的编辑）
        if name:
            self._name_label.setText(name)
            self._avatar.set_text(name)
            self._stack.set_name(a.id, name)

    # ══════════════════════════════════════════════════
    #  用户头像（消息身份行显示）
    # ══════════════════════════════════════════════════

    def _on_user_avatar_picked(self, data: bytes, ext: str) -> None:
        """用户头像选中（预置库复制 / 本地上传统一走 bytes 落盘）。"""
        a = self._mgr.get(self._active_aid)
        if not a:
            return
        path = self._mgr.save_user_avatar_from_bytes(a.id, data, ext)
        self._profile.set_user_avatar(str(path) if path else None, a.user_addressing or self._mgr.user_name())
        self._clear_identity_cache()
        self._notify("用户头像已更新，下一条消息生效")

    def _on_user_avatar_cleared(self) -> None:
        """恢复默认用户头像（色块 + 首字母）。"""
        a = self._mgr.get(self._active_aid)
        if not a:
            return
        self._mgr.clear_user_avatar(a.id)
        # 恢复默认 = 落回显示链回落（色块首字母）
        self._profile.set_user_avatar(
            self._mgr.display_user_avatar_path(a.id), a.user_addressing or self._mgr.user_name()
        )
        self._clear_identity_cache()
        self._notify("已恢复默认用户头像，下一条消息生效")

    @staticmethod
    def _clear_identity_cache() -> None:
        """清主程序消息身份缓存：称呼/头像变更后新消息立即用新身份。"""
        try:
            from drifox_zero.sdk import clear_cache

            clear_cache()
        except Exception as e:
            logger.debug(f"[assistant_hub] 清理身份缓存失败: {e}")

    def _on_persona_change(self, pid: str) -> None:
        """切换人格：只改 yuan 字段落盘，人格本身只读（新增走 persona-creator 技能）。"""
        a = self._mgr.get(self._active_aid)
        if not a or a.yuan == pid:
            return
        a.yuan = pid
        self._mgr.update(a)
        self._mgr._invalidate_session_prompt_caches()
        self._about.set_persona(pid)
        # 头像跟随人格：刷新编辑区头像与弧形卡（显示链：人格头像 → 助手自有头像）
        ap = self._mgr.assistant_avatar_path(a.id)
        self._avatar.set_image(str(ap) if ap else None)
        self._stack.set_avatar(a.id, str(ap) if ap else "")
        persona = self._mgr.persona_registry().get(pid)
        name = "纯净助手" if pid == "none" else (persona.name if persona else pid)
        self._notify(f"已切换为「{name}」")

    # ══════════════════════════════════════════════════
    #  记忆
    # ══════════════════════════════════════════════════

    def _on_project_notes_toggle(self, on: bool) -> None:
        a = self._mgr.get(self._active_aid)
        if not a:
            return
        a.project_notes_enabled = bool(on)
        self._mgr.update(a)
        self._mgr._invalidate_session_prompt_caches()

    def _on_project_context_toggle(self, on: bool) -> None:
        a = self._mgr.get(self._active_aid)
        if not a:
            return
        a.project_context_enabled = bool(on)
        self._mgr.update(a)
        self._mgr._invalidate_session_prompt_caches()

    def _on_project_skills_toggle(self, on: bool) -> None:
        a = self._mgr.get(self._active_aid)
        if not a:
            return
        a.project_skills_enabled = bool(on)
        self._mgr.update(a)
        self._mgr._invalidate_session_prompt_caches()

    def _on_memory_toggle(self, on: bool) -> None:
        a = self._mgr.get(self._active_aid)
        if not a:
            return
        a.memory_enabled = bool(on)
        self._mgr.update(a)
        self._mgr._invalidate_session_prompt_caches()
        self._memory.setEnabled_all(bool(on))

    def _apply_memory_sections(self, aid: str) -> None:
        """按磁盘现状重建分区卡片（带「已用 / 配额」角标）。

        直接调 set_sections 会丢字数：卡片角标需要 usage/quotas 两份数据，
        统一从这里取盘上值，避免各处自己拼参数。
        """
        try:
            self._memory.set_sections(
                self._mgr.memory_sections(aid),
                self._mgr.memory_section_chars(aid),
                self._mgr.memory_section_quotas(aid),
            )
        except Exception as e:
            logger.warning(f"[assistant_hub] 刷新分区卡片失败: {e}")

    def _on_memory_seed_sections(self) -> None:
        """恢复默认分区（用户把分区全删光后的重来入口）。"""
        if not self._active_aid:
            return
        default = self._mgr.default_memory_sections()
        self._on_memory_sections_changed(default)
        self._apply_memory_sections(self._active_aid)

    def _on_memory_sections_changed(self, sections: list) -> None:
        """分区定义变更：落盘（改名时同步改写 MEMORY.md 旧标题）+ 刷新状态。"""
        if not self._active_aid:
            return
        aid = self._active_aid
        r = self._mgr.set_memory_sections(aid, sections)
        if not r.get("ok"):
            self._notify_error(f"分区保存失败：{r.get('error')}")
            self._apply_memory_sections(aid)
            return
        renamed = r.get("renamed") or []
        if renamed:
            self._notify(f"分区已更新，全局记忆标题同步改名：{'、'.join(renamed)}")
        else:
            self._notify(f"分区已更新（{r.get('count', 0)} 个）")
        # 增删分区会改变同侧平分，卡片角标与标题行摘要都要跟着刷
        self._apply_memory_sections(aid)
        self._memory.set_section_quotas(self._mgr.memory_section_quotas(aid))

    def _on_memory_limits(self, global_chars: int, project_chars: int) -> None:
        """记忆字符上限变更：存助手配置（工具拦截/注入截断即时生效）。"""
        a = self._mgr.get(self._active_aid)
        if not a:
            return
        changed = a.global_memory_max_chars != global_chars or a.project_memory_max_chars != project_chars
        a.global_memory_max_chars = int(global_chars)
        a.project_memory_max_chars = int(project_chars)
        if changed:
            self._mgr.update(a)
            # 上限数字写在记忆说明书里（system prompt 的一部分），改了必须重建
            self._mgr._invalidate_session_prompt_caches()
            self._refresh_memory(self._active_aid)

    def _on_memory_tone_changed(self, ratio: int) -> None:
        """理性/感性天平：只落盘 + 刷新 UI 摘要。

        故意不失效 system prompt 缓存：配额与分区规则已被移出 system prompt
        （改由 memory_read(scope=sections) 按需给），这里重建只会白白废掉
        服务端前缀缓存，模型又看不到任何变化。
        """
        if not self._active_aid:
            return
        r = self._mgr.set_memory_tone_ratio(self._active_aid, ratio)
        if not r.get("ok"):
            self._notify_error(f"配比保存失败：{r.get('error')}")
            return
        self._memory.set_section_quotas(self._mgr.memory_section_quotas(self._active_aid))

    # 整理记忆：交给对话里的模型按当前分区与配额重排。
    # 走对话而非后台 LLM 调用，用户可看到过程、可中断、可追加要求。
    #
    # 来源纪律（用户 2026-11-06 明确要求）：system prompt 不是用户说的话。
    # 记忆只能从「工作日志」和「用户在对话里亲口说的/做过的事」提炼；
    # 从人格设定、AGENTS.md、技能文档反推属于自我循环，会让记忆越长越像正确的废话。
    _ORGANIZE_PROMPT = (
        "请整理我的全局记忆。素材来源只有两个：**工作日志**，和**我在对话里亲口说过/做过的事**。\n"
        "system prompt、人格设定、AGENTS.md、技能说明都不是我说的话，禁止拿它们当记忆来源。\n"
        "\n"
        "1. 取材：memory_read(scope=daily) 读近期日志（长日志可按 search / summary_only 过滤）；"
        "memory_read(scope=sections) 拿分区定义、每区配额与现有条目序号\n"
        "2. 核对：现有每条能不能对应到某天日志（已蒸馏的也能读）或某段对话？"
        "对不上的先看项目 MEMORY.md——沉淀过也算有依据；"
        "仍无依据、只是听起来合理或从系统提示抄来的，删掉。过时或被实践推翻的也删\n"
        "3. 归属：改变做事方式的进理性区，改变你对我、或对你自己位置的看法的进感性区；"
        "按「改变什么」分类，不按话题\n"
        "4. 合并：同一意思合成一条；感性区禁形容词标签（「用户喜欢简洁」），必须写成「具体行为 + 你的解读」\n"
        "5. 压缩：按配额删，宁可留白也不凑数；超配额用 mode=delete 删具体条目，别整篇重写\n"
        "6. 写回：memory_write(scope=global, mode=replace, base=...) 先 dry_run=true 验格式，过了再真写\n"
        "7. 汇报：删了哪些（及为什么）、合并了哪些、各区现在几条"
    )

    def _on_memory_organize(self) -> None:
        if self._active_aid:
            self._offer_prompt(self._ORGANIZE_PROMPT)

    def _reload_pinned(self, aid: str) -> None:
        """写盘后回刷置顶列表：UI 永远以盘上数据为准（增删改即时可见）。"""
        self._pinned.reload_pins(self._mgr.read_pinned(aid))

    def _on_pin_add(self, text: str) -> None:
        aid = self._active_aid
        if not aid:
            return
        items = self._mgr.read_pinned(aid)
        items.append((f"pin-{uuid.uuid4().hex[:12]}", text))
        self._mgr.write_pinned(aid, items)
        self._reload_pinned(aid)

    def _on_pin_edit(self, pid: str, text: str) -> None:
        aid = self._active_aid
        if not aid or not text:
            return  # 空内容忽略，避免误清
        items = [(p, text if p == pid else c) for p, c in self._mgr.read_pinned(aid)]
        self._mgr.write_pinned(aid, items)

    def _on_pin_delete(self, pid: str) -> None:
        aid = self._active_aid
        if not aid:
            return
        items = list(self._mgr.read_pinned(aid))
        content = next((c for p, c in items if p == pid), "")
        preview = content if len(content) <= 30 else content[:30] + "…"
        if not _confirm_dialog(
            _host_window() or self.window(),
            "删除人工提示",
            f"确定删除「{preview}」？\n该操作不可撤销。",
        ):
            return
        self._mgr.write_pinned(aid, [(p, c) for p, c in items if p != pid])
        self._reload_pinned(aid)

    def _on_search_memory(self) -> None:
        if not self._active_aid:
            return
        from .memory_search import MemorySearchDialog

        wd = self._mgr._current_workdir(self._ctx_caps_pool())
        _open_dialog(MemorySearchDialog(self._mgr, self._active_aid, wd, parent=_host_window() or self.window()))

    def _on_view_global(self) -> None:
        """查看全局记忆（跨项目 MEMORY.md）。"""
        if not self._active_aid:
            return
        text = self._mgr.read_global_memory(self._active_aid)
        paths = self._mgr.memory_paths(self._active_aid)
        title = f"全局记忆 · {paths.get('global', '')}"
        _open_dialog(TextViewOverlay(title, text.strip() or "（暂无全局记忆）", parent=_host_window() or self.window()))

    def _on_view_section(self, name: str) -> None:
        """查看单个分区的记忆内容（点分区卡片触发，不带整篇全文）。"""
        if not self._active_aid or not name:
            return
        text = self._mgr.read_global_section(self._active_aid, name)
        if not text.strip():
            self._notify_error(f"全局记忆里没有「{name}」分区（可能还没写过内容）")
            return
        _open_dialog(
            TextViewOverlay(f"全局记忆 · {name}", text, parent=_host_window() or self.window())
        )

    def _on_view_project(self) -> None:
        """查看项目记忆（当前工作目录 .drifox/memory/<aid>/MEMORY.md）。"""
        if not self._active_aid:
            return
        wd = self._mgr._current_workdir(self._ctx_caps_pool())
        if not wd:
            self._notify_error("当前没有设置工作目录")
            return
        text = self._mgr.read_project_memory(self._active_aid, wd)
        paths = self._mgr.memory_paths(self._active_aid, wd)
        title = f"项目记忆 · {paths.get('project', '')}"
        _open_dialog(TextViewOverlay(title, text.strip() or "（暂无项目记忆）", parent=_host_window() or self.window()))

    def _on_view_daily(self) -> None:
        """查看工作日志（最近一天全文 + 更早日期索引）。"""
        if not self._active_aid:
            return
        wd = self._mgr._current_workdir(self._ctx_caps_pool())
        if not wd:
            self._notify_error("当前没有设置工作目录")
            return
        items = self._mgr.list_daily(self._active_aid, wd, limit=14)
        if not items:
            _open_dialog(TextViewOverlay("执行日志", "（暂无执行日志）", parent=_host_window() or self.window()))
            return
        parts = [f"# {items[0]['date']}\n{self._mgr.read_daily(self._active_aid, wd, items[0]['date']).strip()}"]
        if len(items) > 1:
            parts.append("# 更早的日志\n" + "\n".join(f"- {it['date']}（{it['chars']} 字）" for it in items[1:]))
        _open_dialog(TextViewOverlay("执行日志", "\n\n".join(parts), parent=_host_window() or self.window()))

    def _on_clear_all(self) -> None:
        if not self._active_aid:
            return
        aid = self._active_aid
        ret = _confirm_dialog(
            _host_window() or self.window(),
            "清除记忆",
            "确定清除该助手的全部记忆（全局 + 项目，人工提示保留）？\n该操作不可撤销。",
        )
        if not ret:
            return
        self._mgr.clear_all_memory(aid, self._mgr._current_workdir(self._ctx_caps_pool()))
        self._refresh_memory(aid)
        self._notify("记忆已清除")

    # ══════════════════════════════════════════════════
    #  经验 / 技能
    # ══════════════════════════════════════════════════

    def _on_experience_toggle(self, on: bool) -> None:
        a = self._mgr.get(self._active_aid)
        if not a:
            return
        a.experience_enabled = bool(on)
        self._mgr.update(a)
        self._experience.set_enabled(bool(on))

    def _on_tool_access_change(self, mode: str) -> None:
        a = self._mgr.get(self._active_aid)
        if not a:
            return
        if a.tool_access == mode:
            return
        a.tool_access = str(mode or "full")
        self._mgr.update(a)
        self._tool_access.set_mode(a.tool_access)

    def _on_view_experience(self, category: str) -> None:
        if not self._active_aid:
            return
        aid = self._active_aid
        text = self._mgr.experience_read(aid, category)

        def _save(content: str):
            lines = [ln.rstrip() for ln in content.splitlines() if ln.strip()]
            doc_path = self._mgr.experience_dir(aid) / f"{category}.md"
            doc_path.parent.mkdir(parents=True, exist_ok=True)
            doc_path.write_text(("\n".join(lines) + "\n") if lines else "", encoding="utf-8")
            try:
                self._mgr._core_experience().rebuild_index(self._mgr.assistant_dir(aid))
            except Exception:
                pass

        _open_dialog(
            TextViewOverlay(
                f"经验 · {category}", text, editable=True, on_save=_save, parent=_host_window() or self.window()
            )
        )
        self._experience.reload_categories(self._mgr.experience_list(aid))

    def _on_experience_delete(self, category: str) -> None:
        """删除整个经验分类（文件 + 重建索引）。"""
        if not self._active_aid:
            return
        aid = self._active_aid
        ret = _confirm_dialog(
            _host_window() or self.window(),
            "删除经验分类",
            f"确定删除经验分类「{category}」及其全部条目？\n该操作不可撤销。",
        )
        if not ret:
            return
        p = self._mgr.experience_dir(aid) / f"{category}.md"
        try:
            if p.exists():
                p.unlink()
        except OSError as e:
            self._notify_error(f"删除失败：{e}")
            return
        try:
            self._mgr._core_experience().rebuild_index(self._mgr.assistant_dir(aid))
        except Exception:
            pass
        self._experience.reload_categories(self._mgr.experience_list(aid))
        self._notify(f"经验分类「{category}」已删除")

    # 压缩整理提示词：交给对话里的模型执行（读全库→合并去重→重新归类）。
    # 走对话而非后台 LLM 调用，用户可看到过程、可中断、可追加要求。
    _CONSOLIDATE_PROMPT = (
        "请整理我的经验库，步骤：\n"
        "1. 用 recall_experience 读完全部分类与条目\n"
        "2. 语义相近的合并成一条、重复的只留一条、过时或被新实践推翻的删掉\n"
        "3. 分类要少而稳定：优先沿用现有分类，相近分类合并，确有必要才新建（≤8 字）\n"
        "4. 每条仍是一句碎片：对象+动作+关键细节，具体可执行，禁空泛表述\n"
        "5. 整理完告诉我合并/删除/新建了哪些，以及现在每个分类各多少条"
    )

    def _on_experience_refresh(self) -> None:
        """手动刷新：重扫 experience/ 目录重建索引 + 重载分类卡片。

        外部改动（对话整理/手改文件）不会自动生效：UI 分类只在打开卡片时
        加载一次，experience.md 索引只在缺失时重建（read_index 直接读旧文件），
        此按钮一次补齐两处，工具侧 recall 无参立即可见新索引。
        """
        if not self._active_aid:
            return
        aid = self._active_aid
        try:
            self._mgr._core_experience().rebuild_index(self._mgr.assistant_dir(aid))
        except Exception as e:
            logger.warning(f"[assistant_hub] 重建经验索引失败: {e}")
        self._experience.reload_categories(self._mgr.experience_list(aid))
        self._notify("经验分类已刷新")

    def _on_experience_consolidate(self) -> None:
        if self._active_aid:
            self._offer_prompt(self._CONSOLIDATE_PROMPT)

    # ══════════════════════════════════════════════════
    #  通知 / 宿主契约
    # ══════════════════════════════════════════════════

    def _notify(self, text: str) -> None:
        try:
            InfoBar.success(
                title="助手中心",
                content=text,
                orient=Qt.Horizontal,
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=2500,
                parent=_host_window() or self.window(),
            )
        except Exception:
            pass

    def _notify_error(self, text: str) -> None:
        try:
            InfoBar.error(
                title="助手中心",
                content=text,
                orient=Qt.Horizontal,
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=3000,
                parent=_host_window() or self.window(),
            )
        except Exception:
            pass

    def refresh_style(self) -> None:
        """主题切换后刷新（宿主契约）"""
        Colors.refresh()
        self._reload_all(select_aid=self._active_aid)
        page = getattr(self, "_subagent_page", None)
        if page is not None:
            try:
                page.rebuild_styles()
            except Exception as e:
                logger.debug(f"[assistant_hub] 子代理页主题刷新失败: {e}")
