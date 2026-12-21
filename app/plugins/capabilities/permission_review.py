"""插件安装前的能力权限审查。

该模块只负责把 manifest 解析成适合 UI 展示的审查结果，不执行安装，也不读取
密钥。安装器和插件运行时仍分别使用自己的校验逻辑。
"""

from __future__ import annotations

from typing import Any

from app.plugins.capabilities import catalog


_LEVEL_LABELS = {
    "none": "无风险",
    "low": "低风险",
    "medium": "中风险",
    "high": "高风险",
}


def review_manifest_permissions(manifest: Any) -> dict[str, Any]:
    """返回安装确认页使用的权限摘要。

    没有 capabilities 的旧 manifest 不阻断安装，但会带兼容模式警告。未知能力
    保留在结果中，避免用户误以为清单已经被完整理解。
    """
    if not isinstance(manifest, dict):
        manifest = {}
    nested = manifest.get("manifest")
    if isinstance(nested, dict):
        manifest = nested

    raw = manifest.get("capabilities")
    if not isinstance(raw, list):
        return {
            "declared": False,
            "compatibility_mode": True,
            "required": [],
            "high_risk": [],
            "unknown": [],
            "summary": ["该插件未声明能力清单，安装后按兼容模式运行"],
            "requires_confirmation": True,
        }

    tokens = [str(item).strip() for item in raw if str(item).strip()]
    expanded = catalog.expand(tokens)
    required = []
    high_risk = []
    for cap_id in sorted(expanded):
        spec = catalog.get(cap_id)
        if spec is None:
            continue
        item = {
            "id": spec.id,
            "group": spec.group,
            "level": spec.level.value,
            "level_label": _LEVEL_LABELS.get(spec.level.value, spec.level.value),
            "summary": spec.summary,
        }
        required.append(item)
        if spec.level.value == "high":
            high_risk.append(item)

    unknown = sorted(set(catalog.unknown_declared(raw)))
    summary = []
    if high_risk:
        summary.append(f"包含 {len(high_risk)} 项高风险能力")
    if required:
        summary.append(f"申请 {len(required)} 项已登记能力")
    if unknown:
        summary.append(f"有 {len(unknown)} 项未知能力声明，运行时不会授予")
    if not summary:
        summary.append("未申请可用能力")
    return {
        "declared": True,
        "compatibility_mode": False,
        "required": required,
        "high_risk": high_risk,
        "unknown": unknown,
        "summary": summary,
        "requires_confirmation": bool(high_risk or required or unknown),
    }

