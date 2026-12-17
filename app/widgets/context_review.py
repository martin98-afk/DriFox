"""桌面输入复核。仅展示处理后的纯文本。"""

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QMessageBox

from app.plugins.registries.context_policy_registry import ContextPolicyRegistry


def confirm_input(parent, text: str) -> bool:
    preview = text
    for tier in ContextPolicyRegistry.get_instance().resolve_chain("send"):
        review = getattr(tier, "review_input", None)
        if callable(review):
            try:
                preview = review(preview)
                if not isinstance(preview, str):
                    raise TypeError
            except Exception:
                QMessageBox.warning(parent, "发送前检查失败", "已取消发送，请检查流水线设置。")
                return False
    if preview == text:
        return True
    dialog = QMessageBox(parent)
    dialog.setWindowTitle("发送前检查")
    dialog.setTextFormat(Qt.TextFormat.PlainText)
    dialog.setText("检测到疑似敏感信息。请展开详情查看遮蔽后的输入。")
    dialog.setInformativeText("本地历史会保留原文。如有误判，可以返回修改。")
    dialog.setDetailedText(preview)
    send = dialog.addButton("遮蔽后发送", QMessageBox.AcceptRole)
    cancel = dialog.addButton("返回修改", QMessageBox.RejectRole)
    dialog.setDefaultButton(cancel)
    dialog.setEscapeButton(cancel)
    dialog.exec_()
    return dialog.clickedButton() is send
