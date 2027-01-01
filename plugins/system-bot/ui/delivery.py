"""从主对话的实际文件记录生成交付列表。仅用户选择目的地后开始本地复制。"""

import os
import re
from pathlib import Path
from urllib.parse import unquote, urlsplit

from PyQt5.QtCore import QIODevice, QObject, QRunnable, QSaveFile, pyqtSignal

_LINK = re.compile(r"\[[^\[\]\n]*\]\((<[^>\n]+>|(?:[^()\n]|\([^()\n]*\))+)\)")


def local_path(href, base="", *, allow_folder=False):
    href = href.strip().removeprefix("<").removesuffix(">")
    if href.lower().startswith("file://"):
        url = urlsplit(href)
        if url.netloc not in ("", "localhost"):
            return ""
        href = url.path
        if os.name == "nt" and re.match(r"^/[A-Za-z]:/", href):
            href = href[1:]
    elif not (os.name == "nt" and re.match(r"^[A-Za-z]:[\\/]", href)):
        if re.match(r"[a-z][a-z0-9+.-]+:", href, re.I) or href.startswith("#"):
            return ""
    value = unquote(href)
    if not value or value.startswith(("//", "\\\\")) or any(ord(c) < 32 for c in value):
        return ""
    path = Path(value).expanduser() if value.startswith("~/") else Path(value)
    if not path.is_absolute():
        if not allow_folder and not path.suffix and not value.startswith(("./", "../")):
            return ""
        path = Path(base) / path
    return os.path.normpath(path)


def files(row):
    """构建索引不查询磁盘，流式输出未结束之前不解析 Markdown。"""
    found = {}
    for item in row.get("attachments") or []:
        if path := item.get("path"):
            found[path] = dict(path=path, name=item.get("name") or Path(path).name, source="附件")
    for event in row.get("toolEvents") or []:
        if event.get("status") == "completed" and (path := event.get("file")):
            found[path] = dict(path=path, name=Path(path).name, source="已写入")
    if row.get("who") not in {"User", "System"} and not row.get("progress") and "](" in row.get("text", ""):
        for match in _LINK.finditer(row["text"]):
            raw = match.group(1).strip()
            try:
                path = local_path(raw, row.get("fileBase") or "")
            except ValueError:
                continue
            if path and path not in found and Path(path).name:
                found[path] = dict(path=path, name=Path(path).name, source="对话链接")
    return list(found.values())


def source(controller, payload):
    """用行 ID 再核对原始记录。不能用任意网页路径或其他会话的行导出文件。"""
    if controller.current is not controller.primary:
        raise ValueError("请从主对话中保存文件。")
    row = next((r for r in controller.primary["chat"] if r["id"] == payload.get("lineId")), None)
    item = next((f for f in files(row) if f["path"] == payload.get("path")), None) if row else None
    if not item:
        raise ValueError("消息内没有这份文件。")
    path = Path(item["path"])
    if item["source"] == "附件":
        from .turn import file_path

        path = file_path(controller.store.home, item)
    elif not path.is_absolute():
        base = controller.api._work_dir_for_line({"id": controller.primary["id"], "lineId": payload["lineId"]})
        path = Path(base) / path
    try:
        path = path.resolve(strict=True)
    except OSError as exc:
        raise ValueError("文件不存在或无法访问。") from exc
    if not path.is_file():
        raise ValueError("只能另存为普通文件。")
    return path, Path(item["name"].replace("\\", "/")).name or path.name


class Result(QObject):
    finished = pyqtSignal(str)


class Export(QRunnable):
    def __init__(self, path, dest):
        super().__init__()
        self.path = path
        self.dest = dest
        self.result = Result()

    def run(self):
        target = QSaveFile(str(self.dest))
        try:
            if not target.open(QIODevice.OpenModeFlag.WriteOnly):
                raise OSError(target.errorString())
            with self.path.open("rb") as stream:
                while data := stream.read(1024 * 1024):
                    if target.write(data) != len(data):
                        raise OSError(target.errorString())
            if not target.commit():
                raise OSError(target.errorString())
        except OSError as error:
            if target.isOpen():
                target.cancelWriting()
            self.result.finished.emit(f"保存失败，{error}")
        else:
            self.result.finished.emit(f"已保存到 {self.dest}")
