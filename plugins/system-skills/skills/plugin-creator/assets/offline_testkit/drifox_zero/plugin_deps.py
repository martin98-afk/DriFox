# -*- coding: utf-8 -*-
"""插件依赖（前置插件）：解析、门禁判定、加载顺序。

契约见 docs/plugins/plugin-dependencies.md。本模块只做纯计算，不碰磁盘、
不碰 Settings、不 import PluginManager（避免循环依赖）：调用方把插件集合、
禁用集合、已拦截集合作为参数传进来。

三件事：
1. ``normalize_declared``：manifest → {name: PluginDep}（宽容，非法条目丢弃 + warning）
2. ``evaluate``：算出「谁的依赖不满足」，返回 {插件名: 原因}；含环检测与传播
3. ``topo_order``：稳定拓扑排序（无依赖时输出与输入顺序逐项一致）
"""

from __future__ import annotations

import heapq
import logging
import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Dict, Iterable, List, Mapping, Optional, Set, Tuple

from drifox_zero.version_gate import parse_semver

logger = logging.getLogger(__name__)

# 与 PluginManager._PLUGIN_NAME_RE 同源（后者不能在此导入：会形成循环）。
# tests/plugins/test_plugin_deps.py 有断言守卫两处一致。
PLUGIN_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")

# 单插件可声明的前置上限（对齐 manifest 既有资源上限口径，超限截断不拒载）
MAX_DECLARED = 32

# 版本约束：只认这几种，其余拒载（契约3：声明即契约，格式非法 = 契约不可信）
_CONSTRAINT_RE = re.compile(r"^(>=|<=|==|>|<|\^|~)?\s*v?(\d+(?:\.\d+){0,2})$")


@dataclass(frozen=True)
class PluginDep:
    """一条前置插件声明。"""

    name: str
    constraint: str = "*"  # 原始约束串，"" / "*" 表示任意版本
    optional: bool = False  # 目标缺失时不拦截（版本不满足仍拦截）
    reason: str = ""  # 仅用于提示


@dataclass(frozen=True)
class _ParsedConstraint:
    """解析后的约束：lower <= v < upper。"""

    lower: Tuple[int, int, int] = (0, 0, 0)
    lower_inclusive: bool = True
    upper: Optional[Tuple[int, int, int]] = None
    upper_inclusive: bool = False
    # 任意版本（"*" / ""）：不看目标版本号。单独标记而非靠 lower=(0,0,0) 推断——
    # 目标版本号不可解析（如 "1.2.3.4"、"2024.1"）时也要放行，否则「只要在场」
    # 的最宽松声明会变成最严拦截。
    any_version: bool = False


@lru_cache(maxsize=256)
def _parse_constraint(raw: str) -> Optional[_ParsedConstraint]:
    """解析约束串；非法返回 None（调用方按拒载处理）。"""
    text = (raw or "").strip()
    if not text or text == "*":
        return _ParsedConstraint(any_version=True)
    m = _CONSTRAINT_RE.match(text)
    if not m:
        return None
    op = m.group(1) or "=="
    ver = parse_semver(m.group(2))
    if ver is None:
        return None
    major, minor, patch = ver
    if op == ">=":
        return _ParsedConstraint(lower=ver, lower_inclusive=True)
    if op == ">":
        return _ParsedConstraint(lower=ver, lower_inclusive=False)
    if op == "<=":
        return _ParsedConstraint(upper=ver, upper_inclusive=True)
    if op == "<":
        return _ParsedConstraint(upper=ver, upper_inclusive=False)
    if op == "==":
        return _ParsedConstraint(lower=ver, lower_inclusive=True, upper=ver, upper_inclusive=True)
    if op == "^":
        return _ParsedConstraint(lower=ver, lower_inclusive=True, upper=(major + 1, 0, 0))
    if op == "~":
        return _ParsedConstraint(lower=ver, lower_inclusive=True, upper=(major, minor + 1, 0))
    return None  # 不可达，正则已限定


