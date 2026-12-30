"""历史正文的只读绘制命令。资源不引用网页、画布、进程或映射。"""

from collections import OrderedDict
from weakref import WeakValueDictionary, ref

from PyQt5 import sip
from PyQt5.QtCore import QRectF, QTimer
from PyQt5.QtGui import QImage

try:
    from compression import zstd as codec
except ImportError:
    import zlib as codec


class _Strip:
    __slots__ = ("data", "source", "__weakref__")

    def __init__(self, data):
        self.data = data
        self.source = None

    def decompress(self, size):
        # 大行带的解码长度由实际像素行确定。限制单帧输出，避免通用解码器
        # 按未知长度多次扩展临时缓冲。异常帧交回原解码器校验，不能截断显示。
        if size >= 256 * 1024 and (factory := getattr(codec, "ZstdDecompressor", None)) is not None:
            decoder = factory()
            pixels = decoder.decompress(self.data, size)
            if decoder.eof and not decoder.unused_data and len(pixels) == size:
                return pixels
        return codec.decompress(self.data)

    def borrowed_rows(self, size):
        # 相邻停放页可能共用完全相同的行带。只借用仍存活且未被改写的原图，
        # 返回时立即拷入目标图，不额外常驻一份解码数据。
        if self.source is not None:
            owner, key, start, length = self.source
            image = owner()
            if size == length and image is not None and image.cacheKey() == key:
                pixels = image.constBits()
                pixels.setsize(image.sizeInBytes())
                # 保留强引用直到目标拷贝或同步绘制结束。
                return image, memoryview(pixels)[start : start + size]
        return None, self.decompress(size)

    def copy_rows(self, bits, offset, size):
        owner, rows = self.borrowed_rows(size)
        bits[offset : offset + size] = rows


# 压缩结果完全相同才合并，弱索引不延长资源生命期。每条指令自带行号和行数。
_strips = WeakValueDictionary()


class RowCache:
    """仅滚动期间复用解码行带。外借图像不入缓存，显式预算始终是硬上限。"""

    _BASE = 2 * 1024 * 1024
    _LIMIT = 8 * 1024 * 1024

    def __init__(self, users, budget=None, *, adaptive=False):
        self.users = users
        self.adaptive = adaptive
        self.images = {}
        self.image_hits = self.bypasses = 0
        self._initial = self.budget = self._BASE if budget is None else budget
        self._limit = self._LIMIT if adaptive and budget is None else self.budget
        self._recent = OrderedDict()
        self.rows = OrderedDict()
        self.used = self.peak = self.hits = self.misses = 0

    def clear(self):
        self.images.clear()
        self.rows.clear()
        self._recent.clear()
        self.used = 0
        self.budget = self._initial

    def read(self, resource, size):
        if resource in self.rows:
            self.rows.move_to_end(resource)
            self.hits += 1
            return None, self.rows[resource]
        owner, data = resource.borrowed_rows(size)
        self.misses += 1
        if owner is not None or size > self._limit:
            return owner, data
        repeated = False
        if self.adaptive:
            # 一次扫过的正文不保留。最近再次曝光才允许扩容，弱引用不阻碍场景回收。
            key = ref(resource)
            repeated = key in self._recent
            self._recent[key] = None
            self._recent.move_to_end(key)
            if len(self._recent) > 64:
                self._recent.popitem(last=False)
            if repeated and self.used + size > self.budget:
                self.budget = min(self._limit, self.used + size)
        if (repeated or self.users[resource] > 1) and size <= self.budget:
            while self.used + size > self.budget:
                old = next(iter(self.rows))
                # 共享率与解码字节同时占优时保留热行。低频大行只借用一次，不挤走常用外框。
                if self.adaptive and self.users[old] > self.users[resource] and len(self.rows[old]) <= size:
                    self.bypasses += 1
                    return owner, data
                self.images.pop(old, None)
                self.used -= len(self.rows.pop(old))
            self.rows[resource] = data
            self.used += size
            self.peak = max(self.used, self.peak)
        return owner, data

    def draw(self, resource, painter, width, y, end, ratio, image_format):
        # 相同压缩字节可对应不同宽高和颜色通道，只有解释方式也相同才共用 Qt 视图。
        entry = self.images.get(resource)
        geometry = (width, end - y, image_format)
        # 对外部只读字节设置 DPR 会触发 Qt 分离并复制整条行带。以逻辑目标矩形映射回原物理像素。
        rect = QRectF(0, y / ratio, width / ratio, (end - y) / ratio)
        if entry is not None and entry[0] == geometry:
            self.rows.move_to_end(resource)
            self.hits += 1
            self.image_hits += 1
            painter.drawImage(rect, entry[1])
            return
        owner, data = self.read(resource, (end - y) * width * 4)
        image = QImage(data, width, end - y, image_format)
        if owner is None and resource in self.rows:
            self.images[resource] = (geometry, image)
        painter.drawImage(rect, image)


