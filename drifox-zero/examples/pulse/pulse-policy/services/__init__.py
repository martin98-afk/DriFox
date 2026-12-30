"""连续异常窗口合并为事件，缺测会打断事件。"""

inject = ["service.pulse-stats:aggregate"]


def _incidents(points, limits):
    incidents = []
    for point in points:
        reasons = []
        if point["p95"] > limits["p95"]:
            reasons.append("latency")
        if point["errors"] * 100 > point["count"] * limits["error_pct"]:
            reasons.append("errors")
        if not reasons:
            continue
        index = point["index"]
        if not incidents or incidents[-1]["end"] + 1 != index:
            incidents.append({"begin": index, "end": index, "peak": 0, "reasons": [], "errors": 0})
        current = incidents[-1]
        current["end"] = index
        current["peak"] = max(current["peak"], point["p95"])
        current["errors"] += point["errors"]
        current["reasons"] = sorted(set(current["reasons"]).union(reasons))
    return incidents


def apply(ctx):
    aggregate = ctx["pulse-stats:aggregate"]

    async def evaluate(events, limits):
        report = await aggregate(events)
        for series in report["series"]:
            series["incidents"] = _incidents(series["points"], limits)
        return report

    ctx.provide("evaluate", evaluate)
