# -*- coding: utf-8 -*-
"""
服务商注册表（ProviderRegistry）— 服务商插件化的数据与逻辑中枢。

「万物为插件」理念下，所有服务商信息（icon / API URL / 默认参数 / 模型列表 /
models.dev 映射 / family 能力 / 用量查询额外字段 / 余额查询 / 套餐用量查询）
全部由 providers 插件声明，主程序不再硬编码任何服务商。

插件约定（与 tools 插件对称）：
- 文件位置：`plugins/<name>/providers/<provider>.py`
- 每个文件暴露 `register(registry)` 函数，内部调用 registry.register(ProviderDef(...))
  或 registry.define(name=..., icon=..., api_url=..., ...)
- 由 plugins/model_backend/loaders/provider_loader.py 负责扫描 + 热重载（本模块只持有注册数据）

聚合视图（替代原 constants.py 各硬编码常量）：
- provider_models()            ← PROVIDER_MODELS
- icon_map()                   ← PROVIDER_ICONS
- default_config(name)         ← FREE_PROVIDERS[name]
- quota_exclude_keys()         ← QUOTA_EXCLUDE_KEYS
- models_dev_map()             ← MODELS_DEV_PROVIDER_MAP
- family_capabilities(family)  ← PROVIDER_CAPABILITIES[family]
- get_merged_provider_models() ← constants.get_merged_provider_models（含 models.dev 合并）
- balance_fetch(name, config)  ← BALANCE_APIS 请求+解析逻辑
- coding_plan_fetch(name, ...) ← coding_plan_fetcher 注册表
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional

from loguru import logger

from drifox_zero import turns

from ..core.modelmeta.model_catalog import recent_models

if TYPE_CHECKING:
    from drifox_zero.capabilities.scope import PluginScope

# ============================================================
# 数据类
# ============================================================


@dataclass
class QuotaField:
    """套餐用量查询额外配置字段（仅用于用量查询，不进入模型参数/API 请求）。

    对应服务商配置中除 API_KEY 外的附加凭据，
    如 OpenCode 的 server_id/cookie/workspace_id、火山的 csrf_token 等。
    """

    key: str  # 存储到服务商配置的字段名（如 "server_id"）
    label: str  # UI 显示名（如 "Server ID:"）
    placeholder: str = ""  # 输入框占位提示


@dataclass
class ProviderDef:
    """一个服务商插件的完整定义（数据 + 可选查询逻辑）"""

    name: str  # 服务商唯一名（历史 FREE_PROVIDERS key，如 "DeepSeek"）
    icon: str = ""  # 图标 key（历史 PROVIDER_ICONS 值；亦为插件 icons/ 目录下的文件名）
    icon_dir: str = ""  # 插件自带深色图标目录（绝对路径；空 → 渲染回退主程序 qrc 资源）
    icon_dir_light: str = ""  # 插件自带浅色图标目录（主题感知；空 → 回退深色/qrc）
    api_url: str = ""  # 默认 API URL
    # 可选 API URL 预设列表（UI 下拉框候选；空 → 由 api_url 单条兜底，
    # 取值统一走 plugins.qt_frontend.utils.provider_ui_meta.get_preset_urls）
    preset_urls: List[str] = field(default_factory=list)
    auth_type: str = "bearer"  # 认证方式：bearer / bce / none / anthropic
    capability_type: str = "chat"  # 能力类型：chat / image_generation / video_generation /
    # speech_generation / speech_recognition …；插件自由标注。
    # 约定全小写，比较为精确匹配（无 lower 归一），大小写不同即视为不同能力
    default_model: str = ""  # 默认模型名（"模型名称"）
    default_params: Dict[str, Any] = field(default_factory=dict)  # 其他默认参数（温度/最大Token/思考模式…）
    register_url: str = ""  # 获取 API Key 的地址（"获取地址"）
    models: List[str] = field(default_factory=list)  # 模型列表（PROVIDER_MODELS）
    models_dev_id: str = ""  # models.dev provider id（MODELS_DEV_PROVIDER_MAP 值）
    family: str = ""  # 能力族（detect_provider_family 返回值，如 "deepseek"）
    capabilities: Dict[str, Any] = field(default_factory=dict)  # family 能力覆盖（PROVIDER_CAPABILITIES 条目）
    # per-model 能力声明（model_id → caps dict，条目同 MODEL_CAPABILITIES）。
    # 服务商对自家模型在自家网关下的权威声明，优先级最高（高于 models.dev）：
    # 网关限额常与官方 API 不同（如 CodeBuddy 的 claude-opus-4.8 为 400K/131K，
    # 与 anthropic 官方 1M/128K 各自成立）。键按 llm_config["模型名称"] 精确匹配
    # （strip 后全等，大小写敏感与 MODEL_CAPABILITIES 一致）。
    model_capabilities: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    extra_quota_fields: List[QuotaField] = field(default_factory=list)  # 用量查询额外字段
    # 余额查询 fetcher：签名 (config: dict) -> {"balance":float,"currency":str,"provider":str}
    #   或 {"hide":True,"provider":str,"tooltip":str|省略} | None
    balance_fetcher: Optional[Callable[[Dict[str, Any]], Optional[Dict[str, Any]]]] = None
    # 套餐用量 fetcher：签名 (config: dict) -> {"rolling":...,"weekly":...,"monthly":...} | None
    coding_plan_fetcher: Optional[Callable[[Dict[str, Any]], Optional[Dict[str, Any]]]] = None
    # 缓存 usage 语义声明（空=自动检测；详见 CacheHitRateTracker）：
    #   "openai"                → prompt_tokens 已含 cached_tokens
    #   "anthropic"             → input_tokens 与缓存三段并列
    #   "prompt_excludes_cache" → OpenAI 字段名但 prompt_tokens 不含 cached_tokens
    usage_semantics: str = ""
    # 缓存 usage 自定义解析钩子：签名 (usage: dict|对象, model: str) -> 标准 dict | None
    # 标准 dict 键：prompt_tokens/completion_tokens/cached_tokens/
    #   cache_creation_5m/cache_creation_1h/input_includes_cache(bool)
    # 返回 None → 回退内置解析。非标 usage 字段的 provider 用它接入缓存统计。
    usage_normalizer: Optional[Callable[[Any, str], Optional[Dict[str, Any]]]] = None

    # ── 便捷属性 ────────────────────────────────────────────

    @property
    def source(self) -> str:
        """注册来源标记（loader 注入，用于热重载清理）"""
        return self._source or ""

    @source.setter
    def source(self, value: str):
        self._source = value

    def to_default_config(self) -> Dict[str, Any]:
        """转成历史 FREE_PROVIDERS[name] 风格的默认配置 dict。

        服务商编辑卡预置表单等依赖此形态，保证兼容。
        """
        cfg: Dict[str, Any] = {
            "API_URL": self.api_url,
            "API_KEY": "",
            "模型名称": self.default_model,
            "认证方式": self.auth_type,
        }
        cfg.update(self.default_params)
        if self.register_url:
            cfg["获取地址"] = self.register_url
        return cfg


# ============================================================
# 通用 fetcher 工厂
# ============================================================

# 余额响应解析的常见路径模板："auto" 表示按层级自动尝试


def make_bearer_balance_fetcher(
    url: str,
    balance_key: str,
    currency: str = "¥",
) -> Callable[[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """生成"Authorization: Bearer <API_KEY>" 型余额查询 fetcher。

    Args:
        url: 余额查询接口
        balance_key: 余额字段名（优先层：data.balance_infos[0][key] → data.data[key] → data[key]）
        currency: 货币符号
    """

    def _fetch(config: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        import requests

        api_key = (config.get("API_KEY", "") or "").strip()
        if not api_key:
            return None
        try:
            resp = requests.get(url, headers={"Authorization": f"Bearer {api_key}"}, timeout=10)
        except Exception:
            return {"hide": True}
        if resp.status_code != 200:
            return {"hide": True, "tooltip": f"余额查询失败 (HTTP {resp.status_code})"}
        try:
            data = resp.json()
        except Exception:
            return {"hide": True, "tooltip": "余额查询异常: 响应不是 JSON"}
        result = _extract_balance_value(data, balance_key)
        if result is None:
            return {"hide": True}
        return {"balance": float(result), "currency": currency}

    return _fetch


def _extract_balance_value(data: Any, key: str) -> Optional[Any]:
    """按常见响应层级提取余额字段值。

    依次尝试：
    1. data.balance_infos[0][key]   （DeepSeek 形态）
    2. data.data[key]               （SiliconFlow 形态）
    3. data[key]
    """
    if isinstance(data, dict):
        infos = data.get("balance_infos")
        if isinstance(infos, list) and infos and isinstance(infos[0], dict):
            v = infos[0].get(key)
            if v not in (None, ""):
                return v
        sub = data.get("data")
        if isinstance(sub, dict):
            v = sub.get(key)
            if v not in (None, ""):
                return v
        v = data.get(key)
        if v not in (None, ""):
            return v
    return None


# ============================================================
# 注册表（单例）
# ============================================================


class ProviderRegistry:
    """服务商注册表（全局单例，风格对齐 PluginManager.get_instance）"""

    _instance: Optional["ProviderRegistry"] = None

    @classmethod
    def get_instance(cls) -> "ProviderRegistry":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def __init__(self):
        self._providers: Dict[str, ProviderDef] = {}
        # 按定义的对象身份关联入口，覆盖某个名字时同文件的其它定义可能仍然生效。
        self._entry_scopes: dict[PluginScope, dict[str, ProviderDef]] = {}
        self._lock = threading.RLock()
        self._warmup_done = False
        # 加载中状态 + 完成事件：warmup 已投递后台线程（deferred register_async），
        # 与主线程消费方并发时由 ensure_loaded 等待加载方收尾，绝不读到半成品
        self._loading = False
        self._loading_thread = None  # 加载者线程 ident：同线程递归时放行（见 ensure_loaded）
        self._load_done = threading.Event()
        # perf: (#6a) 就绪回调链：消费方未就绪时挂回调代替硬等，就绪后 fire 补刷
        self._ready_listeners: List[Callable[[], None]] = []
        self._ready_fired = False
        # 内置 family 兜底（仅用于没有任何插件声明该 family 时，如自定义服务商）。
        # custom 不是"服务商"，而是通用默认能力，不属于可迁移的服务商硬编码。
        self._builtin_family_capabilities: Dict[str, Dict[str, Any]] = {
            "custom": {
                "context_limit": 200000,
                "max_output_tokens": 8192,
                "absolute_limit": 65536,
                "supports_vision": False,
                "supports_thinking": False,
                "thinking_param": None,
            }
        }

    # ── 懒加载预热 ─────────────────────────────────────────

    def ensure_loaded(self) -> None:
        """确保服务商插件已加载（幂等 + 线程安全）。

        warmup 由 deferred 队列投递后台线程（register_async），与消费方并发：
        跨线程已有加载者在跑时等它收尾再返回（不读到半成品）；同线程递归
        （加载路径内经 get/names/all 回环）直接放行读当前已注册内容。
        启动早期任何
        读取入口都需先走本方法触发一次插件扫描；backend 的显式 warmup 也被去重。
        早期扫描可能整体空转（Settings 启停白名单尚未由 PluginManager
        补录新插件 → load_providers 全部跳过），此时不算完成，
        复位标志允许后续调用（如 backend warmup）重试。
        """
        if self._warmup_done:
            return
        with self._lock:
            if self._warmup_done:
                return
            if self._loading:
                if self._loading_thread == threading.get_ident():
                    # 同线程递归：加载路径内调 get/names/all 回环到本方法。
                    # 等自己必死锁，放行读当前已注册内容（旧「先置位后加载」语义）
                    return
                wait_event = self._load_done
            else:
                self._loading = True
                self._loading_thread = threading.get_ident()
                self._load_done.clear()
                wait_event = None
        if wait_event is not None:
            # 加载方 finally 必 set；超时上限防极端慢 import 挂死调用线程，
            # 超时后本次读到部分数据，下次调用自动重试
            wait_event.wait(timeout=60.0)
            return
        fire_ready = False
        try:
            from ..loaders.provider_loader import warmup_providers

            loaded = warmup_providers()
            if any(loaded.values()):
                with self._lock:
                    self._warmup_done = True
                fire_ready = True
            # 零注册 ≠ 正常完成：多为白名单未就绪的早期空转，允许重试
            # （load_providers 同名保护幂等，重复扫描无副作用）。
            # perf: (#6a) 空转分支不 fire：后续重试还会触发，保持等待侧挂起
        except Exception as e:
            logger.warning(f"[ProviderRegistry] 服务商插件懒加载失败: {e}")
            # perf: (#6a) 异常 = 本次终态，fire 让消费方走空表兜底，
            # 保证模型状态属性就位（避免 _current_provider_name 直读点 AttributeError）
            fire_ready = True
        finally:
            self._load_done.set()
            with self._lock:
                self._loading = False
                self._loading_thread = None
            # perf: (#6a) 成败都 fire（空转除外）：一次性 + 清空列表幂等，
            # 锁外逐个调用（回调会 emit Qt 信号，持锁会死锁）
            if fire_ready:
                self._fire_ready()

    # perf: (#6a) ── 就绪回调（消费方挂回调代替硬等）──

    def editor_choices_v1(self) -> dict:
        """Read one in-memory generation. Never join a cold loader on the UI thread."""
        with self._lock:
            names = sorted(self._providers)
            kinds = {str(p.capability_type or "chat").strip() for p in self._providers.values()}
            ready = self._warmup_done
        return {
            "version": 1,
            "ready": ready,
            "names": names,
            "capabilities": ["chat", *sorted(kinds - {"", "chat"})],
        }

    def is_ready(self) -> bool:
        """provider 插件是否已完成有效加载（锁内读，线程安全）"""
        with self._lock:
            return self._warmup_done

    def add_ready_listener(self, fn: Callable[[], None]) -> None:
        """注册就绪回调；已 fire 过则立即同步执行（锁外，语义完备）"""
        with self._lock:
            if self._ready_fired:
                pass
            else:
                self._ready_listeners.append(fn)
                return
        fn()

    def _fire_ready(self) -> None:
        """一次性触发全部就绪回调（幂等；锁外逐个调用）"""
        with self._lock:
            if self._ready_fired:
                return
            self._ready_fired = True
            listeners = self._ready_listeners
            self._ready_listeners = []
        for fn in listeners:
            try:
                fn()
            except Exception:
                logger.exception("[ProviderRegistry] ready listener 执行失败")

    # ── 注册 / 查询 ─────────────────────────────────────────

    def register(self, provider: ProviderDef, source: str = "", *, replace: ProviderDef | None = None) -> bool:
        """注册一个服务商定义，返回是否注册成功。

        同名服务商已注册时不覆盖（先注册者优先，与 tools 的同名保护一致）。
        跨根覆盖只允许替换已核实的同名对象，不删除同一来源的其它服务商。
        """
        with self._lock:
            if self._providers.get(provider.name) is not replace:
                logger.warning(f"[ProviderRegistry] 服务商「{provider.name}」已注册，跳过重复注册 (source={source})")
                return False
            # 系统和用户插件统一处理。仅在默认型号被精简时改用本插件的可选型号。
            if provider.models:
                original = provider.models
                provider.models = recent_models(original)
                if provider.default_model in original and provider.default_model not in provider.models:
                    provider.default_model = provider.models[0]
            provider.source = source
            self._providers[provider.name] = provider
            logger.debug(f"[ProviderRegistry] 已注册服务商: {provider.name} (source={source})")
            return True

    def peek(self, name: str) -> ProviderDef | None:
        """只查现有定义，不从注册路径触发懒加载。"""
        with self._lock:
            return self._providers.get(name)

    def snapshot(self) -> dict[str, ProviderDef]:
        """加载器使用当前注册快照，不在扫描锁内触发懒加载。"""
        with self._lock:
            return self._providers.copy()

    @classmethod
    def stage_reload(cls, source: str, before: dict[str, ProviderDef], retained: set[str]) -> ProviderRegistry:
        """候选注册表独立处理同名保护，读者继续使用原表。复用条目不重新赋值。"""
        candidate = cls()
        candidate._warmup_done = True
        candidate._providers = {n: p for n, p in before.items() if p.source != source or n in retained}
        return candidate

    def publish_reload(self, source: str, before: dict[str, ProviderDef], candidate: ProviderRegistry) -> None:
        """只发布目标插件的改动。目标或即将被覆盖的名字被并发修改时放弃本次发布。"""
        owned = {n for n, p in before.items() if p.source == source}
        incoming = {n: p for n, p in candidate.snapshot().items() if p.source == source}
        with self._lock:
            current = {n for n, p in self._providers.items() if p.source == source}
            affected = owned | incoming.keys()
            if current != owned or any(self._providers.get(n) is not before.get(n) for n in affected):
                raise RuntimeError(f"{source} 重载期间服务商注册发生变化")
            # 新插件首次跨根覆盖时也会替换旧定义，原有会话仍需保留旧入口。
            if any(n in before and incoming.get(n) is not before[n] for n in affected):
                snapshot = turns.preserve_registry(self, ("_providers", "_entry_scopes"))
                if snapshot is not None:
                    snapshot._warmup_done = True
            # 保留未删除名字的相对位置，避免改变同族服务商声明的覆盖顺序。
            self._providers = {n: p for n, p in self._providers.items() if n not in owned or n in incoming} | incoming

    def reconcile_entry_scopes(
        self, pending: dict[PluginScope, dict[str, ProviderDef]]
    ) -> tuple[list[PluginScope], list[PluginScope]]:
        """按最终发布结果核对入口，锁内只撤销许可，插件清理和初始化交给加载器。"""
        retired, published = [], []
        with self._lock:
            self._entry_scopes.update(pending)
            snapshots = None
            for scope, entries in tuple(self._entry_scopes.items()):
                live = {k: v for k, v in entries.items() if self._providers.get(k) is v}
                if not live and not scope.closed and entries:
                    # 同一批发布只需查一次历史表，实际保留期限仍按每个入口分别判断。
                    if snapshots is None:
                        snapshots = turns.snapshots(self)

                    def uses_entry(table, definitions=entries):
                        return any(table._providers.get(k) is v for k, v in definitions.items())

                    if any(map(uses_entry, snapshots)):
                        del self._entry_scopes[scope]
                        turns.retire_when_unused(self, uses_entry, scope.close)
                        continue
                if scope.closed or not live:
                    del self._entry_scopes[scope]
                    scope.closed = True
                    retired.append(scope)
                else:
                    self._entry_scopes[scope] = live
                    if scope in pending:
                        published.append(scope)
        return retired, published

    def clear_source(self, source: str) -> None:
        """卸载指定来源注册的全部服务商（热重载时清理旧版本）"""
        with self._lock:
            for table in turns.snapshots(self):
                for scope, entries in tuple(table._entry_scopes.items()):
                    if any(entry.source == source for entry in entries.values()):
                        # 同一入口的定义都来自同一插件。快照的入口表也要释放对旧定义的引用。
                        del table._entry_scopes[scope]
                        if scope not in self._entry_scopes:
                            scope.closed = True
                table._providers = {n: p for n, p in table._providers.items() if p.source != source}
            for name in [n for n, p in self._providers.items() if p.source == source]:
                del self._providers[name]
                logger.debug(f"[ProviderRegistry] 已卸载服务商: {name} (source={source})")

    def provider_sources(self) -> List[str]:
        """全部插件来源标记（去重排序，热重载全量重建时逐个清理用）"""
        with self._lock:
            return sorted({p.source for p in self._providers.values() if p.source.startswith("plugin:")})

    @turns.reader
    def get(self, name: str) -> Optional[ProviderDef]:
        self.ensure_loaded()
        with self._lock:
            return self._providers.get(name)

    @turns.reader
    def names(self) -> List[str]:
        self.ensure_loaded()
        with self._lock:
            return sorted(self._providers.keys())

    @turns.reader
    def all(self) -> List[ProviderDef]:
        self.ensure_loaded()
        with self._lock:
            return list(self._providers.values())

    # ── 聚合视图（替代 constants 硬编码）────────────────────

    @turns.reader
    def capability_types(self) -> List[str]:
        """已注册的非 chat 能力类型，去重排序。用于服务商墙动态分组与编辑卡下拉。"""
        self.ensure_loaded()
        with self._lock:
            values = {str(p.capability_type or "chat").strip() for p in self._providers.values()}
        values.discard("chat")
        values.discard("")
        return sorted(values)

    @turns.reader
    def provider_models(self) -> Dict[str, List[str]]:
        """所有服务商的模型列表（PROVIDER_MODELS 替代）"""
        self.ensure_loaded()
        with self._lock:
            return {name: list(p.models) for name, p in self._providers.items() if p.models}

    @turns.reader
    def icon_map(self) -> Dict[str, str]:
        """服务商 → 图标 key（PROVIDER_ICONS 替代）"""
        with self._lock:
            return {name: p.icon for name, p in self._providers.items() if p.icon}

    def get_icon_dir(self, name: str) -> str:
        """服务商插件的深色图标目录（绝对路径），无则返回空串"""
        p = self.get(name)
        return p.icon_dir if p else ""

    def get_icon_dir_light(self, name: str) -> str:
        """服务商插件的浅色图标目录（绝对路径），无则返回空串"""
        p = self.get(name)
        return p.icon_dir_light if p else ""

    def default_config(self, name: str) -> Optional[Dict[str, Any]]:
        """服务商默认配置 dict（FREE_PROVIDERS[name] 替代），不存在返回 None"""
        p = self.get(name)
        return p.to_default_config() if p else None

    @turns.reader
    def quota_exclude_keys(self) -> "frozenset[str]":
        """全部服务商用量查询额外字段 key 集合（QUOTA_EXCLUDE_KEYS 替代）"""
        keys = set()
        with self._lock:
            for p in self._providers.values():
                for f in p.extra_quota_fields:
                    keys.add(f.key)
        return frozenset(keys)

    @turns.reader
    def models_dev_map(self) -> Dict[str, str]:
        """服务商 → models.dev provider id（MODELS_DEV_PROVIDER_MAP 替代）"""
        self.ensure_loaded()
        with self._lock:
            return {name: p.models_dev_id for name, p in self._providers.items() if p.models_dev_id}

    @turns.reader
    def family_capabilities(self, family: str) -> Dict[str, Any]:
        """family 能力（PROVIDER_CAPABILITIES 替代）。

        聚合所有声明该 family 的服务商能力的并集（后注册覆盖同名字段）；
        无任何插件声明时回退内置 custom 兜底。
        读路径兜底 ensure_loaded：历史调用方（provider_profile 等）可能早于
        backend warmup 触发，不预热会拿到空聚合（如 session_header 丢失）。
        """
        self.ensure_loaded()
        merged: Dict[str, Any] = {}
        with self._lock:
            for p in self._providers.values():
                if p.family == family and p.capabilities:
                    merged.update(p.capabilities)
        if merged:
            return merged
        return dict(self._builtin_family_capabilities.get(family, self._builtin_family_capabilities["custom"]))

    def get_merged_provider_models(self) -> Dict[str, List[str]]:
        """PROVIDER_MODELS 与 models.dev 动态数据的合并结果（constants 同名函数替代）。

        插件优先，动态模型按服务商追加、去重。合并后统一按系列保留近两代。
        同步失败或禁用时，回退到插件模型。
        """
        static = self.provider_models()
        try:
            from ..core.modelmeta import models_dev_sync as model_catalog

            dynamic = model_catalog.get_dynamic_models()
            dynamic_providers = dynamic.provider_models
        except Exception:
            # 同步模块异常时不影响主程序，直接回退到插件模型
            return static

        # 注册时已精简静态目录，provider_models() 返回独立列表，仅有新增型号时才需再次筛选。
        for provider_name, models in static.items():
            dynamic_models = dynamic_providers.get(provider_name)
            if not dynamic_models:
                continue
            original_count = len(models)
            seen_lower = {m.strip().lower() for m in models}
            for model in dynamic_models:
                key = model.strip().lower()
                if key and key not in seen_lower:
                    models.append(model)
                    seen_lower.add(key)
            if len(models) != original_count:
                static[provider_name] = recent_models(models)
        return static

    # ── 查询执行（余额 / 套餐用量）─────────────────────────

    def has_balance_support(self, name: str) -> bool:
        p = self.get(name)
        return bool(p and p.balance_fetcher)

    def balance_fetch(self, name: str, config: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """执行余额查询（fetcher 由插件提供），无支持返回 None"""
        p = self.get(name)
        if not p or not p.balance_fetcher:
            return None
        return p.balance_fetcher(dict(config or {}))

    def has_coding_plan_support(self, provider_name: str) -> bool:
        """该服务商（或其同 source 插件）是否注册了套餐用量获取器"""
        return self._resolve_coding_plan_fetcher(provider_name) is not None

    @turns.reader
    def _resolve_coding_plan_fetcher(self, provider_name: str) -> Optional[Callable]:
        """按服务商名精确匹配，回退按 family 前缀匹配"""
        p = self.get(provider_name)
        if p and p.coding_plan_fetcher:
            return p.coding_plan_fetcher
        with self._lock:
            for defn in self._providers.values():
                if defn.coding_plan_fetcher and defn.family and defn.family in provider_name:
                    return defn.coding_plan_fetcher
        return None

    def coding_plan_fetch(self, provider_name: str, config: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """执行套餐用量查询（同步，可能阻塞网络），无获取器返回 None"""
        fetcher = self._resolve_coding_plan_fetcher(provider_name)
        if fetcher is None:
            return None
        return fetcher(dict(config or {}))


ProviderRegistryInstance = ProviderRegistry.get_instance


def get_registry() -> ProviderRegistry:
    """获取全局注册表实例（延迟初始化，供消费方统一入口）"""
    return ProviderRegistry.get_instance()
