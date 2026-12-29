"""按供应商实际提供的型号精简目录。未知 ID、私有部署与当前选择保留原样。"""

import re
from collections import defaultdict
from functools import lru_cache

# 只解析已知的公开命名空间，避免将 my-team/gpt-4 等部署名当作公共型号。
_PUBLIC = frozenset(
    """openai anthropic google deepseek deepseek-ai qwen alibaba z-ai zai-org zhipu thudm
    minimax minimaxai moonshotai kimi x-ai xai meta meta-llama xiaomi stepfun stepfun-ai
    meituan meituan-longcat tencent mistral mistralai inclusionai subquadratic bytedance-seed
    baidu thinkingmachines nvidia""".split()
)
# 规格后缀、参数量、上下文与日期均不能当作次版本。Claude 两种命名顺序都在用。
_VERSION = re.compile(
    r"(?P<family>claude-(?:opus|sonnet|haiku|fable)|gpt-image|gpt|gemini|gemma|qwen|"
    r"(?:meta-)?llama|deepseek-v|deepseek-r|glm|minimax-m|kimi-k|mimo-v|grok|step|"
    r"muse-(?:spark|ember|wonder|glimmer)|subq-savant|longcat|ling|ernie|hy|inkling|"
    r"doubao-seed|seed|mistral(?:-large|-small|-medium)?|nemotron|speech|k)"
    r"-?(?P<major>\d{1,2})(?:[.p-](?P<minor>\d{1,2})(?=-|$))?(?P<variant>[ov]?)(?=-|$)"
)
_CLAUDE = re.compile(r"claude-(\d)(?:[.-](\d))?-(opus|sonnet|haiku|fable)(?=-|$)")
_DATE = re.compile(r"-(20\d{2}-\d{2}-\d{2}|20\d{6}|\d{6}|\d{4})(?=-|$)")


@lru_cache(maxsize=8192)
def _identity(model: str):
    """返回系列、版本、同规格快照分组及优先级。只用规范化值比较，发送时保留原始 ID。"""
    label = model.strip().lower()
    prefix, _, name = label.rpartition("/")
    if prefix and prefix not in _PUBLIC and prefix not in {"accounts/fireworks/models", "accounts/fireworks/routers"}:
        return None
    if any(tag in name for tag in ("-private", "-custom", "-ft-", "-finetune", "-local")):
        return None
    name, _, route = name.partition(":")
    name = _CLAUDE.sub(lambda m: f"claude-{m[3]}-{m[1]}.{m[2] or '0'}", name)
    name = name.removeprefix("zai-")
    match = _VERSION.match(name)
    if not match:
        return None
    family = match["family"].removeprefix("meta-")
    if family == "k":
        family = "kimi-k"
    major, minor = int(match["major"]), int(match["minor"] or 0)
    if family == "grok" and (major, minor) == (4, 20):
        minor = 2  # 4.20 发布在 4.3 之前
    version = major, minor
    suffix = name[match.end():]
    date = _DATE.search(suffix)
    stamp = ""
    if date:
        stamp = date[1].replace("-", "")
        suffix = suffix[:date.start()] + suffix[date.end():]
    preview = re.search(r"-(?:preview|beta|exp)(?=-|$)", suffix)
    if preview:
        suffix = suffix[:preview.start()] + suffix[preview.end():]
    # 不同网关路由、价格档位、尺寸分开去重。正式版优先于预览版，无别名才取最新日期。
    group = prefix, family, version, match["variant"], suffix, route
    return family, version, group, (not preview, not stamp, stamp)


def recent_models(models, current="", disabled=()):
    """同一供应商内每个系列保留最近两个可用版本，保持顺序和当前模型。"""
    names = list(models)
    if len(names) < 2:
        return names
    versions = defaultdict(set)
    best = {}
    identities = [_identity(m) if isinstance(m, str) else None for m in names]
    for identity in identities:
        if identity:
            family, version, group, rank = identity
            versions[family].add(version)
            best[group] = max(rank, best.get(group, ()))
    cutoffs = {family: sorted(values)[-2] for family, values in versions.items() if len(values) > 2}
    selected = str(current or "").strip().casefold()
    off = {m for m in disabled if isinstance(m, str)} if isinstance(disabled, (list, tuple, set)) else set()
    keep = []
    for model, identity in zip(names, identities):
        if not identity or model.strip().casefold() == selected:
            keep.append(True)
            continue
        family, version, group, rank = identity
        keep.append(version >= cutoffs.get(family, version) and rank == best[group])
    # 若较新型号全部被用户关闭，不能因此清空原有可选列表或重新启用关闭项。
    if off and not any(ok and isinstance(m, str) and m not in off for m, ok in zip(names, keep)):
        return names
    return [model for model, ok in zip(names, keep) if ok]


def clean_provider_lists(records):
    """加载、同步或保存时仅替换有变化的列表。保留密钥、已选模型及其他配置字段。"""
    if not isinstance(records, dict):
        return records
    result = records
    for uid, row in records.items():
        if not isinstance(row, dict):
            continue
        models = row.get("模型列表")
        if not isinstance(models, list) or not all(isinstance(m, str) for m in models):
            continue
        disabled = row.get("模型关闭列表")
        kept = recent_models(models, row.get("模型名称"), disabled)
        if kept == models:
            continue
        if result is records:
            result = dict(records)
        updated = {**row, "模型列表": kept}
        if isinstance(disabled, list):
            removed = set(models).difference(kept)
            updated["模型关闭列表"] = [m for m in disabled if not isinstance(m, str) or m not in removed]
        result[uid] = updated
    return result
