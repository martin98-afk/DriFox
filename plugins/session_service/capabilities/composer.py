"""进程内发送规则。只使用调用方选定的附件和引用，不根据请求字段打开文件或查询会话。"""

import copy
import ntpath
import re

from loguru import logger

def _expand_file_references(text: str, paths: list[str], embedded, session_refs, basename, session_spans) -> tuple[str, list[str]]:
    """只消费属于本次附件的标记。普通双括号、代码缩进及路径内部空白原样保留。"""
    if "[[" not in text or not (paths or embedded):
        return text, paths
    queues: dict[str, list[str]] = {}
    for path in (*paths, *embedded):
        name = basename(path)
        if "\\" in name and f"[[{name}]]" not in text:
            name = ntpath.basename(name)
        if name:
            queues.setdefault(f"[[{name}]]", []).append(path)
    if not queues:
        return text, paths
    for queue in queues.values():
        queue.reverse()
    # 在原文上匹配一次，路径本身可能包含右括号、双括号或反斜线。
    tokens = re.compile("|".join(map(re.escape, sorted(queues, key=len, reverse=True))))
    inline = set(embedded)
    referenced = set()
    parts, pos = [], 0
    # 只有坐标和标题都匹配的会话引用才参与保护。标题里的 [[...]] 不消耗文件。
    spans = session_spans(text, session_refs)
    protected = next(spans, None)
    for match in tokens.finditer(text):
        while protected and protected[1] <= match.start():
            protected = next(spans, None)
        if protected and match.end() > protected[0]:
            continue
        queue = queues[match[0]]
        if not queue:
            continue
        path = queue.pop()
        start, end = match.span()
        prefix = text[pos:start]
        if prefix:
            parts.append(prefix)
        if path not in inline:
            if parts and not parts[-1][-1].isspace():
                parts.append(" ")
            parts.append(path)
            referenced.add(path)
            if end < len(text) and not text[end].isspace():
                parts.append(" ")
        elif text.startswith(" ", end) and (not parts or parts[-1].endswith(" ")):
            end += 1
        # 编辑器在末尾的附件胶囊后自动插入一个分隔空格。
        pos = end + 1 if end == len(text) - 1 and text[end] == " " else end
    parts.append(text[pos:])
    return "".join(parts), [path for path in paths if path not in referenced]


def compose(text, paths, vision, *, is_media, read_context, basename, session_spans, session_refs=None, embedded=()):
    """先处理原文中的引用标记，最后拼接独立上下文，避免引用正文被二次展开。"""
    contexts, files, media = [], [], []
    inline = list(embedded)
    for path in paths:
        if vision and is_media(path):
            media.append(path)
            continue
        context = read_context(path)
        if context is None:
            files.append(path)
        else:
            contexts.append(context)
            inline.append(path)
    text, remaining = _expand_file_references(text, files, media + inline, session_refs, basename, session_spans)
    if remaining:
        text = "\n".join(([text] if text else []) + remaining)
    if contexts:
        text = "\n\n".join(part for part in (text, *contexts) if part)
    return text, media


def multimodal(text, paths, sid, *, is_video, image, extra_media_uris, inline_block):
    blocks = []
    for path in sorted(paths, key=is_video):
        original, uri = image(path, sid)
        if original is not None:
            blocks.append(original)
            continue
        uris = list(extra_media_uris(path)) if uri is None else ([uri] if uri else [])
        if not uris:
            logger.warning("[ImageAttach] 媒体解码失败")
            blocks.append({"type": "text", "text": "[该媒体附件解码失败，未传入内容]"})
            continue
        if is_video(path):
            blocks.append({"type": "text", "text": f"[视频采样：按时间顺序的 {len(uris)} 帧，不含音频]"})
        blocks.extend(inline_block(uri, sid) for uri in uris)
    if not blocks:
        return None
    return ([{"type": "text", "text": text}] if text else []) + blocks


