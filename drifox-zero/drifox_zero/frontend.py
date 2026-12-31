"""可选的 Web 前端插件。宿主负责创建窗口、隔离页面和授予原生权限。"""

from __future__ import annotations

import base64
import hashlib
import re
from pathlib import Path

from .loaders._source_file import read_source

_TYPES = {
    ".html": "text/html",
    ".css": "text/css",
    ".js": "text/javascript",
    ".mjs": "text/javascript",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".webp": "image/webp",
    ".jpg": "image/jpeg",
    ".woff2": "font/woff2",
}
_MAX_FILE = 2 * 1024 * 1024
_MAX_TOTAL = 8 * 1024 * 1024


class Frontend:
    """只公开清单列出的静态资源。一次装载使用同一份字节快照。"""

    def __init__(self, directory: Path, spec: dict):
        if not isinstance(spec, dict) or set(spec) != {"entry", "files"}:
            raise ValueError("frontend 需要 entry 和 files")
        names = spec["files"]
        if not isinstance(names, list) or not 1 <= len(names) <= 128:
            raise ValueError("frontend.files 应列出 1 到 128 个文件")
        self.entry = spec["entry"]
        self.files: dict[str, bytes] = {}
        self.digests: dict[str, bytes] = {}
        total = 0
        for name in names:
            if (
                not isinstance(name, str)
                or not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,127}", name)
                or Path(name).suffix not in _TYPES
                or name in self.files
            ):
                raise ValueError("frontend.files 只接受不重复的 Web 资源文件名")
            content = read_source(directory / "frontend" / name, _MAX_FILE + 1, confined=True, private=True)
            total += len(content)
            if len(content) > _MAX_FILE or total > _MAX_TOTAL:
                raise ValueError("前端单文件最多 2 MiB，合计最多 8 MiB")
            self.files[name] = content
            self.digests[name] = hashlib.blake2b(content, digest_size=16).digest()
        if not isinstance(self.entry, str) or self.entry not in self.files or not self.entry.endswith(".html"):
            raise ValueError("frontend.entry 需要指向 files 中的 HTML 文件")

    def describe(self):
        return {"entry": self.entry, "files": {name: digest.hex() for name, digest in self.digests.items()}}

    def asset(self, name):
        if not isinstance(name, str) or name not in self.files:
            raise PermissionError("未声明的前端文件")
        return {"mime": _TYPES[Path(name).suffix], "base64": base64.b64encode(self.files[name]).decode("ascii")}


def mount(ctx, entry_file, service=None):
    """发布 request 服务。保留 @view、@asset 和 @call，其余参数只转发给注入的单个业务入口。"""
    from .capabilities.metadata import read_manifest

    directory = Path(entry_file).resolve(strict=True).parents[1]
    view = Frontend(directory, read_manifest(directory)["frontend"])
    target = ctx[service] if service else None

    def request(*args):
        if not args or args == ("@view",):
            return view.describe()
        if args[0] == "@asset" and len(args) == 2:
            return view.asset(args[1])
        if target is None or args[0] in ("@view", "@asset"):
            raise ValueError("未绑定的前端请求")
        if args[0] == "@call":
            return target(*args[1:])
        return target(*args)

    if service:
        from .node import forward_local

        forward_local(service)(request)
    ctx.provide("request", request)
