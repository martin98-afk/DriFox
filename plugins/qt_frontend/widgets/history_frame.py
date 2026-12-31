"""只在同一个历史占位的交接期复用真实 Servo 像素。"""

from collections import OrderedDict
from copy import copy
from weakref import ref

from PyQt5.QtGui import QImage

from ..utils.design_tokens import Colors, chat_font_family, scale_font_size
from .history_scene import RasterScene, scroll_encoder

try:
    from compression import zstd as codec
except ImportError:
    import zlib as codec


# 不在会话对象中保留图片。占位消失后自动释放，跨窗口共享一个压缩字节上限。
MAX_HISTORY_IMAGE_BYTES = 6 * 1024 * 1024
_LIMIT = 8 * 1024 * 1024


class FrameStore:
    """按占位生命期结算。替换、取走和对象销毁只归还当前记录的字节。"""

    def __init__(self, budget):
        self.items = OrderedDict()
        self.used = 0
        self.budget = budget
        # 弱引用的回调也不能强持有缓存，否则整个帧池要等循环 GC 才能释放。
        owner = ref(self)

        def discard(key):
            if (store := owner()) is not None:
                store._discard(key)

        self._on_collect = discard

    def _discard(self, key):
        frame = self.items.pop(key, None)
        if frame is not None:
            self.used -= len(frame.data)
        return frame

    def put(self, slot, frame):
        key = ref(slot, self._on_collect)
        self._discard(key)
        charge = len(frame.data)
        if charge < self.budget:
            self.items[key] = frame
            self.used += charge
        # 预算可能在运行中收紧，超限的新帧不入池，旧帧仍需完成淘汰。
        while self.items and self.used > self.budget:
            _, old = self.items.popitem(last=False)
            self.used -= len(old.data)

    def get(self, slot):
        return self.items.get(ref(slot))

    def pop(self, slot, default=None):
        frame = self._discard(ref(slot))
        return default if frame is None else frame


_frames = FrameStore(_LIMIT)


def _body_text(message):
    if message.get("tool_calls") or message.get("reasoning_content") or message.get("_output_phase"):
        return None
    return message.get("content")


def _style():
    return Colors.CONTENT_BG, Colors.TEXT_PRIMARY, chat_font_family(), scale_font_size(14)


class HistoryFrame:
    """尺寸、主题和内容都相符时才能在原位置绘制，无缩放、无文字重排。"""

    @classmethod
    def capture(cls, cards, batch):
        if not cards or len(cards) != 1 or len(batch) != 1:
            return None
        card = cards[0]
        view = card.__dict__.get("viewer")
        if view is None or not view.__dict__.get("_shared_script_thread"):
            return None
        msg = batch[0]
        text = _body_text(msg)
        if (
            msg.get("role") != "assistant" or not isinstance(text, str) or not text
            or view._streaming or view._band_pending is not None or view._image_y
            or not view.__dict__.get("_history_frame_verified", True)
            or view.__dict__.get("_has_charts") or view.__dict__.get("_exporting_image")
            or view.page().__dict__.get("_history_cover") is not None
            or not card.is_layout_height_settled()
        ):
            return None
        # 已停放的真实页面可直接将压缩帧移交给占位，避免解压后再压一次。
        visibility = view.__dict__.get("_canvas_visibility")
        frozen = getattr(visibility, "_frozen", None)
        if frozen is not None and view._image.isNull() and visibility.has_snapshot() and frozen.matches(view):
            # 共享只读行带，消息归属单独保存，不能改写仍由停放页持有的元数据。
            frame = copy(frozen)
            frame.text = text
            return frame
        image = view._image
        ratio = view.devicePixelRatioF()
        height = round(view.height() * ratio)
        if (
            image.isNull() or image.sizeInBytes() > MAX_HISTORY_IMAGE_BYTES
            or image.format() not in (QImage.Format_RGBA8888_Premultiplied, QImage.Format_ARGB32_Premultiplied)
            or image.devicePixelRatioF() != ratio
            or image.width() != round(view.width() * ratio)
            or not 0 < height <= image.height()
            or (height != image.height() and not view.__dict__.get("_reserve_rows"))
            or (
                view._image_generation != view._frame_generation
                and not (view._canvas_visibility and view._canvas_visibility.has_snapshot())
            )
        ):
            return None
        decoded = getattr(visibility, "_decoded", None)
        if decoded is not None and visibility.has_snapshot():
            key, frozen = decoded
            if key == image.cacheKey() and frozen.matches(view) and frozen.image_format == image.format():
                frame = copy(frozen)
                frame.text = text
                return frame
        return cls(
            image, text, replay=view.__dict__.get("_scene_replay", False), rows=height,
            incremental=view.__dict__.get("_incremental_canvas", False), workspace=scroll_encoder(view),
        )

    def __init__(self, image, text, *, replay=False, rows=None, incremental=False, workspace=None):
        self.ratio = image.devicePixelRatioF()
        self.size = image.size()
        self.image_format = image.format()
        # 压缩时直接借用原图的有效行，不复制或保留后台分配的余量。
        if rows is not None:
            if not 0 < rows <= image.height():
                raise ValueError("正文行数超出原图")
            self.size.setHeight(rows)
        self.style = _style()
        self.text = text
        # 外部 32 位缓冲可能有行尾填充，两个回放路径都按紧凑像素行解码。
        if image.bytesPerLine() != self.size.width() * 4 and image.depth() == 32:
            image = image.copy(0, 0, self.size.width(), self.size.height())
        pixels = image.constBits()
        pixels.setsize(image.bytesPerLine() * self.size.height())
        self.data = (
            RasterScene(
                memoryview(pixels), image.width(), self.size.height(), self.image_format,
                incremental=incremental, workspace=workspace,
                prepared=workspace.pending.take(image) if workspace and workspace.pending else None,
            )
            if replay else codec.compress(memoryview(pixels), level=1)
        )

    def store(self, slot):
        _frames.budget = _LIMIT
        _frames.put(slot, self)

    def _matches_message(self, message):
        return (
            self.text is not None and message.get("role", "assistant") == "assistant"
            and self.text == _body_text(message) and self.style == _style()
        )

    @staticmethod
    def available(slot, message, width, ratio):
        """预判行进方向是否可回放，不取走占位的唯一成品。曝光时仍须重新核对尺寸。"""
        frame = _frames.get(slot)
        return bool(
            frame and isinstance(frame.data, RasterScene) and frame.ratio == ratio
            and frame.size.width() == round(width * ratio) and frame._matches_message(message)
        )

    @staticmethod
    def take(slot, message):
        frame = _frames.pop(slot, None)
        return frame if frame is not None and frame._matches_message(message) else None

    def matches(self, target):
        return (
            self.ratio == target.devicePixelRatioF() and self.style == _style()
            and self.size.width() == round(target.width() * self.ratio)
            and self.size.height() == round(target.height() * self.ratio)
        )

    def decode(self, target, *, share_rows=False, recycled=None):
        if not self.matches(target):
            return None
        return self.decode_verified(share_rows=share_rows, recycled=recycled)

    def decode_verified(self, *, share_rows=False, recycled=None, immutable=False):
        """调用方已在当前同步栈中核对尺寸、主题和倍率。"""
        if isinstance(self.data, RasterScene):
            return self.data.decode(
                self.size, share_rows=share_rows, ratio=self.ratio, recycled=recycled, immutable=immutable,
            )
        data = codec.decompress(self.data)
        image = QImage(data, self.size.width(), self.size.height(), self.image_format)
        image.setDevicePixelRatio(self.ratio)
        return image
