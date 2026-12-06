# -*- coding: utf-8 -*-
"""内置 tier 的阈值读取 — 经 PluginConfigStore 三级链（环境变量 → 存储 → 默认）。

插件名固定 "system-context"：八个内置 tier 的阈值统一由该系统插件的
config_schema 承载，用户可在设置面板调整，也可经 env 覆盖。

读取失败一律回退 default —— tier 不得因配置异常而崩（异常隔离是硬约束）。
"""

from __future__ import annotations

from typing import Any

PLUGIN_NAME = "system-context"

# [E7-A] 模块级共享 store：cfg() 每投影被调 10~20 次（tier 4 层+budget），
# 30 轮工具迭代数百次。共享实例消除逐次建对象开销，也让失效钩子全局生效
# （读盘缓存挂在 plugin_config_store 模块级，写路径失效对所有实例可见）。
_cfg_store: Any = None

def _get_store() -> Any:
    global _cfg_store
    if _cfg_store is None:
        from app.plugins.managers.plugin_config_store import PluginConfigStore

        _cfg_store = PluginConfigStore()
    return _cfg_store

def cfg(key: str, default: Any = None) -> Any:
    """读原始生效值。"""
    try:
        val = _get_store().get(PLUGIN_NAME, key)
    except Exception:
        return default
    if val is None or val == "":
        return default
    return val


def cfg_int(key: str, default: int) -> int:
    """读上下文相关配置的整数值（插件配置优先，缺省用内置默认）。

    写上下文 tier 时用它读阈值，不要硬编码数字。key 见同模块的 cfg_ratio 系列。
    """
    try:
        return int(cfg(key, default))
    except (TypeError, ValueError):
        return default


def cfg_float(key: str, default: float) -> float:
    try:
        return float(cfg(key, default))
    except (TypeError, ValueError):
        return default




# 免裁剪名单：唯一权威来源是工具注册时的 metadata 声明
#   metadata["no_prune"]=True   → 永不截断
#   metadata["no_offload"]=True → 永不落盘
# 下方常量是「工具未声明」场景的兜底（供序列化器等直接调用本函数的路径使用），
# 不进 config_schema —— 工具名单属实现细节，不该让用户手填。
_FALLBACK_PRUNE_SKIP = frozenset({"question", "skill", "todoread"})
_FALLBACK_OFFLOAD_SKIP = frozenset(
    {"question", "todowrite", "todoread", "manage_skill", "mcp_manage", "skill"}
)


def prune_skip_tools() -> frozenset:
    """免截断工具兜底名单（工具 metadata 未声明时生效）。"""
    return _FALLBACK_PRUNE_SKIP


def offload_skip_tools() -> frozenset:
    """免落盘工具兜底名单（工具 metadata 未声明时生效）。"""
    return _FALLBACK_OFFLOAD_SKIP


def cfg_ratio(key: str, default: float) -> float:
    """比例配置：整数百分比（84）→ 0.84；也接受 0.xx 写法（<=1 时视为已归一化）。

    plugin.json 的 number 类型无小数支持，故比例字段以整数百分比录入。
    非法值 clamp 到 (0.01, 0.99) —— 比例越界会让 cascade 永不达标或立刻达标。
    """
    raw = cfg_float(key, default)
    if raw > 1.0:
        raw = raw / 100.0
    return min(max(raw, 0.01), 0.99)