class RowEncoder:
    """一次滚动共用压缩器，单独结束每条带，解码不依赖前序卡片。"""

    def __init__(self):
        self.encoder = None
        self.pending = None
        self.hits = 0

    def compress(self, strip):
        if self.encoder is None:
            # 滚动时优先缩短同步交接。快速档仍是独立无损帧，按压缩后的实际大小计费。
            self.encoder = codec.ZstdCompressor(level=-3)
        try:
            return self.encoder.compress(strip, self.encoder.FLUSH_FRAME)
        except Exception:
            self.clear()
            raise

    def clear(self):
        self.encoder = None


def scroll_encoder(view):
    if not view.__dict__.get("_session_rows") or not hasattr(codec, "ZstdCompressor"):
        return None
    watch = getattr(view.__dict__.get("_canvas_visibility"), "_scroll", None)
    if watch is None or not watch._idle.isActive():
        return None
    if not hasattr(watch, "encoder"):
        watch.encoder = RowEncoder()
    return watch.encoder


def strip_rows(width, height, compact):
    # 同步压缩和后台预压缩共用边界。独立帧可以按物理行范围单独移交。
    limit = height if compact and width <= 64 else 128
    return max(1, min(limit, 512 * 1024 // (width * 4)))


class RasterScene:
    def __init__(
        self, pixels, width, height, image_format=QImage.Format_RGBA8888_Premultiplied, *,
        incremental=False, workspace=None, prepared=None,
    ):
        self.image_format = image_format
        self.incremental = incremental
        # 一张原图只申请一次压缩工作区。每个行带单独结束帧，仍可乱序解码。
        encoder = (workspace or RowEncoder()) if incremental and hasattr(codec, "ZstdCompressor") else None
        stride = width * 4
        self.commands = []
        self.length = 0
        # 行带不跨像素行。按缓存占用限制单次解码的峰值。
        # 窄边在一条指令内完成，正文保留按曝光带解码与旧帧复用的粒度。
        rows = strip_rows(width, height, workspace is not None)
        for y in range(0, height, rows):
            end = min(y + rows, height)
            data = prepared.get((y, end)) if prepared else None
            if data is None:
                strip = pixels[y * stride : end * stride]
                data = encoder.compress(strip) if encoder else codec.compress(strip, level=1)
            elif workspace is not None:
                workspace.hits += 1
            resource = _strips.get(data)
            if resource is None:
                resource = _Strip(data)
                _strips[data] = resource
            self.commands.append((y, end, resource))
            self.length += len(data) + 128

    def __len__(self):
        return self.length

    def borrow_image(self, size, ratio):
        """只有每条指令都指向同一张未变化的原图时，才借出只读 Qt 副本。"""
        if not self.commands or not (source := self.commands[0][2].source):
            return None
        owner, key, _, _ = source
        image = owner()
        if (
            image is None or image.cacheKey() != key or image.size() != size
            or image.devicePixelRatioF() != ratio or image.format() != self.image_format
            or image.bytesPerLine() != size.width() * 4
        ):
            return None
        stride = image.bytesPerLine()
        for y, end, strip in self.commands:
            entry = strip.source
            if (
                not entry or entry[0]() is not image or entry[1] != key
                or entry[2] != y * stride or entry[3] != (end - y) * stride
            ):
                return None
        return QImage(image)

    def decode(self, size, *, share_rows=False, ratio=1, recycled=None, immutable=False):
        # 仅同一滚动区、同像素格式和行距的已解码副本可移交。共享行只需保留原字节。
        previous = ()
        if recycled is not None:
            image, source = recycled
            if (
                image.size() == size and image.format() == self.image_format
                and image.devicePixelRatioF() == ratio and image.bytesPerLine() == size.width() * 4
                and source.image_format == self.image_format
            ):
                previous = source.commands
        if not previous:
            borrowed = self.borrow_image(size, ratio) if immutable and share_rows else None
            if borrowed is not None:
                return borrowed
            image = QImage(size, self.image_format)
            image.setDevicePixelRatio(ratio)
        stride = image.bytesPerLine()
        bits = None
        for index, (y, end, resource) in enumerate(self.commands):
            if index < len(previous) and previous[index] == (y, end, resource):
                continue
            if bits is None:
                # 所有行都相同的移交保持原缓存键，不触发 Qt 写时复制。
                bits = image.bits()
                bits.setsize(image.sizeInBytes())
            if share_rows and resource.source is not None:
                resource.copy_rows(bits, y * stride, (end - y) * stride)
            else:
                bits[y * stride : end * stride] = resource.decompress((end - y) * stride)
        if share_rows:
            owner, key = ref(image), image.cacheKey()
            for y, end, resource in self.commands:
                resource.source = owner, key, y * stride, (end - y) * stride
        return image

    def paint(self, painter, rect, width, ratio, cache=None):
        # 只解开与本次曝光重叠的行带。物理行号除以原始倍率，保留亚像素位置。
        top, bottom = rect.top() * ratio, (rect.bottom() + 1) * ratio
        for y, end, resource in self.commands:
            if y >= bottom:
                break
            if end <= top:
                continue
            if cache is not None:
                cache.draw(resource, painter, width, y, end, ratio, self.image_format)
                continue
            if self.incremental:
                owner, data = resource.borrowed_rows((end - y) * width * 4)
            else:
                data = resource.decompress((end - y) * width * 4)
            image = QImage(data, width, end - y, self.image_format)
            # 只读像素设置 DPR 会触发隐式整带复制，直接映射到逻辑坐标。
            painter.drawImage(QRectF(0, y / ratio, width / ratio, (end - y) / ratio), image)


def can_reserve(message, *, text_limit=2048):
    text = message.get("content")
    return (
        message.get("role") == "assistant" and isinstance(text, str) and 0 < len(text) < text_limit
        and not message.get("tool_calls") and not message.get("reasoning_content") and not message.get("_output_phase")
        and not message.get("_image_attachments")
        and not any(tag in text for tag in ("<", "](", "![", "://", "```", "~~~", "$", "|"))
    )


def raster_history(card):
    """只给本地已落定的短正文申请独立软件画布，流式输出和富媒体保留原生上下文。"""
    import os
    import sys

    if (
        sys.platform != "darwin" or os.getenv("DRIFOX_SERVO_HOST")
        or os.getenv("DRIFOX_SWGL") == "0" or os.getenv("DRIFOX_CANVAS_GL_READ") == "1"
        or card is None or card.__dict__.get("_streaming") or card.__dict__.get("_separate_stream")
    ):
        return False
    source = card.__dict__.get("_source_message")
    return isinstance(source, dict) and can_reserve(source)


def mixed_rows(batches):
    lengths = [len(batch[0]["content"]) for batch in batches if len(batch) == 1 and can_reserve(batch[0])]
    return bool(lengths and max(lengths) - min(lengths) > 2)


def _covered_ahead(chat, viewport, view):
    """只在前面两组短正文均有真实像素时，免去整组恢复。"""
    from .history_frame import HistoryFrame

    motion = chat.__dict__.get("_history_motion")
    if not motion or not motion[1] or chat.__dict__.get("_message_search_query"):
        return False
    step = -1 if motion[1] > 0 else 1
    edge = viewport[0] if step < 0 else viewport[1]
    covered = 0
    for distance in range(1, 17):
        index = edge + step * distance
        if not 0 <= index < len(chat._message_batch):
            break
        batch = chat._message_batch[index]
        if len(batch) != 1:
            return False
        if batch[0].get("role") == "user":
            continue
        if not can_reserve(batch[0]):
            return False
        slot = chat._batch_placeholders.get(index)
        if slot is None:
            if not chat._batch_cards[index]:
                return False
            continue
        if not HistoryFrame.available(slot, batch[0], view.width(), view.devicePixelRatioF()):
            return False
        covered += 1
    return covered > 0


def reserve_mixed_rows(chat, viewport):
    """混排时一次调整已显示的短正文容量，之后沿用到停滚，避免每步重排画布。"""
    watch = chat.chat_container.__dict__.get("_servo_scroll_watch")
    if watch is None or watch.__dict__.get("_checked_mix") or viewport is None:
        return
    watch._checked_mix = True
    batches = chat._message_batch[max(0, viewport[0] - 12) : viewport[1] + 13]
    if not mixed_rows(batches):
        return
    views = []
    for member in list(watch.members):
        view = member._view()
        card = member._card() if member._card else None
        if (
            view is not None and not sip.isdeleted(view)
            and view.__dict__.get("_scene_replay") and view._is_history and not view._streaming
            and card is not None and not sip.isdeleted(card) and can_reserve(card._source_message or {})
        ):
            views.append(view)
    # 按本窗口已实际排版的短页决定预留行数。更长的正文仍按需要增长。
    watch._mixed_rows = min(448, max((view.height() for view in views), default=0))
    if watch._mixed_rows and chat.chat_container.__dict__.get("_frame_budget"):
        # 在边界上收到物理输入时未必有 Move 事件，容量仍须归还。
        watch._idle.start(90)
    replay = bool(views and views[0].__dict__.get("_incremental_canvas") and _covered_ahead(chat, viewport, views[0]))
    for view in views:
        view._reserve_rows = watch._mixed_rows
        if not view._frames_paused:
            view._resize_page()
        elif replay:
            # 前方占位均有已经核验的真实帧，保留页面状态但不唤醒离屏分区。
            continue
        elif view.__dict__.get("_frame_budget") and len(views) <= 8:
            # 快滚已经开始，成组恢复已验收的短页，避免后续跨卡逐页扩容。
            control = view.__dict__.get("_canvas_visibility")
            if control is not None and control.has_snapshot():
                control.resume()


def _retire(window, index, message):
    if message is None or sip.isdeleted(message) or message._lazy_rendered:
        return
    if index >= len(window._batch_cards) or window._batch_cards[index] != [message]:
        return
    cover = message.__dict__.get("_history_cover")
    if cover is None or cover._frame is None or message._streaming or window._batch_must_stay_loaded(index):
        return
    from ..main_widget import _defer_placeholder_layout

    saved = cover._frame
    overhead = message.__dict__.get("_pinned_overhead")
    with _defer_placeholder_layout(window):
        window._unload_batch(index, force=True)
    ph = window._batch_placeholders.get(index)
    if ph is not None:
        saved.store(ph)
        if overhead is not None:
            window._batch_placeholder_overhead[index] = overhead
        return True


def replay_while_moving(chat, card, cover):
    """有完整真实帧时，快滚期间由原生控件绘制。停滚后只接回仍在附近的页面。"""
    frame = cover._frame
    if not isinstance(frame.data, RasterScene) or not frame.matches(cover):
        return False
    # 需要即时命中或异步绘制的消息保留原网页接管流程。
    if not frame.text or any(tag in frame.text for tag in ("<", "](", "![", "://", "```", "~~~")):
        return False
    if chat.__dict__.get("_message_search_query") or card._streaming or chat._is_jump_in_flight():
        return False
    body = chat.chat_container
    timer = body.__dict__.get("_scene_idle")
    if timer is None:
        owner = ref(chat)
        target = ref(body)
        timer = body._scene_idle = QTimer(body)
        timer.setSingleShot(True)
        body._scene_pending = {}
        body._scene_replays = 0

        def settle():
            window, container = owner(), target()
            if window is None or sip.isdeleted(window) or container is None or sip.isdeleted(container):
                return
            if window.chat_container is not container:
                return
            pending, container._scene_pending = container._scene_pending, {}
            viewport = window._viewport_batch_range()
            for index, handle in pending.items():
                message = handle()
                if message is None or sip.isdeleted(message) or message._lazy_rendered:
                    continue
                # 删除和插入历史时索引可能移动，只给原卡片重新挂载。
                index = message.__dict__.get("_message_index", index)
                if not 0 <= index < len(window._batch_cards) or window._batch_cards[index] != [message]:
                    continue
                if viewport and (index < viewport[0] - 1 or index > viewport[1] + 1):
                    if _retire(window, index, message):
                        continue
                if message not in window._pending_lazy_cards:
                    window._pending_lazy_cards.append(message)
            window._resume_pending_lazy_cards()

        timer.timeout.connect(settle)
    if len(body._scene_pending) >= 8:
        # 每轮至多归还一个已滑过的实例。不在落点集中销毁整段卡片。
        viewport = chat._viewport_batch_range()
        for index, handle in list(body._scene_pending.items()):
            old = handle()
            if old is None or sip.isdeleted(old) or old._lazy_rendered:
                body._scene_pending.pop(index)
            elif viewport and (index < viewport[0] - 2 or index > viewport[1] + 2):
                if _retire(chat, index, old):
                    body._scene_pending.pop(index)
                    break
        if len(body._scene_pending) >= 8:
            return False
    body._scene_pending[card._message_index] = ref(card)
    body._scene_replays += 1
    timer.start(90)
    return True
