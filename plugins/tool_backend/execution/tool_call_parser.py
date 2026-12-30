"""工具参数只能修复格式，不能猜测缺失的字段、命令、文件内容或批量操作。"""

import json
import math
import re

import orjson


def _invalid_constant(value):
    raise ValueError(value)


def _finite_number(text):
    number = float(text)
    if not math.isfinite(number):
        raise ValueError(text)
    return number


# 流式截断可能恰好落在完整的第一项之后。不能补括号、补字符串或只提取部分字段。
# 容忍字符串内原样的换行和制表符，保留其值。拒绝 NUL 等其他裸控制字符。
_MULTILINE = json.JSONDecoder(strict=False, parse_constant=_invalid_constant, parse_float=_finite_number)
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff]")


def smart_parse_arguments(raw_args: str, tool_name: str) -> dict | None:
    """主会话和子代理共用的容错入口。保留工具名参数以兼容服务契约。"""
    if not isinstance(raw_args, str):
        return None
    text = raw_args.strip(" \r\n\t")
    if not text:
        return {}
    if not text.startswith("{") or not text.endswith("}") or _CONTROL.search(text):
        return None
    try:
        try:
            result = _MULTILINE.decode(text)
        except json.JSONDecodeError:
            # 仅修复完整顶层对象末尾的多余逗号，随后仍须整串解析成功。
            body = text[:-1].rstrip(" \r\n\t")
            if not body.endswith(",") or not body[1:-1].strip():
                return None
            result = _MULTILINE.decode(body[:-1] + "}")
        # 修复后的参数还要原样进入会话和传输层，排除孤立代理项、超大整数等不可序列化值。
        orjson.dumps(result)
        return result if isinstance(result, dict) else None
    except ValueError, TypeError, RecursionError:
        return None
