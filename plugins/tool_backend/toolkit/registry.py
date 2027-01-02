# -*- coding: utf-8 -*-
"""
工具注册表 — 工具插件化的核心（进程级单例）

职责：
- 注册 / 注销 / 枚举 / 查询工具
- 每个工具注册时携带完整元数据：schema、danger（危险/安全）、icon（SVG 图标名）、
  cn_name（中文显示名）、group（权限卡片分组）、description（权限卡片行描述）、
  aliases（Claude Code 风格别名）、impl（执行函数）
- 版本号单调递增：驱动 schema 缓存失效 + UI（权限卡片/渲染层）热刷新
- 热插拔并发安全：执行方调用前取 snapshot()，unregister 只移除映射，已持有引用不受影响

数据流（单一数据源）：
- get_builtin_tools_schema()   → registry.schemas()        （LLM 工具定义）
- render_helpers 图标/中文名    → registry 元数据            （消息卡片渲染）
- tool_control_card 分组/描述   → registry 元数据            （权限设置卡片）
- tool_classifier 危险分类      → registry.danger            （权限控制器）
- ToolNameMapper 别名          → registry aliases           （hook 上下文/命令解析）
- ToolResources 执行            → registry.impl               （工具分发）
"""

from __future__ import annotations

import copy
import threading
import weakref
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from drifox_zero import turns

from loguru import logger

# 工具危险级别（注册时必须显式声明）
DANGER_SAFE = "safe"
DANGER_DANGEROUS = "dangerous"

# 默认分组：未显式声明 group 的 safe 工具落入"安全操作"兜底组
GROUP_DEFAULT_SAFE = "安全操作"
GROUP_DEFAULT_DANGEROUS = "其他"

# 工具默认 fallback icon 名（插件未声明、registry 找不到、渲染层 except 兜底统一引用）
# 单一来源：修改此处即同步影响 dataclass 默认值 / register() 默认 / get_icon() 兜底 / render_helpers._get_tool_icon_name()
DEFAULT_FALLBACK_ICON = "工具"


def _copy_schema(value: Any, memo: dict[int, Any]) -> Any:
    """快速深拷贝常规 JSON 容器，插件自定义类型仍按 deepcopy 协议处理。"""
    kind = type(value)
    if kind is str or value is None or kind is bool or kind is int or kind is float:
        return value
    if kind is not dict and kind is not list:
        return copy.deepcopy(value, memo)
    key = id(value)
    if key in memo:
        return memo[key]
    # 先登记空容器，保留共享子树和循环引用，不能把同一参数拆成两份。
    if kind is list:
        items = []
        memo[key] = items
        for item in value:
            items.append(_copy_schema(item, memo))
        return items
    fields = {}
    memo[key] = fields
    for name, item in value.items():
        fields[name if type(name) is str else copy.deepcopy(name, memo)] = _copy_schema(item, memo)
    return fields


@dataclass
class ToolRegistration:
    """单个工具的完整注册信息"""

    name: str
    schema: Dict[str, Any]
    impl: Optional[Callable] = None  # 执行函数（可选；内置工具可走 ToolResources 特殊分发）
    danger: str = DANGER_SAFE  # safe | dangerous（强制声明）
    icon: str = DEFAULT_FALLBACK_ICON  # SVG 图标文件名（不含扩展名，渲染层 fallback DEFAULT_FALLBACK_ICON）
    icon_dir: str = ""  # 插件自带深色图标目录（绝对路径；空 → 渲染回退主程序 qrc 资源）
    icon_dir_light: str = ""  # 插件自带浅色图标目录（主题感知；空 → 回退深色/qrc）
    cn_name: str = ""  # 中文显示名（空 → 渲染层回退原名）
    group: str = ""  # 权限卡片分组（空 → 按 danger 落入兜底组）
    description: str = ""  # 权限卡片行内描述
    source: str = "builtin"  # builtin | plugin:<name>
    team_only: bool = False  # 团队专用：仅团队成员可见（非成员从 schema 定义中过滤）
    render: Optional[Callable] = (
        None  # 工具完成框 body 渲染闭包：render(result, tool_name, tool_args, success) -> str|None
    )
    render_mode: str = ""  # 完成框渲染模式：""=默认折叠卡 / "inline"=紧凑单行(无body) / "expand"=完整卡无折叠(body始终展开) / "none"=不渲染完成框
    preview: Optional[Callable] = None  # 自然语言预览闭包：preview(tool_args) -> str（用于 inline 卡/折叠头参数预览）
    summarize: Optional[Callable] = (
        None  # 结果压缩摘要闭包：summarize(tool_name, tool_args: dict, tool_content: str) -> str（历史压缩用）
    )
    aliases: List[str] = field(default_factory=list)  # Claude Code 风格别名
    keep_in_content: bool = False  # 工具完成卡常驻消息正文（不迁入「工具与思考」折叠区）
    metadata: Dict[str, Any] = field(default_factory=dict)
    result_view: Optional[Callable] = None  # 工具完成框 v1，None 表示保持原行为

    # 由加载器在发布前绑定，不接受插件 metadata 中的同名键，不参与 schema 或注册项比较。
    _entry_binding = None

    def parameters_for_call(self, args: dict) -> dict:
        """只为实际传入的兼容字段生成校验副本。模型看到的始终是当前公开契约。"""
        params: dict = self.schema.get("function", {}).get("parameters") or {"type": "object"}
        compat = self.metadata.get("legacy_parameters")
        if not isinstance(compat, dict) or not isinstance(args, dict) or not compat.keys() & args.keys():
            return params
        alternatives = self.metadata.get("required_alternatives", {})
        if not isinstance(alternatives, dict):
            return params
        required = [
            key
            for key in params.get("required", ())
            if key in args or not any(group and all(k in args for k in group) for group in alternatives.get(key, ()))
        ]
        return dict(params, required=required, properties={**params.get("properties", {}), **compat})

    @property
    def is_plugin(self) -> bool:
        return self.source != "builtin"

    @property
    def display_group(self) -> str:
        """生效分组：显式 group 优先，否则按危险级别兜底"""
        if self.group:
            return self.group
        return GROUP_DEFAULT_DANGEROUS if self.danger == DANGER_DANGEROUS else GROUP_DEFAULT_SAFE

    @property
    def display_cn_name(self) -> str:
        return self.cn_name or self.name