def satisfies(version: str, constraint: str) -> bool:
    """版本是否满足约束。约束非法 → False；任意版本约束恒 True。"""
    parsed = _parse_constraint(constraint)
    if parsed is None:
        return False
    if parsed.any_version:
        return True
    ver = parse_semver(version)
    if ver is None:
        return False
    if parsed.lower_inclusive:
        if ver < parsed.lower:
            return False
    elif ver <= parsed.lower:
        return False
    if parsed.upper is not None:
        if parsed.upper_inclusive:
            if ver > parsed.upper:
                return False
        elif ver >= parsed.upper:
            return False
    return True


def normalize_declared(manifest: Mapping[str, Any], self_name: str) -> Dict[str, PluginDep]:
    """从 manifest 提取 ``dependencies.plugins``，宽容规范化。

    丢弃项（记 warning，不拒载）：值类型不符、插件名非法、自依赖、约束串非法。
    超 MAX_DECLARED 截断。
    """
    deps = (manifest or {}).get("dependencies")
    if not isinstance(deps, dict):
        return {}
    raw = deps.get("plugins")
    if not isinstance(raw, dict):
        return {}

    out: Dict[str, PluginDep] = {}
    for key, val in raw.items():
        name = str(key or "").strip()
        if not PLUGIN_NAME_RE.match(name):
            logger.warning(f"[PluginDeps] {self_name} 的前置插件名非法 {key!r}，已丢弃")
            continue
        if name == self_name:
            logger.warning(f"[PluginDeps] {self_name} 声明依赖自身，已丢弃")
            continue
        if isinstance(val, str):
            dep = PluginDep(name=name, constraint=val.strip() or "*")
        elif isinstance(val, dict):
            constraint = str(val.get("version") or "*").strip() or "*"
            dep = PluginDep(
                name=name,
                constraint=constraint,
                optional=bool(val.get("optional", False)),
                reason=str(val.get("reason") or ""),
            )
        else:
            logger.warning(
                f"[PluginDeps] {self_name} 的前置 {name} 声明类型不符"
                f"（期望 str/dict，实际 {type(val).__name__}），已丢弃"
            )
            continue
        if _parse_constraint(dep.constraint) is None:
            logger.warning(f"[PluginDeps] {self_name} 的前置 {name} 版本约束非法 {dep.constraint!r}，已丢弃")
            continue
        out[name] = dep
        if len(out) >= MAX_DECLARED:
            # 恰好 MAX_DECLARED 条时不能说「超过并已截断」——只有在还有剩余条目时才截断
            if len(raw) > len(out):
                logger.warning(f"[PluginDeps] {self_name} 前置声明超过 {MAX_DECLARED} 条，已截断")
            break
    return out


def declared_of(plugin: Any) -> Dict[str, PluginDep]:
    """取某插件的已解析前置声明（鸭子类型：只要求 manifest 属性）。

    结果缓存在 PluginInfo 的 ``_declared_deps_cache`` 上：``iter_load_order``
    与每个 loader 的目录排序都会调用本函数，重复解析纯属浪费；PluginInfo
    在热重载/重扫时整体重建，缓存随旧实例丢弃，无需主动失效。
    """
    cached = getattr(plugin, "_declared_deps_cache", None)
    if cached is not None:
        return cached
    manifest = getattr(plugin, "manifest", None)
    if not isinstance(manifest, dict):
        return {}
    out = normalize_declared(manifest, str(getattr(plugin, "name", "")))
    try:
        plugin._declared_deps_cache = out
    except AttributeError, TypeError:
        pass  # 只读对象/测试假对象，不缓存
    return out


def _version_of(plugin: Any) -> str:
    version = getattr(plugin, "version", "")
    return str(version or "")


