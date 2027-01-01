"""按用户指定范围修改模型选择。每个插件在自己的配置锁内比较并保存。"""

import json
import re

from ..dependencies import config_schemas, event_bus
from ..widgets.cards.settings.plugin_config_form import refresh_config_field
from . import assistant_models as models


def _profile_document(raw):
    # 保留外层结构、顺序及未知字段。禁止用 SDK 兜底生成的四档覆盖损坏原文。
    try:
        doc = json.loads(raw) if raw else []
    except ValueError, TypeError:
        raise ValueError("子代理档案格式异常，请在设置页核对") from None
    rows = doc.get("profiles", doc.get("items")) if isinstance(doc, dict) else doc
    if not isinstance(rows, list):
        raise ValueError("无法核实子代理档案结构")
    indexed = {}
    for item in rows:
        pid = str(item.get("id") or "").strip().lower() if isinstance(item, dict) else ""
        if not re.fullmatch(r"[a-z][a-z0-9_-]{0,47}", pid) or pid in indexed:
            raise ValueError("子代理档案 ID 无效或重复")
        indexed[pid] = item
    return doc, rows, indexed


def add_profile(cfg, plugin, profile, label, description, expected, value):
    from drifox_zero.sdk import MODEL_TIERS, normalize_model_profiles

    if (
        plugin != "system-subagent"
        or not isinstance(profile, str)
        or not re.fullmatch(r"[a-z][a-z0-9_-]{0,47}", profile)
    ):
        raise ValueError("子代理档案 ID 须以小写字母开头，可含小写字母、数字、下划线和短横线，最长 48 字符")
    for text, limit in ((label, 80), (description, 240)):
        if not isinstance(text, str) or not text.isprintable() or text != text.strip() or len(text) > limit:
            raise ValueError("档案名称和用途须为简短单行文本")
    if not isinstance(value, str) or (value and value not in models.candidates(cfg)):
        raise ValueError("请使用 model_options 中的候选原值，或留空跟随统一模型")
    snapshot = models.Snapshot()
    schema = config_schemas.get(plugin)
    report = models.inventory(cfg, plugin, "", None, "models", snapshot=snapshot)
    old = snapshot.values.get(plugin, {})
    if not schema or "model_profiles" not in old or expected != report["revision"]:
        raise ValueError("请重新读取 scope=models, plugin=system-subagent 的 revision 后新增档案")
    doc, rows, indexed = _profile_document(old["model_profiles"])
    if not rows:
        legacy = {tier: old.get("model_" + tier) for tier in MODEL_TIERS}
        rows.extend(normalize_model_profiles("", legacy))
    if profile in indexed or any(item["id"] == profile for item in rows):
        raise ValueError("档案 ID 已存在，请选择不同 ID 或修改原档案")
    rows.append(dict(id=profile, label=label or profile, description=description, model=value))
    raw = json.dumps(doc, ensure_ascii=False)
    if config_schemas.get(plugin) is not schema or not snapshot.store.set_values(
        plugin, {"model_profiles": raw}, expected=old
    ):
        raise RuntimeError("未能保存子代理档案，请重新查询")
    if snapshot.store.get(plugin, "model_profiles") != raw:
        raise RuntimeError("档案回读不一致，请重新查询")
    event_bus().publish(
        "plugin.config.changed", plugin_name=plugin, key="model_profiles", keys=("model_profiles",), source="assistant"
    )
    after = models.inventory(cfg, plugin, "", None, "models")
    row = next((r for r in after["items"] if r.get("profile") == profile), None)
    if not row or row.get("value") != value:
        raise RuntimeError("未能核实新增档案，请重新查询")
    return dict(
        added=row,
        revision=after["revision"],
        verified=1,
        effect="可用 model_profile 指定新档案"
        if row["tiered_models"]
        else "档案已保存，分级仍关闭。用户要求启用时另改 key=tiered_models，expected=false，value=true，使用布尔值",
    )


def _profiles(schema, old, updates, changes):
    from drifox_zero.sdk import MODEL_TIERS

    doc, rows, indexed = _profile_document(old["model_profiles"])
    if rows:
        if not updates.keys() <= indexed.keys():
            raise ValueError("子代理档案已变更，请重新查询")
        for pid, value in updates.items():
            indexed[pid]["model"] = value
        changes["model_profiles"] = json.dumps(doc, ensure_ascii=False)
    for pid, value in updates.items():
        key = "model_" + pid
        field = schema.get_field(key)
        if pid in MODEL_TIERS and field and models.readable(field):
            changes[key] = value
        elif "model_profiles" not in changes:
            raise ValueError("没有可保存的模型档案，请核对插件设置")


