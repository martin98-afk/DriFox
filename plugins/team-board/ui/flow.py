"""成员通信的时间线。每封邮件独立定位，邮件状态只在收件人的泳道内展示。"""

from bisect import bisect_left
from dataclasses import dataclass
from datetime import datetime

from PyQt5.QtCore import QAbstractTableModel, QModelIndex, Qt

STATES = {"pending": "待处理", "in_progress": "进行中", "completed": "已完成", "blocked": "受阻"}
MAIL_STATES = {"pending": "重新排队", "running": "开始处理", "done": "已处理", "failed": "处理失败"}


def clock_text(timestamp):
    return datetime.fromtimestamp(timestamp).strftime("%m-%d %H:%M:%S") if timestamp else "—"


@dataclass(frozen=True, order=True, slots=True)
class FlowEvent:
    at: float
    mail_id: str
    step: int
    label: str
    source: str
    target: str
    subject: str

@dataclass(frozen=True, slots=True)
class LaneSpan:
    """泳道内一次处理的持续状态：从「开始处理」到结束事件跨过的行区间。

    ended 为 0 表示仍在处理（时段延伸到可见的最后一行）。
    """
    window: str
    first: int
    last: int
    started: float
    ended: float = 0.0

    @property
    def rows(self):
        return self.last - self.first + 1


def mail_events(mail):
    source = mail.get("from_window") or "?"
    target = mail.get("to_window") or "?"
    reply = mail.get("type") == "reply"
    subject = mail.get("body" if reply else "subject") or mail.get("subject") or "消息"
    subject = " ".join(subject[:100].split())
    if task_id := mail.get("team_task_id"):
        # 指派与汇报已在主题里嵌入任务号，窄列优先给实际内容留空间。
        for kind in ("任务指派", "交付汇报"):
            prefix = f"{kind} · {task_id} · "
            if subject.startswith(prefix):
                subject = f"{kind} · {subject[len(prefix):]}"
                break
        if not subject.startswith(f"{task_id} "):
            subject = f"{task_id}  {subject}"
    mid = mail["id"]
    yield FlowEvent(mail.get("created_at") or 0, mid, 0, "回复" if reply else "发送", source, target, subject)
    for step, item in enumerate(mail.get("status_history", ()), 1):
        if item.get("at") and item.get("status") in MAIL_STATES:
            yield FlowEvent(item["at"], mid, step, MAIL_STATES[item["status"]], target, target, subject)


class TimelineReader:
    """在工作线程过滤团队边界，仅把当前团队的变化送入视图。"""

    def __init__(self, reader, run_id):
        self.reader = reader
        self.run_id = run_id
        self.versions = {}
        self.members = None
        self.older = []

    def poll(self, load_more=False):
        snapshot = self.reader.get_task_board_snapshot(self.versions, incremental=True, defer_full=True)
        members = {m["window_id"]: (m.get("run_id", ""), m["agent_name"]) for m in snapshot["members"]}
        reset = self.members != members
        if reset and self.versions:
            snapshot = self.reader.get_task_board_snapshot({}, incremental=True, defer_full=True)
            members = {m["window_id"]: (m.get("run_id", ""), m["agent_name"]) for m in snapshot["members"]}
        self.members = members
        self.versions = snapshot["versions"]
        records = snapshot["mailboxes"]
        files = snapshot["files"]
        if files or reset:
            self.older = [(mid, wid) for mid, wid in self.older if wid not in files and wid in members]
            self.older.extend((mid, wid) for wid, ids in files.items() for mid in ids)
            self.older.sort()
        if files or load_more:
            page = {}
            for mid, wid in self.older[-64:]:
                page.setdefault(wid, []).append(mid)
            del self.older[-64:]
            for wid, mails in self.reader.read_board_mail_page(page).items():
                records.setdefault(wid, []).extend(mails)
        changed = {}
        for wid, mails in records.items():
            changed[wid] = [
                m
                for m in mails
                if m.get("type") in ("task", "reply")
                and m.get("id")
                and any(
                    (m.get(side + "_run_id") or members.get(m.get(side + "_window"), (None,))[0]) == self.run_id
                    for side in ("from", "to")
                )
            ]
        lanes = {wid: name for wid, (rid, name) in members.items() if rid == self.run_id}
        return lanes, reset, snapshot["replace"], changed, bool(self.older)


