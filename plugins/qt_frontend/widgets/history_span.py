"""长会话的等高空白占位与网页首帧遮罩。"""

import os
from itertools import count
from time import monotonic
from weakref import ref

from PyQt5 import sip
from PyQt5.QtCore import QEvent, QObject, Qt
from PyQt5.QtGui import QPainter, QPalette
from PyQt5.QtWidgets import QWidget

from ..utils.design_tokens import Colors, _rgba_to_qcolor, opaque_surface_color
from .web_composition import hold_web_surface, release_web_surface


class HistorySpan(QWidget):
    """沿用消息列表背景，滚轮输入直接交给视口。"""

    def __init__(self, parent):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.NoFocus)

    def set_extent(self, count, step, gap):
        # 单个槽要交给普通建卡路径，不能留下多批次标记。
        if count > 1:
            self._history_span = (count, step)
        else:
            self.__dict__.pop("_history_span", None)
        self.setFixedHeight(max(1, count * step - max(0, gap)))


class HistorySpanRanges(QObject):
    """稳定长列表的占位范围。不假定控件有序，只跳过整段不相交的占位。"""

    _SIZE = 32
    _CHANGES = frozenset((QEvent.Type.Move, QEvent.Type.Resize, QEvent.Type.Hide, QEvent.Type.ParentChange))

    def __init__(self, widgets):
        super().__init__()
        self.valid = True
        self._widgets = widgets
        self._blocks = []

    def _index_more(self):
        # 每次最多准备 256 个占位，避免长列表首次建表造成单帧尖峰。
        start = len(self._blocks) * self._SIZE
        for offset in range(start, min(start + 256, len(self._widgets)), self._SIZE):
            block = self._widgets[offset : offset + self._SIZE]
            if not all(type(w) is HistorySpan and w.isVisible() for w in block):
                self._blocks.append(None)
                continue
            top = bottom = block[0].y()
            for widget in block:
                y = widget.y()
                top = min(top, y)
                bottom = max(bottom, y + widget.height())
                widget.installEventFilter(self)
            self._blocks.append((top, bottom))

    def eventFilter(self, a0, a1):
        if a1 is not None and a1.type() in self._CHANGES:
            self.valid = False
        return False

    def release(self):
        for i, bounds in enumerate(self._blocks):
            if bounds is not None:
                start = i * self._SIZE
                for widget in self._widgets[start : start + self._SIZE]:
                    if not sip.isdeleted(widget):
                        widget.removeEventFilter(self)

    def nearby(self, lower, upper, placeholders):
        if len(self._blocks) * self._SIZE < len(self._widgets):
            self._index_more()
        result = []
        anchor = False
        for i, bounds in enumerate(self._blocks):
            start = i * self._SIZE
            if bounds is not None and (bounds[0] > upper or bounds[1] <= lower):
                if anchor:
                    continue
                # 保留一个确定有高度的离屏批次，用于识别整张表是否零高。
                first = self._widgets[start]
                hint = getattr(first, "_placeholder_batch_hint", None)
                if hint is not None and placeholders.get(hint) is first and first.height() > 0:
                    result.append(first)
                    anchor = True
                    continue
            result.extend(self._widgets[start : start + self._SIZE])
        result.extend(self._widgets[len(self._blocks) * self._SIZE :])
        return result


