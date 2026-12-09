"""将散点图数据嵌入离线 widget，所有用户文本按 JSON 数据处理。"""

import math
from functools import cache
from pathlib import Path

import orjson


@cache
def _template():
    return (Path(__file__).resolve().parents[1] / "resources/web/scatter.html").read_text(encoding="utf-8")


def scatter_document(source):
    spec = orjson.loads(source)
    if not isinstance(spec, dict) or not isinstance(spec.get("points"), list):
        raise ValueError("需要包含 points 数组的 JSON 对象")
    if not 1 <= len(spec["points"]) <= 100_000:
        raise ValueError("散点数量需在 1 到 100000 之间")
    for row in spec["points"]:
        if not isinstance(row, list) or len(row) not in (2, 3):
            raise ValueError("每个点的格式为 [x, y] 或 [x, y, 名称]")
        if any(type(n) not in (int, float) or not math.isfinite(n) for n in row[:2]):
            raise ValueError("坐标必须为有限数值")
        if len(row) == 3 and not isinstance(row[2], str):
            raise ValueError("点名称必须为文本")
    data = {"points": spec["points"]}
    for key, default in (("title", "散点图"), ("x", "X"), ("y", "Y")):
        value = spec.get(key, default)
        if not isinstance(value, str):
            raise ValueError("标题和坐标轴名称必须为文本")
        data[key] = value
    payload = orjson.dumps(data).decode().replace("<", "\\u003c")
    return _template().replace("__SCATTER_DATA__", payload)