def make_summarize_from_preview(preview_fn):
    """通用压缩摘要工厂：复用 preview 闭包生成「[工具名] 预览 (N chars)」"""

    def _summarize(tool_name, tool_args, tool_content):
        label = preview_fn(tool_args or {}) if preview_fn else ""
        content_len = len(tool_content or "")
        return f"[{tool_name}] {label} ({content_len:,} chars)"

    return _summarize


def _to_listener_ref(listener: Callable[[int], None]):
    """监听者引用归一化：bound method → (弱引用对象, 函数)；普通 callable 原样保留。

    bound method 每次访问都是新对象，无法直接弱引用；拆成 (obj, func) 后只弱引用
    obj——监听者对象销毁（如权限卡片窗口关闭）后引用自动失效，_notify_change 遍历
    时跳过并顺带清理，避免「已销毁 QWidget 持续接收变更回调」的 listener 泄漏
    （多窗口 × 高频热重载场景：listener 只增不删 → 变更遍历越来越慢 + 内存泄漏）。
    """
    self_ = getattr(listener, "__self__", None)
    func = getattr(listener, "__func__", None)
    if self_ is not None and func is not None:
        return (weakref.ref(self_), func)
    return listener


def _from_listener_ref(ref) -> Optional[Callable[[int], None]]:
    """解析存储的监听者引用；对象已销毁返回 None（调用方丢弃该引用）。"""
    if isinstance(ref, tuple):
        obj = ref[0]()
        if obj is None:
            return None
        from ..dependencies import dispatch

        if not dispatch.alive(obj):
            return None
        return ref[1].__get__(obj)
    return ref


def _same_listener(a, b) -> bool:
    """判断两个监听者引用是否同一（用于 off_change 精确解除）。"""
    if isinstance(a, tuple) and isinstance(b, tuple):
        obj_a = a[0]()
        return obj_a is not None and obj_a is b[0]() and a[1] is b[1]
    return a is b or a == b


