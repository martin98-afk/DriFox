"""会话图片画廊：收集当前会话里可预览的图片，供图片预览左右切换。

来源（按会话顺序、按图片 key 去重）：
- 用户消息图片附件（路径 / data URI / image_ref 落盘副本）
- 正文 Markdown / HTML 里的本地或 data: 图片
- 工具结果视图里的图片（read 图片结果等）
- 成果栏图片（artifacts）
已渲染卡片优先读卡片实时数据（流式 / 运行态），未渲染批次回落到消息数据。
远程 http(s) 图片不参与收集，当前正在看的远程图仍以已解码
的 pixmap 形式留在队列里。
"""

from __future__ import annotations

import base64
import hashlib
import html
import os
import re
import types

from PyQt5.QtCore import QBuffer, QByteArray, QIODevice, QObject, QSize, QThreadPool, Qt, QUrl, pyqtSignal
from PyQt5.QtGui import QImage, QImageIOHandler, QImageReader, QPixmap

from ..dependencies import constants
from .attachment_media import is_video

_IMAGE_EXTS = frozenset(constants.IMAGE_EXTENSIONS) | {".svg"}

# 排除示例代码，兼容生成器用尖括号包裹的路径和正文中带空格、括号的绝对路径。
_CODE_RE = re.compile(r"^ {0,3}(```|~~~).*?(?:^ {0,3}\1|\Z)|`[^`\n]+`", re.MULTILINE | re.DOTALL)
_MD_IMAGE_RE = re.compile(
    r"!\[[^\]\n]*\]\(\s*(?:<([^>\n]+)>|((?:[A-Za-z]:[\\/]|/)(?:[^()\n]|\([^()\n]*\))+?|[^\s)\n]+))"
    r"(?:\s+[\"'][^\"'\n]*[\"'])?\s*\)"
)
_HTML_IMG_START = re.compile(r"<img\b", re.IGNORECASE)
_HTML_IMG_RE = re.compile(r"<img\b[^>]*?\bsrc\s*=\s*([\"'])(.*?)\1", re.IGNORECASE | re.DOTALL)


def _data_digest(uri: str) -> str:
    digest = hashlib.sha1()
    step = 128 * 1024
    for start in range(0, len(uri), step):
        digest.update(uri[start : start + step].encode("utf-8", "ignore"))
    return digest.hexdigest()


class PreviewImage:
    """预览队列里的一张图。path / data_uri / url 三选一，pixmap 可作缓存。"""

    __slots__ = ("path", "data_uri", "url", "pixmap", "_key")

    def __init__(self, *, path: str | None = None, data_uri: str | None = None,
                 url: str | None = None, pixmap: QPixmap | None = None):
        self.path = path
        self.data_uri = data_uri
        self.url = url
        self.pixmap = pixmap
        if path:
            self._key = "path:" + os.path.normcase(path)
        elif data_uri:
            self._key = None
        elif url:
            self._key = "url:" + url
        else:
            self._key = ""

    @property
    def key(self) -> str:
        if self._key is None:
            self._key = "data:" + _data_digest(self.data_uri or "")
        return self._key

    def _match_key(self) -> str:
        # 内嵌图直接按不可变原串比较，复用 str 已算过的哈希。只在本次画廊收集期间持有。
        # 与旧摘要一致，忽略孤立代理码点。
        if not self.path and self.data_uri:
            if self.data_uri.isascii():
                return self.data_uri
            return self.data_uri.encode("utf-8", "ignore").decode("utf-8")
        return self.key

    def load_pixmap(self) -> QPixmap | None:
        if self.pixmap is not None and not self.pixmap.isNull():
            return QPixmap(self.pixmap)
        try:
            image = read_preview_image(self.path, self.data_uri)
        except OSError:
            return None
        return None if image.isNull() else QPixmap.fromImage(image)