class HistoryCardCover(QWidget):
    """网页首次排版期间，用卡片底色遮住复用的旧网页。"""

    _tokens = count(1)

    def __init__(self, card):
        parent = card._viewer_container
        super().__init__(parent)
        surface = card.parentWidget()
        backdrop = (
            surface.palette().color(QPalette.Window).name()
            if surface is not None and surface.autoFillBackground()
            else Colors.CONTENT_BG
        )
        tint = card._base_bg
        self.background = opaque_surface_color(tint, _rgba_to_qcolor(tint).alpha(), backdrop)
        # 交接时整张遮罩都会填底色。让 Qt 裁去后面旧页的重复绘制，仍保留真实交接回执。
        if surface is not None and surface.__dict__.get("_sparse_canvas") and self.background.alpha() == 255:
            self.setAttribute(Qt.WA_OpaquePaintEvent)
        self._started = monotonic()
        self._stamp = None
        self._frame = None
        self._image = None
        self._web_surface = None
        self.token = str(next(self._tokens))
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.NoFocus)
        self.setGeometry(parent.rect())
        parent.installEventFilter(self)
        self.show()

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Resize:
            self.setGeometry(obj.rect())
        return False

    def retain(self, frame):
        self._frame = frame
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(event.rect(), self.background)
        if self._frame is not None:
            from .history_scene import RasterScene

            if isinstance(self._frame.data, RasterScene) and self._frame.matches(self):
                self._frame.data.paint(painter, event.rect(), self._frame.size.width(), self._frame.ratio)
                return
            if self._image is None:
                self._image = self._frame.decode(self)
            if self._image is not None and self._frame.matches(self):
                painter.drawImage(0, 0, self._image)

    def prepare_transfer(self, previous, card):
        # 相近纯文本优先沿用同一网页的原分配。只预测后台网页尺寸，外层占位和
        # 滚动锚点保持原值，最终高度仍由新正文的真实排版决定。
        if self._frame is not None:
            return
        from .history_scene import can_reserve

        before = previous.__dict__.get("_source_message") or {}
        after = card.__dict__.get("_source_message") or {}
        old, new = before.get("content"), after.get("content")
        if (
            isinstance(old, str) and isinstance(new, str) and old and new
            and not previous.viewer.__dict__.get("_reserve_rows")
            and abs(len(old) - len(new)) <= 2 and old.count("\n") == new.count("\n")
            and not any(m.get("tool_calls") or m.get("reasoning_content") for m in (before, after))
            and previous.viewer.height() <= 2 * max(self.height(), 40)
        ):
            self._initial_height = previous.viewer.height()
        elif can_reserve(after) and not self.__dict__.get("_reserve_rows"):
            # 连续复用时沿用上一张网页的分配，控件仍按真实行高裁切。
            self._reserve_rows = previous.viewer.__dict__.get("_reserve_rows", 0)

    def initial_height(self):
        frame = self._frame
        if frame is not None and frame.matches(self):
            return self.height()
        return max(1, self.__dict__.get("_initial_height", self.parentWidget().height()))

    def attach_viewer(self, viewer):
        # 首次合成就使用遮罩所在正文区的尺寸，避免从 40px 空页再拉伸一次。
        visibility = viewer.__dict__.get("_canvas_visibility")
        scroll = getattr(visibility, "_scroll", None)
        if scroll is not None and viewer.__dict__.get("_frame_budget") and self._frame is None:
            self._cost_target = ref(scroll)
        if scroll is not None and scroll.__dict__.get("_mixed_rows") and viewer.__dict__.get("_frame_budget"):
            from .history_scene import can_reserve

            card = visibility._card() if visibility._card else None
            if card is not None and can_reserve(card._source_message or {}):
                self._reserve_rows = scroll._mixed_rows
        if self.__dict__.get("_reserve_rows") and viewer.__dict__.get("_frame_budget"):
            viewer._reserve_rows = self._reserve_rows
        viewer.setFixedHeight(viewer.clamp_surface_height(self.initial_height()))
        self.hold_surface(viewer.__dict__.get("_surface_widget") or viewer.focusProxy())
        page = viewer.page()
        self._waiting_for_web_frame = False
        page._history_cover = self
        self.raise_()

    def hold_surface(self, surface):
        # Servo 的 GL 子控件可能在遮罩建立后才收到第一帧，普通 raise_ 无法盖住它。
        self._web_surface = surface if hold_web_surface(surface, self) else None

    def stamp_content(self, viewer, script):
        # 将消息身份与正文写入同一帧。只有真实像素到达才能结束交接，
        # 避免脚本回调先于合成，特别是同尺寸的池化网页。
        self._stamp = bytes.fromhex(f"da{int(self.token) % 65536:04x}ff")
        viewer._history_stamp = self._stamp
        viewer._history_frame_verified = False
        return script + f"""
        ;(() => {{
            const id = 'dfx-history-{self.token}';
            if (!document.getElementById(id)) {{
                const tag = document.createElement('div');
                tag.id = id;
                tag.setAttribute('aria-hidden', 'true');
                tag.style.cssText = 'all:initial!important;position:fixed!important;top:0!important;left:0!important;'
                    + 'width:1px!important;height:1px!important;pointer-events:none!important;'
                    + 'z-index:2147483647!important;background:#{self._stamp[:3].hex()}!important;';
                if (window._dfxFrontier) {{
                    window._dfxHistoryTag?.remove();
                    window._dfxHistoryTag = tag;
                }}
                document.documentElement.appendChild(tag);
            }}
            reportHeight();
            setTimeout(() => {{
                if (document.getElementById(id)) console.log('pywebview_history_painted:{self.token}');
            }}, 500);
        }})();
        """

    def prepare_web_content(self, script):
        if self._web_surface is None:
            return script
        # 正文与不透明底色进入同一张网页帧。合成时下面仍可保留遮罩，不会透出两层文字。
        style_id = f"dfx-history-backdrop-{self.token}"
        return script + (
            f"\n;if (!document.getElementById('{style_id}')) {{"
            "const style = document.createElement('style');"
            f"style.id = '{style_id}';"
            f"style.textContent = 'html {{ background-color: {self.background.name()} !important; }}';"
            "document.head.appendChild(style);}"
        )

    def reveal_web_content(self, page):
        if self._web_surface is None or sip.isdeleted(self._web_surface):
            self.dismiss(page)
            return
        if self._waiting_for_web_frame:
            return
        self._waiting_for_web_frame = True
        release_web_surface(self._web_surface, self)
        # 网页先覆盖遮罩。恢复合成顺序之后再向该页面请求帧，确认后撤掉下层和临时底色。
        page.runJavaScript(
            "requestAnimationFrame(() => requestAnimationFrame(() => "
            f"console.log('pywebview_history_presented:{self.token}')));"
        )

    def dismiss(self, page=None):
        release_web_surface(self._web_surface, self)
        if page is not None and not sip.isdeleted(page):
            if page.__dict__.get("_history_cover") is self:
                page.__dict__.pop("_history_cover")
            if self._stamp is not None:
                cleanup = f"document.getElementById('dfx-history-{self.token}')?.remove();"
                viewer = page.parent()
                watch = self._cost_target() if self.__dict__.get("_cost_target") else None
                if (
                    viewer is not None and viewer.__dict__.get("_retained_handoff")
                    and viewer.__dict__.get("_history_frame_verified") and self._web_surface is None
                    and viewer.__dict__.get("_reserve_rows") and watch is not None
                    and not sip.isdeleted(watch) and watch._idle.isActive()
                ):
                    # Qt 已抹去角点。下一次复用时随重置一起清理，避免为离屏的 1px 重新生成一帧。
                    viewer._history_cleanup = cleanup
                    if (
                        viewer.__dict__.get("_compact_lines")
                        and os.getenv("DRIFOX_HISTORY_PRECOMPRESS") == "1"
                    ):
                        from .history_encode import prepare_history_rows

                        prepare_history_rows(viewer, watch)
                else:
                    page.runJavaScript(cleanup)
            if self._web_surface is not None:
                page.runJavaScript(f"document.getElementById('dfx-history-backdrop-{self.token}')?.remove();")
        target = self.__dict__.pop("_cost_target", None)
        if target and page is not None and not sip.isdeleted(page) and self._stamp is not None:
            watch = target()
            elapsed = monotonic() - self._started
            if (
                watch is not None and not sip.isdeleted(watch) and 0 < elapsed < 0.5
                and getattr(page.parent(), "_history_frame_verified", False)
            ):
                # 只从真实交接采样。突发压力立即扩展前瞻，低负荷逐次释放。
                old = watch.__dict__.get("_frame_cost", elapsed)
                watch._frame_cost = max(elapsed, 0.75 * old + 0.25 * elapsed)
        self._web_surface = None
        self.hide()
        self.deleteLater()
