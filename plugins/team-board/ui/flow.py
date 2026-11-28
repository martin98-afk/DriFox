"""按邮件身份和实际时间投影团队任务与成员泳道。"""

from dataclasses import dataclass
from datetime import datetime

from PyQt5.QtCore import QAbstractTableModel, QModelIndex, Qt

STATES = {"pending": "待处理", "running": "处理中", "done": "已完成", "failed": "失败"}


def clock_text(timestamp):
    return datetime.fromtimestamp(timestamp).strftime("%m-%d %H:%M:%S") if timestamp else "—"


@dataclass(frozen=True)
class FlowEvent:
    at: float
    task_id: str
    label: str
    source: str
    target: str
    subject: str
    mail_id: str


def project(members, mailboxes, run_id):
    """投递是有向边，状态变化是收件人泳道内的点。旧邮件只展示已记录的时间。"""
    by_window = {m["window_id"]: m for m in members}
    lanes = {wid: m["agent_name"] for wid, m in by_window.items() if m.get("run_id", "") == run_id}
    mails = {}
    for mailbox in mailboxes.values():
        for mail in mailbox:
            if mail.get("id") and mail.get("type") in ("task", "reply"):
                mails[mail["id"]] = mail

    def belongs(mail):
        for side in ("from", "to"):
            wid = mail.get(side + "_window")
            # 新邮件使用发送时归属，旧邮件回退到当前窗口归属。
            rid = mail.get(side + "_run_id") or by_window.get(wid, {}).get("run_id", "")
            if rid == run_id and (rid or wid in by_window):
                return True
        return False

    tasks = {mid: mail for mid, mail in mails.items() if mail["type"] == "task" and belongs(mail)}
    events = []
    replies = {}
    for mid, mail in mails.items():
        reply = mail["type"] == "reply"
        task_id = mail.get("reply_to") if reply else mid
        if task_id not in tasks:
            continue
        source, target = (mail.get(side + "_window") or "?" for side in ("from", "to"))
        for side, wid in (("from", source), ("to", target)):
            lanes.setdefault(wid, mail.get(side + "_agent") or wid)
        subject = tasks[task_id].get("subject") or "无标题任务"
        events.append(
            FlowEvent(mail.get("created_at") or 0, task_id, "回复" if reply else "派单", source, target, subject, mid)
        )
        if reply:
            replies.setdefault(task_id, []).append(mail)
            continue
        for item in mail.get("status_history", ()):
            status = item.get("status")
            label = "重新排队" if status == "pending" else STATES.get(status, status)
            if label and item.get("at"):
                events.append(FlowEvent(item["at"], task_id, label, target, target, subject, mid))
    events.sort(key=lambda e: e.at)
    return lanes, tasks, events, replies


class FlowModel(QAbstractTableModel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.headers = []
        self.columns = {}
        self.events = []
        self.task_tags = {}

    def replace(self, lanes, events, tags):
        self.beginResetModel()
        self.headers = ["时间", "任务"] + [f"{name}\n{wid}" for wid, name in lanes.items()]
        self.columns = {wid: col for col, wid in enumerate(lanes, 2)}
        self.events = events
        self.task_tags = tags
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.events)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.headers)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return self.headers[section]
        return None

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        e = self.events[index.row()]
        if role in (Qt.ItemDataRole.AccessibleTextRole, Qt.ItemDataRole.ToolTipRole):
            return f"{clock_text(e.at)} · {e.label} · {e.source} → {e.target}\n{e.subject}"
        if role == Qt.ItemDataRole.DisplayRole:
            if index.column() == 0:
                return clock_text(e.at)
            if index.column() == 1:
                return e.subject
        return None
