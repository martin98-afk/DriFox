# -*- coding: utf-8 -*-
"""附件与输入历史 Mixin（OpenAIChatToolWindow 拆分 4/N）。

输入历史镜像/落账、历史模式附件恢复、附件登记与芯片重建、用户文本与多模态
附件组装（`image_path_to_data_uri` 已抽到 helpers）。
"""

from __future__ import annotations

import os
import threading
from collections import Counter, deque
from typing import Optional

from loguru import logger
from PyQt5.QtCore import QTimer, Qt
from PyQt5.QtGui import QCursor
from PyQt5.QtWidgets import QLayout, QSizePolicy, QSpacerItem, QWidget

from ...dependencies import attachments as storage, window_actions
from ...utils.motion import Animations
from ..file_drop import handle_file_drag
from ..bottom_input_area import (
    AttachmentChip,
    AttachmentOverflowChip,
    _mention_basename,
    session_spans,
)
from .helpers import image_path_to_data_uri as _image_path_to_data_uri, persist_original_attachment


def _compose(text, paths, vision, **kwargs):
    from ...utils.input_context import read_context
    from ..attachment_media import is_media

    return window_actions.compose(
        text, paths, vision, is_media=is_media, read_context=read_context,
        basename=_mention_basename, session_spans=session_spans, **kwargs,
    )


def _selected_image(path, sid):
    from ...dependencies import constants

    if os.path.splitext(path)[1].lower() not in constants.IMAGE_EXTENSIONS:
        return None, None
    original = persist_original_attachment(path, sid)
    return original, "" if original is not None else (_image_path_to_data_uri(path) or "")


class _PageGap(QSpacerItem):
    """末页空位只参与排版，不创建控件，也不加入附件和焦点序列。"""

    def __init__(self):
        super().__init__(*AttachmentChip._MEDIA_SIZE, QSizePolicy.Fixed, QSizePolicy.Fixed)

    def isEmpty(self):
        # FlowLayout 默认忽略空的布局项，分页空位需要保留完整的一格。
        return False


