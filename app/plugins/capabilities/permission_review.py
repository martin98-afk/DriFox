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


def review_manifest_permissions(manifest: Any, *, raw_manifest: bool = False) -> dict[str, Any]:
    """返回安装确认页使用的权限摘要。

    没有 capabilities 的旧 manifest 不阻断安装，但会带兼容模式警告。未知能力
    保留在结果中，避免用户误以为清单已经被完整理解。
    """
    if not isinstance(manifest, dict):
        manifest = {}
    nested = manifest.get("manifest")
    if not raw_manifest and isinstance(nested, dict):
        manifest = nested

    raw = manifest.get("capabilities")
    if not isinstance(raw, list):
        # 与清单校验和运行时保持一致。只有旧版且完全省略该字段才进入兼容模式。
        version = manifest.get("api_version")
        invalid = "capabilities" in manifest
        strict = isinstance(version, int) and version >= 2
        if invalid:
            message = "能力清单格式有误，宿主按空清单处理，仅保留基础能力"
        elif strict:
            message = "未声明能力清单，宿主按空清单处理，仅保留基础能力"
        else:
            message = "该插件未声明能力清单，兼容模式允许访问当前入口的全部宿主能力，跨插件服务仍需显式声明"
        return {
            "declared": False,
            "compatibility_mode": not invalid and not strict,
            "required": [],
            "high_risk": [],
            "unknown": [],
            "summary": [message],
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
