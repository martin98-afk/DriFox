"""输入框可撤销写入，保留当前附件和提及胶囊。"""
import ntpath
import os
import re
from collections import Counter
from typing import Callable

from loguru import logger
from PyQt5.QtGui import QTextCharFormat, QTextCursor


def write_input(ia, new_text: str, attachments: list[str], append: bool = False) -> bool:
    """两条入口共用一次可撤销的写入。仅还原当前仍存在的附件和原稿占位。"""
    if ia is None or not new_text.strip():
        return False
    current = ia.toPlainText()
    final = new_text
    if append and current:
        separator = "" if current.endswith("\n\n") else "\n" if current.endswith("\n") else "\n\n"
        final = current + separator + new_text

    def tokens(text):
        return Counter(re.findall(r"\[\[([^\[\]\n]+)\]\]", text))

    def basename(path):
        path = str(path)
        if path.startswith("\\\\") or path[1:3] == ":\\":
            return ntpath.basename(path)
        return os.path.basename(path)

    required = tokens(current) | Counter(basename(p) for p in attachments)
    missing = required - tokens(final)
    if missing:
        final += "\n" + " ".join(f"[[{name}]]" for name in missing.elements())

    sync = getattr(ia, "set_attachment_sync_enabled", None)
    convert = getattr(ia, "convert_placeholders_to_mentions", None)
    try:
        if callable(sync):
            sync(False)
        cursor = QTextCursor(ia.document())
        cursor.beginEditBlock()
        try:
            cursor.select(QTextCursor.Document)
            if callable(convert) and ("[[" in final or "@" in final):
                try:
                    insert_with_mentions(cursor, final, convert, attachments)
                except Exception:
                    # 部分宿主提及提供者可能失效。回退到完整文字，仍在同一次撤销操作内。
                    logger.warning("[input.write] 无法还原胶囊，已保留原始文字引用")
                    cursor.select(QTextCursor.Document)
                    cursor.insertText(final, QTextCharFormat())
            else:
                cursor.insertText(final, QTextCharFormat())
        finally:
            cursor.endEditBlock()
        cursor.movePosition(QTextCursor.End)
        ia.setTextCursor(cursor)
        return True
    except Exception as e:
        logger.warning(f"[input.write] 写回输入框异常: {e}")
        return False
    finally:
        if callable(sync):
            sync(True)


def insert_with_mentions(cursor: QTextCursor, text: str, convert: Callable, attachments: list[str]) -> None:
    """宿主按 Python 下标还原胶囊，Qt 光标却按 UTF-16 计数。转换阶段用单码元占位。"""
    plain = QTextCharFormat()
    astral = re.compile(r"[\U00010000-\U0010ffff]")
    if not astral.search(text):
        cursor.insertText(text, plain)
        convert(attachments)
        return

    # 不碰文件路径。文件名本身含补充字符时保留字面引用，发送仍可按原路径匹配。
    marker = next((chr(i) for i in range(0xe000, 0xf900) if chr(i) not in text), None)
    if not marker:
        cursor.insertText(text, plain)
        return
    cursor.insertText(astral.sub(marker, text), plain)
    convert(attachments)
    doc = cursor.document()
    pos = 0
    for char in astral.findall(text):
        match = doc.find(marker, pos)
        if match.isNull():
            # 自定义提及提供者意外消费了占位符时，优先保留完整原文。
            cursor.select(QTextCursor.Document)
            cursor.insertText(text, plain)
            return
        match.insertText(char, plain)
        pos = match.position()
