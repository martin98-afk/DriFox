"""仅在本机统计用户选定目录的元数据，不打开文件，也不保存报告。"""

import os
import stat
from heapq import heappush, heappushpop
from pathlib import Path
from threading import Event, Thread

from .store import uid


class StorageScan:
    def __init__(self, path: str):
        self.root = Path(path)
        self.id = uid()
        self.cancelled = Event()
        self.count = 0
        self.result = None

    def start(self):
        Thread(target=self.run, name="bot-storage", daemon=True).start()

    def snapshot(self):
        return self.result or dict(id=self.id, status="running", count=self.count)

    def run(self, limit=200_000):
        try:
            self.result = self._scan(limit)
        except (ValueError, OSError) as exc:
            self.result = dict(id=self.id, status="error", error=str(exc))

    def _scan(self, limit):
        root = self.root.resolve(strict=True)
        device = root.stat().st_dev
        stack = [root]
        total = skipped = visited = 0
        largest = []
        partial = False
        while stack and not partial:
            if self.cancelled.is_set():
                return None
            folder = stack.pop()
            try:
                # 待处理目录可能在排队后被替换为链接。
                if folder.resolve(strict=True) != folder:
                    skipped += 1
                    continue
                # Windows 的 DirEntry.stat 缓存常把 st_dev 填为 0。每个目录核对一次卷号，
                # 普通文件沿用父目录卷号，不为每个文件额外打开句柄。重解析点始终跳过。
                if os.name == "nt" and folder != root and folder.stat().st_dev != device:
                    skipped += 1
                    continue
                with os.scandir(folder) as entries:
                    for entry in entries:
                        if self.cancelled.is_set():
                            return None
                        if visited >= limit:
                            partial = True
                            break
                        visited += 1
                        try:
                            info = entry.stat(follow_symlinks=False)
                        except OSError:
                            skipped += 1
                            continue
                        entry_device = info.st_dev
                        if os.name == "nt" and not entry_device:
                            entry_device = device
                        if (
                            entry_device != device
                            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                        ):
                            skipped += 1
                        elif stat.S_ISDIR(info.st_mode):
                            stack.append(Path(entry.path))
                        elif stat.S_ISREG(info.st_mode):
                            self.count += 1
                            total += info.st_size
                            item = (info.st_size, entry.path)
                            if len(largest) < 10:
                                heappush(largest, item)
                            else:
                                heappushpop(largest, item)
                        else:
                            skipped += 1
            except OSError:
                if folder == root:
                    raise
                skipped += 1
        return dict(
            id=self.id,
            status="done",
            folder=str(root),
            count=self.count,
            total=total,
            skipped=skipped,
            partial=partial,
            files=[
                dict(size=size, path=str(Path(path).relative_to(root)), absolute=path)
                for size, path in sorted(largest, reverse=True)
            ],
        )
