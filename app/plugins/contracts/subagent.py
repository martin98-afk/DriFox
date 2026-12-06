"""子代理预设、派发工具和团队建成员共用的模型档案。"""

from __future__ import annotations

import json
import re
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional

MODEL_TIERS = {"top": "顶级", "high": "高级", "medium": "中级", "basic": "基础"}

_DEFAULT_DESCRIPTIONS = {
    "top": "跨系统设计、高风险决策",
    "high": "复杂故障诊断、多模块改动",
    "medium": "常规实现、分析与验证",
    "basic": "摘要、提取、格式整理",
}
_PROFILE_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{0,47}$")


def default_model_profiles(legacy_models: Optional[Mapping[str, Any]] = None) -> List[Dict[str, str]]:
    """返回内置档案，并吸收旧的 ``model_<tier>`` 配置。"""
    legacy_models = legacy_models or {}
    return [
        {
            "id": tier,
            "label": label,
            "description": _DEFAULT_DESCRIPTIONS[tier],
            "model": str(legacy_models.get(tier) or "").strip(),
        }
        for tier, label in MODEL_TIERS.items()
    ]


def normalize_model_profiles(raw: Any, legacy_models: Optional[Mapping[str, Any]] = None) -> List[Dict[str, str]]:
    """解析配置中的模型档案，兼容空值、JSON 字符串和旧四档字段。"""
    data = raw
    if isinstance(data, str):
        try:
            data = json.loads(data) if data.strip() else []
        except (TypeError, ValueError, json.JSONDecodeError):
            data = []
    if isinstance(data, dict):
        data = data.get("profiles", data.get("items", []))
    result: List[Dict[str, str]] = []
    seen = set()
    if isinstance(data, list):
        for item in data:
            if not isinstance(item, dict):
                continue
            profile_id = str(item.get("id") or "").strip().lower()
            if not _PROFILE_ID_RE.fullmatch(profile_id) or profile_id in seen:
                continue
            seen.add(profile_id)
            result.append(
                {
                    "id": profile_id,
                    "label": str(item.get("label") or profile_id),
                    "description": str(item.get("description") or ""),
                    "model": str(item.get("model") or "").strip(),
                }
            )
    if not result:
        return default_model_profiles(legacy_models)
    return result


def model_profile_ids(read: Optional[Callable[[str, Any], Any]] = None) -> List[str]:
    """读取当前档案 ID。能力不可用时返回内置档案。"""
    legacy = {}
    raw = None
    if read is not None:
        try:
            raw = read("model_profiles", "")
            legacy = {tier: read(f"model_{tier}", "") for tier in MODEL_TIERS}
        except Exception:
            raw = None
    return [p["id"] for p in normalize_model_profiles(raw, legacy)]


def model_profile_parameter() -> dict:
    return {
        "type": "string",
        "description": (
            "模型档案 ID。可用内置档案 top/high/medium/basic，也可使用用户在子代理设置中创建的自定义档案，"
            "例如 coding、frontend。留空按预设和统一模型回退。"
        ),
    }


def model_tier_parameter() -> dict:
    return {
        "type": "string",
        "enum": list(MODEL_TIERS),
        "description": (
            "按任务难度选模型档位：top 跨系统设计或高风险决策，high 复杂诊断和多模块改动，"
            "medium 常规实现与分析，basic 摘要、提取等机械任务。分级关闭时使用统一模型。"
        ),
    }
