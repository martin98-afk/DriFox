"""只为已写入历史的会话保存最近一次推荐或 Esc 标记。"""

import json
from collections import OrderedDict
from pathlib import Path

from loguru import logger
from PyQt5.QtCore import QFileDevice, QIODevice, QSaveFile, QTimer


class HistoryCache:
    def __init__(self, owner, pool, limit):
        self.entries = OrderedDict()
        self.limit = limit
        self.path = None
        self.timer = QTimer(owner)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.flush)
        if pool is None or "storage.data_dir" not in pool:
            return
        try:
            root = pool["storage.data_dir"]
            if not root:
                return
            self.path = Path(root) / "plugin_data" / "system-follow-up" / "predictions.json"
            if not self.path.is_file() or self.path.stat().st_size > 256_000:
                return
            rows = json.loads(self.path.read_bytes())
            if not isinstance(rows, list):
                return
            for row in rows[-limit:]:
                if not isinstance(row, list) or len(row) != 4 or not all(isinstance(s, str) for s in row):
                    continue
                sid, model, fingerprint, text = row
                if sid and len(text) <= 120 and text.isprintable():
                    self.entries[sid] = (model, fingerprint, text)
        except Exception as exc:
            logger.debug(f"[system-follow-up] 读取历史推荐失败 {type(exc).__name__}")

    def remember(self, key, text, pool):
        if self.path is None:
            return
        try:
            # 未落库或临时会话只使用控制器的内存缓存。
            if pool["session.history"]["find_index"](key.session_id) is None:
                return
        except Exception:
            return
        self.entries[key.session_id] = (key.model, key.fingerprint, text)
        self.entries.move_to_end(key.session_id)
        if len(self.entries) > self.limit:
            self.entries.popitem(last=False)
        self.timer.start(150)

    def forget(self, sid):
        if self.entries.pop(sid, None) is not None:
            self.timer.start(150)

    def flush(self):
        self.timer.stop()
        if self.path is None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            data = json.dumps([[sid, *row] for sid, row in self.entries.items()], ensure_ascii=False).encode()
            output = QSaveFile(str(self.path))
            if not output.open(QIODevice.WriteOnly):
                raise OSError(output.errorString())
            output.setPermissions(QFileDevice.ReadOwner | QFileDevice.WriteOwner)
            if output.write(data) != len(data) or not output.commit():
                raise OSError(output.errorString())
        except OSError as exc:
            logger.debug(f"[system-follow-up] 保存历史推荐失败 {type(exc).__name__}")
