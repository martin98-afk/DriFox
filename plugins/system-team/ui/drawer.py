"""团队会话与发起会话共用输入区的一个抽屉位置。"""

from collections import Counter

from PyQt5 import sip
from PyQt5.QtCore import QEvent, QRect, QSize, Qt, QTimer
from PyQt5.QtGui import QColor, QFontMetrics, QPainter
from PyQt5.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QStyle,
    QStyledItemDelegate,
)

from drifox_zero.sdk import AppIcon, Colors, font_size_css, get_unified_scrollbar_style, parse_color
from drifox_zero.sdk import get_unified_font
from drifox_zero.sdk import scale_font_size
from drifox_zero.sdk import stable_text_hue as _stable_text_hue
from drifox_zero.sdk import Member, TeamMemberTray


def _team_reader():
    from drifox_zero.sdk import caps_for

    reader = caps_for("team.read", surface="ui")
    return reader() if reader else None


def session_id(window):
    manager = getattr(window, "session_manager", None)
    session = manager.get_current_session() if manager else None
    return getattr(session, "session_id", "") or ""


def _permission_reader():
    try:
        from collections.abc import Mapping

        from drifox_zero.sdk import pool_for

        pool = pool_for(surface="ui") if callable(pool_for) else None
        key = "service.fox-runtime:permissions"
        if isinstance(pool, Mapping) and key in pool:
            return pool[key]
    except Exception:
        pass
    return None


def _member_detail(reader, sid):
    try:
        if reader and (row := reader(sid)):
            return f"最近一次 Fox 运行 · 许可 {row['approved']} 次 · 拒绝 {row['denied']} 次"
    except Exception:
        pass
    return ""


def button(parent, text, action):
    widget = QPushButton(text, parent)
    widget.setCursor(Qt.CursorShape.PointingHandCursor)
    widget.clicked.connect(action)
    return widget


class MemberDrawer(TeamMemberTray):
    def __init__(self, controller):
        super().__init__(controller.host)
        host = controller.host
        self.selected.connect(host._select_team_member)
        self.menuRequested.connect(host._show_team_member_menu)
        self.toggleRequested.connect(host._toggle_team_drawer)
        self.back = button(self, "发起会话", lambda: controller.back(self.team_id))
        self.back.setIcon(AppIcon.LEFT_ARROW.qicon())
        self.back.setAccessibleName("返回发起会话")
        self.layout().insertWidget(0, self.back)
        self.can_return = False
        self.progress = QLabel(self)
        self.progress.setObjectName("teamProgress")
        self.progress.hide()
        self.layout().addWidget(self.progress)
        self._room = 0
        self._version = None
        self._read = None
        self._updates = QTimer(self)
        self._updates.setInterval(1000)
        self._updates.timeout.connect(self._progress)

    def bind(self, team_id, members, current, collapsed):
        if team_id != self.team_id:
            self._version = None
            self.progress.clear()
            self.progress.hide()
        super().bind(team_id, members, current, collapsed)
        if self.isVisible():
            self._progress()

    def showEvent(self, event):
        super().showEvent(event)
        self._progress()
        self._updates.start()

    def hideEvent(self, event):
        self._updates.stop()
        super().hideEvent(event)

    def _progress(self):
        if not self.current:
            return
        try:
            if self._read is None:
                from drifox_zero.sdk import caps_for

                factory = caps_for("team.read", plugin="system-team", surface="ui")
                if not factory:
                    return
                self._read = factory()
            counts = self._read.get_team_progress(self.current, self._version)
            if not counts or counts["run_id"] != self.team_id:
                return
        except Exception:
            self._read = self._version = None
            self.progress.hide()
            return
        self._version = counts["version"]
        total, done, blocked = counts["total"], counts["completed"], counts["blocked"]
        text = f"已完成 {done}/{total}" if total else ""
        if blocked:
            text += f"  ·  {blocked} 受阻"
        self.progress.setText(text)
        self.progress.setToolTip(text)
        color = Colors.WARNING if blocked else Colors.TEXT_SECONDARY
        self.progress.setStyleSheet(f"background:transparent;color:{color};padding:0 6px;{font_size_css(12)}")
        self._layout_progress()

    def _layout_progress(self):
        self.progress.setVisible(bool(self.progress.text()) and self._room >= 300 + self.progress.sizeHint().width())

    def set_context(self, width, available, queue_open):
        self.back.setVisible(self.can_return)
        self.back.setText("发起会话" if available > 460 else "")
        self.back.setToolTip("返回发起会话")
        reserved = self.back.sizeHint().width() + 3 if self.can_return else 0
        self._room = available - reserved
        self._layout_progress()
        super().set_context(width, self._room, queue_open)


