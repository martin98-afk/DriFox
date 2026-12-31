"""远程文件操作。所有入口（包括回复中的路径）共用电脑端的共享目录。"""

from __future__ import annotations

import hashlib
import os
import re
import stat
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import quote, unquote

from .bridge import project_folder
from .uploads import valid_filename

TEXT_LIMIT = 2 * 1024**2
UPLOAD_LIMIT = 256 * 1024**2
MEDIA_LIMIT = 64 * 1024**2
CHUNK = 256 * 1024
MEDIA = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".avif": "image/avif",
    ".bmp": "image/bmp",
    ".pdf": "application/pdf",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".m4a": "audio/mp4",
    ".ogg": "audio/ogg",
    ".mp4": "video/mp4",
    ".webm": "video/webm",
    ".mov": "video/quicktime",
}
_WRITE = threading.Lock()
_DENIED = "文件未共享，请在电脑「设置 → 远程对话 → 文件共享」添加所在文件夹"


class FileError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def _visible(name):
    return valid_filename(name) and not name.startswith(".")


def _regular(info):
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1


def _safe_root(path: Path, data: Path):
    return (
        path.is_absolute()
        and path != path.parent
        and not Path.home().is_relative_to(path)
        and not path.name.startswith(".")
        # 源码项目可包含 .drifox，但隐藏子树仍不可浏览。禁止直接共享配置和设备记录。
        and (not data.is_relative_to(path) or any(part.startswith(".") for part in data.relative_to(path).parts))
        and not path.is_relative_to(data)
    )


def shared_folders(config, data):
    folders = {}
    if isinstance(config, list):
        for row in config:
            if isinstance(row, dict) and isinstance(row.get("path"), str):
                path = Path(row["path"])
                if _safe_root(path, data) and ".." not in path.parts:
                    folders[path] = row.get("write") is True
    return folders


def inbox(data):
    path = data / "收发箱"
    path.mkdir(mode=0o700, exist_ok=True)
    return path


def _roots(service):
    data = service.auth.data_dir().resolve()
    return {inbox(data): True, **shared_folders(service.host_call(service.config).get("file_roots"), data)}


def _target(roots, raw, *, writing=False):
    if not isinstance(raw, str) or not raw or len(raw) > 4096 or "\0" in raw:
        raise FileError("路径无效")
    path = Path(raw)
    root = max((r for r in roots if path.is_relative_to(r)), key=lambda r: len(r.parts), default=None)
    if root is None or any(not _visible(part) for part in path.relative_to(root).parts):
        raise FileError(_DENIED, 403)
    if writing and not roots[root]:
        raise FileError("此文件夹仅允许查看和下载", 403)
    # 桌面保存的是规范路径。拒绝共享目录被替换、链接跳转及 Windows 目录联接。
    if path.resolve(strict=True) != path or path.is_symlink() or path.is_junction():
        raise FileError("不支持访问链接", 403)
    info = path.lstat()
    if not (stat.S_ISDIR(info.st_mode) or _regular(info)):
        raise FileError("仅支持普通文件和文件夹", 403)
    return path, root


def _listing(roots, raw):
    if not raw:
        return {"items": [{"path": str(r), "name": r.name, "dir": True, "write": w} for r, w in roots.items()]}
    path, root = _target(roots, raw)
    items = []
    with os.scandir(path) as entries:
        for entry in entries:
            if not _visible(entry.name) or entry.is_symlink() or entry.is_junction():
                continue
            try:
                info = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            folder = stat.S_ISDIR(info.st_mode)
            if folder or _regular(info):
                items.append(dict(name=entry.name, path=entry.path, dir=folder, size=info.st_size, time=info.st_mtime))
    items.sort(key=lambda i: (not i["dir"], i["name"].casefold()))
    crumbs = [{"name": p.name, "path": str(p)} for p in [*reversed(path.parents), path] if p.is_relative_to(root)]
    return dict(items=items, write=roots[root], crumbs=crumbs)


@contextmanager
def _reader(path):
    if not _regular(path.lstat()):
        raise FileError("请选择普通文件")
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if not _regular(info):
            raise FileError("不支持访问链接", 403)
        yield stream, info


def _text(path):
    with _reader(path) as (source, info):
        raw = source.read(TEXT_LIMIT + 1)
    if len(raw) > TEXT_LIMIT or re.search(rb"[\x00-\x08\x0b\x0e-\x1f]", raw):
        raise FileError("仅支持预览和编辑 2 MiB 以内的 UTF-8 文本，可下载原文件", 415)
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeError:
        raise FileError("无法预览此格式，可下载原文件", 415) from None
    return raw, text, hashlib.sha256(raw).hexdigest(), info


@contextmanager
def _temporary(path):
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".remote-", delete=False) as out:
        tmp = Path(out.name)
        try:
            yield out, tmp
        finally:
            out.close()
            tmp.unlink(missing_ok=True)


