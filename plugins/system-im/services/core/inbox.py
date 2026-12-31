"""只在接收和宿主接管之间暂存消息。SQLite 提交前刷盘，提交失败的孤儿在启动时清理。"""

import json
import os
from uuid import UUID

from loguru import logger

from drifox_zero.sdk import MessageEvent


class Inbox:
    def __init__(self, root):
        self.root = root / "inbox"

    def path(self, key):
        return self.root / (UUID(hex=key).hex + ".json")

    def save(self, key, event):
        payload = json.dumps(
            dict(
                text=event.text,
                chat_id=event.chat_id,
                media_urls=event.media_urls or [],
                media_types=event.media_types or [],
            ),
            ensure_ascii=False,
        ).encode()
        self.root.mkdir(mode=0o700, exist_ok=True)
        fd = os.open(self.path(key), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        if hasattr(os, "O_DIRECTORY"):
            directory = os.open(self.root, os.O_DIRECTORY | os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)

    def read(self, row, route):
        data = json.loads(self.path(row["id"]).read_bytes())
        if not isinstance(data, dict) or data.get("chat_id") != route.chat_id:
            raise ValueError("已切换投递地址")
        text = data.get("text")
        if not isinstance(text, str) or text.lstrip().startswith("/"):
            raise ValueError("不能恢复指令")
        for name in ("media_urls", "media_types"):
            if not isinstance(data[name], list) or not all(isinstance(item, str) for item in data[name]):
                raise ValueError("附件信息损坏")
        return MessageEvent(
            text=text,
            platform=route.platform,
            chat_type=route.chat_type,
            chat_id=route.chat_id,
            user_id=row["sender"],
            message_id=row["message_id"] or "",
            media_urls=data["media_urls"],
            media_types=data["media_types"],
        )

    def discard(self, key):
        try:
            self.path(key).unlink(missing_ok=True)
        except OSError, ValueError:
            logger.warning("[Gateway] 临时收件清理失败，将在下次启动时重试")

    def sweep(self, pending):
        for path in self.root.glob("*.json"):
            if path.stem not in pending:
                self.discard(path.stem)