class _RunDelegate(QStyledItemDelegate):
    """只绘制可见行。操作控件由当前行共用。"""

    def __init__(self, drawer):
        super().__init__(drawer.list)
        self.drawer = drawer
        self.refresh()

    def refresh(self):
        self.title = get_unified_font(bold=True)
        self.title.setPixelSize(scale_font_size(13))
        self.body = get_unified_font()
        self.body.setPixelSize(scale_font_size(11))
        self.tm = QFontMetrics(self.title)
        self.fm = QFontMetrics(self.body)
        self.height = max(53, self.tm.height() + self.fm.height() + 16)

    def sizeHint(self, option, index):
        return QSize(1, self.height)

    def paint(self, painter, option, index):
        rid = index.data(Qt.ItemDataRole.UserRole)
        info = self.drawer.runs.get(rid)
        if not info or painter is None:
            return
        painter.save()
        try:
            painter.setRenderHint(QPainter.Antialiasing)
            r = option.rect.adjusted(1, 2, -1, -2)
            selected = bool(option.state & QStyle.StateFlag.State_Selected)
            painter.setPen(Qt.PenStyle.NoPen)
            if selected or option.state & QStyle.StateFlag.State_MouseOver:
                painter.setBrush(parse_color(Colors.CARD_BG_SOLID if selected else Colors.HOVER_BG_STRONG))
                painter.drawRoundedRect(r, 10, 10)
            dark = parse_color(Colors.TEXT_PRIMARY).lightness() > 128
            accent = QColor.fromHsl(_stable_text_hue(rid), 148, 172 if dark else 108)
            badge = QColor(accent)
            badge.setAlpha(40 if dark else 26)
            size = min(r.height() - 10, max(31, self.tm.height() + 10))
            avatar = QRect(r.left() + 10, r.center().y() - size // 2, size, size)
            painter.setBrush(badge)
            painter.drawRoundedRect(avatar, 9, 9)
            painter.setPen(accent)
            painter.setFont(self.title)
            painter.drawText(avatar, Qt.AlignmentFlag.AlignCenter, info["label"][:1].upper() or "团")
            left = avatar.right() + 11
            width = max(0, r.right() - left - 10 - (self.drawer.run_actions.width() if selected else 0))
            align = Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft
            top = r.center().y() - (self.tm.height() + self.fm.height() + 2) // 2
            painter.setPen(parse_color(Colors.TEXT_PRIMARY))
            title = info["title"]
            painter.drawText(
                QRect(left, top, width, self.tm.height()),
                align,
                self.tm.elidedText(title, Qt.TextElideMode.ElideMiddle, width),
            )
            painter.setFont(self.body)
            y = top + self.tm.height() + 2
            status = info["state"]
            dot = parse_color(
                {"待确认": Colors.WARNING, "出错": Colors.ERROR, "执行中": Colors.INFO, "思考中": Colors.INFO}.get(
                    status, Colors.TEXT_SECONDARY
                )
            )
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(dot)
            painter.drawEllipse(left, y + self.fm.height() // 2 - 3, 6, 6)
            caption = status
            if info["count"]:
                caption += f"  ·  {info['count']} 人"
            if info.get("reply"):
                caption += "  ·  " + " ".join(info["reply"][:120].split())
            painter.setPen(parse_color(Colors.TEXT_SECONDARY))
            painter.drawText(
                QRect(left + 11, y, width - 11, self.fm.height()),
                align,
                self.fm.elidedText(caption, Qt.TextElideMode.ElideRight, max(0, width - 11)),
            )
        finally:
            painter.restore()


class OriginDrawer(QFrame):
    """按运行 ID 选择团队，当前行复用一组操作按钮。"""

    def __init__(self, controller):
        super().__init__(controller.host)
        self.controller = controller
        self.sid = ""
        self.runs = {}
        self.expanded = False
        self.queue_open = False
        self.hide()
        head = QHBoxLayout(self)
        head.setContentsMargins(0, 4, 0, 4)
        self.toggle = button(self, "", self._toggle)
        self.toggle.setCheckable(True)
        head.addWidget(self.toggle)
        self.resume = button(self, "回到团队", self._open)
        self.resume.setObjectName("resumeTeam")
        self.resume.setIcon(AppIcon.CHEVRON_RIGHT_MED.qicon())
        self.resume.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        head.addWidget(self.resume)
        self.alert = button(self, "", self._attention)
        self.alert.setObjectName("teamAlert")
        self.strip = QFrame(self)
        self.strip.setObjectName("originRuns")
        self.strip.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        body = QVBoxLayout(self.strip)
        body.setContentsMargins(7, 0, 7, 5)
        body.setSpacing(3)
        self.list = QListWidget(self.strip)
        self.delegate = _RunDelegate(self)
        self.list.setItemDelegate(self.delegate)
        self.list.setMouseTracking(True)
        self.list.setUniformItemSizes(True)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setAccessibleName("本会话发起的团队")
        self.list.currentRowChanged.connect(self._actions)
        self.list.itemActivated.connect(lambda _: self._open())
        body.addWidget(self.list)
        viewport = self.list.viewport()
        bar = self.list.verticalScrollBar()
        assert viewport is not None and bar is not None
        self.run_actions = QFrame(viewport)
        self.run_actions.setObjectName("runActions")
        actions = QHBoxLayout(self.run_actions)
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(4)
        self.result = button(self.run_actions, "回执", self._result)
        self.send = button(self.run_actions, "派单", self._send)
        self.enter = button(self.run_actions, "进入", self._open)
        self.enter.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        self.enter.setIcon(AppIcon.CHEVRON_RIGHT_MED.qicon())
        self.enter.setObjectName("enterRun")
        for btn in (self.result, self.send, self.enter):
            actions.addWidget(btn)
        viewport.installEventFilter(self)
        bar.valueChanged.connect(self._place_actions)
        self.refresh_style()

    def eventFilter(self, a0, a1):
        watched, event = a0, a1
        if (
            event is not None
            and watched is self.list.viewport()
            and event.type() in (QEvent.Type.Resize, QEvent.Type.Show)
        ):
            self._place_actions()
        return super().eventFilter(watched, event)

    def _place_actions(self):
        index = self.list.currentIndex()
        viewport = self.list.viewport()
        if viewport is None or not index.isValid():
            self.run_actions.hide()
            return
        rect = self.list.visualRect(index)
        narrow = rect.width() < 440
        self.send.setText("派单" if narrow else "发给 Leader")
        self.enter.setText("" if narrow else "进入")
        self.enter.setAccessibleName("进入团队")
        self.run_actions.adjustSize()
        self.run_actions.move(
            rect.right() - self.run_actions.width() - 9, rect.center().y() - self.run_actions.height() // 2
        )
        self.run_actions.setVisible(rect.intersects(viewport.rect()))
        viewport.update()

    def refresh_style(self):
        self.delegate.refresh()
        style = f"""
            QPushButton {{ color:{Colors.TEXT_PRIMARY}; background:transparent;
                border:0; border-radius:7px; padding:4px 7px; {font_size_css(12)} }}
            QPushButton:hover, QPushButton:checked {{ background:{Colors.CARD_BG_SOLID}; }}
            QPushButton:disabled {{color:{Colors.TEXT_SECONDARY};}}
        """
        self.setStyleSheet(style)
        self.strip.setStyleSheet(
            style
            + f"""
            QFrame#originRuns, QFrame#runActions, QListWidget {{ border:0; background:transparent; outline:0;
                color:{Colors.TEXT_PRIMARY}; {font_size_css(12)} }}
            QFrame#runActions QPushButton {{ color:{Colors.TEXT_SECONDARY};padding:5px 8px; }}
            QFrame#runActions QPushButton:hover {{ color:{Colors.TEXT_PRIMARY};background:{Colors.HOVER_BG_STRONG}; }}
            QFrame#runActions QPushButton#enterRun {{ color:{Colors.TEXT_PRIMARY};background:{Colors.HOVER_BG};font-weight:600; }}
            QFrame#runActions QPushButton#enterRun:hover {{ background:{Colors.HOVER_BG_STRONG}; }}
        """
        )
        if (bar := self.list.verticalScrollBar()) is not None:
            bar.setStyleSheet(get_unified_scrollbar_style(4))
        if (viewport := self.list.viewport()) is not None:
            viewport.setAutoFillBackground(False)
        if self.runs:
            self.list.setFixedHeight(self.delegate.height * min(len(self.runs), 4))
            self._place_actions()

    def selected_run(self):
        item = self.list.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else ""

    def bind(self, sid, runs):
        selected = self.selected_run() if sid == self.sid else ""
        if self.sid != sid:
            self.expanded = False
        self.sid, self.runs = sid, runs
        counts = Counter(info["label"] for info in runs.values())
        self.list.blockSignals(True)
        index = 0
        for i, (rid, info) in enumerate(runs.items()):
            row = self.list.item(i)
            if row is None:
                row = QListWidgetItem(self.list)
            label = info["label"] or "团队"
            if counts[info["label"]] > 1:
                label += "  ·  " + info.get("number", rid[:6])
            info["title"] = label
            text = f"{label}　 {info['count']} 人　 {info['state']}"
            if info.get("reply"):
                text += "　上次回复 · " + " ".join(info["reply"][:120].split())
            row.setText(text)
            row.setData(Qt.ItemDataRole.UserRole, rid)
            row.setToolTip(f"{label} · {rid}")
            if rid == selected:
                index = i
        while self.list.count() > len(runs):
            self.list.takeItem(self.list.count() - 1)
        self.list.setCurrentRow(index)
        self.list.blockSignals(False)
        self.list.setFixedHeight(self.delegate.height * min(len(runs), 4))
        needs = [rid for rid, info in runs.items() if info["urgent"]]
        self.alert.setVisible(bool(needs))
        self.alert.setText(f"{len(needs)} 待处理")
        self._actions()
        parent = self.parentWidget()
        if parent is self.controller.host:
            self.set_context(0, 300, self.queue_open)
        elif callable(sync := getattr(parent, "_sync_visibility", None)):
            sync()

    def set_context(self, width, available, queue_open):
        self.queue_open = queue_open
        full = self.expanded and not queue_open
        self.toggle.setChecked(full)
        info = next(iter(self.runs.values()))
        quick = len(self.runs) == 1 and bool(info["leader"]) and not full and available > 320 and not queue_open
        self.resume.setVisible(quick)
        if quick:
            available -= self.resume.sizeHint().width() + 6
        title = f"我的团队 {len(self.runs)}"
        if len(self.runs) == 1 and available > 300:
            title = info["title"] + " · " + info["state"]
        if available < 165:
            title = f"团队 {len(self.runs)}"
        title = self.toggle.fontMetrics().elidedText(
            title, Qt.TextElideMode.ElideRight, max(55, min(230, available - 50))
        )
        self.toggle.setText(title.replace("&", "&&") + ("  ⌃" if full else "  ⌄"))
        self.strip.setVisible(full)
        self._place_actions()

    def _toggle(self):
        self.expanded = self.queue_open or not self.expanded
        if callable(show := getattr(self.parentWidget(), "show_members", None)):
            show()

    def _attention(self):
        self.list.setCurrentRow(0)
        self.expanded = True
        if callable(show := getattr(self.parentWidget(), "show_members", None)):
            show()

    def _actions(self):
        info = self.runs.get(self.selected_run(), {})
        self.send.setEnabled(bool(info.get("leader")))
        self.send.setToolTip("向当前团队的 Leader 派单" if info.get("leader") else "当前没有可用的 Leader")
        self.result.setVisible(bool(info.get("reply")))
        self.enter.setEnabled(bool(info.get("count")))
        self._place_actions()

    def _open(self):
        self.controller.enter(self.selected_run())

    def _result(self):
        info = self.runs.get(self.selected_run(), {})
        if info.get("reply"):
            box = QMessageBox(self)
            box.setWindowTitle(info["title"] + " · Leader 回执")
            box.setTextFormat(Qt.TextFormat.PlainText)
            box.setText(info["reply"])
            box.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            box.open()

    def _send(self):
        rid = self.selected_run()
        info = self.runs.get(rid)
        if not info or not info["leader"]:
            return
        sid, leader = self.sid, info["leader"]
        text, ok = QInputDialog.getMultiLineText(self, "发给 Leader", info["title"] + " · " + leader)
        if not ok or not text.strip() or sip.isdeleted(self):
            return
        if not self.controller.dispatch(sid, rid, leader, text.strip()):
            QMessageBox.warning(self, "未发送", "发起会话或 Leader 已变化，请核对后重试。")
        else:
            self.controller.host._sync_team_tray()
            self.send.setToolTip("已投递到 " + leader)


class TeamDrawers:
    def __init__(self, host):
        self.host = host
        self.members = self.origin = None

    @staticmethod
    def _member_run_id(sid: str) -> str:
        """会话的团队运行 id（成员表权威；空=非成员）。"""
        if not sid:
            return ""
        try:
            tm = _team_reader()
            return (tm.get_member_run_id(sid) or "") if tm is not None and tm.is_team_member(sid) else ""
        except Exception:
            return ""

    def _session_states(self) -> dict[str, str]:
        """一次抽屉刷新只读取一次活动表，前台会话的即时状态优先。"""
        from drifox_zero.sdk import caps_for

        try:
            activity = caps_for("conversation.activity", surface="ui")
            states = dict(activity["states"]()) if activity else {}
        except Exception:
            states = {}
        cur = self.host.get_current_window()
        state = getattr(cur, "_ai_state", "idle") or "idle"
        if state != "idle" and (sid := session_id(cur)):
            states[sid] = state
        return states

    def _member_rows(self, rid: str):
        """把当前 run 的成员（session_id）投影成 TeamMemberTray 的 Member 元组。"""
        try:
            manager = _team_reader()
            records = manager.get_members(run_id=rid) if manager else None
        except Exception:
            return ()
        if not records:
            return ()
        states = self._session_states()
        counts = Counter(str(m.get("agent_name") or "") for m in records)
        members = []
        reader = _permission_reader() if hasattr(Member, "detail") else None
        for m in sorted(records, key=lambda x: str(x.get("agent_name") or "") != "leader"):
            role = str(m.get("agent_name") or "")
            mid = str(m.get("window_id") or "")
            if not role or not mid:
                continue
            name = role if counts[role] == 1 else f"{role} · {mid[:6]}"
            state = states.get(mid, "idle")
            fields = {}
            if detail := _member_detail(reader, mid):
                fields["detail"] = detail
            if callable(Member):
                members.append(Member(window_id=mid, role=role, name=name, state=state, **fields))
        return tuple(members)

    def _origin_session(self, rid: str) -> str:
        try:
            manager = _team_reader()
            return str(manager.origin_session(rid) or "") if manager is not None else ""
        except Exception:
            return ""

    def return_action(self, rid):
        sid = self._origin_session(rid)
        if not sid:
            return None

        def _back():
            try:
                self.host._bind_session(sid)
            except Exception:
                pass

        return _back

    def back(self, rid):
        sid = self._origin_session(rid)
        if not sid:
            return
        try:
            if session_id(self.host.get_current_window()) == sid:
                return
            self.host._bind_session(sid)
        except Exception:
            pass

    def enter(self, rid):
        """从发起会话进入团队（切到 leader 会话）。"""
        if not rid:
            return False
        manager = _team_reader()
        current = self.host.get_current_window()
        cur_sid = session_id(current)
        if self._member_run_id(cur_sid) == rid:
            self.host._show_conversation_view()
            return True
        if not manager or not cur_sid or manager.origin_session(rid) != cur_sid or self._member_run_id(cur_sid):
            return False
        leader = ""
        try:
            members = [str(m["window_id"]) for m in manager.get_members(run_id=rid) or [] if m.get("window_id")]
            leader = str(manager.get_leader_window_id(run_id=rid) or "")
            if leader not in members:
                leader = members[0] if members else ""
        except Exception:
            leader = ""
        if not leader:
            return False
        try:
            navigate = getattr(self.host, "_request_history_activation", None)
            if callable(navigate):
                navigate(leader, member=True, after_bind=self.host._show_conversation_view)
                return True
            self.host._bind_session(leader)
        except Exception:
            return False
        self.host._show_conversation_view()
        return self._member_run_id(session_id(self.host.get_current_window())) == rid

    def dispatch(self, sid, rid, leader, text):
        from drifox_zero.sdk import pool_for

        pool = pool_for(surface="ui", host=self.host.get_current_window())
        return bool(pool and "team.dispatch" in pool and pool["team.dispatch"](sid, rid, leader, text))

    def tracks(self, window):
        rid = self._member_run_id(session_id(window))
        tray = self.host._team_tray
        return (tray is self.members and self.members is not None and self.members.team_id == rid) or (
            tray is self.origin and self.origin is not None and rid in self.origin.runs
        )

    def resolve(self, current):
        host = self.host
        cur_sid = session_id(current)
        rid = self._member_run_id(cur_sid)
        if rid:
            if self.members is None or sip.isdeleted(self.members):
                self.members = MemberDrawer(self)
            tray = self.members
            rows = self._member_rows(rid)
            if not rows:
                return None
            try:
                manager = _team_reader()
                tray.pinned_window_id = manager.get_leader_window_id(run_id=rid) if manager else ""
                tray.can_return = bool(manager and manager.origin_session(rid))
            except Exception:
                tray.pinned_window_id = ""
                tray.can_return = False
            tray.recipient = next((m.name for m in rows if m.window_id == cur_sid), rows[0].name)
            tray.bind(rid, rows, cur_sid, host._tab_panel.team_collapsed(rid))
            if tray.parentWidget() is current._composer_tray:
                current._composer_tray._sync_visibility()
            return tray
        # 发起会话（非成员）：展示本会话发起的团队列表
        try:
            manager = _team_reader()
            if manager is None:
                return None
            links = manager.origin_runs(cur_sid)
        except Exception:
            return None
        if not links:
            return None
        activity = self._session_states()
        runs = {}
        for run, info in links.items():
            try:
                records = manager.get_members(run_id=run) or []
            except Exception:
                records = []
            member_ids = [str(m.get("window_id") or "") for m in records if m.get("window_id")]
            if not member_ids and not info.get("reply"):
                continue
            states = {activity.get(mid, "idle") for mid in member_ids}
            state = next(
                (
                    v
                    for k, v in (
                        ("question", "待确认"),
                        ("error", "出错"),
                        ("streaming", "执行中"),
                        ("thinking", "思考中"),
                    )
                    if k in states
                ),
                None,
            )
            try:
                leader = manager.get_leader_window_id(run_id=run)
            except Exception:
                leader = ""
            if leader not in member_ids:
                leader = ""
            info.update(
                number="#" + (leader[-4:] if leader else run[:6]),
                count=len(member_ids),
                leader=leader,
                urgent=state in ("待确认", "出错"),
                state=state or ("已关闭" if not member_ids else "已回复" if info.get("reply") else "空闲"),
            )
            runs[run] = info
        if not runs:
            return None
        if self.origin is None or sip.isdeleted(self.origin):
            self.origin = OriginDrawer(self)
        self.origin.bind(
            cur_sid, dict(sorted(runs.items(), key=lambda row: (not row[1]["urgent"], not row[1]["count"])))
        )
        return self.origin

    def release(self):
        if not self.host._tab_panel._team_groups:
            self.dispose()

    def dispose(self):
        for tray in (self.origin, self.members):
            if tray is not None and not sip.isdeleted(tray):
                tray.deleteLater()
        self.origin = self.members = None