class FlowModel(QAbstractTableModel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.lanes = {}
        self.columns = {}
        self.events = []
        self.mails = {}
        self.box_ids = {}
        self.spans = []
        self._rows = {}
        self._span_map = {}

    def apply(self, lanes, reset, replace, changed):
        old_ids = set()
        if reset:
            self.box_ids.clear()
        for wid in replace:
            old_ids.update(self.box_ids.pop(wid, ()))
        updates = {}
        for wid, mails in changed.items():
            ids = self.box_ids.setdefault(wid, set())
            for mail in mails:
                mid = mail["id"]
                ids.add(mid)
                updates[mid] = mail
                for side in ("from", "to"):
                    member = mail.get(side + "_window") or "?"
                    lanes.setdefault(member, mail.get(side + "_agent") or member)
        if not reset:
            lanes = self.lanes | lanes
        if not (reset or old_ids or updates or lanes != self.lanes):
            return False
        rebuild = reset or bool(old_ids) or len(updates) > 32 or lanes != self.lanes
        if rebuild:
            self.beginResetModel()
            if reset:
                self.mails.clear()
            for mid in old_ids:
                self.mails.pop(mid, None)
            self.mails.update(updates)
            self.lanes = lanes
            self.columns = {wid: col for col, wid in enumerate(lanes, 2)}
            self.events = sorted(event for mail in self.mails.values() for event in mail_events(mail))
            self._rebuild_spans()
            self.endResetModel()
        else:
            for mid, mail in updates.items():
                old = set(mail_events(self.mails[mid])) if mid in self.mails else set()
                new = set(mail_events(mail))
                self.mails[mid] = mail
                for event in sorted(old - new, reverse=True):
                    row = bisect_left(self.events, event)
                    self.beginRemoveRows(QModelIndex(), row, row)
                    self.events.pop(row)
                    self.endRemoveRows()
                for event in sorted(new - old):
                    row = bisect_left(self.events, event)
                    self.beginInsertRows(QModelIndex(), row, row)
                    self.events.insert(row, event)
                    self.endInsertRows()
            self._rebuild_spans()
        return True

    def _rebuild_spans(self):
        """把每封邮件的处理时段折算成收件人泳道上的行区间，行号随事件增删重算。"""
        self._rows = {(event.mail_id, event.step): row for row, event in enumerate(self.events)}
        last_row = len(self.events) - 1
        spans = []
        for mail in self.mails.values():
            window, mid = mail.get("to_window") or "", mail.get("id")
            if not window:
                continue
            opened = None
            for step, item in enumerate(mail.get("status_history") or (), 1):
                status = item.get("status")
                if status == "running":
                    opened = (step, item.get("at") or 0)
                    continue
                if status not in ("pending", "done", "failed") or opened is None:
                    continue
                first = self._rows.get((mid, opened[0]))
                last = self._rows.get((mid, step))
                if first is not None and last is not None and last > first:
                    spans.append(LaneSpan(window, first, last, opened[1], item.get("at") or 0))
                opened = None
            if opened:
                first = self._rows.get((mid, opened[0]))
                if first is not None and last_row > first:
                    spans.append(LaneSpan(window, first, last_row, opened[1]))
        self.spans = spans
        self._span_map = {(span.window, row): span for span in spans for row in range(span.first, span.last + 1)}

    def span_at(self, row, window):
        """取某行在某成员泳道上的处理时段，无时段返回 None。"""
        return self._span_map.get((window, row))

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.events)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else 2 + len(self.lanes)

    def name_at(self, col):
        """列号 → 成员名；泳道配色按名字派生，与 Tab 栏成员头像同源。"""
        wid = next((wid for wid, c in self.columns.items() if c == col), None)
        return self.lanes.get(wid, "")

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            if section < 2:
                return ("时间", "消息")[section]
            wid = next((wid for wid, col in self.columns.items() if col == section), None)
            return self.lanes.get(wid)
        return None

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        event = self.events[index.row()]
        if role == Qt.ItemDataRole.AccessibleTextRole:
            return f"{clock_text(event.at)} · {event.label} · {self.lanes[event.source]} → {self.lanes[event.target]} · {event.subject}"
        if role == Qt.ItemDataRole.DisplayRole:
            if index.column() == 0:
                return clock_text(event.at)
            if index.column() == 1:
                return event.subject
        return None
