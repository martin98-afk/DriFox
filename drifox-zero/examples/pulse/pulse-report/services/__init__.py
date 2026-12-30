"""回放入口。只取本次绑定的服务，不持有跨代全局句柄。"""

inject = ["service.pulse-ingest:normalize", "service.pulse-policy:evaluate"]


def apply(ctx):
    normalize = ctx["pulse-ingest:normalize"]
    evaluate = ctx["pulse-policy:evaluate"]

    async def analyze(rows, limits=None):
        if not isinstance(rows, list) or not 1 <= len(rows) <= 10000:
            raise ValueError("每批需要 1 到 10000 条请求")
        thresholds = {"p95": 800, "error_pct": 5}
        if limits is not None:
            if not isinstance(limits, dict) or limits.keys() - thresholds.keys():
                raise ValueError("未知阈值")
            thresholds.update(limits)
        for key, maximum in (("p95", 3600000), ("error_pct", 100)):
            if type(thresholds[key]) is not int or not 0 <= thresholds[key] <= maximum:
                raise ValueError("阈值超出范围")
        batch = await normalize(rows)
        if not batch["events"]:
            raise ValueError("没有有效请求")
        result = await evaluate(batch["events"], thresholds)
        return {**result, "limits": thresholds, "quality": batch["quality"]}

    ctx.provide("analyze", analyze)