class ToolRegistry:
    """工具注册表（进程级单例）。version 号驱动缓存失效与热重载快照。"""

    _instance: Optional["ToolRegistry"] = None
    _instance_lock = threading.Lock()

    def __init__(self):
        self._tools: Dict[str, ToolRegistration] = {}
        self._lock = threading.RLock()
        self._version = 0
        self._names_version = -1
        self._sorted_names: list[str] = []
        self._metadata_version = -1
        self._session_tools: tuple[str, ...] = ()
        self._replaceable: tuple[str, ...] = ()
        self._listeners: dict[object, Any] = {}  # 每次订阅持有独立标识，绑定方法仍弱引用接收者。
        self._notify_suspend = 0  # 批量通知挂起计数（嵌套安全）
        self._notify_pending = False  # 挂起期间是否发生变更（恢复计数归零时补发一次）
        # schema 过滤器（owner → fn）：对话前按 owner 裁剪发给 LLM 的工具 schema。
        # fn(schemas, ctx) -> list；ctx 含 session_id。插件禁用/卸载时按 owner 清理。
        self._schema_filters: Dict[str, Callable] = {}
        self._stage = threading.local()
        # 聚合缓存（PERF T32）：六个聚合查询此前每次调用都 O(N) 全表扫描，
        # 权限链/渲染链/视觉注入链在同一次流式循环里反复调用 → O(N²)。
        # 用 _version 比对做惰性重建：register/unregister/clear 已自增 version，
        # 无需改动写路径。五个 frozenset 一次重建（同一 version 下保持恒等）。
        self._agg_version: int = -1
        self._agg_team_only: frozenset = frozenset()
        self._agg_dangerous: frozenset = frozenset()
        self._agg_safe: frozenset = frozenset()
        self._agg_keep_content: frozenset = frozenset()
        self._agg_provides_image: frozenset = frozenset()
        # 原始 group 字段聚合（对应 tools_in_group；与 group_map() 的 display_group 不同）
        self._agg_by_group: Dict[str, frozenset] = {}

    # ========== 单例 ==========

    @classmethod
    def get_instance(cls) -> "ToolRegistry":
        """获取进程级单例"""
        if cls._instance is None:
            with cls._instance_lock:
                if cls._instance is None:
                    cls._instance = cls()
        return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        """重置单例（仅测试用）"""
        with cls._instance_lock:
            cls._instance = None

    # ========== 注册 / 注销 ==========

    def register(
        self,
        name: str,
        schema: Dict[str, Any],
        impl: Optional[Callable] = None,
        danger: Optional[str] = None,
        icon: str = "",
        icon_dir: str = "",
        icon_dir_light: str = "",
        cn_name: str = "",
        group: str = "",
        description: str = "",
        source: str = "builtin",
        aliases: Optional[List[str]] = None,
        team_only: bool = False,
        render: Optional[Callable] = None,
        render_mode: str = "",
        preview: Optional[Callable] = None,
        summarize: Optional[Callable] = None,
        metadata: Optional[Dict[str, Any]] = None,
        keep_in_content: bool = False,
        trusted: bool = False,
        result_view: Optional[Callable] = None,
        _entry_binding=None,
    ) -> bool:
        """注册工具。返回是否发生了变更（覆盖已存在视为变更）。

        - danger 强制声明：插件工具（source != builtin）未声明 danger 拒绝注册
        - source 白名单：builtin 源只能由内置种子流程（trusted=True）写入，
          防止插件伪装 builtin 绕过 danger 强制声明

        注意：当前全部工具经 _PluginRegistryProxy 强制 source="plugin:*"，
        source="builtin" 路径已无生产调用方（保留兼容 + 安全护栏，勿删）。
        """
        if not name or not isinstance(name, str):
            logger.warning(f"[ToolRegistry] 非法工具名: {name!r}")
            return False
        if source == "builtin" and not trusted:
            logger.warning(f"[ToolRegistry] 工具 {name} 声称 builtin 源但非可信流程，拒绝注册")
            return False
        if danger is None:
            if source != "builtin":
                logger.warning(f"[ToolRegistry] 插件工具 {name} 未声明 danger，拒绝注册（必须显式声明）")
                return False
            # builtin：按 tool_classifier 分类推断（registry 空时兜底 safe）
            danger = _classify_fallback(name)
        if danger not in (DANGER_SAFE, DANGER_DANGEROUS):
            logger.warning(f"[ToolRegistry] 工具 {name} danger 非法值 {danger!r}，拒绝注册")
            return False
        # A3：schema 规范化（warning 不拒载）——在副本上改，不污染调用方数据；
        # function.name 必须等于注册名、parameters 必须为 object、description 上限 2KB。
        safe_schema = _copy_schema(schema, {}) if isinstance(schema, dict) else schema
        if isinstance(safe_schema, dict):
            fn = safe_schema.get("function")
            if isinstance(fn, dict):
                if fn.get("name") is not None and fn.get("name") != name:
                    logger.warning(
                        f"[ToolRegistry] [SchemaGuard] 工具 {name} function.name={fn.get('name')!r} "
                        f"与注册名不一致，已剔除修正为注册名"
                    )
                    fn["name"] = name
                params = fn.get("parameters")
                if not isinstance(params, dict) or params.get("type") != "object":
                    logger.warning(
                        f"[ToolRegistry] [SchemaGuard] 工具 {name} parameters 缺失或非 object，"
                        f"已剔除并置为空 object schema"
                    )
                    fn["parameters"] = {"type": "object", "properties": {}}
                desc = fn.get("description")
                if isinstance(desc, str) and len(desc) > 2048:
                    logger.warning(
                        f"[ToolRegistry] [SchemaGuard] 工具 {name} description 长度 {len(desc)} 超 2KB，已截断"
                    )
                    fn["description"] = desc[:2048]
        reg = ToolRegistration(
            name=name,
            schema=safe_schema,
            impl=impl,
            danger=danger,
            icon=icon or DEFAULT_FALLBACK_ICON,
            icon_dir=icon_dir,
            icon_dir_light=icon_dir_light,
            cn_name=cn_name,
            group=group,
            description=description,
            source=source,
            team_only=bool(team_only),
            render=render,
            render_mode=render_mode,
            preview=preview,
            result_view=result_view,
            summarize=summarize,
            aliases=list(aliases or []),
            keep_in_content=bool(keep_in_content),
            metadata=dict(metadata or {}),
        )
        reg._entry_binding = _entry_binding
        with self._lock:
            self._tools[name] = reg
            self._version += 1
        self._notify_change()
        return True

    def replace_plugin_tools(self, owner, previous, incoming, schema_filter):
        """只提交已校验的注册项；并发修改过目标时不覆盖。插件代码和通知均在锁外。"""
        source = f"plugin:{owner}"
        with self.notify_batch(), self._lock:
            old = {name: reg for name, reg in self._tools.items() if reg.source == source}
            owned = {name for name, reg in previous.items() if reg.source == source}
            if old.keys() != owned or any(
                self._tools.get(name) is not previous.get(name) for name in owned | incoming.keys()
            ):
                raise RuntimeError("重载期间注册项已改变")
            if any(entry.source != source for entry in incoming.values()):
                raise ValueError("工具来源与插件不一致")
            turns.preserve_registry(self, ("_tools", "_schema_filters"))
            for name in old:
                del self._tools[name]
            if incoming:
                self._tools.update(incoming)
            if old or incoming:
                # 批内监听器只观察最终版本。保留逐条删除和整批写入对应的版本增量。
                self._version += len(old) + bool(incoming)
                self._notify_change()
            if schema_filter is None:
                self._schema_filters.pop(owner, None)
            else:
                self._schema_filters[owner] = schema_filter
        return old

    @contextmanager
    def stage_filter(self, owner):
        """能力池拿到的是正式表的绑定方法，重载线程的过滤器先写暂存区。"""
        pending = {}
        last = getattr(self._stage, "filters", None)
        self._stage.filters = (owner, pending)
        try:
            yield pending
        finally:
            self._stage.filters = last

    def unregister(self, name: str) -> bool:
        """注销工具。返回是否发生了变更。"""
        with self._lock:
            for table in turns.snapshots(self):
                if table._tools.pop(name, None) is not None:
                    table._version += 1
            if name not in self._tools:
                return False
            del self._tools[name]
            self._version += 1
        self._notify_change()
        return True

    def unregister_by_source(self, source: str) -> int:
        """按来源批量注销（插件卸载/热重载清理，幂等）。返回注销数量。

        运行时经能力池注册的工具不经过 PluginToolLoader 的工具名清单，
        卸载时只能按 source 反查，否则会留下指向已卸载插件代码的残留工具。
        """
        with self._lock:
            for table in turns.snapshots(self):
                table._remove_source_locked(source)
            count = self._remove_source_locked(source)
        if count:
            self._notify_change()
        return count

    def _remove_source_locked(self, source: str) -> int:
        # 快照和当前表都要清理，只有过滤器的插件也不能残留回调。
        self._schema_filters.pop(source.removeprefix("plugin:"), None)
        names = [name for name, entry in self._tools.items() if entry.source == source]
        if names:
            for name in names:
                del self._tools[name]
            self._version += 1
        return len(names)

    def clear(self) -> None:
        """清空全部注册（测试用）"""
        with self._lock:
            turns.invalidate(self)
            self._schema_filters.clear()
            if not self._tools:
                return
            self._tools.clear()
            self._version += 1
        self._notify_change()

    # ========== 查询 ==========

    @turns.reader
    def get(self, name: str) -> Optional[ToolRegistration]:
        with self._lock:
            return self._tools.get(name)

    @turns.reader
    def get_many(self, names: list[str]) -> list[ToolRegistration | None]:
        """按输入顺序取同一版本的注册项。未注册的名称保留空位。"""
        with self._lock:
            return list(map(self._tools.get, names))

    def preview_target(self, name: str, args: dict, result: str):
        if result and (entry := self.get(name)):
            resolve = entry.metadata.get("preview_target")
            if callable(resolve):
                try:
                    return resolve(args, result)
                except Exception as exc:
                    logger.warning(f"工具 {name} 预览目标解析失败: {exc}")
        return None

    def open_preview(self, name: str, target: str):
        entry = self.get(name)
        activate = entry.metadata.get("open_preview") if entry else None
        if callable(activate):
            try:
                activate(target)
            except Exception as exc:
                logger.warning(f"工具 {name} 打开预览失败: {exc}")

    def resolve_forwarded_call(self, call: dict) -> dict:
        """解析注册的中转工具，保留原始消息和 call ID。无效调用交给中转入口报错。"""
        import json

        from .tool_name_mapper import ToolNameMapper

        fn = call["function"]
        entry = self.get(ToolNameMapper.to_native(fn["name"]))
        resolver = (entry.metadata or {}).get("resolve_call") if entry else None
        if not callable(resolver):
            return call
        try:
            payload = fn.get("arguments", {})
            if isinstance(payload, str):
                payload = json.loads(payload)
            if not isinstance(payload, dict):
                return call
            resolved = resolver(payload)
            if not isinstance(resolved, (tuple, list)) or len(resolved) != 2:
                return call
            name, args = resolved
            if not isinstance(name, str) or not isinstance(args, dict):
                return call
            name = ToolNameMapper.to_native(name)
            target = self.get(name)
            if target is None and not name.startswith("mcp__"):
                return call
            if target and (target.metadata or {}).get("resolve_call"):
                return call
            return {**call, "function": {**fn, "name": name, "arguments": json.dumps(args, ensure_ascii=False)}}
        except ValueError, TypeError, KeyError:
            return call

    @turns.reader
    def has(self, name: str) -> bool:
        with self._lock:
            return name in self._tools

    @turns.reader
    def names(self) -> List[str]:
        with self._lock:
            # 热重载时旧回合仍读自己的快照。换代只替换列表，调用方始终拿到独立副本。
            if self._names_version != self._version:
                self._sorted_names = sorted(self._tools)
                self._names_version = self._version
            return self._sorted_names.copy()

    @turns.reader
    def list(self) -> List[ToolRegistration]:
        """返回全部注册（副本，调用方可安全持有）"""
        with self._lock:
            return list(self._tools.values())

    def _index_metadata_locked(self) -> None:
        """只保留工具名。各会话在自己的表中解析当前回调，不额外持有已卸载插件。"""
        if self._metadata_version == self._version:
            return
        listeners = []
        replaceable = []
        for name, entry in self._tools.items():
            if not (metadata := entry.metadata):
                continue
            if callable(metadata.get("session_event")) and entry.source.startswith("plugin:"):
                listeners.append(name)
            if "superseded_by" in metadata:
                replaceable.append(name)
        self._session_tools = tuple(listeners)
        self._replaceable = tuple(replaceable)
        self._metadata_version = self._version

    @turns.reader
    def session_listener_entries(self) -> list[ToolRegistration]:
        """按注册顺序返回当前会话的事件处理工具，权限仍由派发方逐次核对。"""
        with self._lock:
            self._index_metadata_locked()
            return [self._tools[name] for name in self._session_tools]

    @turns.reader
    def superseded_names(self, visible: set[str]) -> set[str]:
        """局部投影无需为未使用的工具建索引，全量投影只查声明过替代关系的工具。"""
        with self._lock:
            if len(visible) >= len(self._tools):
                self._index_metadata_locked()
            if self._metadata_version != self._version or len(visible) < len(self._replaceable):
                return {
                    name
                    for name in visible
                    if (entry := self._tools.get(name)) and entry.metadata.get("superseded_by") in visible
                }
            return {
                name
                for name in self._replaceable
                if name in visible and self._tools[name].metadata.get("superseded_by") in visible
            }

    @turns.reader
    def schemas(self) -> List[Dict[str, Any]]:
        """返回全部 schema 副本（给 LLM 用）。

        [PERF] 2026-11-19 #12：锁内仅取 values 快照（解掉持锁深拷贝与高频
        get()/has() 争锁），锁外做两层浅克隆（顶层 dict + "function" 子 dict，
        O(n) 指针级替换全量 deepcopy）。唯一已知写点（description 注入）落在
        克隆层，不穿透 registry 原始数据；parameters 等叶子共享依赖约定：
        调用方不得原地改叶子（未来新增写点须同步扩层）。
        """
        with self._lock:
            snapshot = list(self._tools.values())
        out: List[Dict[str, Any]] = []
        for reg in snapshot:
            s = dict(reg.schema)
            fn = s.get("function")
            if isinstance(fn, dict):
                s["function"] = dict(fn)
            out.append(s)
        return out

    @turns.reader
    def snapshot(self) -> Dict[str, ToolRegistration]:
        """执行快照：工具执行前取用，热重载（unregister）不影响已启动调用。"""
        with self._lock:
            return dict(self._tools)

    @turns.reader
    def versioned_entries(self):
        """Capture one registry revision, without mixing entries from a later reload."""
        with self._lock:
            return self._version, tuple(self._tools.values())

    @turns.reader
    def version(self) -> int:
        with self._lock:
            return self._version

    # ========== 聚合查询（渲染层 / 权限层 / 别名层共用） ==========

    def get_meta(self, name: str) -> Dict[str, Any]:
        """获取单个工具的展示元数据（渲染层/权限卡片用）。未注册返回空 dict。"""
        reg = self.get(name)
        if reg is None:
            return {}
        return {
            "icon": reg.icon,
            "cn_name": reg.display_cn_name,
            "group": reg.display_group,
            "danger": reg.danger,
            "description": reg.description,
            "source": reg.source,
        }

    def get_icon(self, name: str) -> str:
        reg = self.get(name)
        return reg.icon if reg is not None else DEFAULT_FALLBACK_ICON

    def get_icon_dir(self, name: str) -> str:
        """获取工具插件的自带深色图标目录（空 = 无插件图标，渲染回退主程序资源）"""
        reg = self.get(name)
        return reg.icon_dir if reg is not None else ""

    def get_icon_dir_light(self, name: str) -> str:
        """获取工具插件的自带浅色图标目录（空 = 无浅色版，渲染回退深色/qrc）"""
        reg = self.get(name)
        return reg.icon_dir_light if reg is not None else ""

    def get_cn_name(self, name: str) -> str:
        reg = self.get(name)
        return reg.display_cn_name if reg is not None else ""

    def get_danger(self, name: str) -> str:
        """查询工具危险级别（未注册默认 safe）"""
        reg = self.get(name)
        return reg.danger if reg is not None else DANGER_SAFE

    def get_group(self, name: str) -> str:
        reg = self.get(name)
        return reg.display_group if reg is not None else GROUP_DEFAULT_SAFE

    def get_aliases(self, name: str) -> List[str]:
        reg = self.get(name)
        return list(reg.aliases) if reg is not None else []

    def is_team_only(self, name: str) -> bool:
        """工具是否团队专用（仅团队成员可见）"""
        reg = self.get(name)
        return reg.team_only if reg is not None else False

    def get_render(self, name: str):
        """获取工具完成框渲染闭包（未注册返回 None，渲染层回退默认）"""
        reg = self.get(name)
        return reg.render if reg is not None else None

    def get_render_mode(self, name: str) -> str:
        """获取工具完成框渲染模式（""=默认折叠卡 / inline=紧凑单行 / expand=无折叠展开 / none=不渲染）"""
        reg = self.get(name)
        return reg.render_mode if reg is not None else ""

    def get_preview(self, name: str):
        """获取工具自然语言预览闭包（未注册返回 None，渲染层回退 key=value 格式）"""
        reg = self.get(name)
        return reg.preview if reg is not None else None

    def get_summarize(self, name: str):
        """获取工具结果压缩摘要闭包（未注册返回 None，压缩器回退通用摘要）"""
        reg = self.get(name)
        return reg.summarize if reg is not None else None

    def is_protected(self, name: str) -> bool:
        """工具内容是否需完整保留（压缩时跳过裁剪，metadata["protect"]=True）"""
        reg = self.get(name)
        return bool(reg and reg.metadata and reg.metadata.get("protect"))

    def is_no_prune(self, name: str) -> bool:
        """是否永不截断工具结果（metadata["no_prune"]=True）。

        与 protect 不同：protect = 压缩时完整保留，不阻止超阈值截断。
        异常时回退 False（不豁免）—— 与 is_protected 的「保护优先」相反：
        豁免失败最坏只是多截一次，而保护失败会永久丢内容。
        """
        try:
            reg = self.get(name)
            return bool(reg and reg.metadata and reg.metadata.get("no_prune"))
        except Exception:
            return False

    def is_no_offload(self, name: str) -> bool:
        """是否永不落盘（metadata["no_offload"]=True）。异常时回退 False。"""
        try:
            reg = self.get(name)
            return bool(reg and reg.metadata and reg.metadata.get("no_offload"))
        except Exception:
            return False

    def is_interactive(self, name: str) -> bool:
        """是否为交互式工具（UI 弹窗/人工介入，metadata["interactive"]=True）"""
        reg = self.get(name)
        return bool(reg and reg.metadata and reg.metadata.get("interactive"))

    def is_ui_managed(self, name: str) -> bool:
        """是否为专属 UI 工具（不创建通用流式块，由专属 UI 处理，metadata["ui_managed"]=True）"""
        reg = self.get(name)
        return bool(reg and reg.metadata and reg.metadata.get("ui_managed"))

    def permission_resolve_args(self, name: str, arguments: dict) -> tuple:
        """提取权限检查参数（统一消费点，避免各执行路径行为分叉）。

        返回 (mode, arg)：
        - ("task", first_agent)：metadata["permission_task"] → resolver.resolve_task(first_agent)
        - ("plain", arg)：metadata["permission_arg"] → resolver.resolve(name, arg)
        - ("plain", "")：未声明 → resolver.resolve(name)
        """
        reg = self.get(name)
        meta = (reg.metadata or {}) if reg is not None else {}
        arguments = arguments or {}
        if meta.get("permission_task"):
            if meta.get("permission_task_agent"):
                return "task", arguments.get("agent") or "build"
            tasks = arguments.get("tasks", [])
            first_agent = tasks[0].get("agent", "") if tasks and len(tasks) > 0 else ""
            return "task", first_agent
        arg_name = meta.get("permission_arg")
        if arg_name:
            return "plain", arguments.get(arg_name, "")
        return "plain", ""

    def _ensure_aggregates_locked(self) -> None:
        """按 _version 惰性重建聚合缓存（调用方必须已持 self._lock）。

        version 未变直接返回；变了则五个 frozenset + 按 group 聚合一次重建。
        """
        version = self._version
        if self._agg_version == version:
            return
        team_only = []
        dangerous = []
        safe = []
        keep_content = []
        provides_image = []
        by_group: Dict[str, List[str]] = {}
        for name, reg in self._tools.items():
            if reg.team_only:
                team_only.append(name)
            if reg.danger == DANGER_DANGEROUS:
                dangerous.append(name)
            elif reg.danger == DANGER_SAFE:
                safe.append(name)
            if reg.keep_in_content:
                keep_content.append(name)
            if (reg.metadata or {}).get("provides_image"):
                provides_image.append(name)
            by_group.setdefault(reg.group, []).append(name)
        self._agg_team_only = frozenset(team_only)
        self._agg_dangerous = frozenset(dangerous)
        self._agg_safe = frozenset(safe)
        self._agg_keep_content = frozenset(keep_content)
        self._agg_provides_image = frozenset(provides_image)
        self._agg_by_group = {g: frozenset(names) for g, names in by_group.items()}
        self._agg_version = version

    @turns.reader
    def team_only_tools(self) -> frozenset:
        """全部团队专用工具名（供 schema 过滤）。返回不可变 frozenset（T32 缓存化）"""
        with self._lock:
            self._ensure_aggregates_locked()
            return self._agg_team_only

    @turns.reader
    def provides_image_tools(self) -> frozenset:
        """提供视觉内容（截图/图片读取）的工具名集合（metadata["provides_image"]=True）。

        供 运行时 视觉注入路径使用（替代硬编码 screenshot/read 判断）：
        工具结果可携带 image_data（协议 B）或可解析出本地图片路径（协议 A）时声明。
        返回不可变 frozenset（T32 缓存化）。
        """
        with self._lock:
            self._ensure_aggregates_locked()
            return self._agg_provides_image

    @turns.reader
    def group_map(self) -> Dict[str, List[ToolRegistration]]:
        """按展示分组聚合（权限卡片用）。保持注册顺序，组内危险工具在前。"""
        groups: Dict[str, List[ToolRegistration]] = {}
        with self._lock:
            for reg in self._tools.values():
                groups.setdefault(reg.display_group, []).append(reg)
        for tools in groups.values():
            tools.sort(key=lambda r: 0 if r.danger == DANGER_DANGEROUS else 1)
        return groups

    @turns.reader
    def tools_in_group(self, group: str) -> frozenset:
        """返回指定展示分组内的全部工具名（插件注册时声明的 group）。

        供主程序各消费点（文件写入组判定/审查白名单/统计）复用，
        避免 group 名散落为硬编码工具名集合。
        返回不可变 frozenset（T32 缓存化）；空分组返回空集。
        """
        with self._lock:
            self._ensure_aggregates_locked()
            return self._agg_by_group.get(group, frozenset())

    @turns.reader
    def keep_in_content_tools(self) -> frozenset:
        """始终展示在正文的工具名集合（消息卡片正文/工具区分区用）。

        纯参数派生：注册时显式声明 keep_in_content=True（如 write/edit/multi_edit、
        subagent_para、question）。不做 group/语义标记隐式推断——
        语义键（interactive/subagent_task）另有消费点，借用会误触发其他流程。
        返回不可变 frozenset（T32 缓存化）。
        """
        with self._lock:
            self._ensure_aggregates_locked()
            return self._agg_keep_content

    @turns.reader
    def dangerous_tools(self) -> frozenset:
        """全部危险工具名。返回不可变 frozenset（T32 缓存化）"""
        with self._lock:
            self._ensure_aggregates_locked()
            return self._agg_dangerous

    @turns.reader
    def safe_tools(self) -> frozenset:
        """全部安全工具名。返回不可变 frozenset（T32 缓存化）"""
        with self._lock:
            self._ensure_aggregates_locked()
            return self._agg_safe

    # ========== 作用域过滤（按 agent 可用工具） ==========

    # ========== Schema 过滤器（对话前裁剪发给 LLM 的工具列表）==========

    def register_schema_filter(self, owner: str, fn: Callable) -> None:
        """注册 schema 过滤器（同 owner 覆盖）。

        fn(schemas: List[Dict], ctx: Dict) -> List[Dict]：返回裁剪后的 schema 列表
        （可原地过滤返回子序列，也可返回原列表表示不干预）。
        """
        if not callable(fn):
            raise TypeError("schema filter 必须可调用")
        stage = getattr(self._stage, "filters", None)
        if stage is not None and owner == stage[0]:
            stage[1][owner] = fn
            return
        with self._lock:
            self._schema_filters[owner] = fn

    def unregister_schema_filter(self, owner: str, *, expected: Callable | None = None) -> None:
        """按实例撤销时只移除原回调，旧代清理不得删掉同名新过滤器。"""
        stage = getattr(self._stage, "filters", None)
        if stage is not None and owner == stage[0]:
            if expected is None or stage[1].get(owner) is expected:
                stage[1].pop(owner, None)
                return
        with self._lock:
            if expected is None or self._schema_filters.get(owner) is expected:
                self._schema_filters.pop(owner, None)

    @turns.reader
    def apply_schema_filters(self, schemas: List[Dict[str, Any]], ctx: Optional[Dict[str, Any]] = None) -> List[Dict]:
        """依次应用全部过滤器；单个过滤器异常时跳过（不拖垮工具下发）。"""
        with self._lock:
            if not self._schema_filters:
                return schemas
            filters = self._schema_filters.copy()
        current = schemas
        for owner, fn in filters.items():
            try:
                result = fn(current, dict(ctx or {}))
                if isinstance(result, list):
                    current = result
            except Exception as e:
                logger.warning(f"[ToolRegistry] schema 过滤器 {owner} 执行失败，已跳过: {e}")
        return current

    # ========== 缓存失效钩子 ==========

    def on_change(self, listener: Callable[[int], None]) -> None:
        """注册变更监听（schema 缓存失效 / UI 刷新）。返回后立即以当前版本回调一次。

        bound method 监听者以弱引用持有：监听者对象销毁后引用自动失效，不会发生
        「已销毁对象持续接收回调」的泄漏；需要主动解除时调用 off_change。
        """
        self.subscribe(listener)

    def subscribe(self, listener: Callable[[int], None]) -> Callable[[], None]:
        """清理函数只持有订阅标识，同一回调重复注册可独立撤销。"""
        token = object()
        owner = weakref.ref(self)
        entry = _to_listener_ref(listener)
        with self._lock:
            self._listeners[token] = entry
        try:
            listener(self._version)
        except Exception as e:
            logger.warning(f"[ToolRegistry] 变更监听回调失败: {e}")

        def unsubscribe():
            if (registry := owner()) is not None:
                with registry._lock:
                    registry._listeners.pop(token, None)

        return unsubscribe

    def off_change(self, listener: Callable[[int], None]) -> None:
        """解除变更监听（不存在 / 已随对象销毁自动失效时静默忽略）。"""
        target = _to_listener_ref(listener)
        with self._lock:
            for token, ref in self._listeners.copy().items():
                if _same_listener(ref, target):
                    self._listeners.pop(token, None)

    @contextmanager
    def notify_batch(self):
        """批量变更上下文：期内多次 register/unregister 合并为一次变更通知。

        热重载全量重扫（先注销全部工具再全量重注册）会产生几十次变更，
        若逐次 notify 会让 UI 重建/缓存失效反复排队。批量上下文把通知
        压成一次：恢复计数归零时若有变更标记立即补发。可嵌套。

        用法::
            with registry.notify_batch():
                registry.register(...)
                registry.register(...)
        """
        self.suspend_notify()
        try:
            yield
        finally:
            self.resume_notify()

    def suspend_notify(self) -> None:
        """挂起变更通知（可嵌套，配合 resume_notify 使用）"""
        with self._lock:
            self._notify_suspend += 1

    def resume_notify(self) -> None:
        """恢复变更通知；挂起计数归零且期间发生过变更时补发一次。

        ★ 并发安全：flush 决策（清 pending + 版本/监听快照）与计数操作
        原子完成于锁内，回调在锁外执行——避免另一线程在回调前重新挂起
        导致"已清 pending 但通知被吞"的延迟语义错位。
        """
        with self._lock:
            if self._notify_suspend <= 0:
                return
            self._notify_suspend -= 1
            if self._notify_suspend != 0 or not self._notify_pending:
                return
            self._notify_pending = False
            version = self._version
            refs = self._listeners.copy()
        self._dispatch_notify(version, refs)

    def _notify_change(self) -> None:
        with self._lock:
            if self._notify_suspend > 0:
                # 挂起中：只记标记，不发通知（resume 计数归零时补发一次）
                self._notify_pending = True
                return
            version = self._version
            refs = self._listeners.copy()
        self._dispatch_notify(version, refs)

    def _dispatch_notify(self, version: int, refs: dict[object, Any]) -> None:
        """锁外执行变更通知（回调不应持 registry 锁，避免阻塞 register/unregister）。"""
        dead = []
        for token, ref in refs.items():
            listener = _from_listener_ref(ref)
            if listener is None:
                dead.append(token)
                continue
            try:
                listener(version)
            except Exception as e:
                logger.warning(f"[ToolRegistry] 变更监听回调失败: {e}")
        if dead:
            with self._lock:
                for token in dead:
                    self._listeners.pop(token, None)


def _classify_fallback(tool_name: str) -> str:
    """builtin 源未声明 danger 时的兜底分类（registry 空时无法查表，按危险关键词启发式）。

    [deprecated] 当前无生产调用方（全部工具经插件代理注册且强制声明 danger），
    仅保留供 builtin 种子路径/安全护栏使用。
    """
    dangerous_hint = (
        "write",
        "edit",
        "multi_edit",
        "bash",
        "exec",
        "kill",
        "remove",
        "delete",
        "upload",
        "mouse",
        "keyboard",
        "subagent",
        "todowrite",
        "background_task",
    )
    base = tool_name
    if tool_name.startswith("mcp__"):
        parts = tool_name.split("__", 2)
        base = parts[2] if len(parts) > 2 else tool_name
    return DANGER_DANGEROUS if base in dangerous_hint else DANGER_SAFE
