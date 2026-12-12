"""OAuth 后端注册与授权流程。"""

from typing import Dict, Type

from app.core.auth.base import OAuthAppConfig, OAuthBackend, run_authorization_code_flow

__all__ = [
    "OAuthAppConfig",
    "OAuthBackend",
    "get_oauth_backend",
    "register_backend",
    "available_platforms",
    "run_authorization_code_flow",
]

# ── 平台注册表 ────────────────────────────────────────────

_BACKENDS: Dict[str, Type[OAuthBackend]] = {
}


def register_backend(backend_cls: Type[OAuthBackend]) -> None:
    """注册一个平台后端（供插件或新平台模块调用）"""
    if not backend_cls.name:
        raise ValueError("OAuthBackend 子类必须定义非空的 name")
    _BACKENDS[backend_cls.name] = backend_cls


def available_platforms() -> list:
    """返回所有已注册的平台标识列表"""
    return sorted(_BACKENDS.keys())


# ── 工厂函数 ──────────────────────────────────────────────


def get_oauth_backend(name: str = "") -> OAuthBackend:
    """
    获取 OAuth 平台后端实例。

    Args:
        name: 平台标识。为空时自动探测：
              遍历已注册平台，返回第一个已绑定的；
              若无可绑定的平台则抛 ValueError。

    Raises:
        ValueError: 平台名未注册，或未绑定任何平台
    """
    if not name:
        # 自动探测已绑定的平台
        for platform_name, backend_cls in _BACKENDS.items():
            try:
                backend = backend_cls()
                if backend.is_bound():
                    return backend
            except Exception:
                continue
        raise ValueError("未绑定任何云平台账号")

    backend_cls = _BACKENDS.get(name)
    if backend_cls is None:
        raise ValueError(f"未知的 OAuth 平台: {name}（已注册: {', '.join(available_platforms())}）")
    return backend_cls()
