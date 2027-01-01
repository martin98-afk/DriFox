"""从已注册表单读取模型选择，不枚举文件或返回供应商连接参数。"""

import hashlib
import json
import re

from ..dependencies import config_schemas, model_selection, plugin_config_store
from ..widgets.cards.settings.model_picker import FOLLOW_LABEL

_TOPIC = re.compile(r"供应商|服务商|模型|\b(?:providers?|models?|llm)\b", re.I)
_PRIVATE_VALUE = re.compile(r"://|[?&=]|#(?![0-9]+:)|(?:^|[:\s])(?:sk-|bearer\s)|api[_-]?key|password|token\s*:", re.I)


def model_query(query):
    return bool(_TOPIC.search(query))


def _public(value):
    if not isinstance(value, str) or not value.isprintable() or len(value) > 160 or _PRIVATE_VALUE.search(value):
        return ""
    return value.strip()


def _selection(key, title, raw, fallback, required=False):
    row = dict(key=key, title=title[:80], type="model", writable=True, required=required)
    if not raw:
        row.update(value="", status="待配置" if required else fallback[:80])
    elif value := _public(raw):
        provider, sep, model = value.partition(":")
        row.update(value=value, status="已指定", provider=provider if sep else "", model=model if sep else value)
    else:
        row.update(status="已设置，值未展示", writable=False)
    return row


def readable(field):
    return (
        field.type == "model"
        and not field.hidden
        and not field.env
        and not re.search(
            r"secret|password|passwd|key|token|credential|cookie|authorization|密码|密钥|令牌|凭证",
            field.key + " " + field.label,
            re.I,
        )
    )


def selections(schema, store):
    name = schema.plugin_name
    fields = {f.key: f for f in schema.form_fields if readable(f)}
    # 子代理使用动态档案覆盖旧四档。只读取 SDK 规范化后的名称与模型，不返回原始 JSON。
    profiles = schema.get_field("model_profiles") if name == "system-subagent" else None
    if profiles and not profiles.hidden and not profiles.env and profiles.type == "textarea":
        from drifox_zero.sdk import MODEL_TIERS, normalize_model_profiles

        legacy = {}
        for tier in MODEL_TIERS:
            if field := fields.pop("model_" + tier, None):
                legacy[tier] = store.get(name, field.key)
        tiered = store.get(name, "tiered_models") is True
        for profile in normalize_model_profiles(store.get(name, profiles.key), legacy):
            row = _selection(profiles.key, profile["label"], profile["model"], "跟随统一模型")
            yield dict(row, profile=profile["id"], tiered_models=tiered)
    for f in fields.values():
        yield _selection(f.key, f.label, store.get(name, f.key), f.placeholder or FOLLOW_LABEL, f.required)


def _condition(schema, store):
    # 已随包的联动开关。只投影已知的布尔或枚举值，避免把插件整份配置当作模型信息。
    trigger = {
        "system-question": ("question_timeout_action", "ai"),
        "system-follow-up": ("follow_up_enabled", True),
        "system-title-generator": ("title_enabled", True),
        "system-context": ("codex_model_summary", True),
    }.get(schema.plugin_name)
    if not trigger:
        return None
    key, expected = trigger
    field = schema.get_field(key)
    if not field or field.hidden or field.env or field.type not in ("bool", "select"):
        return None
    value = store.get(schema.plugin_name, key)
    return dict(setting=field.label[:80], when=dict(field.options).get(expected, expected), active=value == expected)


def _fold(text):
    return "".join(c for c in text.casefold() if c.isalnum() and c != "的")


def candidates(cfg):
    """复用桌面选择器的重名消歧与禁用过滤，只向工具返回公开名称。"""
    configs = model_selection.provider_configs(cfg.llm_saved_providers.value or {})
    for cid, config in configs.items():
        name = config.get("display_name", "")
        if not name or ":" in name or config.get("capability_type", "chat") != "chat":
            continue
        if model_selection.provider_id(configs, name) != cid:
            continue
        for model in model_selection.provider_models(config, cid):
            value = f"{name}:{model}"
            if model and _public(value) == value:
                yield value


def options(cfg, query, page):
    terms = [_fold(t) for t in re.split(r"[\s的:/]+", query) if _fold(t)]
    values = list(dict.fromkeys(v for v in candidates(cfg) if all(t in _fold(v) for t in terms)))
    values.sort(key=lambda v: (_fold(v) != _fold(query), len(v), v))
    start = (page - 1) * 32
    return dict(
        scope="model_options",
        page=page,
        total=len(values),
        has_more=start + 32 < len(values),
        items=[
            dict(value=v, provider=v.partition(":")[0], model=v.partition(":")[2]) for v in values[start : start + 32]
        ],
        note="只列已配置且启用的聊天候选。修改时原样传 value，重名供应商保留编号。",
    )


