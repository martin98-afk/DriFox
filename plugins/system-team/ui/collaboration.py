"""输入区的团队入口。面板只负责选择与确认，会话操作走 team.session。"""

from loguru import logger
from PyQt5 import sip
from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QFrame, QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout

from drifox_zero.sdk import CheckBox, Colors, ComboBox, FormDialog, Member, PushButton, RadioButton, font_size_css

_TEAM_TOOLS = {
    "team_manage": "团队管理",
    "team_task": "团队任务清单",
    "team_send_message": "发送邮件",
    "team_review_permission": "审批成员工具",
}
_TOOL_SETTINGS = "能力管理 → 工具 → 内置团队工具"


def _label(text, *, size=13, bold=False, muted=False):
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    color = Colors.TEXT_SECONDARY if muted else Colors.TEXT_PRIMARY
    weight = "font-weight:600;" if bold else ""
    label.setStyleSheet(f"background:transparent;color:{color};{font_size_css(size)}{weight}")
    return label


class TeamDialog(FormDialog):
    def __init__(self, parent, sid, state, manage_tools):
        super().__init__(parent)
        self.setObjectName("teamCollaborationDialog")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setClosableOnMaskClicked(True)
        self.widget.setFixedWidth(min(452, max(300, parent.width() - 34)))
        self.viewLayout.setSpacing(12)
        self.yesButton.setObjectName("teamConfirm")
        self.cancelButton.setObjectName("teamCancel")
        self.sid = sid
        self.state = state
        self.manage_tools = manage_tools
        self.missing = self._missing_tools()
        if state["run_id"]:
            self._exit()
        else:
            self._launch()

    def _missing_tools(self):
        if self.manage_tools is None:
            return []
        return [name for name in _TEAM_TOOLS if not self.manage_tools(name)]

    def _title(self, title):
        self.setAccessibleName(title)
        self.viewLayout.addWidget(_label(title, size=17, bold=True))
        if self.missing:
            names = "、".join(_TEAM_TOOLS[name] for name in self.missing)
            self.tool_hint = _label(f"以下工具不可用：{names}。启用后对所有团队生效，成员操作仍需按规则审批。")
            self.viewLayout.addWidget(self.tool_hint)
            self.restore = PushButton("启用缺少的团队工具", self.widget)
            self.restore.setObjectName("teamEnableTools")
            self.restore.clicked.connect(self._restore_tools)
            self.viewLayout.addWidget(self.restore)

    def _restore_tools(self):
        self.restore.setEnabled(False)
        try:
            for name in self.missing:
                # 恢复整组后其余工具通常已注册，无需反复热加载。
                if not self.manage_tools(name) and not self.manage_tools(name, enabled=True):
                    break
            self.missing = self._missing_tools()
        except Exception:
            logger.exception("[system-team] 启用团队工具失败")
        if self.missing:
            self.tool_hint.setText(f"部分工具仍不可用，请在「{_TOOL_SETTINGS}」中检查。")
            self.restore.setEnabled(True)
            return
        self.restore.hide()
        self.tool_hint.setText("团队工具已启用。已失败的操作不会自动重试。")
        if not self.state["run_id"]:
            self._preview(self.picker.currentIndex())

    def _launch(self):
        self._title("智能体团队")
        self.templates = sorted(self.state["templates"], key=lambda t: t["name"] != "default-team")
        self.picker = ComboBox(self.widget)
        self.picker.setObjectName("teamTemplate")
        self.picker.setAccessibleName("选择团队模板")
        for t in self.templates:
            title = "默认团队" if t["name"] == "default-team" else t["name"]
            self.picker.addItem(f"{title}　·　{len(t['roles'])} 人")
        self.viewLayout.addWidget(self.picker)
        self.picker.setVisible(len(self.templates) > 1)
        self.roster = QFrame(self.widget)
        self.roster.setObjectName("teamRoster")
        self.roster.setStyleSheet(f"QFrame#teamRoster {{background:{Colors.HOVER_BG};border-radius:10px;}}")
        self.row = QHBoxLayout(self.roster)
        self.row.setSpacing(8)
        self.row.setContentsMargins(12, 12, 12, 12)
        self.viewLayout.addWidget(self.roster)
        self.hint = _label("", muted=True)
        self.viewLayout.addWidget(self.hint)
        self.draft = CheckBox("将当前草稿和附件移到队长的输入框", self.widget)
        self.draft.setObjectName("teamCarryDraft")
        self.draft.setChecked(self.state["has_draft"])
        self.draft.setVisible(self.state["has_draft"])
        self.viewLayout.addWidget(self.draft)
        self.yesButton.setText("进入团队")
        self.yesButton.setDefault(True)
        self.picker.currentIndexChanged.connect(self._preview)
        self._preview(self.picker.currentIndex())

    def _preview(self, index):
        while item := self.row.takeAt(0):
            if widget := item.widget():
                widget.hide()
                widget.deleteLater()
        template = self.templates[index]
        roles = template["roles"]
        limit = max(2, min(5, (self.widget.width() - 76) // 81))
        for i, role in enumerate(roles[:limit]):
            group = QFrame(self.roster)
            group.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            column = QVBoxLayout(group)
            column.setContentsMargins(0, 0, 0, 0)
            column.setSpacing(5)
            avatar = _label("", size=14, bold=True)
            avatar.setAlignment(Qt.AlignmentFlag.AlignCenter)
            avatar.setFixedHeight(24)
            if i == limit - 1 and len(roles) > limit:
                avatar.setText(f"+{len(roles) - i}")
                name = "其他成员"
                group.setToolTip("、".join(roles[i:]))
            else:
                member = Member("", role, role, "idle")
                avatar.setPixmap(member.icon(avatar, 24).pixmap(24, 24))
                name = member.role_label
                group.setToolTip(member.label)
            caption = _label("", size=12, bold=True)
            caption.setWordWrap(False)
            caption.setAlignment(Qt.AlignmentFlag.AlignCenter)
            caption.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            width = (self.widget.width() - 76) // min(len(roles), limit) - self.row.spacing()
            caption.setText(caption.fontMetrics().elidedText(name, Qt.TextElideMode.ElideRight, width))
            group.setAccessibleName(group.toolTip())
            column.addWidget(avatar)
            column.addWidget(caption)
            self.row.addWidget(group, 1)
        ready = "leader" in roles
        self.yesButton.setEnabled(ready and not self.missing)
        self.hint.setText(
            "向队长描述任务，由队长分工、跟进和汇总。" if ready else "这个模板没有队长，请选择包含 leader 的团队。"
        )
        self.picker.setToolTip(template.get("description", ""))

    def _exit(self):
        # 单选项和底部按钮跟随界面正文字号，比说明文字大一档。
        self.setStyleSheet(f"QAbstractButton {{ {font_size_css(14)} }}")
        self._title("离开团队")
        state = self.state
        count = len(state["members"])
        self.disband = RadioButton("结束整个团队", self.widget)
        self.disband.setObjectName("teamDisband")
        self.single = RadioButton("仅当前成员离开", self.widget)
        self.single.setObjectName("teamLeaveOne")
        self.single.toggled.connect(self._exit_label)
        if state["busy"]:
            self.viewLayout.addWidget(
                _label(f"还有 {len(state['busy'])} 位成员正在处理任务。切回普通对话后，团队会在后台继续工作。")
            )
            self.disband.hide()
            self.single.hide()
            self.yesButton.setText("切回普通对话")
            return
        if state.get("retry"):
            self.viewLayout.addWidget(_label("有来信因模型请求失败而待处理。可取消并在出错的会话中重试。"))
        if count > 1:
            self.viewLayout.addWidget(self.single)
            if self.sid == state["leader"]:
                hint = "队长职责将交给其他成员，其余成员继续协作。"
            else:
                hint = "其他成员继续协作，当前会话恢复为普通对话。"
            self.viewLayout.addWidget(_label(hint, muted=True))
        else:
            self.single.hide()
        self.viewLayout.addWidget(self.disband)
        hint = f"{count} 位成员全部离开。保留各自的会话记录和已生成的文件。"
        if state["unfinished"]:
            hint += f" 还有 {state['unfinished']} 项任务未完成。"
        self.viewLayout.addWidget(_label(hint, muted=True))
        if count == 1 or (self.sid == state["leader"] and not state["unfinished"] and not state.get("retry")):
            self.disband.setChecked(True)
        else:
            self.single.setChecked(True)
        self._exit_label()

    def _exit_label(self):
        self.yesButton.setText("仅当前成员离开" if self.single.isChecked() else "结束团队")

    def apply_choice(self, api, settled):
        if not self.state["run_id"]:
            if self._missing_tools():
                raise ValueError(f"团队工具不可用，请在「{_TOOL_SETTINGS}」中启用。")
            item = self.templates[self.picker.currentIndex()]
            return api["start"](
                item["name"], expected_session_id=self.sid, roles=item["roles"], carry_draft=self.draft.isChecked(), settled=settled
            )
        if self.state["busy"]:
            return api["back"](expected_session_id=self.sid, run_id=self.state["run_id"])
        return api["leave"](
            expected_session_id=self.sid,
            run_id=self.state["run_id"],
            members=self.state["members"],
            leader=self.state["leader"],
            disband=self.disband.isChecked(),
            task_version=self.state["task_version"],
            retry=self.state["retry"], settled=settled,
        )


def open_team(context, dialogs):
    view = context.get("main_widget")
    sid = context.get("session_id")
    pool = context.get("capabilities")
    if not view or not pool:
        return
    parent = view.window()
    if any(not sip.isdeleted(d) and d.parentWidget() is parent for d in dialogs):
        return

    def warn(reason):
        if "ui.notify" in pool:
            pool["ui.notify"]("团队协作", reason, kind="warning")
    if "team.session" not in pool:
        return warn("请先在能力管理中启用团队会话。")
    api = pool["team.session"]
    if view.__dict__.get("_team_dialog_request") is not None:
        return
    token = view._team_dialog_request = object()

    def opened(state, error):
        if sip.isdeleted(view) or view.__dict__.get("_team_dialog_request") is not token:
            return
        view._team_dialog_request = None
        if isinstance(error, ValueError):
            return warn(str(error))
        if error is not None or not isinstance(state, dict):
            return warn("无法读取当前团队，请检查团队插件是否可用。")
        if not state["run_id"] and not state["templates"]:
            return warn("没有可用团队，请启用内置团队模板或保存自己的团队模板。")
        manage = pool["plugin.tools.manage"] if "plugin.tools.manage" in pool else None
        dialog = TeamDialog(parent, sid, state, manage)

        def settled(_, error):
            if not sip.isdeleted(view) and error is not None:
                warn(str(error) if isinstance(error, ValueError) else "未能切换团队，请核对当前会话。")

        def apply():
            if dialog not in dialogs or sip.isdeleted(view):
                return
            try:
                dialog.apply_choice(api, settled)
            except ValueError as exc:
                warn(str(exc))
            except Exception:
                logger.exception("[system-team] 切换团队失败")
                warn("未能切换团队，请核对当前会话。")

        dialogs.add(dialog)
        dialog.accepted.connect(apply)
        dialog.finished.connect(lambda _: dialogs.discard(dialog))
        dialog.show()
        (dialog.cancelButton if state["run_id"] else dialog.yesButton).setFocus()

    try:
        api["describe"](sid, opened)
    except Exception as exc:
        opened(None, exc)
