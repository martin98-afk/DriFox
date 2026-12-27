"""连续长表格、单层项目符号列表的流式 Markdown。完整行复用，末行保持可改写。"""

import re
from collections.abc import Callable
from dataclasses import dataclass

# 只接收独立行。引用、扩展标签、公式、转义、围栏可能跨行改变前文的含义。
_COMPLEX = re.compile(r"[\x00-\x09\x0b-\x1f<>\[\]$~\\]")
_SEPARATOR = re.compile(r"\|(?: *:?-+:? *\|)+ *")
_ITEM = re.compile(r"[-+*] (?:[^\s#+\->|][^|]*)?")
_MIN_SOURCE = 512
_MAX_HTML = 512 * 1024


@dataclass(slots=True)
class LiveRows:
    source: str
    header: str
    html: str
    compact: bool


def render_rows(
    text: str, compact: bool, previous: LiveRows | None, render: Callable[..., str]
) -> tuple[str, LiveRows | None]:
    """用原渲染器转换末尾，表头一起传入以保留列数、对齐和单元格格式。"""
    if len(text) < _MIN_SOURCE or not text.startswith(("|", "- ", "+ ", "* ")):
        return render(text, compact=compact), None

    if previous and (previous.compact != compact or not text.startswith(previous.source)):
        previous = None
    if previous:
        header = previous.header
        start = len(previous.source)
    else:
        header = ""
        if text.startswith("|"):
            head, _, rest = text.partition("\n")
            divider, _, body = rest.partition("\n")
            if not body or not _SEPARATOR.fullmatch(divider):
                return render(text, compact=compact), None
            header = head + "\n" + divider + "\n"
        start = len(header)

    tail = text[start:]
    rows = tail.removesuffix("\n").split("\n")
    piece = header + tail
    partial_dash = not header and rows[-1] == "-" and len(rows) > 1
    if (
        _COMPLEX.search(piece)
        # 单反引号代码在列表项或单元格内解析。只允许最后一行暂未配对，围栏仍整段解析。
        or "``" in piece
        or ("`" in piece and any(line.count("`") % 2 for line in piece.split("\n")[:-1]))
        or not tail
        or (header and not all(row.startswith("|") for row in rows))
        or (not header and not all(_ITEM.fullmatch(row) for row in (rows[:-1] if partial_dash else rows)))
    ):
        return render(text, compact=compact), None

    # 校验实际生成的结构。比如列表尾的单个 '-' 能把前一行变成二级标题。
    html = render(piece, compact=compact)
    opening, row_tag, closing = ("<tbody>\n", "<tr>", "</tbody>\n</table>") if header else ("<ul>\n", "<li>", "</ul>")
    _, marker, body = html.partition(opening)
    if not marker or not html.endswith(closing) or body.count(row_tag) != len(rows) - int(partial_dash):
        if previous:
            html = render(text, compact=compact)
        return html, None
    if previous:
        html = previous.html + body
    if partial_dash:
        # '-' 可能只是下一项的开头，也可能将上一项变为标题，先保留原来的切点。
        return html, previous
    if len(html) > _MAX_HTML or (not previous and len(rows) < 2):
        return html, None

    # 末行即使已有换行也保留给下一包，避免把尚未闭合的内容提前固定。
    cut = text.rfind("\n", 0, len(text) - 1) + 1
    return html, LiveRows(text[:cut], header, html[: html.rindex(row_tag)], compact)