def evaluate(
    plugins: Mapping[str, Any],
    *,
    disabled: Iterable[str] = (),
    blocked: Iterable[str] = (),
) -> Dict[str, str]:
    """算出依赖不满足的插件。

    Args:
        plugins: {插件名: PluginInfo}（合并后的最终集合，user 覆盖 system 之后）
        disabled: 显式禁用的插件名集合（读 disabled_plugins，不读 enabled_plugins——
            新插件尚未写进 enabled 名单，用 enabled 判定会把它们误判为禁用）
        blocked: 已被其它门禁（平台/版本/api/依赖冲突）拦截的插件名集合

    Returns:
        {插件名: 原因}，空 dict 表示全部通过。原因形如 ``未安装 X`` /
        ``X 已禁用`` / ``X 版本 v1.0.0 不满足 >=2.0.0``。
    """
    disabled_set = set(disabled)
    blocked_set = set(blocked)
    declared = {name: declared_of(p) for name, p in plugins.items()}
    if not any(declared.values()):
        return {}
    reasons: Dict[str, str] = {}

    # 1) 逐条核对
    for name, deps in declared.items():
        for dep in deps.values():
            target = plugins.get(dep.name)
            if target is None:
                if not dep.optional:
                    # 用户插件禁用是移出 plugins/ 目录，此时它根本不在集合里，
                    # 无法区分「没装」与「被禁用」，文案两者都覆盖
                    reasons[name] = f"未安装或已禁用 {dep.name}"
                    break
                continue
            if dep.name in disabled_set:
                reasons[name] = f"前置 {dep.name} 已禁用"
                break
            if dep.name in blocked_set:
                reasons[name] = f"前置 {dep.name} 被拦截"
                break
            if not satisfies(_version_of(target), dep.constraint):
                reasons[name] = f"前置 {dep.name} 版本 v{_version_of(target) or '?'} 不满足 {dep.constraint}"
                break

    # 2) 环检测：在「本地已通过」的子图上跑拓扑，剩余节点成环
    alive = [n for n in plugins if n not in reasons]
    indeg = dict.fromkeys(alive, 0)
    # 保留被拦截节点的反向边供下游传播，但它们不参与环检测。
    children: Dict[str, List[str]] = {n: [] for n in plugins}
    for n in alive:
        for dep in declared[n]:
            if dep in children and dep != n:
                children[dep].append(n)
                if dep in indeg:
                    indeg[n] += 1
    queue = [n for n in alive if indeg[n] == 0]
    seen = 0
    while queue:
        cur = queue.pop()
        seen += 1
        for child in children[cur]:
            indeg[child] -= 1
            if indeg[child] == 0:
                queue.append(child)
    if seen < len(alive):
        # 剩余 indeg>0 的节点 = 环上节点 + 环下游节点（下游因依赖环而永不归零）。
        # 必须区分：下游的真实原因应是「前置 X 被拦截」，交给第 3 步传播，
        # 否则文案会把它误报成「循环依赖」。
        remaining = [n for n in alive if indeg[n] > 0]
        cyclic = _find_cycle_members(remaining, declared, children)
        for n in cyclic:
            chain = _describe_cycle(n, declared, cyclic)
            reasons[n] = f"循环依赖: {chain}"
        logger.warning(f"[PluginDeps] 检测到循环依赖，已拦截 {len(cyclic)} 个插件: {sorted(cyclic)}")

    if reasons:
        _propagate_blocked(declared, children, reasons)
    return reasons


def _propagate_blocked(
    declared: Mapping[str, Dict[str, PluginDep]], children: Mapping[str, List[str]], reasons: Dict[str, str]
) -> None:
    """按原逐轮扫描的次序处理受影响节点，多条前置同时失败时仍按清单顺序选原因。"""
    positions = {name: i for i, name in enumerate(declared)}
    scheduled = set(reasons)
    pending: list[tuple[int, int, str]] = []

    def schedule(name: str, turn: int, position: int) -> None:
        for child in children[name]:
            if child not in scheduled:
                scheduled.add(child)
                index = positions[child]
                # 扫描游标已经过了这个插件时，下轮才看得到本次拦截。
                heapq.heappush(pending, (turn + (index < position), index, child))

    for name in reasons:
        schedule(name, 0, -1)
    while pending:
        turn, position, name = heapq.heappop(pending)
        first = next(dep for dep in declared[name] if dep in reasons)
        reasons[name] = f"前置 {first} 被拦截"
        schedule(name, turn, position)


