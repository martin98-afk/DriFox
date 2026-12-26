# -*- coding: utf-8 -*-
"""
服务商插件 — StepFun Plan

数据全部由本插件声明（万物为插件）：icon / API URL / 默认参数 / 模型列表 /
models.dev 映射 / family 能力。
预置端点来自 codefox 命名端点预设（vendorKey=stepfun-step-plan）。
"""

from app.plugins.registries.provider_registry import ProviderDef

_USAGE = None


def _usage():
    """按路径显式 compile 加载同目录共用用量/余额解析模块（规避 .pyc mtime 缓存）。"""
    global _USAGE
    if _USAGE is None:
        import importlib.util
        from pathlib import Path

        path = Path(__file__).with_name("_usage_fetchers.py")
        spec = importlib.util.spec_from_file_location("_drifox_usage_fetchers", path)
        mod = importlib.util.module_from_spec(spec)
        exec(compile(path.read_text(encoding="utf-8"), str(path), "exec"), mod.__dict__)
        _USAGE = mod
    return _USAGE



def _fetch_models(config):
    """模型列表获取钩子：GET {base}/models（Bearer，非 x-api-key）。

    StepFun Step Plan 部署的模型列表按 Bearer 鉴权（对话走 Anthropic Messages）；
    内置 fetch 对 anthropic 认证方式不发 Authorization 头，故走本钩子。
    """
    import requests

    api_url = str((config or {}).get("API_URL", "") or "").strip().rstrip("/")
    api_key = str((config or {}).get("API_KEY", "") or "").strip()
    if not api_url or not api_key:
        return []
    headers = {"Authorization": f"Bearer {api_key}", "Accept": "application/json"}
    try:
        resp = requests.get(f"{api_url}/models", headers=headers, timeout=10)
        if resp.status_code != 200:
            return []
        data = resp.json()
    except Exception:
        return []
    if isinstance(data, list):
        rows = data
    elif isinstance(data, dict):
        rows = data.get("data") or data.get("models") or []
    else:
        rows = []
    out = []
    for row in rows:
        if isinstance(row, str) and row:
            out.append(row)
        elif isinstance(row, dict) and (row.get("id") or row.get("name")):
            out.append(str(row.get("id") or row.get("name")))
    return out


def register(registry):
    """注册 StepFun Plan 服务商定义"""
    registry.register(
        ProviderDef(
            name="StepFun Plan",
            icon="stepfun",
            api_url="https://api.stepfun.com/step_plan/v1",
            auth_type="anthropic",
            default_model="step-5",
            default_params={
                "温度": 0.7,
                "最大Token": 200000,
            },
            register_url="https://platform.stepfun.com/interface-key",
            models=[
                "step-5",
                "step-router-v1",
                "step-3.7-flash",
                "step-3.5-flash-2603",
                "step-3.5-flash",
            ],
            models_dev_id="stepfun-step-plan",
            family="stepfun",
            capabilities={"models_hook": _fetch_models, "list_group": "Coding Plan"},
            coding_plan_fetcher=lambda config: _usage().fetch_stepfun_usage(config),
        )
    )
