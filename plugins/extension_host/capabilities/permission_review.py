"""插件安装前的能力权限审查。

解析审查结果，复核安装器和运行时共用的本地授权记录。不执行插件代码。
"""

from __future__ import annotations

from typing import Any

from drifox_zero.capabilities import catalog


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


def footprint(manifest: dict) -> dict:
    """只存储授权相关字段。使用声明本身，避免 CLI 和桌面加载了不同的能力目录。"""
    raw = manifest.get("capabilities")
    version = manifest.get("api_version")
    scope = sorted({str(item).strip() for item in raw if str(item).strip()}) if isinstance(raw, list) else []
    isolation = [key for key in ("service_process", "ui_process", "ui_worker") if key in manifest]
    spec = manifest.get("service_process")
    if isinstance(spec, dict) and spec.get("sandbox") in ("scoped", "wasi"):
        isolation.append(spec["sandbox"])
    result = {
        "compatibility": "capabilities" not in manifest and not (isinstance(version, int) and version >= 2),
        "capabilities": scope,
        "isolation": isolation,
    }
    from drifox_zero.loaders.stdio_ui import ViewSpec, uses_stdio_ui

    if uses_stdio_ui(manifest):
        ui = ViewSpec.parse(manifest)
        result["stdio"] = {"runtime": ui.stdio.runtime, "entry": ui.stdio.entry, "view": ui.view}
    elif isinstance(spec, dict) and "stdio" in spec:
        from drifox_zero.loaders._stdio_service import StdioSpec

        if "sandbox" in spec:
            raise ValueError("外部运行时不能声明 Python 沙箱")
        # 与启动时共用声明校验。收据只绑定标识与文件名，不读取本机解释器配置。
        stdio = StdioSpec.parse(spec["stdio"])
        result["stdio"] = {"runtime": stdio.runtime, "entry": stdio.entry}
    return result


def _grant_diff(path, name, manifest):
    """仅市场受管包有收据。无收据的旧插件和开发链接沿用原有授权路径。"""
    import json
    from pathlib import Path

    path = Path(path)
    if path.parent.name not in ("plugins", "plugins-disabled") or path.is_symlink():
        return "", []
    record = path.parent.parent / "plugin_grants" / (path.name + ".json")
    try:
        with record.open("rb") as stream:
            approval = json.loads(stream.read(512 * 1024))
        if approval["name"] != name or approval["schema"] != 1:
            return "插件身份已变化，需要重新确认权限", []
        allowed = approval["scope"]
        if not isinstance(allowed, dict):
            return "无法读取插件权限记录，请重新确认", []
        actual = footprint(manifest)
        # 旧收据没有 stdio。新增、撤掉或更换运行时及入口均须重新审查。
        if ("stdio" in allowed) != ("stdio" in actual) or allowed.get("stdio") != actual.get("stdio"):
            return "插件外部运行时或入口发生变化，请重新确认", []
        if set(allowed["isolation"]) - set(actual["isolation"]):
            return "插件进程隔离范围发生变化，请重新确认", []
        additions = set(actual["capabilities"]) - set(allowed["capabilities"])
        if additions:
            additions.difference_update(catalog.expand(allowed["capabilities"]))
        if allowed["compatibility"]:
            additions = {cap for cap in additions if cap.startswith("service.")}
        elif actual["compatibility"]:
            return "插件请求恢复兼容权限，请重新确认", []
        if additions:
            return "", sorted(additions)
    except FileNotFoundError:
        return "", []
    except OSError, ValueError, TypeError, KeyError, RecursionError:
        return "无法读取插件权限记录，请重新确认", []
    return "", []


def grant_changes(path, name, manifest):
    """市场预览与落位复用同一授权上限，完整返回待确认项。"""
    issue, additions = _grant_diff(path, name, manifest)
    return [issue] if issue else additions


def grant_issue(path, name, manifest):
    issue, additions = _grant_diff(path, name, manifest)
    if additions:
        return "插件新增未确认的权限 " + "、".join(additions[:5])
    return issue