class AttachmentInputMixin:
    _MAX_VISIBLE_CHIPS: int
    _attachments: list[str]
    _attach_container: QWidget
    _attach_layout: QLayout

    def _composer_history_port(self):
        backend = getattr(self, "backend", None)
        if callable(getattr(backend, "get_input_history_async", None)):
            return backend
        # Preserve compatibility for embedded hosts and isolated unit fixtures.
        return getattr(self, "session_store", None)

    def _load_input_history(self, retry: int = 0):
        """从数据库加载输入历史到输入框

        启动窗口期查询失败（disk I/O error 等）存储层返回 None：延迟重试，
        不把失败当空历史吞掉（启动瞬时故障后上下键历史为空，直至用户发消息
        才恢复）。至多重试 2 次，发送路径 _record_input_history 的重拉天然兜底。
        """
        store = AttachmentInputMixin._composer_history_port(self)
        if not store or getattr(self, "_is_destroyed", False):
            return
        cache = getattr(self, "_input_history_cache", None)
        if retry and cache is not None and not getattr(self, "_input_history_unseeded", False):
            return  # 发送时已经成功补读，定时重试不能冲掉仍在等待写入的新消息。
        def apply(history, error=None):
            if getattr(self, "_is_destroyed", False):
                return
            if error is not None:
                logger.warning(f"[InputHistory] 加载失败: {error}")
            if history is None:
                if retry < 2:
                    QTimer.singleShot(5000, lambda: self._load_input_history(retry + 1))
                return
            # Read the live cache, not the captured pre-request cache: user
            # input may have been recorded while the database request was pending.
            current = getattr(self, "_input_history_cache", None)
            if current and getattr(self, "_input_history_unseeded", False):
                history = storage.seed_history(current, history)
            self._input_history_unseeded = False
            self._input_history_cache = list(history)
            self.input_area.load_history(history)

        submit = getattr(store, "get_input_history_async", None)
        if callable(submit):
            if self.__dict__.get("_input_history_read_pending") is not None:
                return
            if cache is None:
                # New input can be buffered while the first read is in flight.
                self._input_history_cache = []
                self._input_history_unseeded = True
            token = object()
            self._input_history_read_pending = token

            def settled(history, error=None):
                if self.__dict__.get("_input_history_read_pending") is not token:
                    return
                self._input_history_read_pending = None
                if AttachmentInputMixin._composer_history_port(self) is not store:
                    return
                if not getattr(self, "_input_history_unseeded", False):
                    if cache is None or getattr(self, "_input_history_cache", None) is not cache:
                        return
                apply(history, error)

            try:
                submit(settled)
            except Exception as exc:
                settled(None, exc)
            return
        try:
            history = store.get_input_history()
        except Exception as exc:
            apply(None, exc)
        else:
            apply(history)

    @staticmethod
    def _merge_input_history_cache(cache, text, attachments=None, limit=100, *, session_refs=None):
        return storage.merge_history(cache, text, attachments, limit, session_refs=session_refs)

    def _record_input_history(self, text: str, attachments: Optional[list] = None):
        """记录用户输入（含附件路径）到历史数据库

        [I12] 发送路径主线程零 SQL：原实现同步 add_input_history（去重
        SELECT + INSERT + COUNT(+DELETE)）+ get_input_history（LIMIT 100）
        共 4~5 次锁往返。现在：
        - UI 缓存由内存镜像维护（_merge_input_history_cache，与存储层
          相邻去重/最新在前/100 条上限同口径），即时更新零等待
        - 后台线程按实例串行提交输入记录，由后端写入
        - 镜像未就绪时远端查询异步补种；仅旧本地引擎使用同步兼容路径
        """
        try:
            cache = getattr(self, "_input_history_cache", None)
            store = AttachmentInputMixin._composer_history_port(self)
            if cache is None:
                if not store:
                    return
                if callable(getattr(store, "get_input_history_async", None)):
                    # 首次输入不等待远端读取。回调合并届时的最新镜像，
                    # 旧结果不能覆盖等待期间的输入或阻塞键盘交互。
                    AttachmentInputMixin._load_input_history(self)
                    cache = getattr(self, "_input_history_cache", None)
                    if cache is None:
                        self._input_history_unseeded = True
                        cache = []
                else:
                    # 仅旧本地引擎兼容同步读取。
                    try:
                        history = store.get_input_history()
                    except Exception as exc:
                        logger.warning(f"[InputHistory] 暂时无法补读历史: {exc}")
                        history = None
                    self._input_history_unseeded = history is None
                    cache = list(history or [])
            refs = []
            text = storage.history_text(text)
            if isinstance(getattr(self.input_area, "_session_refs", None), list):
                refs = self.input_area.session_references(text)
            merged = self._merge_input_history_cache(cache, text, attachments, session_refs=refs)
            self._input_history_cache = merged
            self.input_area.load_history(merged)
            if store:
                # UI 按提交顺序入队。队首写完再移出，非空时始终只有一个线程负责消费。
                if not hasattr(self, "_input_history_writes"):
                    self._input_history_writes = threading.Lock(), deque()
                lock, pending = self._input_history_writes
                with lock:
                    if not text and not attachments:
                        return
                    pending.append((store, text, list(attachments or []), merged[0].get("_session_refs", []) if refs else []))
                    if len(pending) > 1:
                        return

                def _bg_record():
                    while True:
                        with lock:
                            target, content, paths, links = pending[0]
                        try:
                            if links:
                                target.add_input_history(content, paths, session_refs=links)
                            else:
                                target.add_input_history(content, paths)
                        except Exception as exc:
                            logger.warning(f"[InputHistory] 后台落账失败: {exc}")
                        with lock:
                            pending.popleft()
                            if not pending:
                                return

                threading.Thread(target=_bg_record, daemon=True, name="input-history-save").start()
        except Exception as exc:
            logger.warning(f"[InputHistory] 记录输入失败: {exc}")

    def _on_entering_history_mode(self):
        """历史浏览模式即将进入 — 保存当前附件，退出时恢复"""
        self._history_working_attachments = self._attachments.copy()

    def _on_history_attachments_restored(self, paths: list):
        """回看时直接切换到目标附件，避免先清空再显示的闪动和重复解码。"""
        self._attachments[:] = [p for p in dict.fromkeys(paths or []) if p and os.path.exists(p)]
        self._attachment_page = 0
        self._sync_input_draft_attachments()
        self._rebuild_attachment_chips()
        if self.input_area._history_index >= 0:
            self._restore_missing_file_mentions()

    def _on_history_mode_exited(self):
        """退出历史浏览模式 — 恢复进入时保存的附件"""
        self._on_history_attachments_restored(self._history_working_attachments)
        # working line 经 toPlainText() 保存时胶囊已展开成 [[basename]]，
        # setPlainText 回填后需依进入时保存的附件路径把占位符转回胶囊
        refs = getattr(self.input_area, "_history_working_refs", None)
        if refs:
            self.input_area.convert_placeholders_to_mentions(self._history_working_attachments, refs)
        else:
            self.input_area.convert_placeholders_to_mentions(self._history_working_attachments)
        self._restore_missing_file_mentions()

    def _handle_attachment_drag(self, obj, event) -> bool:
        """对话列（含限宽留白）、消息和输入卡共用一个附件投放区。"""
        edit = self.__dict__.get("input_area")
        if edit is None or not edit.isVisible() or not edit.isEnabled() or edit.isReadOnly():
            return False
        window = self.window()
        area = getattr(window, "_chat_wrapper", self)
        viewport = edit.viewport()
        if obj not in (area, self.chat_container, self._input_card, self._attach_container, edit, viewport):
            return False
        # 设置或全页插件切入时，动画下层的对话可能仍报告可见。
        stack = getattr(window, "_content_stack", None)
        if (stack is not None and stack.currentIndex() != 0) or not self._is_tab_active():
            return False

        def attach(paths):
            # 在正文里按落点插入，其他位置沿用光标并保留草稿选区的文字。
            if obj is viewport:
                edit.setTextCursor(edit.cursorForPosition(event.pos()))
            else:
                cursor = edit.textCursor()
                if cursor.hasSelection():
                    cursor.setPosition(cursor.selectionEnd())
                    edit.setTextCursor(cursor)
            self._on_files_dropped(paths)
            edit.setFocus(Qt.OtherFocusReason)

        return handle_file_drag(area, event, attach)

    def _on_files_dropped(self, paths: list[str]):
        """输入框内部动作已完成排版；外部拖放及插件引用在这里补一次插入。"""
        seen = set(self._attachments)
        added = list(dict.fromkeys(path for path in paths if path and path not in seen))
        if not added:
            return
        self._attachments.extend(added)
        edit = self.__dict__.get("input_area")
        if edit is not None and not edit._registering_files:
            present = set(edit.inline_file_paths())
            fresh = [p for p in added if p not in present]
            if fresh:
                edit.insert_attachments(fresh, notify=False)
        # 外部拖放先登记再插入，同名胶囊位置确定后只保存一次草稿。
        self._sync_input_draft_attachments()
        self._rebuild_attachment_chips()

    def _refresh_attachment_presentation(self):
        """在线升级时，保留原输入控件与正文，只迁移旧附件的表现形式。"""
        from ..attachment_media import is_media

        edit = self.input_area
        for path in self._attachments:
            if is_media(path):
                edit.remove_mention_objects(path)
        self._clear_attachment_chips()
        self._rebuild_attachment_chips()
        self._restore_missing_file_mentions()

    def _restore_missing_file_mentions(self):
        """当前草稿和输入历史沿用原回调签名。"""
        self._restore_inline_files(self._attachments)

    def _restore_inline_files(self, paths):
        from ..attachment_media import is_media

        files = [p for p in paths if not is_media(p)]
        if not files:
            return
        edit = self.input_area
        present = set(edit.inline_file_paths())
        missing = [p for p in files if p not in present]
        if missing:
            from PyQt5.QtGui import QTextCursor

            edit.moveCursor(QTextCursor.End)
            edit.insert_attachments(missing, notify=False)

    def _on_media_restored(self, old, paths):
        """按媒体顺序回放撤销，普通胶囊由文档自己的撤销链路同步。"""
        from ..attachment_media import is_media

        if old == paths:
            return
        self._attachments[:] = [p for p in self._attachments if not is_media(p)] + paths
        self._sync_input_draft_attachments()
        self._rebuild_attachment_chips()

    def _on_file_mention_confirmed(self, path: str):
        """@路径 + 空格确认：路径已由输入框折叠成胶囊，这里只登记附件

        与 _on_file_mention_selected 的区别：那条链路（卡片选中）由 main_widget
        负责把 @query 替换成胶囊；本路径的文本替换已在输入框内部完成，
        重复调用 insert_file_mention 会把胶囊连带空格一起吞掉。
        """
        if self._add_attachment(path):
            self._rebuild_attachment_chips()

    def _sync_input_draft_attachments(self):
        """附件列表变化 → 记入当前会话/项目草稿页的附件缓存（供切换时恢复）

        - 草稿恢复期间跳过（正在回填目标会话的附件）
        - 历史浏览模式跳过（展示的是历史条目的附件，不是当前草稿）
        """
        if self.__dict__.get("_restoring_input_draft", False):
            return
        input_area = self.__dict__.get("input_area")
        if hasattr(input_area, "dismiss_suggestion"):
            input_area.dismiss_suggestion()
        if input_area is not None and getattr(input_area, "_history_index", -1) >= 0:
            return
        try:
            # Use the same visible-editor ownership rule as the text buffer;
            # the Worker mirror can already be on the target before the UI.
            key = self._input_draft_key()
        except Exception:
            return
        if not key:
            return
        drafts = self.__dict__.setdefault("_input_draft_attachments", {})
        paths = list(self.__dict__.get("_attachments") or [])
        if len(paths) > 1 and input_area is not None:
            # 纯文本展开只保留 basename。同名文件按真实胶囊的位置配对，其他附件保持原位。
            names = Counter(map(_mention_basename, paths))
            if any(count > 1 for count in names.values()):
                positions = {path: i for i, path in enumerate(dict.fromkeys(input_area.inline_file_paths()))}
                groups = {}
                for index, path in enumerate(paths):
                    name = _mention_basename(path)
                    if names[name] > 1:
                        groups.setdefault(name, []).append(index)
                for indices in groups.values():
                    ordered = sorted((paths[i] for i in indices), key=lambda p: positions.get(p, len(positions)))
                    for index, path in zip(indices, ordered, strict=True):
                        paths[index] = path
                self._attachments[:] = paths
        if paths:
            drafts[key] = paths
        else:
            drafts.pop(key, None)

    def _add_attachment(self, path: str) -> bool:
        """登记一个附件（去重）。返回是否实际新增

        只维护数据、不碰 UI —— UI 由 :meth:`_rebuild_attachment_chips` 统一重建。
        分开是为了让「一次拖入 20 个文件」只触发一次布局重排，而不是 20 次。
        """
        if not path or path in self._attachments:
            return False
        self._attachments.append(path)
        self._sync_input_draft_attachments()
        return True

    def _clear_attachment_chips(self):
        """移除附件栏中所有 chip widget（不动 self._attachments）"""
        if turn := self.__dict__.get("_attachment_turn"):
            turn.hide()
        while self._attach_layout.count():
            item = self._attach_layout.takeAt(0)
            widget = item.widget() if item else None
            if widget is None:
                continue
            self._attach_layout.removeWidget(widget)
            try:
                widget.setParent(None)
            except RuntimeError:
                # C++ 对象已被回收（窗口关闭竞态），忽略
                pass
            widget.deleteLater()

    def _on_paste_image_saved(self, path: str):
        """粘贴图片后台落盘完成：给对应芯片补上缩略图。

        增量重建只追加新芯片，不会重建已存在的芯片；而粘贴时芯片早于文件写完创建，
        缩略图那时读不到，所以这里就地把占位图标换成实际内容。
        """
        target = os.path.normpath(path)
        for index in range(self._attach_layout.count()):
            item = self._attach_layout.itemAt(index)
            chip = item.widget() if item else None
            if isinstance(chip, AttachmentChip) and os.path.normpath(chip.filepath) == target:
                chip.refresh_thumbnail()
                break
        self._rebuild_attachment_chips()

    def _render_attachment_chip(self, path: str):
        """按路径创建一个 chip 并接到附件栏末尾"""
        chip = AttachmentChip(path, self._attach_container)
        # 直连槽而非 lambda：removed 自带 path 参数，语义等价，
        # 且不会像循环内的 lambda 那样因闭包迟绑定捕获到错误的变量。
        chip.removed.connect(self._remove_attachment)
        chip.imagePreviewRequested.connect(self._preview_input_image, Qt.QueuedConnection)
        self._attach_layout.addWidget(chip)
        # addWidget 默认下一拍才 show，FlowLayout 会把这段时间的整排新图当成空行。
        if self._attach_container.isVisible():
            chip.show()

    def _rendered_chips(self):
        """当前已渲染的（路径序列, 溢出 chip）

        溢出 chip 是布局里唯一的非 AttachmentChip 组件，没有则返回 None。
        """
        paths: list[str] = []
        overflow_chip = None
        for i in range(self._attach_layout.count()):
            item = self._attach_layout.itemAt(i)
            widget = item.widget() if item else None
            if widget is None:
                continue
            if isinstance(widget, AttachmentChip):
                paths.append(widget.filepath)
            else:
                overflow_chip = widget
        return paths, overflow_chip

    def _next_attachment_page(self):
        self._turn_attachment_page(1)

    def _previous_attachment_page(self):
        self._turn_attachment_page(-1)

    def _turn_attachment_page(self, direction):
        from ..attachment_media import is_media
        from ..attachment_preview import AttachmentPageTurn

        size = self._MAX_VISIBLE_CHIPS
        media = [path for path in self._attachments if is_media(path)]
        pages = (len(media) + size - 1) // size
        if pages < 2:
            return
        turn = self.__dict__.get("_attachment_turn")
        frames = []
        if self._attach_container.isVisible() and Animations.motion_enabled():
            if turn is None:
                turn = self._attachment_turn = AttachmentPageTurn(self._attach_container)
            # 只让图片随上一页移出，关闭按钮和悬停框不能烘进转场。
            for chip in self._attach_container.findChildren(AttachmentChip):
                chip.sync_media_hover(False)
            frames = turn.capture(self._attach_layout)
        self._attachment_page = (self._attachment_page + direction) % pages
        self._rebuild_attachment_chips(media=media)
        if turn is not None and frames:
            turn.play(frames, direction)

    def _rebuild_attachment_chips(self, *, media=None):
        """按窗口约定限制每页项数。分页只改变展示，发送顺序仍由 _attachments 决定。"""
        from ..attachment_media import is_media

        if media is None:
            media = [p for p in self._attachments if is_media(p)]
        edit = self.__dict__.get("input_area")
        if edit is not None:
            edit._media_restored = self._on_media_restored
            edit.set_media_paths(media)
        size, total = self._MAX_VISIBLE_CHIPS, len(media)
        pages = max(1, (total + size - 1) // size)
        page = self._attachment_page = min(getattr(self, "_attachment_page", 0), pages - 1)
        visible = media[page * size : (page + 1) * size]
        rendered, overflow_chip = self._rendered_chips()
        # 同一路径可能已被新文件覆盖。只在回填时核对当前页的文件版本，
        # 正常打字、附件增删和翻页不增加 stat 调用。
        if rendered and (
            self.__dict__.get("_restoring_input_draft") or getattr(edit, "_setting_history_text", False)
        ):
            for i in range(self._attach_layout.count()):
                chip = self._attach_layout.itemAt(i).widget()
                if isinstance(chip, AttachmentChip) and chip.filepath in visible and chip._preview is not None:
                    chip._preview.refresh()
        if rendered != visible or (overflow_chip and pages == 1):
            if turn := self.__dict__.get("_attachment_turn"):
                turn.hide()
            # 仅摘下布局项。保留仍在本页的控件、焦点和正在解码的缩略图。
            kept = {}
            more = None
            while self._attach_layout.count():
                item = self._attach_layout.takeAt(0)
                if item is None:
                    break
                chip = item.widget()
                if chip is None:
                    continue
                if chip is overflow_chip and pages > 1:
                    more = item
                elif isinstance(chip, AttachmentChip) and chip.filepath in visible:
                    kept[chip.filepath] = item
                else:
                    chip.hide()
                    # 与清空附件时一致。标注替换后，延迟销毁前也不能让窗口查到旧附件。
                    chip.setParent(None)
                    chip.deleteLater()
            for path in visible:
                if path in kept:
                    self._attach_layout.addItem(kept.pop(path))
                else:
                    self._render_attachment_chip(path)
            if pages > 1:
                for _ in range(size - len(visible)):
                    self._attach_layout.addItem(_PageGap())
            if more is not None:
                self._attach_layout.addItem(more)
        if pages > 1:
            if overflow_chip is None:
                overflow_chip = AttachmentOverflowChip(total - size, total, self._attach_container)
                overflow_chip.activated.connect(self._next_attachment_page)
                overflow_chip.previous.connect(self._previous_attachment_page)
                self._attach_layout.addWidget(overflow_chip)
            overflow_chip.set_counts(total - size, total, page, pages)
        tray = self._attach_container
        tray.setVisible(bool(total))
        if rendered != visible and tray.isVisible():
            # 先完成补位，再按屏幕上的实际鼠标位置命中。无需等待下一次鼠标移动。
            self._attach_layout.activate()
            hit = tray.childAt(tray.mapFromGlobal(QCursor.pos()))
            for chip in tray.findChildren(AttachmentChip):
                chip.sync_media_hover(hit is chip or (hit is not None and chip.isAncestorOf(hit)))

    def _replace_image_attachment(self, old: str, new: str):
        if old in self._attachments:
            self._attachments[self._attachments.index(old)] = new
            self._sync_input_draft_attachments()
            self._rebuild_attachment_chips()

    def _remove_attachment(self, path: str):
        """移除指定附件（点 chip 的 × 触发）"""
        from ..attachment_media import is_media

        if path not in self._attachments:
            return
        if is_media(path):
            self.input_area.remove_media(path)
        self._attachments.remove(path)
        self._sync_input_draft_attachments()
        self._rebuild_attachment_chips()
        # 同步清理正文里的引用：inline 胶囊优先，兼容遗留的 [[basename]] 字面文本
        if not is_media(path) and not self.input_area.remove_mention_objects(path):
            self.input_area.remove_placeholder(_mention_basename(path))

    def _on_attachments_removed_from_text(self, names: list):
        """正文里的 [[basename]] 被删除 → 同步移除附件栏对应的 chip

        胶囊被删除同样走到这里：toPlainText() 把胶囊展开成 [[basename]]，
        胶囊没了，展开结果里对应的占位符也就消失了。

        与 :meth:`_remove_attachment` 互为反向，共同构成双向同步：
        删附件 → 删正文引用；删正文引用 → 删附件。
        """
        from ..attachment_media import is_media

        if not self._attachments:
            return
        # 同名文件和同标题上下文要保留仍在文档中的那一份。
        pending = Counter(names)
        edit = self.__dict__.get("input_area")
        present = set(edit.inline_file_paths()) if edit is not None else set()
        kept = []
        for path in self._attachments:
            name = _mention_basename(path)
            if pending[name] and not is_media(path) and path not in present:
                pending[name] -= 1
            else:
                kept.append(path)
        if len(kept) != len(self._attachments):
            self._attachments[:] = kept
            self._sync_input_draft_attachments()
            self._rebuild_attachment_chips()

    def _clear_attachments(self):
        """清空所有附件"""
        self._attachments.clear()
        self._attachment_page = 0
        self._clear_attachment_chips()
        self._attach_container.hide()
        if hasattr(self.input_area, "set_media_paths"):
            self.input_area.set_media_paths([])
        self._sync_input_draft_attachments()

    def _queued_attachments(self, entry, config):
        """排队期间可能切模型；只在视觉能力变化时用原始快照重新分流。"""
        from ..attachment_media import is_media
        from ...dependencies import model_metadata

        vision = bool(model_metadata.resolve_model_capabilities(config).get("supports_vision")) if config else None
        return window_actions.queued_input(entry, vision, is_media=is_media, prepare=self._prepare_attachments)

    def _prepare_attachments(self, text, paths, supports_vision, *, session_refs=None):
        return _compose(text, paths, supports_vision, session_refs=session_refs)

    def _build_user_text_with_attachments(self, user_text, attachments=None, *, embedded=(), session_refs=None):
        if attachments is None:
            attachments = self._attachments
            if not session_refs:
                user_text = storage.history_text(user_text)
        return _compose(user_text, attachments, False, embedded=embedded, session_refs=session_refs)[0]

    def _encode_image_attachments_to_multimodal(self, user_text, image_paths, model_name, *, session_id=None):
        from ..attachment_media import extra_media_uris, is_video

        sid = (getattr(self, "_current_session_id", "") or "") if session_id is None else session_id
        return window_actions.multimodal(
            user_text, image_paths, sid, is_video=is_video, image=_selected_image,
            extra_media_uris=extra_media_uris, inline_block=storage.inline_block,
        )
