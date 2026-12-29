"""连续长表格、单层列表的流式 Markdown。完整行复用，末行保持可改写。"""

import re
from collections.abc import Callable
from dataclasses import dataclass

# 只接收独立行。引用、扩展标签、公式、转义、围栏可能跨行改变前文的含义。
_COMPLEX = re.compile(r"[\x00-\x09\x0b-\x1f<>\[\]$~\\]")
_SEPARATOR = re.compile(r"\|(?: *:?-+:? *\|)+ *")
_ITEM = re.compile(r"[-+*] (?:[^\s#+\->|][^|]*)?")
# 短标题和引导句未达到独立切片门槛，首次保留原始排版，后续只转换列表或表格尾部。
_INTRO = re.compile(r"(?:#{1,6} )?\w[\w ，。！？、：:（）()/—-]{0,62}\n\n")
_ORDERED_START = re.compile(r"[0-9]+\. ")
_ORDERED_ITEM = re.compile(r"[0-9]+\. (?:[^\s#+\->|][^|]*)?")
_PARTIAL_NUMBER = re.compile(r"[0-9]+\.?")
_NUMBER_TAG = re.compile(r'<li data-n="([0-9]+)">')
_MIN_SOURCE = 512
_MAX_HTML = 512 * 1024


@dataclass(slots=True)
class LiveRows:
    source: str
    header: str
    html: str
    compact: bool
    numbered_items: int = 0  # 前缀内已固定的有序列表项数，和 Markdown 中的原始序号无关。


def completes_list_marker(text: str, before: int) -> bool:
    """只回看最长 9 位编号和句点。跨包的标记一旦补齐空格，立即按新条目排版。"""
    start = text.rfind("\n", max(0, before - 11), before) + 1
    if not 0 < before - start <= 10:
        return False
    if before == start + 1 and text.startswith(("- ", "+ ", "* "), start):
        return True
    match = _ORDERED_START.match(text, start, start + 11)
    return bool(match and before < match.end())


def render_rows(
    text: str, compact: bool, previous: LiveRows | None, render: Callable[..., str]
) -> tuple[str, LiveRows | None]:
    """用原渲染器转换末尾，表头一起传入以保留列数、对齐和单元格格式。"""
    if len(text) < _MIN_SOURCE:
        return render(text, compact=compact), None
    intro = _INTRO.match(text)
    first = intro.end() if intro else 0
    ordered = bool(_ORDERED_START.match(text, first))
    if not (ordered or text.startswith(("|", "- ", "+ ", "* "), first)):
        return render(text, compact=compact), None

    if previous and (previous.compact != compact or not text.startswith(previous.source)):
        previous = None
    if previous:
        header = previous.header
        start = len(previous.source)
    else:
        header = ""
        if text.startswith("|", first):
            head, _, rest = text[first:].partition("\n")
            divider, _, body = rest.partition("\n")
            if not body or not _SEPARATOR.fullmatch(divider):
                return render(text, compact=compact), None
            header = head + "\n" + divider + "\n"
        start = first + len(header)

    tail = text[start:]
    rows = tail.removesuffix("\n").split("\n")
    piece = header + tail if previous else text
    item = _ORDERED_ITEM if ordered else _ITEM
    partial = (
        len(rows) > 1 and not header and (bool(_PARTIAL_NUMBER.fullmatch(rows[-1])) if ordered else rows[-1] == "-")
    )
    if (
        _COMPLEX.search(piece)
        # 单反引号代码在列表项或单元格内解析。只允许最后一行暂未配对，围栏仍整段解析。
        or "``" in piece
        or ("`" in piece and any(line.count("`") % 2 for line in piece.split("\n")[:-1]))
        or not tail
        or (header and not all(row.startswith("|") for row in rows))
        or (not header and not all(item.fullmatch(row) for row in (rows[:-1] if partial else rows)))
    ):
        return render(text, compact=compact), None

    # 校验实际生成的结构。比如列表尾的单个 '-' 能把前一行变成二级标题。
    html = render(piece, compact=compact)
    if ordered:
        opening, row_tag, closing = "<ol>\n", '<li data-n="', "</ol>"
    elif header:
        opening, row_tag, closing = "<tbody>\n", "<tr>", "</tbody>\n</table>"
    else:
        opening, row_tag, closing = "<ul>\n", "<li>", "</ul>"
    _, marker, body = html.partition(opening)
    count = len(rows) - int(partial)
    if not marker or not html.endswith(closing) or body.count(row_tag) != count:
        if previous:
            html = render(text, compact=compact)
        return html, None
    offset = previous.numbered_items if previous else 0
    if previous:
        # 末尾按独立片段转换，有序列表会从 1 重新计数。仅平移新片段中生成的编号。
        if ordered:
            body = _NUMBER_TAG.sub(lambda m: f'<li data-n="{offset + int(m[1])}">', body)
        html = previous.html + body
    if len(html) > _MAX_HTML or (not previous and count < 2):
        return html, None

    # 末行即使已有换行也保留给下一包，避免把尚未闭合的内容提前固定。
    cut = text.rfind("\n", 0, len(text) - 1) + 1
    if partial:
        # '-' 或 '12.' 会改变上一行的解释，上一项和不完整的标记都交给下一包。
        cut = text.rfind("\n", 0, cut - 1) + 1
    fixed = offset + count - 1 if ordered else 0
    return html, LiveRows(text[:cut], header, html[: html.rindex(row_tag)], compact, fixed)
