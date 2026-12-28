"""把 Servo 表单请求呈现为异步 Qt 对话框。"""

import re

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QColor
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QColorDialog,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QInputDialog,
    QFormLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QVBoxLayout,
)


def _apply_select_style(popup, choices, source):
    """单选下拉框在宿主测量、定位前跟随参考控件。"""
    from PyQt5 import sip

    combo = source()
    if combo is None or sip.isdeleted(combo) or not combo.styleSheet() or not choices.count():
        return
    # 父弹层完成初始化后再量新样式，否则 Qt 仍按旧字体和边框返回行高。
    popup.ensurePolished()
    popup.setAttribute(Qt.WA_TranslucentBackground)
    popup.layout().setContentsMargins(0, 0, 0, 0)
    popup.setStyleSheet(combo.styleSheet())
    choices.setMouseTracking(True)
    choices.setCursor(Qt.PointingHandCursor)
    choices.setFont(combo.font())

    # 在宿主根据弹层尺寸定位前，按新行高排整行，保留锚点宽度和屏幕边界。
    screen = popup.screen()
    limit = screen.availableGeometry().height() // 2 if screen else 400
    frame = 2 * choices.frameWidth()
    row_height = max(1, choices.sizeHintForRow(0))
    rows = min(choices.count(), 9, max(1, (limit - frame) // row_height))
    width = choices.sizeHintForColumn(0) + frame
    if rows < choices.count():
        width += choices.verticalScrollBar().sizeHint().width()
    width = max(choices.minimumWidth(), min(choices.maximumWidth(), width))
    choices.setFixedSize(width, row_height * rows + frame)
    popup.setFixedSize(choices.size())
    selected = choices.selectedItems()
    if selected:
        choices.setCurrentItem(selected[0])


def page_dialog(parent, event):
    """返回对话框及读取确认值的函数。取消和导航失效由调用者处理。"""
    kind = event["kind"]
    if kind == "file":
        dialog = QFileDialog(parent)
        dialog.setAcceptMode(QFileDialog.AcceptOpen)
        dialog.setFileMode(QFileDialog.ExistingFiles if event["multiple"] else QFileDialog.ExistingFile)
        patterns = ["*." + ext for ext in event["filters"] if re.fullmatch(r"[\w.+-]+", ext)]
        if patterns:
            dialog.setNameFilters(["网页推荐类型 (" + " ".join(patterns) + ")", "所有文件 (*)"])
        read = dialog.selectedFiles
    elif kind == "color":
        rgb = event.get("color") or {"red": 0, "green": 0, "blue": 0}
        dialog = QColorDialog(QColor(rgb["red"], rgb["green"], rgb["blue"]), parent)

        def read():
            color = dialog.currentColor()
            return {"red": color.red(), "green": color.green(), "blue": color.blue()}

    elif kind == "select":
        from PyQt5.QtWidgets import QApplication, QHBoxLayout, QPushButton

        from ..utils.design_tokens import Colors, readable_text_on
        from ..utils.appearance import get_font_family_css

        Colors.refresh()
        anchor = event.get("anchor")
        popup = bool(anchor)
        dialog = QDialog(parent, Qt.Popup | Qt.FramelessWindowHint) if popup else QDialog(parent)
        dialog.setObjectName("servoSelectDialog")
        layout = QVBoxLayout(dialog)
        if popup:
            layout.setContentsMargins(2, 2, 2, 2)
        else:
            layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)
        choices = QListWidget(dialog)
        choices.setObjectName("servoSelectChoices")
        choices.setSelectionMode(
            QAbstractItemView.MultiSelection if event["multiple"] else QAbstractItemView.SingleSelection
        )
        if popup:
            choices.setMinimumWidth(max(160, min(480, int(anchor[2]))))
            choices.setMaximumWidth(480)
        else:
            choices.setMinimumWidth(320)
            choices.setMaximumWidth(640)
        choices.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        choices.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        choices.setTextElideMode(Qt.ElideRight)
        layout.addWidget(choices)
        selected = set(event["selected"])
        for entry in event["options"]:
            group = entry.get("Optgroup")
            if group and group["label"]:
                heading = QListWidgetItem(group["label"], choices)
                heading.setFlags(Qt.NoItemFlags)
            for option in group["options"] if group else [entry["Option"]]:
                item = QListWidgetItem(option["label"], choices)
                item.setData(Qt.UserRole, option["id"])
                if option["is_disabled"]:
                    item.setFlags(Qt.NoItemFlags)
                item.setSelected(option["id"] in selected)

        accent_text = readable_text_on(Colors.TEXT_ACCENT, Colors.BUTTON_TEXT_ON_ACCENT)
        frame = f"border: 1px solid {Colors.BORDER};" if popup else ""
        dialog.setStyleSheet(f"""
            QDialog#servoSelectDialog {{ background-color: {Colors.CONTENT_BG}; color: {Colors.TEXT_PRIMARY}; {frame} }}
            QListWidget#servoSelectChoices {{
                background-color: {Colors.CONTENT_BG}; color: {Colors.TEXT_PRIMARY};
                border: 1px solid {Colors.BORDER}; border-radius: 6px;
                padding: 3px; outline: none; font-size: 13px; {get_font_family_css()}
            }}
            QListWidget#servoSelectChoices::item {{ padding: 4px 8px; }}
            QListWidget#servoSelectChoices::item:selected {{
                background-color: {Colors.TEXT_ACCENT}; color: {accent_text};
            }}
            QListWidget#servoSelectChoices::item:disabled {{ color: {Colors.TEXT_SECONDARY}; }}
            QPushButton#servoSelectCancel {{
                background-color: {Colors.CONTENT_BG}; color: {Colors.TEXT_PRIMARY};
                border: 1px solid {Colors.BORDER}; border-radius: 6px; padding: 5px 16px;
            }}
            QPushButton#servoSelectCancel:hover {{ border-color: {Colors.BORDER_ACCENT}; }}
            QPushButton#servoSelectAccept {{
                background-color: {Colors.TEXT_ACCENT}; color: {accent_text};
                border: none; border-radius: 6px; padding: 5px 16px; font-weight: 600;
            }}
        """)
        choices.ensurePolished()
        row_heights = [choices.sizeHintForRow(index) for index in range(choices.count())]
        fallback_row_height = choices.fontMetrics().height() + 16
        content_height = sum(height if height > 0 else fallback_row_height for height in row_heights)
        content_height = max(content_height, fallback_row_height)
        screen = dialog.screen() or QApplication.primaryScreen()
        available_height = screen.availableGeometry().height() if screen else 800
        max_list_height = max(48, min(480, int(available_height * 0.65) - 140))
        choices.setFixedHeight(min(content_height + 2 * choices.frameWidth() + 8, max_list_height))

        if not (popup and not event["multiple"]):
            button_row = QHBoxLayout()
            button_row.setSpacing(8)
            button_row.addStretch(1)
            cancel_button = QPushButton("取消", dialog)
            cancel_button.setObjectName("servoSelectCancel")
            accept_button = QPushButton("确定", dialog)
            accept_button.setObjectName("servoSelectAccept")
            for button in (cancel_button, accept_button):
                button.setMinimumWidth(88)
                button.setFixedHeight(36)
                button.setAutoDefault(False)
            accept_button.setDefault(True)
            cancel_button.clicked.connect(dialog.reject)
            accept_button.clicked.connect(dialog.accept)
            button_row.addWidget(cancel_button)
            button_row.addWidget(accept_button)
            layout.addLayout(button_row)
        source = getattr(parent, "_select_style_source", None)
        if popup and not event["multiple"] and source is not None:
            _apply_select_style(dialog, choices, source)
        dialog.adjustSize()
        if popup:
            from PyQt5.QtCore import QPoint

            x, y, width, height = anchor
            below = parent.mapToGlobal(QPoint(int(x), int(y + height)))
            popup_screen = QApplication.screenAt(below) or QApplication.primaryScreen()
            area = popup_screen.availableGeometry() if popup_screen else None
            size = dialog.size()
            px, py = below.x(), below.y()
            if area is not None:
                px = max(area.left(), min(px, area.right() - size.width()))
                if py + size.height() > area.bottom():
                    above = parent.mapToGlobal(QPoint(int(x), int(y))).y() - size.height()
                    py = above if above >= area.top() else max(area.top(), area.bottom() - size.height())
            dialog.move(px, py)
            # 单选下拉由 ServoView._show_control 用非模态 show() 打开，避免 macOS 把 QDialog.open()
            # 转成窗口 Sheet 导致锁死在父窗口居中；记下的坐标在 show() 后再次落位。
            dialog._servo_popup_pos = (px, py)
            if not event["multiple"]:
                dialog.setProperty("_servo_select_popup", True)
                choices.itemClicked.connect(
                    lambda item: dialog.accept() if item.flags() & Qt.ItemIsEnabled else None
                )
            choices.itemActivated.connect(
                lambda item: dialog.accept() if item.flags() & Qt.ItemIsEnabled else None
            )

        def read():
            return [item.data(Qt.UserRole) for item in choices.selectedItems()]

    elif kind == "auth":
        dialog = QDialog(parent)
        form = QFormLayout(dialog)
        realm = QLabel(("代理认证，目标站点 " if event["proxy"] else "站点认证 ") + event["origin"])
        realm.setTextFormat(Qt.PlainText)
        form.addRow(realm)
        user = QLineEdit()
        password = QLineEdit()
        password.setEchoMode(QLineEdit.Password)
        form.addRow("用户名", user)
        form.addRow("密码", password)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)

        def read():
            return {"user": user.text(), "password": password.text()}

    elif kind == "prompt":
        dialog = QInputDialog(parent)
        dialog.setLabelText(event["text"])
        for label in dialog.findChildren(QLabel):
            label.setTextFormat(Qt.PlainText)
        dialog.setTextValue(event["value"])
        read = dialog.textValue
    else:
        dialog = QMessageBox(parent)
        dialog.setTextFormat(Qt.PlainText)
        if kind == "permission":
            dialog.setText("当前标签内的网页内容请求权限 " + event["feature"] + "。允许此次请求？")
        else:
            dialog.setText(event["text"])
        dialog.setStandardButtons(QMessageBox.Ok if kind == "alert" else QMessageBox.Ok | QMessageBox.Cancel)
        dialog.setDefaultButton(QMessageBox.Ok if kind == "alert" else QMessageBox.Cancel)

        def read():
            return dialog.standardButton(dialog.clickedButton()) == QMessageBox.Ok

    titles = {
        "file": "网页选择文件",
        "color": "网页选择颜色",
        "select": "网页选项",
        "auth": "HTTP 身份验证",
        "permission": "网页权限",
        "prompt": "网页输入",
        "confirm": "网页确认",
        "alert": "网页消息",
    }
    dialog.setWindowTitle(titles[kind])
    return dialog, read