def _find_cycle_members(
    candidates: List[str], declared: Mapping[str, Dict[str, PluginDep]], children: Mapping[str, List[str]]
) -> Set[str]:
    """只标记真正成环的强连通分量。两次非递归遍历，长依赖链不受递归深度限制。"""
    remaining = set(candidates)
    finished = []
    visited = set()
    for start in candidates:
        if start in visited:
            continue
        visited.add(start)
        stack = [(start, iter(declared[start]))]
        while stack:
            name, edges = stack[-1]
            for dep in edges:
                if dep in remaining and dep not in visited:
                    visited.add(dep)
                    stack.append((dep, iter(declared[dep])))
                    break
            else:
                finished.append(name)
                stack.pop()

    members = set()
    for start in reversed(finished):
        if start not in remaining:
            continue
        component = [start]
        remaining.remove(start)
        for name in component:
            for child in children[name]:
                if child in remaining:
                    remaining.remove(child)
                    component.append(child)
        # 自依赖在声明解析时已经排除。
        if len(component) > 1:
            members.update(component)
    # 沿用原候选集合的遍历顺序，避免强连通分量的发现次序影响回执。
    return {name for name in set(candidates) if name in members}


def _describe_cycle(start: str, declared: Mapping[str, Dict[str, PluginDep]], cyclic: Iterable[str]) -> str:
    """从 start 沿依赖走一圈，拼出 ``A → B → A`` 便于定位。

    只在 ``cyclic``（真环成员）内走：走环外节点会拼出 ``x → x`` 这类误导描述。
    """
    inside = cyclic if isinstance(cyclic, set) else set(cyclic)
    path: List[str] = []
    seen: Dict[str, int] = {}
    cur = start
    while cur not in seen and len(path) <= len(inside):
        seen[cur] = len(path)
        path.append(cur)
        nxt = ""
        for dep in declared.get(cur, {}).values():
            if dep.name in inside:
                nxt = dep.name
                break
        if not nxt:
            break
        cur = nxt
    if cur in seen:
        path = path[seen[cur] :] + [cur]
    return " → ".join(path) if path else start


def topo_order(names: Iterable[str], deps: Mapping[str, Iterable[str]]) -> List[str]:
    """稳定拓扑排序：被依赖方在前。

    - 无依赖时输出与输入顺序逐项一致（回归保护：loader 现状即字典序）
    - 成环节点按输入顺序追加到末尾（不丢插件，拦截由 evaluate 负责）
    - 依赖指向集合外的名字一律忽略（跨根/未安装由门禁负责）
    """
    ordered = list(names)
    index = {n: i for i, n in enumerate(ordered)}
    in_order = len(index) == len(ordered)
    if in_order and not any(deps.values()):
        return ordered
    indeg = dict.fromkeys(ordered, 0)
    children: Dict[str, List[str]] = {}
    for n in ordered:
        for dep in deps.get(n, ()) or ():
            if dep in indeg and dep != n:
                children.setdefault(dep, []).append(n)
                indeg[n] += 1
                if index[dep] > index[n]:
                    in_order = False
    if in_order:
        return ordered

    heap = [index[n] for n in ordered if indeg[n] == 0]
    heapq.heapify(heap)
    out: List[str] = []
    while heap:
        cur = ordered[heapq.heappop(heap)]
        out.append(cur)
        for child in children.get(cur, ()):
            indeg[child] -= 1
            if indeg[child] == 0:
                heapq.heappush(heap, index[child])
    if len(out) < len(ordered):
        done = set(out)
        out.extend(n for n in ordered if n not in done)
    return out