def _plans(snapshot, targets, value):
    pending = {}
    for row in targets:
        if row.get("value") == value:
            continue
        if not value and row["required"]:
            raise ValueError("必填模型不能留空")
        changes, profiles = pending.setdefault(row["plugin"], ({}, {}))
        if "profile" in row:
            profiles[row["profile"]] = value
        else:
            changes[row["key"]] = value
    for name, (changes, profiles) in pending.items():
        schema = config_schemas.get(name)
        old = snapshot.values[name]
        if profiles:
            _profiles(schema, old, profiles, changes)
        for key in changes:
            field = schema.get_field(key)
            if not field or field.hidden or field.env or key not in old:
                raise ValueError("配置字段已变化，请重新查询")
            if not value and field.default:
                raise ValueError("该选择器有非空默认值，不能清空")
        # 防止用户在查询后添加/修改自定义档案或更新旧版分级值。
        expected = {key: v for key, v in old.items() if key in changes or key == "model_profiles"}
        yield name, schema, changes, expected


def update_models(cfg, plugin, key, profile, expected, value):
    if not isinstance(value, str) or not isinstance(profile, str) or not isinstance(expected, str):
        raise ValueError("模型选择和原值必须为字符串")
    batch = key == "plugin_models"
    if batch and (profile or not value):
        raise ValueError("统一插件模型需要明确候选值，不能指定单个档案")
    if not batch and (not plugin or (key == "model_profiles") != bool(profile)):
        raise ValueError("单项修改需要 plugin；模型档案还需指定 profile")
    if value and value not in models.candidates(cfg):
        raise ValueError("该供应商与模型组合不可用。用 drifox_settings(scope=model_options,query=名称) 查准确 value")
    snapshot = models.Snapshot()
    report = models.inventory(cfg, plugin, "", None, "models", snapshot=snapshot)
    targets = [row for row in report["items"] if batch or (row["key"] == key and row.get("profile", "") == profile)]
    if not targets or (not batch and len(targets) != 1):
        raise ValueError("未找到公开的模型选择器，请重新查询")
    if any(not row["writable"] for row in targets):
        raise ValueError("存在无法展示原值的模型项，请先在设置页核对")
    if expected != report["revision"] and (batch or expected != targets[0].get("value")):
        raise ValueError("设置已变化或范围不符，请重新查询当前模型设置，不要覆盖用户的新选择")
    plans = list(_plans(snapshot, targets, value))
    saved = []
    for name, schema, changes, previous in plans:
        try:
            if config_schemas.get(name) is not schema or not snapshot.store.set_values(
                name, changes, expected=previous
            ):
                raise RuntimeError("未能保存配置")
            saved.append(name)
            for changed, actual in changes.items():
                if snapshot.store.get(name, changed) != (actual or schema.get_field(changed).default):
                    raise RuntimeError("设置回读不一致")
                refresh_config_field(name, schema.get_field(changed), actual)
            event_bus().publish(
                "plugin.config.changed",
                plugin_name=name,
                key=next(iter(changes)),
                keys=tuple(changes),
                source="assistant",
            )
        except Exception as exc:
            done = "、".join(saved) or "无"
            raise RuntimeError(f"{name} 保存或核对未完成，已写入的插件为 {done}。请重新查询，勿重复整批执行") from exc
    selected = {(r["plugin"], r["key"], r.get("profile")) for r in targets}
    after = models.inventory(cfg, plugin, "", None, "models")
    verified = [
        r for r in after["items"] if (r["plugin"], r["key"], r.get("profile")) in selected and r.get("value") == value
    ]
    if len(verified) != len(targets) or (batch and after["total"] != len(targets)):
        raise RuntimeError("写入后模型清单有变化，请重新读取模型配置")
    return dict(
        scope="models",
        value=value,
        verified=len(verified),
        changed=sum(r.get("value") != value for r in targets),
        plugins=saved,
        revision=after["revision"],
        effect="已核对存储选择，开关、主会话和供应商配置保持原样",
    )