def _inline_image_bytes(data_uri: str, offset: int) -> bytes | QByteArray:
    """原图与缩略图共享分块解码，避免大图切片和 ASCII 副本同时驻留。"""
    size = len(data_uri) - offset
    if size <= 128 * 1024:
        return base64.b64decode(data_uri[offset:].encode("ascii", "ignore"))
    from ..dependencies import image_utils

    raw = QByteArray()
    raw.reserve(size // 4 * 3)
    for chunk in image_utils.iter_decoded_image(data_uri, offset, errors="ignore"):
        raw.append(chunk)
    return raw


def _read_oriented(reader: QImageReader, height: int) -> QImage:
    reader.setAutoTransform(True)
    if height:
        # Qt 先按原始方向缩放再应用 EXIF。90° 和 270° 的照片要按原始宽度计算图高。
        size = reader.size()
        rotate = int(reader.transformation() & QImageIOHandler.Transformation.TransformationRotate90) != 0
        if rotate:
            size.transpose()
        if size.isValid() and size.height() > height:
            target = QSize(max(1, round(size.width() * height / size.height())), height)
            reader.setScaledSize(target.transposed() if rotate else target)
    return reader.read()


def read_preview_image(path: str | None, data_uri: str | None, *, thumbnail_height: int = 0) -> QImage:
    """只访问本地文件或内嵌数据。工作线程不持有预览控件或 QPixmap。"""
    if path:
        reader = QImageReader(path)
        image = _read_oriented(reader, thumbnail_height)
        if not image.isNull() or thumbnail_height:
            return image
        if not data_uri:
            raise OSError(reader.errorString())
    if data_uri:
        offset = data_uri.find(",") + 1
        if not offset and not thumbnail_height:
            return QImage()
        buffer = QBuffer()
        try:
            buffer.setData(_inline_image_bytes(data_uri, offset))
        except ValueError:
            # 旧消息可能省略结尾的填充，缩略图与打开原图均保留 Qt 的宽松解码兜底。
            buffer.setData(QByteArray.fromBase64(data_uri[offset:].encode("ascii", "ignore")))
        buffer.open(QIODevice.OpenModeFlag.ReadOnly)
        return _read_oriented(QImageReader(buffer), thumbnail_height)
    return QImage()


class PreviewRead(QObject):
    """后台解码原图。只把 QImage 交回主线程，不持有窗口或缓存整本画廊。"""

    finished = pyqtSignal(QImage)

    def __init__(self, path, data_uri=None, *, index=0):
        super().__init__()
        self.index = index
        self.path = path
        self.data_uri = data_uri
        self.error = ""
        self.cancelled = False

    def cancel(self):
        self.cancelled = True
        self.data_uri = None

    def start(self, receive):
        self.finished.connect(receive, Qt.QueuedConnection)
        QThreadPool.globalInstance().start(self._run)

    def _run(self):
        try:
            image = QImage() if self.cancelled else read_preview_image(self.path, self.data_uri)
            if not self.cancelled and not image.isNull():
                fmt = QImage.Format_ARGB32_Premultiplied if image.hasAlphaChannel() else QImage.Format_RGB32
                image = image.convertToFormat(fmt)
        except Exception as exc:
            self.error = str(exc)
            image = QImage()
        self.finished.emit(QImage() if self.cancelled else image)


def _resolve_local_path(raw: str, workdir: str | None = None) -> str | None:
    """路径 / file:// URL → 存在的绝对路径；相对路径按 workdir 解析。"""
    if not isinstance(raw, str):
        return None
    raw = raw.strip()
    if not raw or raw.startswith(("data:", "http://", "https://", "qrc:", "blob:")):
        return None
    if len(raw) >= 2 and raw.startswith("<") and raw.endswith(">"):
        raw = raw[1:-1].strip()
    if raw.startswith("file:"):
        try:
            local = QUrl(raw).toLocalFile()
        except Exception:
            return None
        if not local:
            return None
        path = os.path.normpath(local)
        return path if os.path.isfile(path) else None
    expanded = os.path.expandvars(os.path.expanduser(raw))
    if "\n" in expanded or "\x00" in expanded:
        return None
    if os.path.isabs(expanded):
        path = os.path.normpath(expanded)
        return path if os.path.isfile(path) else None
    candidates = []
    if workdir:
        candidates.append(os.path.join(workdir, expanded))
    candidates.append(expanded)
    for candidate in candidates:
        if os.path.isfile(candidate):
            return os.path.normpath(os.path.abspath(candidate))
    return None


def image_from_source(raw: str | None, workdir: str | None = None,
                      pixmap: QPixmap | None = None) -> PreviewImage | None:
    """把路径 / file:// URL / data URI / http URL 转成 PreviewImage。

    http(s) 只有带 pixmap（当前正在看的图）时才接受，不参与批量收集。
    """
    if not isinstance(raw, str):
        return None
    raw = html.unescape(raw.strip())
    if not raw:
        return None
    if raw.startswith("data:"):
        if not raw.startswith("data:image"):
            return None
        return PreviewImage(data_uri=raw, pixmap=pixmap)
    if raw.startswith(("http://", "https://")):
        return PreviewImage(url=raw, pixmap=pixmap) if pixmap is not None else None
    path = _resolve_local_path(raw, workdir)
    if path is None:
        return None
    # _resolve_local_path 已检查文件是否存在。翻页时仍由解码器处理文件被移走的情况。
    return PreviewImage(path=path, pixmap=pixmap)


def _source_key(raw: str | None, workdir: str | None = None) -> str:
    """源字符串 → 画廊内部匹配键。"""
    image = image_from_source(raw, workdir, pixmap=None)
    # http 当前图不在收集集里，按 url key 也匹配不到；直接构造 key 即可
    if image is not None:
        return image._match_key()
    if isinstance(raw, str):
        raw = raw.strip()
        if raw.startswith(("http://", "https://")):
            return "url:" + raw
        if raw.startswith("data:image"):
            return "data:" + _data_digest(raw)
    return ""


def _image_from_parts(source: str | None, data_uri: str | None,
                      workdir: str | None) -> PreviewImage | None:
    if source:
        image = image_from_source(source, workdir)
        if image is not None:
            return image
    if data_uri:
        return image_from_source(data_uri, workdir)
    return None


def _widget_alive(widget) -> bool:
    if widget is None:
        return False
    try:
        from PyQt5 import sip

        return not sip.isdeleted(widget)
    except Exception:
        return True


def _host_workdir(host) -> str | None:
    if host is None:
        return None
    getter = getattr(host, "_get_current_workdir", None)
    if not callable(getter):
        return None
    try:
        value = getter()
    except Exception:
        return None
    return value if isinstance(value, str) and value else None


def _session_host(owner):
    """从预览宿主（MessageCard / 壳窗口 / TabManagerWindow）定位当前会话宿主。"""
    if owner is None:
        return None
    candidates = [owner]
    try:
        top = owner.window()
        if top is not None and top is not owner:
            candidates.append(top)
    except Exception:
        pass
    node = owner
    try:
        for _ in range(12):
            node = node.parent()
            if node is None:
                break
            candidates.append(node)
    except Exception:
        pass
    # TabManagerWindow 这类壳窗口把对话视图嵌在子页里：经 get_current_window 转发
    for cand in list(candidates):
        getter = getattr(cand, "get_current_window", None)
        if not callable(getter):
            continue
        try:
            current = getter()
        except Exception:
            current = None
        if current is not None:
            candidates.append(current)
    for cand in candidates:
        if cand is not None and hasattr(cand, "_message_batch"):
            return cand
    return None


class _ExtrasArguments:
    """轻量消息（带 _x_idx）的 tool arguments 懒加载器。"""

    def __init__(self, host, batches, cards_by_batch):
        self._patches: dict = {}
        try:
            load_fn = getattr(host, "_get_load_msg_extras_fn", None)
            load_fn = load_fn() if callable(load_fn) else None
            sid_getter = getattr(host, "_current_session_id_for_extras", None)
            session_id = sid_getter() if callable(sid_getter) else ""
            if not callable(load_fn) or not session_id:
                return
            idxs = []
            for i, batch in enumerate(batches or []):
                cards = cards_by_batch[i] if i < len(cards_by_batch or []) else None
                if cards and any(_widget_alive(card) for card in cards):
                    continue
                for msg in batch or []:
                    if not isinstance(msg, dict) or msg.get("role") != "tool":
                        continue
                    if msg.get("name") != "read" or not msg.get("success", True):
                        continue
                    if not str(msg.get("content") or "").startswith("[图片: "):
                        continue
                    idx = msg.get("_x_idx")
                    if isinstance(idx, int) and not isinstance(idx, bool) and "arguments" not in msg:
                        idxs.append(idx)
            if idxs:
                patches = load_fn(session_id, sorted(set(idxs)))
                if isinstance(patches, dict):
                    self._patches = patches
        except Exception:
            self._patches = {}

    def arguments_for(self, msg: dict) -> dict:
        args = msg.get("arguments")
        if isinstance(args, dict):
            return args
        idx = msg.get("_x_idx")
        if isinstance(idx, int):
            patch = self._patches.get(idx) or {}
            if isinstance(patch, dict) and isinstance(patch.get("arguments"), dict):
                return patch["arguments"]
        return {}


def _prepare_view(block: dict, host, workdir: str | None):
    """未预渲染的工具结果块 → ResultView（仅支持声明了 result_view 的工具）。"""
    name = block.get("name") or ""
    if not name:
        return None
    result = str(block.get("result") or "")
    if name == "read" and not result.startswith("[图片: "):
        return None
    try:
        from ..dependencies import tools_registry

        entry = tools_registry().get(name)
        if entry is None or not callable(getattr(entry, "result_view", None)):
            return None
    except Exception:
        return None
    owner = host if hasattr(host, "_get_current_workdir") else types.SimpleNamespace(
        _get_current_workdir=lambda: workdir or ""
    )
    temp = {
        "type": "tool_result",
        "name": name,
        "arguments": block.get("arguments") or {},
        "result": result,
        "success": bool(block.get("success", True)),
        "tool_call_id": block.get("tool_call_id") or "",
    }
    try:
        from ..contracts.tool_result_view import prepare_result_view

        prepare_result_view(temp, owner)
        return temp.get("_result_view")
    except Exception:
        return None


def _read_image_path(block: dict, workdir: str | None) -> PreviewImage | None:
    """read 图片结果的兜底解析（不依赖 result_view 注册表 / 能力声明）。"""
    if block.get("name") != "read" or not block.get("success", True):
        return None
    if not str(block.get("result") or "").startswith("[图片: "):
        return None
    args = block.get("arguments")
    if not isinstance(args, dict):
        return None
    raw = args.get("path") or args.get("file_path")
    if not isinstance(raw, str) or not raw:
        return None
    path = _resolve_local_path(raw, workdir)
    if path is None:
        return None
    if os.path.splitext(path)[1].lower() not in constants.IMAGE_EXTENSIONS:
        return None
    return PreviewImage(path=path)


def _images_from_tool_result(block: dict, host, workdir: str | None):
    view = block.get("_result_view")
    if view is None:
        view = _prepare_view(block, host, workdir)
    if view is None:
        image = _read_image_path(block, workdir)
        if image is not None:
            yield image
        return
    for item in getattr(view, "items", ()) or ():
        path = getattr(item, "path", None)
        if not isinstance(path, str) or not path:
            continue
        image = image_from_source(path, workdir)
        if image is not None:
            yield image


def _images_from_artifacts(items, workdir: str | None):
    if not isinstance(items, (list, tuple)):
        return
    for item in items:
        if not isinstance(item, dict):
            continue
        path = str(item.get("path") or "").strip()
        if not path:
            continue
        kind = str(item.get("kind") or "").strip().lower()
        if kind:
            if kind != "image":
                continue
        elif os.path.splitext(path)[1].lower() not in _IMAGE_EXTS:
            continue
        image = image_from_source(path, workdir)
        if image is not None:
            yield image


def _images_from_text(text, workdir: str | None):
    if not isinstance(text, str) or not text:
        return
    # 历史会话大多是纯文本。先查起始符号，不为每一条长回复创建小写副本。
    markdown = "!" in text and "![" in text
    html_image = "<" in text and _HTML_IMG_START.search(text) is not None
    if not markdown and not html_image:
        return
    if "`" in text or "~~~" in text:
        text = _CODE_RE.sub("", text)
    raw_urls = []
    if markdown:
        raw_urls.extend(match.group(1) or match.group(2) for match in _MD_IMAGE_RE.finditer(text))
    if html_image:
        raw_urls.extend(match.group(2) for match in _HTML_IMG_RE.finditer(text))
    for raw in raw_urls:
        image = image_from_source(raw, workdir)
        if image is not None and not (image.path and is_video(image.path)):
            yield image


def _image_url_from_block(block: dict) -> str:
    btype = block.get("type")
    if btype == "image_url":
        img = block.get("image_url")
        return str(img.get("url", "") if isinstance(img, dict) else (img or "")).strip()
    if btype == "input_image":
        return str(block.get("image_url") or "").strip()
    if btype == "image":
        src = block.get("source")
        if isinstance(src, dict):
            if src.get("type") == "base64":
                return f"data:{src.get('media_type', 'image/png')};base64,{src.get('data', '')}"
            if src.get("type") == "url":
                return str(src.get("url") or "").strip()
    return ""


def _images_from_blocks(blocks, host, workdir: str | None):
    if isinstance(blocks, str):
        yield from _images_from_text(blocks, workdir)
        return
    if not isinstance(blocks, (list, tuple)):
        return
    for block in blocks:
        if isinstance(block, str):
            yield from _images_from_text(block, workdir)
            continue
        if not isinstance(block, dict):
            continue
        btype = block.get("type")
        if btype == "text":
            text = block.get("text") or ""
            pend = block.get("_pend")
            if isinstance(pend, list) and pend:
                text += "".join(str(part) for part in pend)
            yield from _images_from_text(text, workdir)
        elif btype in ("image_url", "input_image", "image", "image_ref"):
            raw_url = _image_url_from_block(block)
            image = image_from_source(raw_url, workdir) if raw_url else None
            if image is not None:
                yield image
                continue
            try:
                from .card_viewers import iter_fallback_image_sources
            except Exception:
                continue
            for data_uri, ref_path in iter_fallback_image_sources([block]):
                image = _image_from_parts(ref_path, data_uri, workdir)
                if image is not None:
                    yield image
        elif btype == "tool_result":
            yield from _images_from_tool_result(block, host, workdir)


def _images_from_message(msg: dict, host, workdir: str | None, extras: _ExtrasArguments):
    if not isinstance(msg, dict):
        return
    role = msg.get("role")
    if role == "user":
        try:
            from .card_viewers import iter_image_attachment_sources
        except Exception:
            iter_image_attachment_sources = None
        content = msg.get("content")
        atts = msg.get("_image_attachments")
        if iter_image_attachment_sources is not None:
            try:
                for source, data_uri, _path in iter_image_attachment_sources(
                    list(atts) if isinstance(atts, list) else [], content
                ):
                    image = _image_from_parts(source, data_uri, workdir)
                    if image is not None:
                        yield image
            except Exception:
                pass
        if isinstance(content, str):
            yield from _images_from_text(content, workdir)
        elif isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get("type") == "text":
                    yield from _images_from_text(block.get("text") or "", workdir)
        return
    if role == "assistant":
        yield from _images_from_blocks(msg.get("content"), host, workdir)
        yield from _images_from_artifacts(msg.get("artifacts"), workdir)
        return
    if role == "tool":
        block = {
            "type": "tool_result",
            "name": msg.get("name") or "",
            "arguments": extras.arguments_for(msg),
            "result": msg.get("content") or "",
            "success": bool(msg.get("success", True)),
            "tool_call_id": msg.get("tool_call_id") or "",
        }
        yield from _images_from_tool_result(block, host, workdir)
        yield from _images_from_artifacts(msg.get("artifacts"), workdir)


def _card_preview_images(card, host, workdir: str | None):
    try:
        role = getattr(card, "role", "")
    except RuntimeError:
        return
    if role == "user":
        try:
            sources = getattr(card, "_preview_image_sources", None) or []
        except RuntimeError:
            sources = []
        for source, data_uri, _path in sources:
            image = _image_from_parts(source, data_uri, workdir)
            if image is not None:
                yield image
        return
    if role != "assistant":
        return
    try:
        blocks = getattr(card, "_content_data", None)
    except RuntimeError:
        blocks = None
    if isinstance(blocks, (list, tuple, str)):
        yield from _images_from_blocks(blocks, host, workdir)
    try:
        panel = card.get_inline_panel("artifacts")
    except Exception:
        panel = None
    if panel is not None:
        try:
            items = getattr(panel, "_items", None)
        except RuntimeError:
            items = None
        for image in _images_from_artifacts(items, workdir):
            yield image


def collect_session_preview_images(host) -> list[PreviewImage]:
    """按会话顺序收集当前会话可预览图片（去重）。宿主不支持时返回空列表。"""
    host = _session_host(host)
    if host is None:
        return []
    workdir = _host_workdir(host)
    batches = list(getattr(host, "_message_batch", None) or [])
    cards_by_batch = list(getattr(host, "_batch_cards", None) or [])
    extras = _ExtrasArguments(host, batches, cards_by_batch)

    out: list[PreviewImage] = []
    seen: set[str] = set()

    def add(image: PreviewImage | None) -> None:
        if image is None or not (key := image._match_key()) or key in seen:
            return
        seen.add(key)
        out.append(image)

    visited: set[int] = set()
    for idx, batch in enumerate(batches):
        cards = cards_by_batch[idx] if idx < len(cards_by_batch) else None
        alive = [card for card in (cards or []) if _widget_alive(card)]
        if alive:
            for card in alive:
                visited.add(id(card))
                for image in _card_preview_images(card, host, workdir):
                    add(image)
        else:
            for msg in batch or []:
                for image in _images_from_message(msg, host, workdir, extras):
                    add(image)

    # 布局中尚未登记批次的实时卡片（如刚创建的流式卡）
    layout = getattr(host, "chat_layout", None)
    if layout is not None:
        try:
            count = layout.count()
        except Exception:
            count = 0
        for i in range(count):
            try:
                item = layout.itemAt(i)
                widget = item.widget() if item is not None else None
            except Exception:
                continue
            if widget is None or id(widget) in visited:
                continue
            if not hasattr(widget, "_content_data"):
                continue
            visited.add(id(widget))
            for image in _card_preview_images(widget, host, workdir):
                add(image)
    return out


def build_session_gallery(owner, pixmap: QPixmap | None, current_source: str | None):
    """为当前预览构造画廊，返回 (items, index)；不足两张或无法定位返回 (None, 0)。"""
    host = _session_host(owner)
    if host is None:
        return None, 0
    workdir = _host_workdir(host)
    items = collect_session_preview_images(host)
    index = -1
    key = _source_key(current_source, workdir)
    if key:
        for i, item in enumerate(items):
            if item._match_key() == key:
                index = i
                break
    if index < 0:
        current = image_from_source(current_source, workdir, pixmap=pixmap)
        if current is None:
            return None, 0
        items.insert(0, current)
        index = 0
    if len(items) < 2:
        return None, 0
    return items, index
