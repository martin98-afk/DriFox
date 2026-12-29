"""市场安装与升级共享的权限差异检查。清单索引只用于预览，落位按真实清单复核。"""

import json
import tempfile
import time
from pathlib import Path

from drifox_zero.sdk import use

permissions = use("service.extension_host:permission_review")


def _external_label(spec):
    if not spec:
        return "无外部运行时"
    if "view" in spec:
        mode = "原生库在主进程执行，需另行授权" if spec["view"] == "appkit" else "宿主原生控件"
        return f"{spec['runtime']} · ui/{spec['entry']} · {mode}"
    return f"{spec['runtime']} · services/{spec['entry']}"


def summarize(manifest):
    review = permissions.review_manifest_permissions(manifest, raw_manifest=True)
    try:
        scope = permissions.footprint(manifest)
    except ValueError:
        # 无效的远端入口只能显示错误，不生成可复用的授权上限。
        review["invalid_stdio"] = True
        review["requires_confirmation"] = True
        review["summary"].append("外部运行时或入口无效，无法安装")
        return review
    if "stdio" in scope:
        review["stdio"] = scope["stdio"]
        review["requires_confirmation"] = True
        review["summary"].append(
            f"外部运行时 · {_external_label(scope['stdio'])}。进程可访问本机资源，仅授权可信代码。"
        )
    review["isolation"] = scope["isolation"]
    if scope["isolation"]:
        labels = {
            "service_process": "独立服务进程",
            "scoped": "受限计算（实验）",
            "wasi": "WASI 沙箱",
            "ui_process": "独立界面进程",
            "ui_worker": "界面后台进程",
        }
        review["summary"].append("运行方式 · " + "、".join(labels[key] for key in scope["isolation"]))
    review["tokens"] = scope["capabilities"]
    review["patterns"] = (
        [item for item in (manifest.get("capabilities") or []) if isinstance(item, str) and "*" in item]
        if isinstance(manifest.get("capabilities"), list)
        else []
    )
    return review


def additions(previous, current):
    """兼容模式没有跨插件服务权限。未知声明和通配模式也不能借升级自动扩张。"""
    known = {item["id"] for item in previous["required"]}
    added = [
        item["id"]
        for item in current["required"]
        if item["id"] not in known and (not previous["compatibility_mode"] or item["group"] == "service")
    ]
    if current["compatibility_mode"] and not previous["compatibility_mode"]:
        added.append("旧版兼容模式")
    for field in ("unknown", "patterns"):
        added.extend(sorted(set(current.get(field, ())) - set(previous.get(field, ()))))
    added.extend("取消 " + key for key in previous.get("isolation", ()) if key not in current.get("isolation", ()))
    if current.get("invalid_stdio"):
        added.append("外部运行时或入口无效")
    elif previous.get("stdio") != current.get("stdio"):
        before, after = _external_label(previous.get("stdio")), _external_label(current.get("stdio"))
        added.append(f"外部运行时变更 · {before} → {after}")
    # CLI 入口可能不加载 Qt 能力目录，额外比较未被本入口展开的声明。
    visible = {item["id"] for item in current["required"]}
    if not previous["compatibility_mode"]:
        added.extend(set(current.get("tokens", ())) - set(previous.get("tokens", ())) - visible)
    return sorted(set(added))


def verifier(name, approved):
    def verify(manifest):
        if not isinstance(manifest, dict) or str(manifest.get("name") or name).strip() != name:
            raise ValueError(f"{name} 的下载清单 plugin.json 缺失或名称不符")
        if approved.get("invalid_stdio"):
            raise PermissionError(f"{name} 的外部运行时或入口无效，请重新审查")
        extra = additions(approved, summarize(manifest))
        if extra:
            raise PermissionError(
                f"{name} 的下载清单超出已确认的能力范围，请在插件市场重新审查（{', '.join(extra[:5])}）"
            )

    return verify


def index_verifier(meta):
    manifest = meta.get("manifest") if isinstance(meta.get("manifest"), dict) else meta
    process = manifest.get("service_process")
    ui = manifest.get("ui_worker")
    # 索引可限制工具安装申请的能力，但它本身不能授权外部程序。
    if any(isinstance(item, dict) and "stdio" in item for item in (process, ui)):

        def require_review(_manifest):
            raise PermissionError("外部运行时需要在插件市场确认运行时和入口")

        return require_review
    if "capabilities" not in manifest:
        return None
    if manifest is meta and manifest["capabilities"] is None:
        manifest = {k: v for k, v in manifest.items() if k != "capabilities"}
    return verifier(meta["name"], summarize(manifest))


def record_path(target):
    return target.parent.parent / "plugin_grants" / (target.name + ".json")


def record_grants(target, manifest):
    """在旧目录备份释放前提交，只记录实际安装的最小权限范围。"""
    record = record_path(target)
    receipt = {
        "schema": 1,
        "name": target.name,
        "version": str(manifest.get("version", ""))[:100],
        "updated": int(time.time()),
        "scope": permissions.footprint(manifest),
    }
    record.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(receipt, ensure_ascii=False).encode()
    if len(data) > 512 * 1024:
        raise ValueError("权限记录过大")
    stream = tempfile.NamedTemporaryFile(dir=record.parent, delete=False)
    pending = Path(stream.name)
    try:
        with stream:
            stream.write(data)
        pending.replace(record)
    finally:
        pending.unlink(missing_ok=True)