class Snapshot:
    """一次查询内每个设置只取一次，版本包括待写入的原值，避免覆盖并发操作。"""

    def __init__(self):
        self.store = plugin_config_store.PluginConfigStore()
        self.values = {}

    def get(self, plugin, key):
        data = self.values.setdefault(plugin, {})
        if key not in data:
            data[key] = self.store.get(plugin, key)
        return data[key]

    def revision(self):
        raw = json.dumps(self.values, sort_keys=True, ensure_ascii=False).encode()
        return hashlib.sha256(raw).hexdigest()[:16]


def _provider_summary(cfg):
    providers = cfg.llm_saved_providers.value
    providers = providers if isinstance(providers, dict) else {}
    default = providers.get(cfg.llm_selected_model.value)
    default = default if isinstance(default, dict) else {}
    return {
        "location": "系统设置 → 供应商，添加或管理模型并设为默认。当前会话在输入框下方选择模型。",
        "setup": "供应商配置负责 API 地址与认证、模型列表和默认选择。插件选择器复用该列表，无需逐个配置凭据。",
        "saved_providers": len(providers),
        "default_provider": _public(default.get("name") or default.get("provider_name")),
        "default_model": _public(default.get("模型名称")),
    }


def inventory(cfg, plugin, query, page, scope, *, snapshot=None):
    if scope == "app" and not plugin:
        return dict(
            scope="app",
            app=_provider_summary(cfg),
            items=[],
            total=0,
            has_more=False,
            note="软件的供应商和默认模型见 app。插件模型统一用 scope=models 查询。",
        )
    schemas = config_schemas.list_schemas()
    if plugin:
        schemas = [s for s in schemas if s.plugin_name == plugin]
        if not schemas:
            raise ValueError("未找到该插件的注册表单，请核对插件 ID")
    store = snapshot or Snapshot()
    rows = []
    conditions = {}
    for schema in sorted(schemas, key=lambda s: s.plugin_name):
        for row in selections(schema, store):
            rows.append(dict(plugin=schema.plugin_name, section=schema.title[:80], **row))
        if condition := _condition(schema, store):
            conditions[schema.plugin_name] = condition
    # 自然语言中的通用词不应掩盖其他插件。命中特定插件或用途时优先列在前面。
    terms = [s for s in _TOPIC.split(query) if len(s.strip()) >= 2]
    if terms:
        rows.sort(
            key=lambda r: (
                not any(
                    t.strip() in " ".join((r["plugin"], r["section"], r["title"], r["key"])).casefold() for t in terms
                )
            )
        )
    # 只有对外查询分页。写前校验和写后核对使用同一范围的完整清单。
    size = 32 if page is not None else len(rows)
    start = ((page or 1) - 1) * size
    result = dict(
        scope="models",
        items=rows[start : start + size],
        conditions=conditions,
        total=len(rows),
        page=page,
        plugins=len({r["plugin"] for r in rows}),
        has_more=start + size < len(rows),
        note="范围为已注册的公开模型选择器及子代理档案，含可选覆盖项。仅 required=true 且未设置表示必填待配置。"
        "分级关闭时档案不生效。已指定不代表连接可用。自绘界面未声明的字段不在此表内。",
    )
    result["coverage"] = {
        "registered_forms": len(schemas),
        "model_plugins": sorted({r["plugin"] for r in rows}),
        "model_fields": len(rows),
        "required_missing": sum(r["status"] == "待配置" for r in rows),
        "complete": start == 0 and not result["has_more"],
        "source": "运行中的公开设置注册表，含匹配的模型选择器及已知生效条件。与磁盘上的安装包或项目文件无关。",
    }
    if not plugin and scope != "plugins":
        result["app"] = _provider_summary(cfg)
    result["revision"] = store.revision()
    if plugin == "system-subagent" and "model_profiles" in store.values.get(plugin, {}):
        result["add_profile"] = (
            "新增等级用 manage_settings(plugin=system-subagent,key=add_model_profile,profile=新ID,label=名称,description=用途,expected=本次revision,value=候选原值或空串)。分级开关 tiered_models 独立控制。"
        )
    result["change"] = (
        "多页时先按 next 查全，确认各页 revision 一致。查目标用 drifox_settings(scope=model_options,query=供应商和模型名)。"
        "明确要求全部统一时用 manage_settings(key=plugin_models,expected=本次 revision,value=候选原值)，"
        "传 plugin 仅统一该插件，版本必须来自相同范围。含备用与停用档案，不改变开关、默认供应商或当前会话。"
    )
    return result