def _save(roots, body):
    path, _ = _target(roots, body.get("path"), writing=True)
    text = body.get("text")
    if not isinstance(text, str) or re.search(r"[\x00-\x08\x0b\x0e-\x1f]", text):
        raise FileError("无效的文本内容")
    with _WRITE:
        raw, old, revision, info = _text(path)
        if revision != body.get("revision"):
            raise FileError("电脑上的文件已更改，请先复制编辑内容，再重新打开文件", 409)
        if not info.st_mode & 0o222:
            raise FileError("电脑上的文件为只读", 403)
        newline = "\r\n" if "\r\n" in old else "\r" if "\r" in old and "\n" not in old else "\n"
        data = text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", newline)
        encoded = data.encode("utf-8-sig" if raw.startswith(b"\xef\xbb\xbf") else "utf-8")
        if len(encoded) > TEXT_LIMIT:
            raise FileError("编辑内容超过 2 MiB", 413)
        with _temporary(path) as (out, temp):
            out.write(encoded)
            out.close()
            temp.chmod(info.st_mode & 0o777)
            current = path.lstat()
            if not os.path.samestat(info, current) or current.st_mtime_ns != info.st_mtime_ns:
                raise FileError("文件已在其他位置修改，未覆盖原件", 409)
            os.replace(temp, path)
    return {"revision": hashlib.sha256(encoded).hexdigest(), "size": len(encoded)}


def _upload(handler, roots):
    size = handler.headers.get("Content-Length", "")
    if not size.isdigit() or len(size) > 10 or int(size) > UPLOAD_LIMIT:
        raise FileError("单个文件最大 256 MiB", 413)
    parent, _ = _target(roots, unquote(handler.headers.get("X-Folder", "")), writing=True)
    name = unquote(handler.headers.get("X-Filename", ""))
    if not _visible(name):
        raise FileError("请更换文件名，不支持隐藏文件或特殊字符")
    path = parent / name
    with _temporary(path) as (out, temp):
        remaining = int(size)
        while remaining:
            block = handler.rfile.read(min(CHUNK, remaining))
            if not block:
                raise FileError("上传中断，未写入文件")
            remaining -= out.write(block)
        out.close()
        if not handler.service.auth.is_valid(handler._token()):
            raise FileError("设备需要重新配对", 401)
        _target(_roots(handler.service), str(parent), writing=True)
        # 原子发布且不替换已有文件。Windows 的 rename 自带同名保护。
        if os.name == "nt":
            os.rename(temp, path)
        else:
            os.link(temp, path)
    return {}


def _transfer(handler, path, preview):
    media = MEDIA.get(path.suffix.lower())
    if preview and not media:
        raw, text, revision, info = _text(path)
        return {"text": text, "revision": revision, "size": len(raw), "editable": bool(info.st_mode & 0o222)}
    with _reader(path) as (source, info):
        if preview and info.st_size > MEDIA_LIMIT:
            raise FileError("媒体预览上限为 64 MiB，可下载原文件", 413)
        handler.send_response(200)
        handler.send_header("Content-Type", media if preview else "application/octet-stream")
        handler.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + quote(path.name))
        handler.send_header("Content-Length", str(info.st_size))
        handler.send_header("Cache-Control", "no-store")
        handler.send_header("X-Content-Type-Options", "nosniff")
        handler.end_headers()
        remaining = info.st_size
        try:
            while remaining:
                chunk = source.read(min(remaining, CHUNK))
                if not chunk:
                    break
                handler.wfile.write(chunk)
                remaining -= len(chunk)
        except OSError:
            handler.close_connection = True
        if remaining:
            handler.close_connection = True


def handle_files(handler, action):
    """已配对设备专用。上传使用原始字节流，其他请求使用 JSON，不在网址暴露路径。"""
    try:
        roots = _roots(handler.service)
        if action == "upload":
            result = _upload(handler, roots)
        else:
            body = handler._body(TEXT_LIMIT * 6 + 8192 if action == "save" else 32768)
            if body is None:
                return
            raw = body.get("path")
            if action == "list":
                result = _listing(roots, raw)
            elif action == "save":
                result = _save(roots, body)
            elif action in ("preview", "download"):
                if action == "download" and isinstance(raw, str) and raw and not Path(raw).is_absolute():
                    project = body.get("project")
                    directory = (
                        handler.service.host_call(project_folder, project)
                        if isinstance(project, str) and project
                        else ""
                    )
                    if not directory:
                        raise FileError("此会话没有项目目录，请使用文件的完整路径")
                    raw = str(Path(directory) / raw)
                path, _ = _target(roots, raw)
                result = _transfer(handler, path, action == "preview")
                if result is None:
                    return
            else:
                raise FileError("未知操作", 404)
        handler._json({"ok": True, **result})
        return
    except FileError as exc:
        status, message = exc.status, str(exc)
    except FileExistsError:
        status, message = 409, "已存在同名文件，请重命名后上传"
    except FileNotFoundError:
        status, message = 404, "文件或文件夹已移动或不存在"
    except OSError, ValueError:
        status, message = 400, "无法访问，请检查文件名、电脑权限与磁盘空间"
    handler.close_connection = True
    handler._json({"ok": False, "error": message}, status)
