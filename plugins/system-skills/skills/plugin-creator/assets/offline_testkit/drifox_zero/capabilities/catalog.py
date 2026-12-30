"""能力元数据由服务发布者声明。动态服务必须精确授权，不参与通配符展开。"""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Dict, FrozenSet, Iterable, List, Optional, Set

from drifox_zero.contracts.capabilities import CapabilityLevel, CapabilitySpec
from drifox_zero.distribution import bundled, installed, surfaces

CATALOG: Dict[str, CapabilitySpec] = {}
FLAGS: dict[str, set[str]] = {}
OWNERS: dict[str, str] = {}


def _index():
    for owner, manifest in bundled().items():
        for cid, spec in manifest["system_services"].get("provides", {}).items():
            if cid in CATALOG or cid.startswith("service."):
                raise ValueError(f"{owner} 的能力声明冲突 {cid}")
            CATALOG[cid] = CapabilitySpec(
                id=cid,
                group=cid.partition(".")[0],
                level=CapabilityLevel(spec["level"]),
                summary=spec["summary"],
                surfaces=frozenset(spec["surfaces"]),
                legacy_keys=tuple(spec.get("legacy", ())),
                value_style=spec.get("style", "factory"),
            )
            OWNERS[cid] = owner
            for flag in spec.get("flags", ()):
                FLAGS.setdefault(flag, set()).add(cid)


_index()

# 旧键 → 能力 ID（ctx["services"] 的投影依据）
LEGACY_MAP: Dict[str, str] = {}
for _sid, _s in CATALOG.items():
    for _legacy in _s.legacy_keys:
        LEGACY_MAP[_legacy] = _sid

# 服务使用冒号隔开插件名与操作名，避免 a 与 a.b 相互占用命名空间。
_SERVICE = re.compile(r"service\.([A-Za-z0-9][A-Za-z0-9_.-]{0,63}):([a-z][a-z0-9_]{0,63})")


class ScopedService(str):
    """注册表内部的局部键，原始 ID 仍用于核对发布者及服务格式。"""

    logical: str

    def __new__(cls, logical, generation):
        key = super().__new__(cls, f"{logical}#{generation}")
        key.logical = logical
        return key


def service_owner(cap_id: str) -> str:
    match = _SERVICE.fullmatch(cap_id.logical if isinstance(cap_id, ScopedService) else cap_id)
    return match[1] if match else ""


@lru_cache(maxsize=256)
def _service_spec(cap_id: str) -> Optional[CapabilitySpec]:
    owner = service_owner(cap_id)
    if not owner:
        return None
    return CapabilitySpec(cap_id, "service", CapabilityLevel.HIGH, f"{owner} 发布的服务", frozenset(surfaces()))


def get(cap_id: str) -> Optional[CapabilitySpec]:
    """服务按精确 ID 审查，始终不进入宿主目录和通配集合。"""
    if cap_id.startswith("service."):
        # 同一逻辑服务共用能力声明。全局规格缓存不能保留已退出租户的局部键。
        return _service_spec(cap_id.logical if isinstance(cap_id, ScopedService) else cap_id)
    return CATALOG.get(cap_id)


def groups() -> Set[str]:
    return {s.group for s in CATALOG.values()}


def in_group(group: str) -> Set[str]:
    return {cid for cid, s in CATALOG.items() if s.group == group}


def expand(ids: Iterable[str]) -> FrozenSet[str]:
    """把 manifest 声明展开为能力 ID 集合（处理通配）。

    未知 ID 原样保留（注册表里没有对应 provider，构建池时自然不可用）。
    """
    out: Set[str] = set()
    for raw in ids:
        token = str(raw).strip()
        if not token:
            continue
        if token == "*":
            out.update(CATALOG.keys() - FLAGS.get("entry_only", set()))
        elif token.endswith(".*"):
            out.update(in_group(token[:-2]) - FLAGS.get("entry_only", set()))
        else:
            out.add(token)
    return frozenset(out)


# 校验清单时也识别其他入口的声明。此集合绝不用于授权、注入和通配符展开。
_DECLARED = frozenset(cid for info in installed().values() for cid in info["system_services"].get("provides", {}))
_DECLARED_GROUPS = frozenset(cid.partition(".")[0] for cid in _DECLARED)


def unknown_declared(raw: object) -> List[str]:
    """manifest capabilities 声明里的未知项（加载期语义校验用）。

    expand 对未知 ID 静默保留、池构建时不匹配任何 provider，插件侧表现为
    拿不到能力却看不到原因（typo 如 ``example.Read`` 最典型）。本函数把
    这类声明在加载期挑出来，由 PluginManager 记入 manifest_warnings。

    按所有随包入口声明校验：``*`` 合法；``group.*`` 检查 group 存在；
    其余 token 必须命中声明目录 或符合跨插件服务的精确 ID 格式。
    """
    if not isinstance(raw, list):
        return []
    out: List[str] = []
    for item in raw:
        token = str(item).strip()
        if not token or token == "*":
            continue
        if token.endswith(".*"):
            if token[:-2] not in _DECLARED_GROUPS and token[:-2] not in groups():
                out.append(token)
        elif token not in _DECLARED and get(token) is None:
            out.append(token)
    return out
