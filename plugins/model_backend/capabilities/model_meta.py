# -*- coding: utf-8 -*-
"""模型/服务商枚举能力的共享实现（供 ui 与 tool 双 surface 注册同一份 provider）。

背景：插件里渲染「选服务商 / 选模型」下拉此前没有合规通道，四个插件各自
json.load(~/.drifox/app.config) 的 LLM.SavedProviders 抄同一份样板（git-panel /
prompt-enhancer / chinese-chess / ip-switcher）。这里把它收成能力，让插件
不再自写路径判定与 JSON 结构假设。

为什么单独成文件：provider.list / model.enumerate 注册在 ui 与 tool 两个
surface，逻辑完全相同。放任一 *_core.py 里另一面就得跨面 import；复制两份
则会漂移。两个 provider 函数是纯函数（host 进、数据出），天然可共享。

服务商与模型来自会话选择或当前可用的配置快照。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from loguru import logger


def selection_for(host):
    from ..core.modelmeta.selection import ModelSelection

    from ..dependencies import clients_api
    Client = clients_api.Client

    if isinstance(host, Client):
        return host.selection()
    if isinstance(getattr(host, "_valid_configs", None), dict):
        return host
    return ModelSelection()


def _models_for(selection: Any, config_id: str) -> List[str]:
    """指定服务商的可选模型名（复用服务商配置的三重兜底实现）。"""
    get_list = getattr(selection, "_get_model_list_for_provider", None)
    if not callable(get_list):
        return []
    try:
        models = get_list(config_id)
    except Exception as e:  # noqa: BLE001 — 配置异常不应炸掉整个枚举
        logger.debug(f"[Capability] 取模型列表失败 cid={config_id}: {e}")
        return []
    return [str(m) for m in (models or []) if str(m).strip()]


def _display_name(config: Dict[str, Any], config_id: str) -> str:
    """实例显示名三级回落：display_name → provider_name → config_id。"""
    return str(config.get("display_name") or config.get("provider_name") or config_id or "")


def _models_dev_id(provider_name: str) -> str:
    """取 ProviderDef 声明的 models.dev provider id；查不到给空串。"""
    if not provider_name:
        return ""
    try:
        from ..registries.provider_registry import ProviderRegistry

        pdef = ProviderRegistry.get_instance().get(provider_name)
    except Exception:
        return ""
    return str(getattr(pdef, "models_dev_id", "") or "")


def provider_list(host: Any):
    """provider.list 的 provider：返回已配置服务商清单（不含密钥与 URL）。

    每项：id / provider_name / display_name / is_current / model_count /
    models_dev_id / capability_type（实例内存态能力类型，缺省回落 chat）。
    ⚠️ 刻意不带 API_KEY 与 API_URL：前者属于 model.config 的职责；后者看着
    无害，配合社工手法可把插件流量引到别处。
    """

    def list_providers() -> List[Dict[str, Any]]:
        selection = selection_for(host)
        valid = getattr(selection, "_valid_configs", None)
        if not isinstance(valid, dict) or not valid:
            return []
        current_id = str(getattr(selection, "_current_provider_name", "") or "")
        out: List[Dict[str, Any]] = []
        for config_id, config in valid.items():
            if not isinstance(config, dict):
                continue
            cid = str(config_id or "")
            pname = str(config.get("provider_name") or cid)
            out.append(
                {
                    "id": cid,
                    "provider_name": pname,
                    "display_name": _display_name(config, cid),
                    "is_current": cid == current_id,
                    "model_count": len(_models_for(selection, cid)),
                    "models_dev_id": _models_dev_id(pname),
                    "capability_type": str(config.get("capability_type", "chat") or "chat"),
                }
            )
        out.sort(key=lambda item: (item["display_name"] or "").lower())
        return out

    return list_providers


def model_enumerate(host: Any):
    """model.enumerate 的 provider：指定服务商的可选模型列表（含能力标记）。

    每项：name / is_current / supports_vision / supports_thinking /
    context_limit / note / capability_type（该实例的能力类型，缺省回落 chat）。

    provider 参数走服务商配置 `_resolve_service_provider` 的五级匹配（config_id →
    display_name 缓存 → display_name 遍历 → provider_name 精确 → 大小写不敏感）；
    未知服务商返回空列表，**不静默串到别的服务商**。缺省 provider = 当前服务商。
    """

    def enumerate_models(provider: str = "", *, names_only: bool = False) -> List[Dict[str, Any]]:
        selection = selection_for(host)
        valid = getattr(selection, "_valid_configs", None)
        if not isinstance(valid, dict) or not valid:
            return []

        resolver = getattr(selection, "_resolve_service_provider", None)
        if str(provider or "").strip():
            if not callable(resolver):
                return []
            config_id = resolver(str(provider).strip())
            if not config_id or config_id not in valid:
                return []  # 显式指名的服务商不存在 → 不静默串到别的服务商
        else:
            config_id = str(getattr(selection, "_current_provider_name", "") or "") or next(iter(valid), "")
        if not config_id or config_id not in valid:
            return []

        config = valid[config_id] or {}
        models = _models_for(selection, config_id)
        if not models:
            return []

        is_root = config_id == str(getattr(selection, "_current_provider_name", "") or "")
        current_model = (
            str(getattr(selection, "_current_model_name", "") or "") if is_root else str(config.get("模型名称") or "")
        )
        pname = str(config.get("provider_name") or config_id)

        out: List[Dict[str, Any]] = []
        for name in models:
            out.append(
                {
                    "name": name,
                    "is_current": bool(current_model) and name == current_model,
                    "capability_type": str(config.get("capability_type", "chat") or "chat"),
                    **({} if names_only else _model_caps(name, pname)),
                }
            )
        return out

    return enumerate_models



def directory(host: Any):
    """One safe model-directory snapshot; only configured IDs and public metadata."""
    def read(provider: str = "", *, catalog: bool = False, names_only: bool = False):
        selection = selection_for(host)
        providers = provider_list(selection)()
        enumerate_models = model_enumerate(selection)
        models = enumerate_models(provider, names_only=names_only)
        result = {"providers": providers, "models": models}
        if catalog:
            result["catalog"] = {
                row["id"]: enumerate_models(row["id"], names_only=names_only)
                for row in providers
            }
        return result

    return read


def _model_caps(model: str, provider_name: str) -> Dict[str, Any]:
    """单模型的展示用能力字段（视觉/思考/上下文/说明）。

    走 resolve_capabilities_for_model：它把用户「声明_*」六键（ModelOverrides）
    灌进 resolve 链 L0，第三方网关的显式声明优先于 models.dev 推断值——网关额度
    与官方 API 各自成立，不该被反向覆盖。裸 resolve_model_capabilities 不读
    ModelOverrides，声明层恒空（注释与实现曾经不符）。
    """
    try:
        from ..core.modelmeta.model_capabilities import resolve_capabilities_for_model

        caps = resolve_capabilities_for_model(model, provider_name) or {}
    except Exception as e:  # noqa: BLE001 — 能力查询失败不该中断枚举
        logger.debug(f"[Capability] 取模型能力失败 {provider_name}/{model}: {e}")
        caps = {}
    return {
        "supports_vision": bool(caps.get("supports_vision")),
        "supports_thinking": bool(caps.get("supports_thinking")),
        "context_limit": _as_int_or_none(caps.get("context_limit")),
        "note": str(caps.get("note") or ""),
    }


def _as_int_or_none(value: Any) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
