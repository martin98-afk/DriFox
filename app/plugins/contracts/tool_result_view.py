"""受验证的工具结果视图 v1；消息的归组和生命周期由宿主决定。"""
from copy import deepcopy
from pathlib import Path
from typing import NamedTuple

from loguru import logger


class Text(NamedTuple):
    text: str
    muted: bool


class Image(NamedTuple):
    path: str
    width: int
    height: int
    revision: int


class ResultView(NamedTuple):
    header: bool
    items: tuple[Text | Image, ...]


def _parse(data, assets):
    if not isinstance(data, dict) or data.keys() - {"version", "header", "items"}:
        raise ValueError("视图结构无效")
    if type(data.get("version")) is not int or data["version"] != 1:
        raise ValueError("视图版本无效")
    header, nodes = data.get("header", True), data.get("items")
    if type(header) is not bool or not isinstance(nodes, list) or not 1 <= len(nodes) <= 16:
        raise ValueError("视图数量或头部字段无效")
    items = []
    for node in nodes:
        if not isinstance(node, dict):
            raise ValueError("视图元素须为对象")
        if node.get("kind") == "text" and not node.keys() - {"kind", "text", "muted"}:
            text, muted = node.get("text"), node.get("muted", False)
            if type(text) is not str or not 0 < len(text) <= 4096 or type(muted) is not bool:
                raise ValueError("视图文本无效")
            items.append(Text(text, muted))
        elif node.get("kind") == "image" and not node.keys() - {"kind", "arg", "width", "height", "action"}:
            width, height = node.get("width"), node.get("height")
            if not all(type(n) is int and 1 <= n <= 512 for n in (width, height)):
                raise ValueError("图片缩略图尺寸越界")
            key = node.get("arg")
            if node.get("action") != "preview_image" or key not in assets:
                raise ValueError("图片资源或预览动作未获授权")
            path, revision = assets[key]
            items.append(Image(path, width, height, revision))
        else:
            raise ValueError("未知视图元素")
    return ResultView(header, tuple(items))


def prepare_result_view(block, host):
    if block.get("type") != "tool_result":
        return
    from app.tools.registry import ToolRegistry

    block.pop("_result_view", None)
    block.pop("_view_key", None)
    entry = ToolRegistry.get_instance().get(block.get("name", ""))
    if not entry or entry.render_mode == "none":
        return
    render = getattr(entry, "result_view", None)
    if not callable(render):
        return
    assets, args = {}, block.get("arguments") or {}

    def image_info(key):
        import os
        from app.plugins.capabilities.registry import CapabilityRegistry
        from PyQt5.QtGui import QImageReader

        if key not in ("path", "file_path") or not block.get("success") or not args.get(key):
            return None
        raw = os.path.expandvars(args[key])
        if raw.startswith(("//", chr(92) * 2)) or "://" in raw:
            return None
        path = Path(raw).expanduser()
        if not path.is_absolute():
            owner = entry.source.removeprefix("plugin:")
            declared = CapabilityRegistry.get_instance().resolve_declared(owner)
            if not declared or "workdir.read" not in declared:
                return None
            root = host._get_current_workdir()
            if not root:
                return None
            path = Path(root) / path
        if not path.is_absolute() or not path.is_file():
            return None
        reader = QImageReader(str(path))
        size = reader.size()
        if size.isEmpty() or bytes(reader.format()).lower() not in (b"png", b"jpeg", b"jpg", b"gif", b"webp", b"bmp"):
            return None
        stat = path.stat()
        assets[key] = (str(path), stat.st_mtime_ns)
        return {"width": size.width(), "height": size.height(), "bytes": stat.st_size,
                "format": path.suffix[1:].upper()}

    try:
        ctx = {"version": 1, "name": entry.name, "arguments": deepcopy(args), "result": str(block.get("result", "")),
               "success": bool(block.get("success")), "image_info": image_info}
        data = render(ctx)
        if data is not None:
            view = _parse(data, assets)
            if ToolRegistry.get_instance().get(entry.name) is entry:
                block["_result_view"] = view
    except Exception as exc:
        logger.warning("工具视图回退：{} / {} / {}", entry.source, entry.name, type(exc).__name__)