def queued_input(entry, vision, *, is_media, prepare):
    """仅视觉能力改变时重算原始草稿，普通续发沿用入队时的上下文快照。"""
    text = str(entry.get("text") or "")
    media = entry.get("image_paths") or []
    meta = entry.get("input_meta") or {}
    paths = meta.get("_input_attachments") or []
    raw = meta.get("_raw_input_text")
    if vision is not None and vision != bool(media) and isinstance(raw, str) and any(map(is_media, paths)):
        return prepare(raw, paths, vision, session_refs=meta.get("_session_refs"))
    return text, media


def queue_payload(entry, text, images, *, encode, model_name):
    options = dict(entry.get("input_meta") or {})
    if images:
        options["_image_attachments"] = list(images)
        # 仅复用本会话、本次选择的媒体，编辑正文不再打开图片或重复保存。
        sid, paths, blocks = entry.get("_prepared_media") or (None, (), None)
        if sid == entry["session_id"] and paths == tuple(images) and blocks:
            options["_user_content"] = ([{"type": "text", "text": text}] if text else []) + copy.deepcopy(blocks)
        else:
            options["_user_content"] = encode(
                user_text=text, image_paths=images, model_name=model_name, session_id=entry["session_id"]
            )
    if entry.get("hook_event"):
        options["_hook_event"] = entry["hook_event"]
    if entry.get("turn_prompt"):
        options["_turn_prompt"] = copy.deepcopy(entry["turn_prompt"])
    return text, options


def edit_draft(previous, new_text, *, session_spans):
    """生成独立候选，拒绝或编码失败时无需回滚已展示的草稿。"""
    new_text = new_text if "\n" in new_text else new_text.strip()
    if not new_text.strip():
        return None
    entry = dict(previous)
    for key in ("input_meta", "turn_prompt"):
        if key in entry:
            entry[key] = copy.deepcopy(entry[key])
    meta = entry.get("input_meta")
    if meta and new_text != entry["text"]:
        paths = meta.get("_input_attachments")
        if paths:
            media = set(entry.get("image_paths") or ())
            files = [path for path in paths if path not in media]
            suffix = "\n" + "\n".join(files)
            if not files:
                meta["_raw_input_text"] = new_text
            elif new_text.endswith(suffix) and "[[" not in (meta.get("_raw_input_text") or ""):
                meta["_raw_input_text"] = new_text[: -len(suffix)]
            else:
                # 删除已展开的路径不应移除独立的媒体或任务邮件身份。
                if media:
                    meta.update(_input_attachments=list(entry["image_paths"]), _raw_input_text=new_text)
                else:
                    meta.pop("_input_attachments", None)
                    meta.pop("_raw_input_text", None)
        if meta.get("_session_refs"):
            # 队列编辑器没有对象格式。只保留原位置与标题均吻合的显式引用。
            raw = meta.get("_raw_input_text", new_text) if paths else new_text
            refs = [
                {"start": pos, "title": link.title, "session_id": link.session_id}
                for pos, _, link in session_spans(raw, meta["_session_refs"])
            ]
            if refs:
                meta.update(_session_refs=refs, _raw_input_text=raw)
            else:
                meta.pop("_session_refs", None)
                if not meta.get("_input_attachments"):
                    meta.pop("_raw_input_text", None)
        if not meta:
            entry.pop("input_meta", None)
    if prompt := entry.get("turn_prompt"):
        before_text = (previous.get("input_meta") or {}).get("_raw_input_text") or previous["text"]
        after_text = (entry.get("input_meta") or {}).get("_raw_input_text") or new_text
        before, after = before_text.split(maxsplit=1), after_text.split(maxsplit=1)
        if before and after and before[0] == after[0]:
            for fields in prompt.values():
                fields["remainder"] = after[1] if len(after) > 1 else ""
        else:
            entry.pop("turn_prompt", None)  # 编辑成其他命令/普通文本时不得沿用旧提示词。
    entry["text"] = new_text
    return entry
