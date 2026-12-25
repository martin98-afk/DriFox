"""对本条助手回复关联的最后一次能力检索作出评价。"""

from PyQt5.QtGui import QCursor
from PyQt5.QtWidgets import QAction, QMenu, QToolTip

from app.core.services.capability_quality import RATINGS, feedback


def _target(card):
    turn = getattr(card, "_turn_id", None)
    if not turn or getattr(card, "role", None) != "assistant":
        return None, None
    host = card._resolve_footer_host()
    return (host.session_manager.get_current_session() if host else None), turn


def can_rate(context):
    return feedback(*_target(context.get("card"))) is not None


def build_menu(context):
    card = context.get("card")
    session, turn = _target(card)
    snapshot = feedback(session, turn)
    if not snapshot:
        return None

    menu = QMenu(card)

    def action(label):
        item = QAction(label, menu)
        menu.addAction(item)
        return item

    action("末次工具调用成功" if snapshot["ok"] else "末次工具调用失败").setEnabled(False)
    status = {
        "mismatch": "结果与预设条件不符",
        "no_evidence": "缺少验收证据",
        "error": "调用失败，无法验收",
        "verified": "部分步骤通过，任务未核实",
    }.get(snapshot["check"], "任务未核实")
    if snapshot["answer"] == "omitted":
        status = "已取到字段，回复未包含所需原值"
    action("预设验收条件已通过" if snapshot["complete"] else status).setEnabled(False)
    menu.addSeparator()

    def save(value):
        current, current_turn = _target(card)
        if current is session and turn == current_turn:
            if feedback(session, turn, trace=snapshot["trace"], rating=value):
                return
        QToolTip.showText(QCursor.pos(), "未保存评价，请重新打开原回复的菜单。", card)

    for value, label in RATINGS.items():
        item = action(label)
        item.setCheckable(True)
        item.setChecked(value == snapshot["rating"])
        item.triggered.connect(lambda checked=False, choice=value: save(choice))
    if snapshot["rating"]:
        menu.addSeparator()
        action("撤销评价").triggered.connect(lambda: save(""))
    return menu


def open_feedback(context):
    if menu := build_menu(context):
        menu.aboutToHide.connect(menu.deleteLater)
        menu.popup(QCursor.pos())
    return False
