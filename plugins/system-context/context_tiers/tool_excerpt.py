"""日志和搜索结果以原文行号摘录，先存原文再生成引用。"""

import re
from array import array
from bisect import bisect_left
from itertools import chain, islice

from drifox_zero.sdk import (
    CACHE_NONE,
    STAGE_INGEST,
    TierOutcome,
    cfg_int,
    needs_tool_projection,
    offload_skip_tools,
    prune_skip_tools,
    tool_registry_api,
    use,
)

tool_result_persister = use("service.tool_service:tool_result_persister")

_ERROR_EN = "error|exception|failed|fatal|traceback|panic|failure"
_ERROR_CN = "错误|失败|异常"
_ISSUE = re.compile(rf"\b(?:{_ERROR_EN}|warn(?:ing)?)\b|{_ERROR_CN}|警告", re.I)
_ERROR = re.compile(rf"\b(?:{_ERROR_EN})\b|{_ERROR_CN}", re.I)
_PATH = re.compile(r"(?:^|\s)[^\s:]+\.\w+[:(]\d+")
_NUMBER = re.compile(r"^\d+:")
_LOG = re.compile(r"\b(?:INFO|DEBUG|TRACE|PASS|ERROR|WARN(?:ING)?|FAILED|FATAL)\b")
_SKIP = re.compile(r"\s*+(?:\{|\[\{|<persisted-output>)")


def _lines(text):
    """分块到完整行再拆分。优先取 LF，避免切断 CRLF。"""
    separator = next((c for c in "\n\r\v\f\x1c\x1d\x1e\x85\u2028\u2029" if c in text), None)
    if separator is None:
        if text:
            yield text
        return
    start = 0
    while (end := text.find(separator, start + 2048)) >= 0:
        yield from text[start : end + 1].splitlines()
        start = end + 1
    yield from text[start:].splitlines()


def excerpt(text, name, limit):
    if limit <= 0 or limit >= len(text) or _SKIP.match(text):
        return ""
    # 只有几行的超长输出不必做逐行正则匹配。
    lines = _lines(text)
    first = list(islice(lines, limit + 1))
    if len(first) <= limit:
        return ""
    errors, warnings, paths = array("Q"), array("Q"), array("Q")
    # 只索引文件头。文件头自身和首个文件之前的行仍按无归属处理。
    headers = array("Q")

    def owner(index):
        pos = bisect_left(headers, index)
        if not pos or (pos < len(headers) and headers[pos] == index):
            return None
        return headers[pos - 1]

    known = name.lower() in {"grep", "search", "rg", "bash", "shell", "run_tests", "powershell", "search_code"}
    logs = 0
    size = 0
    for size, line in enumerate(chain(first, lines), 1):
        # 同一文件的错误已经占满摘录，后续行不会改变优先级。
        if len(errors) >= limit and (known or logs >= 2) and (not headers or headers[-1] < errors[0]):
            break
        index = size - 1
        if name == "grep" and line.startswith("匹配文件: "):
            headers.append(index)
            continue
        # 普通行只扫描一次。警告和错误共存时仍把整行归为错误。
        if _ISSUE.search(line):
            if _ERROR.search(line):
                errors.append(index)
            elif len(warnings) < limit or (headers and headers[-1] > warnings[0]):
                warnings.append(index)
        elif len(paths) < limit or (headers and headers[-1] > paths[0]):
            if (headers and _NUMBER.match(line)) or _PATH.search(line):
                paths.append(index)
        if not known and logs < 2 and _LOG.search(line):
            logs += 1
    if not known and logs < 2:
        return ""
    chosen = set()
    for index in chain(errors, warnings, paths):
        header = owner(index)
        if header is not None and header not in chosen:
            if len(chosen) + 2 > limit:
                continue
            chosen.add(header)
        chosen.add(index)
        if len(chosen) >= limit:
            break
    for index in chain(errors, warnings, paths):
        if len(chosen) >= limit:
            break
        if index not in chosen:
            continue
        header = owner(index)
        for neighbor in (index - 1, index + 1):
            if 0 <= neighbor < size and len(chosen) < limit and owner(neighbor) == header:
                chosen.add(neighbor)
    lines = islice(_lines(text), max(chosen, default=-1) + 1)
    return "\n".join(f"{i + 1} │ {line}" for i, line in enumerate(lines) if i in chosen)


class ExcerptTier:
    id = "tool_excerpt"
    label = "日志与搜索结果提取"
    description = "保存本步收到的原文，再按行号摘录错误、警告和文件位置。建议放在截断和落盘之前。"
    order = 11
    pipeline_phase = -1
    default_enabled = False
    stages = frozenset({STAGE_INGEST})
    cache_impact = CACHE_NONE
    preview_safe = True

    @staticmethod
    def preview_sample(stage):
        lines = [f"INFO  task {i} finished validating input parameters" for i in range(90)]
        lines[35:38] = ["WARNING invalid format", "src/parser.py:86: invalid input", "ERROR unexpected delimiter"]
        return {
            "messages": [{"role": "tool", "name": "run_tests", "tool_call_id": "logs", "content": "\n".join(lines)}]
        }

    def should_apply(self, view):
        return any(needs_tool_projection(m) for m in view.messages)

    def apply(self, view):
        minimum = max(1, cfg_int("excerpt_min_chars", 3000))
        limit = max(3, min(100, cfg_int("excerpt_lines", 16)))
        skip = offload_skip_tools() | prune_skip_tools()
        api = tool_registry_api("read", module_globals=globals())
        result = list(view.messages)
        count = failed = 0
        persister = None
        for i, msg in enumerate(view.messages):
            text, name = msg.get("content"), msg.get("name") or ""
            if not needs_tool_projection(msg) or not isinstance(text, str) or len(text) < minimum or name in skip:
                continue
            if api and (api["is_no_prune"](name) or api["is_no_offload"](name)):
                continue
            snippet = excerpt(text, name, limit)
            if not snippet or len(snippet) >= len(text):
                continue
            try:
                if persister is None:
                    persister = tool_result_persister.ToolResultPersister(
                        view.session_id, app_data_root=view.artifact_root
                    )
                path = persister.persist_original(msg, text)
            except OSError:
                path = ""
            if not path:
                failed += 1
                continue
            block = f"<persisted-output>\n完整原文（用 read 回读）{path}\n重点摘录（原文行号）\n{snippet}\n</persisted-output>"
            if len(block) < len(text):
                result[i] = {**msg, "content": block, "_context_ingested": True}
                count += 1
        if count or failed:
            return TierOutcome(result, note=f"提取 {count} 份重点，保存失败 {failed} 份")
        return TierOutcome.skip()


def register(registry):
    registry["context.tier.register"](ExcerptTier())
