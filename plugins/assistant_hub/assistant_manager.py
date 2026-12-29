# -*- coding: utf-8 -*-
"""assistant_manager.py — 助手管理（参考 OpenHanako core/agent.ts / server/routes/agents.ts）

提供 AssistantManager 单例，负责：
1. 助手 CRUD（创建 / 列表 / 删除 / 主助手 / 排序 / 切换）
2. 助手元数据读写（assistant.yaml）
3. 人格注入（identity_and_persona：只拼 personas/<yuan>/persona.md 基底；
   人格由 PersonaRegistry 管理，新增人格走 persona-creator 技能）
4. 头像管理（avatars/assistant.{png,jpg,webp,svg}）
5. 人工提示（pinned.md，SessionStart 注入会话消息）
6. 三层记忆（按助手与工作目录隔离）：
   - 全局记忆  <aid_dir>/MEMORY.md（跨项目）
   - 项目记忆  {workdir}/.drifox/memory/<aid>/MEMORY.md
   - 执行日志  同目录 YYYY-MM-DD.md，整理后仍可回查
   - 静态说明走 BuildSystemPrompt，快照走 SessionStart，按需补充走 PreUserMessage
   - 写入走 memory_read / memory_write 专用工具（模型自主写，无后台管线）

AssistantManager 与 AgentManager 解耦：
- 不修改 /plugins/system/agents/*.md
- 不修改 AgentManager 既有行为
- 通过 register_assistant_agent() 派生一个动态 agent（name = "assistant_<id>"，
  mode=subagent）注入 AgentManager。

存储根目录：<app_data_dir>/assistant_hub/<assistant_id>/
"""

from __future__ import annotations

import json
import re
import shutil
import sys
import threading
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from functools import wraps
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import yaml
from loguru import logger


# 复用项目里 yaml 加载的兼容写法：safe_load + 失败兜底 {}
def _caps(cap_id):
    """取某能力（无 ctx 场景统一走 sdk 的 caps_for，host 由宿主解析）。"""
    from drifox_zero.sdk import caps_for

    return caps_for(cap_id)


def _safe_yaml_load(text: str) -> Dict[str, Any]:
    try:
        loaded = yaml.safe_load(text)
        return loaded if isinstance(loaded, dict) else {}
    except Exception:
        return {}


def _yaml_dump(data: Dict[str, Any]) -> str:
    """统一 yaml 写出风格：utf-8，无 None 字段，allow_unicode 不转义中文"""
    cleaned = {k: v for k, v in data.items() if v is not None}
    return yaml.safe_dump(
        cleaned,
        allow_unicode=True,
        sort_keys=False,
        default_flow_style=False,
        width=120,
    )


# ────────────────────────────────────────────────────────────────────
# 元数据 dataclass
# ────────────────────────────────────────────────────────────────────


@dataclass
class Assistant:
    """助手元数据（与磁盘 assistant.yaml 一一对应）

    字段取值遵循 openhanako 的最小可用集合，未设置时回落到 builtin default。
    """

    id: str
    name: str = ""
    yuan: str = "build"  # 体系（openhanako 概念：DriFox 这里映射为系统智能体名）
    color: str = "#7C3AED"  # 头像主色
    avatar_path: str = ""  # 相对 avatars/ 的文件路径，空表示内置色块
    primary: bool = False  # 是否主助手
    order: int = 0
    # 是否启用记忆体系（关闭后记忆不注入、memory_write 暂停）
    memory_enabled: bool = True
    # 模型覆盖：空表示继承 yuan
    model: str = ""
    temperature: Optional[float] = None
    steps: Optional[int] = None
    # 对外人格（控制其他 agent 调用本助手时看到的描述）
    public_description: str = ""
    # 经验体系（recall/record_experience 工具自主维护）：默认关闭
    experience_enabled: bool = False
    # 项目笔记（AGENTS.md）注入开关：主智能体按此开关控制；子智能体始终注入
    project_notes_enabled: bool = True
    # 项目上下文（项目根目录 + git 状态）注入开关：主智能体按此开关控制；子智能体始终注入
    project_context_enabled: bool = True
    # 项目技能（<项目根>/.drifox/skills/ 自动发现与注入）开关
    project_skills_enabled: bool = True
    # 预置工具档位（控制初始注入的 schema，不影响可用性）：full=全量 / coding=编码 / readonly=仅安全类 / minimal=bash+write+edit / search=仅搜索+中转 / none=无工具
    tool_access: str = "full"
    # 记忆字符上限（UI 可配；<=0 时回落内置默认）
    global_memory_max_chars: int = 4000
    project_memory_max_chars: int = 3000
    # 感性占比（全局记忆分区配额的滑轨，0~100；感性池 = 全局上限 × ratio%）
    memory_tone_ratio: int = 30
    # 对用户的称呼（{{userName}} 模板变量覆盖）：空 = 跟随系统用户名
    user_addressing: str = ""
    # ── 子代理实体字段（与 plugins.conversation_engine.core.conversation.agent.Agent 同名同义）──
    # 角色：primary（只能做主助手）/ subagent（只能被派发）/ all（两者皆可）
    mode: str = "primary"
    # 工具权限：与 Agent.permission 同结构（{"write": "deny", "*": "allow"}）
    permission: Dict[str, Any] = field(default_factory=dict)
    # 执行器声明：None/{kind:builtin} = 内置 LLM 循环；{kind:acp,...} = 外部执行器
    executor: Optional[Dict[str, Any]] = None
    # 创建/更新时间戳
    created_at: str = ""
    updated_at: str = ""

    def to_yaml(self) -> str:
        d = {
            "id": self.id,
            "name": self.name,
            "yuan": self.yuan,
            "color": self.color,
            "avatar_path": self.avatar_path,
            "primary": self.primary,
            "order": self.order,
            "memory_enabled": self.memory_enabled,
            "model": self.model,
            "temperature": self.temperature,
            "steps": self.steps,
            "public_description": self.public_description,
            "experience_enabled": self.experience_enabled,
            "project_notes_enabled": self.project_notes_enabled,
            "project_context_enabled": self.project_context_enabled,
            "project_skills_enabled": self.project_skills_enabled,
            "tool_access": self.tool_access,
            "global_memory_max_chars": self.global_memory_max_chars,
            "project_memory_max_chars": self.project_memory_max_chars,
            "memory_tone_ratio": self.memory_tone_ratio,
            "user_addressing": self.user_addressing,
            "mode": self.mode,
            "permission": self.permission or {},
            "executor": self.executor or {},
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }
        return _yaml_dump(d)

    @classmethod
    def from_yaml(cls, text: str, default_id: str = "") -> "Assistant":
        data = _safe_yaml_load(text)
        if not isinstance(data, dict):
            data = {}
        a = cls(
            id=str(data.get("id") or default_id),
            name=str(data.get("name") or ""),
            yuan=str(data.get("yuan") or "build"),
            color=str(data.get("color") or "#7C3AED"),
            avatar_path=str(data.get("avatar_path") or ""),
            primary=bool(data.get("primary", False)),
            order=int(data.get("order", 0) or 0),
            memory_enabled=bool(data.get("memory_enabled", True)),
            model=str(data.get("model") or ""),
            temperature=data.get("temperature"),
            steps=data.get("steps"),
            public_description=str(data.get("public_description") or ""),
            experience_enabled=bool(data.get("experience_enabled", False)),
            project_notes_enabled=bool(data.get("project_notes_enabled", True)),
            project_context_enabled=bool(data.get("project_context_enabled", True)),
            project_skills_enabled=bool(data.get("project_skills_enabled", True)),
            tool_access=str(data.get("tool_access") or "full"),
            global_memory_max_chars=int(data.get("global_memory_max_chars", 4000) or 0),
            project_memory_max_chars=int(data.get("project_memory_max_chars", 3000) or 0),
            # 旧 yaml 无此字段：直接取默认 30，不把 int(None) 当成 0（否则被 clamp 到 10）
            memory_tone_ratio=int(data.get("memory_tone_ratio", 30) or 30),
            user_addressing=str(data.get("user_addressing") or ""),
            mode=str(data.get("mode") or ("primary" if bool(data.get("primary", False)) else "all")),
            permission=data["permission"] if isinstance(data.get("permission"), dict) else {},
            executor=data.get("executor") if isinstance(data.get("executor"), dict) else None,
            created_at=str(data.get("created_at") or ""),
            updated_at=str(data.get("updated_at") or ""),
        )
        # 旧 yuan 值映射到 v2 persona id（kong→none）
        a.yuan = _MIGRATE_YUAN.get(a.yuan, a.yuan)
        return a

    @classmethod
    def new(cls, name: str, id: Optional[str] = None, mode: str = "primary") -> "Assistant":
        """工厂：创建新助手（生成 id 与时间戳，颜色随机但稳定）。

        ``mode`` 与 Agent.mode 同义：primary（只做主助手）/ subagent（只做子代理）/ all。
        子代理实体走 ``mode="subagent"``，不放头像色块以外的额外状态。
        """
        aid = id or _generate_id(name)
        now = _now_iso()
        return cls(
            id=aid,
            name=name,
            yuan="build",
            mode=mode,
            color=_pick_stable_color(aid),
            avatar_path="",
            primary=False,
            order=0,
            memory_enabled=True,
            model="",
            temperature=None,
            steps=None,
            public_description="",
            project_notes_enabled=True,
            project_context_enabled=True,
            project_skills_enabled=True,
            created_at=now,
            updated_at=now,
        )


# ────────────────────────────────────────────────────────────────────
# 助手运行时上下文（推送至 dynamic agent 时用）
# ────────────────────────────────────────────────────────────────────


# ────────────────────────────────────────────────────────────────────
# 工具函数
# ────────────────────────────────────────────────────────────────────


def _now_iso() -> str:
    from datetime import datetime

    return datetime.utcnow().replace(microsecond=0).isoformat() + "Z"


_ID_SAFE_RE = re.compile(r"[^a-z0-9_-]+")


def _generate_id(name: str) -> str:
    """由中文/英文名生成稳定 id（小写 + 短 hash 兜底重名）"""
    base = _ID_SAFE_RE.sub("-", (name or "").strip().lower()).strip("-")
    if not base:
        base = "assistant"
    short = uuid.uuid5(uuid.NAMESPACE_DNS, name or "assistant").hex[:6]
    return f"{base}-{short}"


def _pick_stable_color(seed: str) -> str:
    """稳定调色板：根据 seed 生成 16 色调色板之一"""
    palette = [
        "#7C3AED",  # violet
        "#DB2777",  # pink
        "#DC2626",  # red
        "#EA580C",  # orange
        "#D97706",  # amber
        "#CA8A04",  # yellow
        "#65A30D",  # lime
        "#16A34A",  # green
        "#059669",  # emerald
        "#0891B2",  # cyan
        "#0284C7",  # sky
        "#2563EB",  # blue
        "#4F46E5",  # indigo
        "#6D28D9",  # purple
        "#9333EA",  # fuchsia
        "#475569",  # slate
    ]
    h = sum(ord(c) for c in seed) if seed else 0
    return palette[h % len(palette)]


def _avatar_supported_exts() -> Tuple[str, ...]:
    return ("png", "jpg", "jpeg", "webp", "svg")


# 旧 yuan 值 → v2 persona id（kong→none；butter/ming 仍为合法内置人格，不迁移）
_MIGRATE_YUAN = {"kong": "none"}

# core 子包加载器缓存（模块名 assistant_hub_core.<key>）
_CORE_MODULES: Dict[str, Any] = {}
_CORE_LOAD_LOCK = threading.RLock()


def _load_core_module(key: str, rel: str):
    """按文件路径加载 plugins/assistant_hub/core/ 下模块并缓存（hook/UI 共享实例语义）。

    mtime 自检：manager 本身随 assistant_hub_manager 模块热重建，但本 dict 缓存
    独立于 sys.modules——文件更新后按 mtime 重新加载，否则 core 改动不生效。
    """
    import importlib.util

    path = Path(__file__).resolve().parent / "core" / rel
    try:
        mtime = path.stat().st_mtime
    except OSError:
        mtime = 0.0
    with _CORE_LOAD_LOCK:
        cached = _CORE_MODULES.get(key)
        if cached is not None and getattr(cached, "_source_mtime", -1.0) >= mtime:
            return cached
        spec = importlib.util.spec_from_file_location(f"assistant_hub_core.{key}", str(path))
        if spec is None or spec.loader is None:
            raise ImportError(f"无法加载 {path}")
        module = importlib.util.module_from_spec(spec)
        # 直接写 sys.modules：模块名前缀 assistant_hub_core. 已在 plugin.json 的
        # module_prefixes 声明（AST 安全网按声明放行 + 热重载按声明 purge）。
        # 早先这里用 sys_modules() 包一层以绕开静态扫描 —— 属规避手法，已纠正。
        sys.modules[f"assistant_hub_core.{key}"] = module
        spec.loader.exec_module(module)
        setattr(module, "_source_mtime", mtime)
        _CORE_MODULES[key] = module
        return module


# ────────────────────────────────────────────────────────────────────
# 对外描述模板（AGENTS.public.md：其他 agent 调用本助手时看到的简介）
# ────────────────────────────────────────────────────────────────────


_BUILTIN_PUBLIC_TEMPLATE = """# {name}

{name} 是一个**通用 AI 助手**。可以聊天、写代码、改文档，并保留本次会话中产生的关键记忆。
"""


# ────────────────────────────────────────────────────────────────────
# AssistantManager
# ────────────────────────────────────────────────────────────────────


def _memory_transaction(method):
    """让需先读后写的操作和同一助手的 journal 提交共用锁。"""

    @wraps(method)
    def locked(self, aid, *args, **kwargs):
        with self._core_entries().transaction(self._assistant_dir(aid)):
            return method(self, aid, *args, **kwargs)

    return locked


class AssistantManager:
    """助手管理器（全局单例）"""

    _instance: Optional["AssistantManager"] = None

    # 会话级临时助手：{session_id: assistant_id}（持久化 _session_overrides.json，
    # 重启后恢复；由 @提及触发，仅影响对应会话的注入身份与开关判断）
    _session_overrides: Dict[str, str] = {}

    # 会话归属映射：{session_id: assistant_id}（持久化 _session_map.json）；
    # 历史会话归属只用于追溯，当前轮读写与 hook 共用 override → 主助手。
    _session_map: Dict[str, str] = {}

    def __init__(self, root_dir: Optional[str] = None):
        self._explicit_root = bool(root_dir)
        self._root: Path = Path(root_dir) if root_dir else self._default_root()
        self._assistants: Dict[str, Assistant] = {}
        self._loaded = False
        # 根目录签名（mtime + assistant.yaml 数量）：技能/脚本直接写盘后据此增量重载
        self._root_sig: Optional[tuple] = None

    # ── 单例 ──

    @classmethod
    def get_instance(cls, root_dir: Optional[str] = None) -> "AssistantManager":
        if cls._instance is None:
            cls._instance = cls(root_dir=root_dir or globals().get("_inherited_data_root"))
        if root_dir:
            cls._instance._explicit_root = True
        if root_dir and Path(root_dir) != cls._instance._root:
            cls._instance._root = Path(root_dir)
            cls._instance._loaded = False
            cls._instance._root_sig = None
        if not cls._instance._loaded:
            cls._instance._load_all()
        return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        """测试/重载用：清空单例"""
        cls._instance = None
        cls._session_overrides = {}
        cls._session_map = {}

    # ── 根目录 ──

    def _default_root(self) -> Path:
        """默认根目录：<app_data_dir>/assistant_hub

        数据根优先经能力池 ``storage.data_dir`` 取（插件不直连主程序内部模块），
        能力未就绪/未授权时退回 sdk 直通，最后兜底用户目录。

        统一 ``resolve()``：开发环境 app_data 是相对路径（``Path('.drifox')``），
        不绝对化会随进程 CWD 漂移——同步 provider 注册的 local_dir 按注册时
        CWD 解析，插件读写按调用时 CWD 解析，两者会分叉到不同目录。
        """
        app_data = ""
        try:
            from drifox_zero.sdk import caps_for

            app_data = str(caps_for("storage.data_dir") or "")
        except Exception:
            app_data = ""
        if not app_data:
            try:
                from drifox_zero.sdk import get_app_data_dir

                app_data = str(get_app_data_dir() or "")
            except Exception:
                app_data = ""
        if not app_data:
            # 兜底：用户目录/.drifox/assistant_hub
            app_data = str(Path.home() / ".drifox")
        return (Path(app_data) / "assistant_hub").resolve()

    @property
    def root(self) -> Path:
        return self._root

    # ── 文件 IO ──

    def subagent_store(self):
        core = _load_core_module("subagents", "subagents.py")
        store = core.SubAgentStore.get_instance(self.root / "subagents")
        store.personas = self.persona_registry
        return store, core

    def _assistant_dir(self, aid: str) -> Path:
        return self._root / aid

    def _yaml_path(self, aid: str) -> Path:
        return self._assistant_dir(aid) / "assistant.yaml"

    def _public_md_path(self, aid: str) -> Path:
        return self._assistant_dir(aid) / "AGENTS.public.md"

    def _pinned_path(self, aid: str) -> Path:
        return self._assistant_dir(aid) / "pinned.md"

    def _avatar_dir(self, aid: str) -> Path:
        return self._assistant_dir(aid) / "avatars"

    def _ensure_dir(self, path: Path) -> None:
        path.mkdir(parents=True, exist_ok=True)

    # ── 加载 ──

    def _load_all(self) -> None:
        """启动时从磁盘扫描全部助手"""
        self._ensure_dir(self._root)
        self._load_session_map()
        self._load_session_overrides()
        try:
            for entry in sorted(self._root.iterdir(), key=lambda p: p.name):
                if not entry.is_dir():
                    continue
                yaml_path = entry / "assistant.yaml"
                if not yaml_path.exists():
                    continue
                try:
                    text = yaml_path.read_text(encoding="utf-8")
                    a = Assistant.from_yaml(text, default_id=entry.name)
                    self._assistants[a.id] = a
                except Exception as e:
                    logger.warning(f"[assistant_hub] 加载 {entry.name} 失败: {e}")
        except FileNotFoundError:
            pass
        if not self._assistants:
            self._seed_defaults()
        self._converge_primary()
        self._loaded = True
        self._root_sig = self._scan_root_sig()
        logger.info(f"[assistant_hub] 已加载 {len(self._assistants)} 个助手")

    def _scan_root_sig(self) -> Optional[tuple]:
        """根目录签名：mtime + 助手 yaml 数量。"""
        try:
            return (self._root.stat().st_mtime, sum(1 for _ in self._root.glob("*/assistant.yaml")))
        except OSError:
            return None

    def ensure_fresh(self) -> None:
        """外部直接写盘后按根目录签名增量重载。

        技能（assistant-creator）不走本进程的 create()，只写
        ``<root>/<id>/assistant.yaml``。签名里带 yaml 数量，既能在新增目录后
        重扫，也能兜住「目录已建、yaml 还没写完」的窗口。已有助手目录内部
        的文件变更不碰：那些走 update() 同步内存。
        """
        if not self._loaded:
            return
        sig = self._scan_root_sig()
        if sig is None:
            return
        if self._root_sig is not None and sig == self._root_sig:
            return
        self._load_all()

    def _converge_primary(self) -> None:
        """多主/无主收敛（读侧防御）。

        双主来源：热重载窗口期旧实例 update() 整体写回旧 primary 态。
        规则：唯一主 → 不动；多主/无主 → 保留稳定排序首位。结果写回磁盘。
        """
        if not self._assistants:
            return
        primaries = [a for a in self._assistants.values() if a.primary]
        if len(primaries) == 1:
            return
        stable = self.list_assistants_sorted_by_stable()
        keep = stable[0].id
        now = _now_iso()
        for k, v in self._assistants.items():
            new_primary = k == keep
            if v.primary != new_primary:
                v.primary = new_primary
                v.updated_at = now
                self._write_yaml(v)

    def list_assistants_sorted_by_stable(self) -> List[Assistant]:
        """稳定排序（不考虑 primary）：order 升序 → created_at 升序 → id。"""
        return sorted(self._assistants.values(), key=lambda a: (a.order, a.created_at, a.id))

    def _seed_defaults(self) -> None:
        """首次启动（库为空）预置 4 个助手：DriFox（主助手+默认激活）/ 花子 / 空 / 毒蛇妹。

        只在根目录完全为空时执行一次；用户删除后不会复活（目录已存在 yaml）。
        头像：从 personas/<id>/avatar.png 复制到助手 avatars/agent.png。
        毒蛇妹：默认关闭记忆（不沉淀跨会话上下文）、开启经验（保留经验库与回忆工具）。
        """
        seeds = [
            ("build", "DriFox", "build", True, None, None),
            ("hanako", "花子", "hanako", False, None, None),
            ("pure", "空", "none", False, None, None),
            ("viper", "毒蛇妹", "viper", False, False, True),
        ]
        try:
            for name, display, yuan, primary, memory, experience in seeds:
                # 默认值准备好再写入，避免冷启动每个助手重复序列化和原子替换。
                a = Assistant.new(name=display, id=name)
                a.yuan = yuan
                a.primary = primary
                if memory is not None:
                    a.memory_enabled = bool(memory)
                if experience is not None:
                    a.experience_enabled = bool(experience)
                self._create_files(a)
                # 人格头像 → 助手头像
                try:
                    reg = self.persona_registry()
                    pap = reg.avatar_path(yuan)
                    if pap and pap.exists():
                        self.save_avatar_from_bytes(a.id, pap.read_bytes(), pap.suffix.lstrip("."))
                except Exception as e:
                    logger.debug(f"[assistant_hub] seed 头像复制失败 ({name}): {e}")
            logger.info("[assistant_hub] 已预置默认助手: build / hanako / pure / viper")
        except Exception as e:
            logger.warning(f"[assistant_hub] 预置助手失败: {e}")

    # ── CRUD ──

    def list_assistants(self) -> List[Assistant]:
        """列出全部助手（按 order 升序，主助手居首）"""
        items = list(self._assistants.values())
        items.sort(key=lambda a: (not a.primary, a.order, a.created_at))
        return items

    def get(self, aid: str) -> Optional[Assistant]:
        return self._assistants.get(aid)

    def has(self, aid: str) -> bool:
        return aid in self._assistants

    def create(self, name: str, id: Optional[str] = None, yuan: str = "build") -> Assistant:
        """创建新助手并落盘（人格走 PersonaRegistry，不落盘身份/提示词文件）"""
        a = Assistant.new(name=name, id=id)
        a.yuan = yuan or a.yuan
        self._create_files(a)
        return a

    def _create_files(self, a: Assistant) -> None:
        self._assistants[a.id] = a
        self._write_yaml(a)
        ppath = self._public_md_path(a.id)
        if not ppath.exists():
            ppath.write_text(
                _BUILTIN_PUBLIC_TEMPLATE.format(name=a.name or a.id),
                encoding="utf-8",
            )
        self._ensure_dir(self._avatar_dir(a.id))
        logger.info(f"[assistant_hub] 创建助手: {a.id} ({a.name})")

    def delete(self, aid: str) -> bool:
        """删除助手（连同目录），不存在或唯一助手时返回 False"""
        if aid not in self._assistants:
            return False
        if self._assistants[aid].primary or len(self._assistants) <= 1:
            return False  # 主助手与唯一助手不可删除
        path = self._assistant_dir(aid)
        self._assistants.pop(aid, None)
        try:
            if path.exists():
                shutil.rmtree(path)
        except Exception as e:
            logger.warning(f"[assistant_hub] 删除 {path} 失败: {e}")
        logger.info(f"[assistant_hub] 删除助手: {aid}")
        return True

    def reload_from_disk(self) -> None:
        """重新从盘加载助手元数据。

        热重载窗口期 UI 与工具可能各持一个实例（旧卡片持旧实例写内存+盘，
        工具拿新实例读旧内存）→ 判定前重读盘消除分歧。update() 均即时落盘，
        重读不会丢失已确认状态。
        """
        self._load_all()

    def update(self, a: Assistant) -> None:
        """更新助手元数据落盘。

        写侧互斥：热重载/多实例窗口期，其他实例的内存态可能过期
        （曾把旧主助手整体写回造成双主），这里以 a 为准收敛——
        a.primary=True 时清掉其余助手的主标记（内存+盘）。
        """
        a.updated_at = _now_iso()
        self._assistants[a.id] = a
        self._write_yaml(a)
        if a.primary:
            now = a.updated_at
            for k, v in self._assistants.items():
                if k != a.id and v.primary:
                    v.primary = False
                    v.updated_at = now
                    self._write_yaml(v)

    def set_primary(self, aid: str) -> bool:
        """设置主助手（互斥）。

        主助手即不 @ 时的默认身份：切换后清空 system prompt 缓存，
        所有会话下一条消息生效。
        """
        if aid not in self._assistants:
            return False
        changed = not self._assistants[aid].primary
        now = _now_iso()
        for k, v in self._assistants.items():
            new_primary = k == aid
            if v.primary != new_primary:
                v.primary = new_primary
                v.updated_at = now
                self._write_yaml(v)
        if changed:
            self._invalidate_session_prompt_caches()
            self._invalidate_identity_cache()
        return True

    def save_order(self, ordered_ids: List[str]) -> bool:
        """保存助手排序"""
        ok = True
        for idx, aid in enumerate(ordered_ids):
            a = self._assistants.get(aid)
            if not a:
                continue
            a.order = idx
            self._write_yaml(a)
        return ok

    def _write_yaml(self, a: Assistant) -> None:
        path = self._yaml_path(a.id)
        self._ensure_dir(path.parent)
        tmp = path.with_suffix(".yaml.tmp")
        tmp.write_text(a.to_yaml(), encoding="utf-8")
        # Windows 下 Defender/索引服务可能瞬时持有目标句柄，replace 报 WinError 5，
        # 短退避重试吸收（20/40/80/160ms，总窗口约 300ms），穷尽才抛
        for attempt in range(5):
            try:
                tmp.replace(path)
                return
            except PermissionError:
                if attempt == 4:
                    raise
                time.sleep(0.02 * (2**attempt))

    # ── ID 校验 ──

    @staticmethod
    def validate_id(aid: str) -> bool:
        if not aid or len(aid) > 64:
            return False
        return bool(re.match(r"^[a-z0-9][a-z0-9_\-]*$", aid.lower()))

    # ── 当前助手（= 主助手，不 @ 时的默认身份）──

    @classmethod
    def active_id(cls) -> str:
        """当前生效助手 id（= 主助手；@提及的会话级临时切换走 session override）。"""
        inst = cls.get_instance()
        return next((a.id for a in inst._assistants.values() if a.primary), next(iter(inst._assistants), ""))

    # ── 会话级临时助手（@提及触发，仅影响单个 session 的 system prompt）──

    @classmethod
    def set_session_override(cls, session_id: str, aid: str) -> bool:
        """设置某会话的临时助手（aid 为空串 = 清除 override，跟随全局主助手）。

        仅影响 session_id 对应会话的 BuildSystemPrompt 注入，不改变全局
        主助手。返回是否发生变化。
        """
        if not session_id:
            return False
        if aid:
            mgr = cls.get_instance()
            if not mgr.has(aid):
                return False
        overrides = cls.get_instance()._session_overrides
        if overrides.get(session_id, "") == aid:
            return False
        if aid:
            overrides[session_id] = aid
        else:
            overrides.pop(session_id, None)
        # 防膨胀：超上限裁掉最旧的一半（dict 保插入序，对齐 _session_map）
        if len(overrides) > 1000:
            for k in list(overrides.keys())[:500]:
                overrides.pop(k, None)
        # 持久化：重启后恢复，SessionStart 记忆注入也能按临时助手开关判断
        cls.get_instance()._save_session_overrides()
        # 同步归属映射（提前落盘，不等轮次结束）
        if aid:
            cls.record_session_aid(session_id, aid)
        # 身份行跟随：消息身份解析有会话级缓存，override 变化必须失效，
        # 否则新消息仍显示旧助手（2026-09-22 身份行不更新根因）
        cls._invalidate_identity_cache()
        return True

    @classmethod
    def record_session_aid(cls, session_id: str, aid: str) -> None:
        """记录会话归属（sid 当前使用的助手）：记忆素材过滤的数据源。"""
        if not session_id or not aid:
            return
        inst = cls.get_instance()
        if cls._session_map.get(session_id) == aid:
            return
        cls._session_map[session_id] = aid
        # 防膨胀：超上限裁掉最旧的一半（dict 保插入序）
        if len(cls._session_map) > 1000:
            for k in list(cls._session_map.keys())[:500]:
                cls._session_map.pop(k, None)
        inst._save_session_map()

    @classmethod
    def resolve_session_aid(cls, session_id: str) -> str:
        """会话当前归属助手；映射无记录/助手已删回落主助手（兼容旧数据）。"""
        fallback = cls.active_id()
        if not session_id:
            return fallback
        aid = cls._session_map.get(session_id, "")
        if aid and cls.get_instance().has(aid):
            return aid
        return fallback

    def _session_state_dir(self) -> Path:
        """会话级运行时状态目录：<app_data>/cache/assistant_hub/。

        会话归属/临时 override 是纯运行时状态，非业务数据——assistant_hub
        根目录整体注册为云同步业务目录（config_sync provider_id="assistant_hub"），
        放根下会被整包推上云。cache 取 root 旁的 cache/assistant_hub（与宿主
        commands_cache/头像缓存同源惯例）；root 传参时随 root 隔离，测试可断言。
        """
        return (self._root.parent / "cache" / "assistant_hub").resolve()

    def _session_map_path(self) -> Path:
        return self._session_state_dir() / "_session_map.json"

    def _save_session_map(self) -> None:
        try:
            self._ensure_dir(self._session_state_dir())
            self._session_map_path().write_text(json.dumps(self._session_map, ensure_ascii=False), encoding="utf-8")
        except Exception as e:
            logger.debug(f"[assistant_hub] 保存 session map 失败: {e}")

    def _load_session_map(self) -> None:
        p = self._session_map_path()
        legacy = self._root / "_session_map.json"
        src = p if p.exists() else legacy
        try:
            data = json.loads(src.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                type(self)._session_map = {str(k): str(v) for k, v in data.items()}
        except Exception:
            return
        if src == legacy and src.exists():
            # 旧位置（业务同步目录）一次性迁到 cache，避免继续被云同步上传
            self._save_session_map()
            try:
                legacy.unlink()
            except Exception:
                pass

    @classmethod
    def get_session_override(cls, session_id: str) -> str:
        """读会话级临时助手；无 override 或助手已删除返回空串（跟随全局）。"""
        if not session_id:
            return ""
        inst = cls.get_instance()
        aid = inst._session_overrides.get(session_id, "")
        if aid and not inst.has(aid):
            inst._session_overrides.pop(session_id, None)
            inst._save_session_overrides()
            return ""
        return aid

    def _session_overrides_path(self) -> Path:
        return self._session_state_dir() / "_session_overrides.json"

    def _save_session_overrides(self) -> None:
        try:
            self._ensure_dir(self._session_state_dir())
            self._session_overrides_path().write_text(
                json.dumps(self._session_overrides, ensure_ascii=False), encoding="utf-8"
            )
        except Exception as e:
            logger.debug(f"[assistant_hub] 保存 session overrides 失败: {e}")

    def _load_session_overrides(self) -> None:
        p = self._session_overrides_path()
        legacy = self._root / "_session_overrides.json"
        src = p if p.exists() else legacy
        try:
            data = json.loads(src.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                type(self)._session_overrides = {str(k): str(v) for k, v in data.items()}
        except Exception:
            return
        if src == legacy and src.exists():
            # 旧位置（业务同步目录）一次性迁到 cache，避免继续被云同步上传
            self._save_session_overrides()
            try:
                legacy.unlink()
            except Exception:
                pass

    # ── 预置工具档位（初始注入 schema，hooks 与 UI 统计共用归属逻辑）──

    _TOOL_ACCESS_MODES = ("full", "coding", "readonly", "minimal", "search", "none")

    @classmethod
    def tool_access_for(cls, session_id: str) -> str:
        """会话生效的预置工具档位：会话 override 助手优先，否则主助手；异常兜底 full。"""
        try:
            aid = cls.get_session_override(session_id) if session_id else ""
            if not aid:
                aid = cls.active_id()
            a = cls.get_instance().get(aid)
            mode = str(getattr(a, "tool_access", "") or "full")
            return mode if mode in cls._TOOL_ACCESS_MODES else "full"
        except Exception:
            return "full"

    @staticmethod
    def _invalidate_session_prompt_caches() -> None:
        """清空所有窗口所有 session 的 system_prompt 缓存。

        经能力池 session.invalidate：一次语义动作覆盖 ChatBackend 活跃实例与
        ChatEngine 兜底两条路径（插件不再摸私有类属性）。
        """
        invalidate = _caps("session.invalidate")
        if invalidate is None:
            logger.warning("[assistant_hub] 无 session.invalidate 能力，跳过缓存失效")
            return
        try:
            invalidate()
        except Exception as e:
            logger.warning(f"[assistant_hub] 失效 system_prompt 缓存失败: {e}")

    @staticmethod
    def _invalidate_session_prompt(session_id: str) -> None:
        """只清空指定 session 的 system_prompt 缓存（会话级临时助手切换用）。

        经能力池 session.invalidate(session_id)：一次语义动作，插件不再遍历
        ChatBackend._active_instances 摸私有类属性。

        ⚠️ 必须是 staticmethod：调用方写 ``mgr._invalidate_session_prompt(sid)``，
        漏装饰时 session_id 被 self 吃掉、真实 sid 变成多余实参 → TypeError
        被上层 except 吞掉，缓存永不清 → 选中的助手身份本轮不生效。
        """
        if not session_id:
            return
        invalidate = _caps("session.invalidate")
        if invalidate is None:
            logger.warning("[assistant_hub] 无 session.invalidate 能力，跳过缓存失效")
            return
        try:
            invalidate(session_id)
        except Exception as e:
            logger.warning(f"[assistant_hub] 失效会话 system_prompt 失败: {e}")

    @staticmethod
    def _invalidate_identity_cache() -> None:
        """清空主程序消息身份解析缓存（主助手切换 / 会话 override 变化时）。

        ``message_identity.resolve_identity`` 按 (session_id, role) 缓存解析结果，
        助手身份变化后不清缓存，新消息的身份行（名字+头像）仍解析出旧助手，
        直到新建会话（新 session_id 换缓存 key）才恢复——2026-09-22 三个症状
        （切主助手头像不更新 / @临时助手身份行不跟随）的共同根因。
        解析成本极低，整表清空即可。
        """
        try:
            from drifox_zero.sdk import clear_cache

            clear_cache()
        except Exception as e:
            logger.debug(f"[assistant_hub] 清空身份缓存失败: {e}")

    # ── 对外描述 (AGENTS.public.md：其他 agent 调用本助手时看到的简介) ──

    def read_public_md(self, aid: str) -> str:
        path = self._public_md_path(aid)
        if path.exists():
            return path.read_text(encoding="utf-8")
        a = self.get(aid)
        name = a.name if a else aid
        return _BUILTIN_PUBLIC_TEMPLATE.format(name=name)

    def write_public_md(self, aid: str, content: str) -> bool:
        path = self._public_md_path(aid)
        self._ensure_dir(path.parent)
        path.write_text(content, encoding="utf-8")
        return True

    # ── 头像 ──

    def avatar_files(self, aid: str) -> List[Path]:
        d = self._avatar_dir(aid)
        if not d.exists():
            return []
        result: List[Path] = []
        for ext in _avatar_supported_exts():
            p = d / f"agent.{ext}"
            if p.exists():
                result.append(p)
        return result

    def avatar_path(self, aid: str) -> Optional[Path]:
        files = self.avatar_files(aid)
        return files[0] if files else None

    def assistant_avatar_path(self, aid: str) -> Optional[Path]:
        """助手头像显示链：元人格头像 → 助手自有头像（存量回落）→ None。

        头像归属人格：人格头像（含用户级覆盖）优先，改一处全助手跟随；
        助手自有 agent.png（含预置种子头像）仅在该人格无头像时兜底显示。
        """
        a = self.get(aid)
        if a and a.yuan:
            try:
                p = self.persona_registry().avatar_path(a.yuan)
                if p:
                    return p
            except Exception:
                pass
        return self.avatar_path(aid)

    def has_own_avatar(self, aid: str) -> bool:
        """助手是否有自有头像（区别于人格回落）。"""
        return self.avatar_path(aid) is not None

    def save_avatar_from_bytes(self, aid: str, data: bytes, ext: str) -> Optional[Path]:
        ext = ext.lower().lstrip(".")
        if ext not in _avatar_supported_exts():
            return None
        d = self._avatar_dir(aid)
        self._ensure_dir(d)
        for old_ext in _avatar_supported_exts():
            old = d / f"agent.{old_ext}"
            if old.exists():
                try:
                    old.unlink()
                except OSError:
                    pass
        target = d / f"agent.{ext}"
        target.write_bytes(data)
        return target

    def clear_avatar(self, aid: str) -> bool:
        d = self._avatar_dir(aid)
        if not d.exists():
            return True
        for old_ext in _avatar_supported_exts():
            old = d / f"agent.{old_ext}"
            if old.exists():
                try:
                    old.unlink()
                except OSError:
                    pass
        return True

    # ── 用户头像（该助手视角下「你」的头像，注入消息身份行显示）──

    def user_avatar_path(self, aid: str) -> Optional[Path]:
        """用户头像：avatars/user.{ext}，未设置返回 None（渲染层回落色块+首字母）。"""
        d = self._avatar_dir(aid)
        if not d.exists():
            return None
        for ext in _avatar_supported_exts():
            p = d / f"user.{ext}"
            if p.exists():
                return p
        return None

    def display_user_avatar_path(self, aid: str) -> Optional[Path]:
        return self.user_avatar_path(aid)

    def save_user_avatar_from_bytes(self, aid: str, data: bytes, ext: str) -> Optional[Path]:
        """保存用户头像（预置库复制与本地上传统一走 bytes 落盘，不引用源路径）。"""
        ext = ext.lower().lstrip(".")
        if ext not in _avatar_supported_exts():
            return None
        d = self._avatar_dir(aid)
        self._ensure_dir(d)
        for old_ext in _avatar_supported_exts():
            old = d / f"user.{old_ext}"
            if old.exists():
                try:
                    old.unlink()
                except OSError:
                    pass
        target = d / f"user.{ext}"
        target.write_bytes(data)
        return target

    def clear_user_avatar(self, aid: str) -> bool:
        d = self._avatar_dir(aid)
        if not d.exists():
            return True
        for old_ext in _avatar_supported_exts():
            old = d / f"user.{old_ext}"
            if old.exists():
                try:
                    old.unlink()
                except OSError:
                    pass
        return True

    # ── 置顶记忆 ──

    @staticmethod
    def _parse_pinned(text: str) -> List[Tuple[str, str]]:
        """解析 pinned.md 为 list[(pin_id, content)]

        格式：每条以 ``- `` 或 ``* `` 开头；末尾可隐含 ``<!-- pin:<id> -->``
        注释；缺省 id 则按行号生成稳定 ID。
        """
        items: List[Tuple[str, str]] = []
        for idx, raw in enumerate(text.splitlines()):
            line = raw.rstrip()
            stripped = line.strip()
            if not stripped:
                continue
            if not (stripped.startswith("- ") or stripped.startswith("* ")):
                continue
            content = stripped[2:].strip()
            pin_id = f"pin-{idx}"
            m = re.search(r"<!--\s*pin:([a-zA-Z0-9_\-]+)\s*-->", content)
            if m:
                pin_id = m.group(1)
                content = re.sub(r"<!--\s*pin:[a-zA-Z0-9_\-]+\s*-->", "", content).strip()
            items.append((pin_id, content))
        return items

    @staticmethod
    def _dump_pinned(items: List[Tuple[str, str]]) -> str:
        lines = ["# 人工提示", ""]
        lines.append("本文件的内容会在会话启动时注入，永不衰减。")
        lines.append("可以直接编辑保存；在 UI 中也可以一条条增删。")
        lines.append("")
        for pid, content in items:
            content = (content or "").strip()
            if not content:
                continue
            lines.append(f"- {content} <!-- pin:{pid} -->")
        return "\n".join(lines) + "\n"

    # ── 人工提示（pinned.md）──

    def read_pinned(self, aid: str) -> List[Tuple[str, str]]:
        path = self._pinned_path(aid)
        if not path.exists():
            return []
        try:
            return self._parse_pinned(path.read_text(encoding="utf-8"))
        except Exception as e:
            logger.warning(f"[assistant_hub] 解析 pinned.md 失败 ({aid}): {e}")
            return []

    def write_pinned(self, aid: str, items: List[Tuple[str, str]]) -> bool:
        path = self._pinned_path(aid)
        self._ensure_dir(path.parent)
        path.write_text(self._dump_pinned(items), encoding="utf-8")
        return True

    # ── 公开元数据（不带敏感字段）──

    def public_metadata(self, a: Assistant) -> Dict[str, Any]:
        return {
            "id": a.id,
            "name": a.name,
            "yuan": a.yuan,
            "color": a.color,
            "avatar_path": a.avatar_path,
            "primary": a.primary,
            "memory_enabled": a.memory_enabled,
            "experience_enabled": a.experience_enabled,
            "model": a.model,
            "public_description": a.public_description,
            "created_at": a.created_at,
            "updated_at": a.updated_at,
        }

    # ════════════════════════════════════════════════════════════════
    #  v2 门面：人格 / 记忆（双层 store）/ 经验（转发 core 子包）
    # ════════════════════════════════════════════════════════════════

    # ── core 模块懒加载 ──

    def _core_persona(self):
        return _load_core_module("persona", "persona.py")

    def _core_store(self):
        return _load_core_module("memory.store", "memory/store.py")

    def _core_prompts(self):
        return _load_core_module("memory.prompts", "memory/prompts.py")

    def _core_entries(self):
        return _load_core_module("memory.entries", "memory/entries.py")

    def _core_view(self):
        return _load_core_module("memory.view", "memory/view.py")

    def _core_ontology(self):
        return _load_core_module("memory.ontology", "memory/ontology.py")

    def _core_policy(self):
        return _load_core_module("memory.policy", "memory/policy.py")

    def _core_feedback(self):
        return _load_core_module("memory.feedback", "memory/feedback.py")

    def _core_semantic(self):
        return _load_core_module("memory.semantic", "memory/semantic.py")

    def _core_recall(self):
        return _load_core_module("memory.recall", "memory/recall.py")

    def _core_migrate(self):
        return _load_core_module("memory.migrate", "memory/migrate.py")

    def _core_experience(self):
        return _load_core_module("experience", "experience.py")

    # ── 通用 ──

    def user_name(self) -> str:
        return self._core_persona().resolve_user_name()

    def persona_registry(self):
        return self._core_persona().PersonaRegistry.get_instance()

    def assistant_dir(self, aid: str) -> Path:
        return self._assistant_dir(aid)

    def experience_dir(self, aid: str) -> Path:
        return self._assistant_dir(aid) / "experience"

    def experience_index_path(self, aid: str) -> Path:
        return self._assistant_dir(aid) / "experience.md"

    # ── 人格段组装 ──

    def identity_and_persona(self, aid: str) -> str:
        """人格段：只拼 personas/<yuan>/persona.md 基底，fill 模板变量。

        persona="none" 时不注入（纯净助手）；人格不可编辑，新增人格走
        persona-creator 技能写入 personas/<id>/persona.md 热生效。
        """
        a = self.get(aid)
        if a is None:
            return ""
        persona_mod = self._core_persona()
        reg = persona_mod.PersonaRegistry.get_instance()
        # 对用户的称呼：助手自定义优先，空回落系统用户名
        user = (a.user_addressing or "").strip() or self.user_name()
        agent_name = a.name or a.id
        persona = reg.get(a.yuan)
        if persona is None or not persona.prompt.strip():
            return ""
        return reg.render(a.yuan, persona.prompt.strip(), agent_name=agent_name, user_name=user)

    # ── 注入块（BuildSystemPrompt / SessionStart hook 与 UI 统计共用，单一数据源）──

    def identity_block(self, aid: str) -> str:
        """人格块（BuildSystemPrompt hook 注入系统提示词）。

        仅含助手身份与人格段；记忆说明书与记忆内容由 memory_system_block
        追加（同 hook 内拼接），人工提示由 SessionStart hook 以会话消息注入。
        无人格段时返回空串（保持原行为）。
        """
        a = self.get(aid)
        if a is None:
            return ""
        persona_block = self.identity_and_persona(aid)
        if not persona_block.strip():
            return ""
        header = f"# 助手：{a.name or a.id}"
        return header + "\n\n" + persona_block.strip()

    def pinned_block(self, aid: str) -> str:
        """人工提示块（SessionStart hook 注入会话消息，role=user 的 hook 消息）。

        人工添加的明确要求，不受 memory_enabled 控制，始终注入。
        """
        a = self.get(aid)
        if a is None:
            return ""
        pinned = self.read_pinned(aid)
        pin_lines = [f"- {(c or '').strip()}" for _pid, c in pinned if (c or "").strip()]
        if not pin_lines:
            return ""
        return "# 人工提示\n\n以下为用户人工添加的明确要求，直接遵守。\n\n" + "\n".join(pin_lines)

    def memory_system_block(self, aid: str, workdir: str = "") -> str:
        """记忆体系说明书（BuildSystemPrompt hook 注入系统提示词）。

        **只含静态纪律**：记忆内容、分区清单、配额、日志索引全部不进来——
        它们都会变，一旦进 system prompt，每变一次就把服务端前缀 KV 缓存整段作废。
        记忆内容走 memory_snapshot_block（SessionStart 注入会话消息，会话内一次性）。
        """
        a = self.get(aid)
        if a is None or not a.memory_enabled:
            return ""
        store = self._core_store()
        prompts = self._core_prompts()
        aid_dir = self._assistant_dir(aid)

        global_file = str(store.global_memory_path(aid_dir))
        proj_dir = (
            str(store.project_dir(workdir, aid))
            if workdir
            else "{项目根}/" + store.PROJECT_DIR_NAME + "/" + store.MEMORY_SUBDIR + "/" + aid
        )
        # 顺手确保默认分区已落盘（新助手不必等用户打开 UI 才有归类骨架）；
        # 返回值不含分区内容，纯静态，不影响 system prompt 恒定。
        try:
            store.ensure_default_sections(aid_dir)
        except Exception:
            pass
        # 统一分区标签：system prompt 里每一块都要有 <xxx> 边界，
        # 模型才能分清哪段是人格、哪段是记忆纪律、哪段是项目笔记。
        return (
            "<memory_system>\n"
            + prompts.build_memory_system(global_file, proj_dir, self.memory_max_chars(aid))
            + "\n</memory_system>"
        )

    @_memory_transaction
    def bind_memory_concept(self, aid, workdir, scope, ref, base, concept, *, expected=""):
        if scope not in ("global", "project"):
            raise ValueError("本体只可绑定到全局或项目长期记忆")
        if (a := self.get(aid)) is None or not a.memory_enabled:
            raise ValueError("记忆已暂停")
        return self._core_ontology().bind(self, aid, workdir, scope, ref, base, concept, expected=expected)

    @_memory_transaction
    def finish_memory_turn(self, aid, wd, sid, answer, reason="completed"):
        a = self.get(aid)
        if a is None or not a.memory_enabled:
            reason = "cancelled"
        return self._core_feedback().finish(self, aid, wd, sid, answer, reason)

    @_memory_transaction
    def review_memory_use(self, aid, wd, event_id, outcome, source="user"):
        if (a := self.get(aid)) is None or not a.memory_enabled:
            raise ValueError("记忆已暂停")
        self._core_feedback().review(self, aid, wd, event_id, outcome, source)

    @_memory_transaction
    def memory_inspection(self, aid, wd):
        recall, ontology = self._core_recall(), self._core_ontology()
        rows = list(recall.global_records(self.memory_state(aid)))
        if wd:
            rows.extend(recall.project_records(self.read_project_memory(aid, wd).strip()))
        nodes = ontology.resolve(self, aid, wd, rows, strict=True)
        blocked = self._core_policy().verdicts(rows, nodes)
        feedback = self._core_feedback()
        scopes = ("global", "project") if wd else ("global",)
        return {
            "rows": rows,
            "nodes": nodes,
            "blocked": blocked,
            "quality": feedback.quality(self, aid, wd, rows, blocked),
            "events": list(reversed(feedback.history(self, aid, wd))),
            "bases": {s: self.memory_fingerprint(aid, s, wd) for s in scopes},
            "revisions": {s: ontology.revision(self, aid, wd, s) for s in scopes},
        }

    def memory_read_notice(self, aid, wd, scope, ref=""):
        """按层读仍保留可编辑原文，在正文之外标明不能当作现行结论的条目。"""
        recall = self._core_recall()
        rows = list(recall.global_records(self.memory_state(aid)))
        if wd:
            rows.extend(recall.project_records(self.read_project_memory(aid, wd).strip()))
        nodes = self._core_ontology().resolve(self, aid, wd, rows)
        blocked = self._core_policy().verdicts(rows, nodes)
        warnings = [
            f"{r.ref} {blocked[r.key]}"
            for r in rows
            if r.scope == scope and r.key in blocked and (not ref or r.ref == ref)
        ]
        if not warnings:
            return ""
        return "原文含非当前约定，请勿直接套用（完整清单见 quality）\n" + "、".join(warnings[:12]) + "\n"

    def memory_quality(self, aid, wd):
        info = self.memory_inspection(aid, wd)
        details = [f"[{r.scope} {r.ref}] {info['blocked'][r.key]}" for r in info["rows"] if r.key in info["blocked"]]
        return "\n".join([info["quality"], *details])

    @_memory_transaction
    def correct_memory(self, aid, wd, scope, ref, base, content, value="", expected=""):
        a = self.get(aid)
        if a is None or not a.memory_enabled:
            raise ValueError("记忆已暂停")
        return self._core_ontology().correct(self, aid, wd, scope, ref, base, content.strip(), value, expected)

    @_memory_transaction
    def adapt_memory_edit(self, aid, wd, scope, mode, args):
        return self._core_ontology().adapt_edit(self, aid, wd, scope, mode, args)

    @_memory_transaction
    def append_bound_memory(self, aid, wd, content, section, concept, base=""):
        if (a := self.get(aid)) is None or not a.memory_enabled:
            raise ValueError("记忆已暂停")
        return self._core_ontology().append_bound(self, aid, wd, content, section, concept, base)

    def memory_ontology(self, aid, workdir):
        return self._core_ontology().describe(self, aid, workdir)

    def search_memory_records(self, aid: str, workdir: str, query: str) -> list:
        a = self.get(aid)
        if a is None or not a.memory_enabled:
            return []
        return self._core_recall().search_records(self, aid, workdir, query)

    def recall_memory(self, aid, workdir, query, *, session_id="", limit=6, track_id="", version="") -> str:
        a = self.get(aid)
        if a is None or not a.memory_enabled:
            return ""
        return self._core_recall().search(
            self, aid, workdir, query, session_id=session_id, limit=limit, track_id=track_id, version=version
        )

    def memory_snapshot_block(self, aid: str, workdir: str = "", *, session_id: str = "") -> str:
        """记忆快照（SessionStart hook 注入会话消息，会话内只注入一次）。

        系统提示词必须会话内恒定，记忆内容因此改走消息通道：会话首条带上快照，
        之后的检索只追加到当前轮，保持 system prompt 与历史前缀不变。
        会话内新写的内容由 memory_write 的返回值回显，模型当轮即可见。
        超限时按全局条目或项目段落取舍。
        """
        a = self.get(aid)
        if a is None or not a.memory_enabled:
            return ""
        store = self._core_store()
        limits = self.memory_max_chars(aid)
        parts: list[str] = []

        # 全局记忆：按条目装包，超预算整条让位，绝不半条截断
        state = self.memory_state(aid)
        p_text = (store.read_project_memory(workdir, aid) or "").strip() if workdir else ""
        recall = self._core_recall()
        rows = [*recall.global_records(state), *recall.project_records(p_text)]
        bindings = self._core_ontology().resolve(self, aid, workdir, rows)
        policy = self._core_policy()
        blocked = policy.verdicts(rows, bindings)
        state, p_text = policy.filtered(state, p_text, rows, blocked)
        if any(reason.startswith("冲突") for reason in blocked.values()):
            parts.append("存在冲突的记忆已隔离，用 memory_read(scope=quality) 核对后再决定。")
        packed = self._core_view().pack_injection(
            state, self.memory_sections(aid), self.memory_section_quotas(aid), limits["global"]
        )
        if packed["text"].strip():
            parts.append(
                "<global_memory>\n以下是跨项目的全局记忆。\n\n"
                + self._core_view().as_data(packed["text"])
                + "\n</global_memory>"
            )

        # 项目记忆
        packed_project = self._core_view().pack_project(p_text, limits["project"])["text"]
        if packed_project:
            body = self._core_view().as_data(packed_project)
            parts.append("<project_memory>\n以下是本项目的工作记忆。\n\n" + body + "\n</project_memory>")

        if session_id:
            self._core_recall().remember_snapshot(
                (self._assistant_dir(aid), workdir, session_id),
                state,
                packed["omitted"],
                p_text,
                packed_project,
            )
        # 近期日志索引 + 超期蒸馏提示
        if workdir:
            index = store.daily_index_text(workdir, aid)
            if index:
                parts.append("<daily_logs>\n" + index + "\n</daily_logs>")
            stale = store.stale_daily(workdir, aid)
            if stale:
                parts.append(
                    "**ACTION REQUIRED**: 以下旧日志已超过 30 天且未蒸馏，请按记忆说明书蒸馏流程处理"
                    "（校对→并入项目 MEMORY.md→严选全局→打标 mark_distilled）：" + "、".join(stale[:10])
                )

        return "\n\n".join(parts)

    def prompt_stats(self, aid: str) -> Dict[str, int]:
        """注入块统计：chars=人格+人工提示+记忆体系块字符数；tokens_est≈1.6 字符/token。"""
        block = ""
        try:
            parts = [self.identity_block(aid), self.pinned_block(aid), self.memory_system_block(aid)]
            block = "\n\n".join(p for p in parts if p)
        except Exception:
            pass
        chars = len(block)
        return {"chars": chars, "tokens_est": int(chars / 1.6)}

    # ── 记忆读写门面（hook / 工具 / UI 共用）──

    def memory_max_chars(self, aid: str = "") -> Dict[str, int]:
        """记忆文件字符上限：助手配置优先（<=0 回落内置默认）。"""
        store = self._core_store()
        a = self.get(aid) if aid else None
        g = int(getattr(a, "global_memory_max_chars", 0) or 0) if a is not None else 0
        p = int(getattr(a, "project_memory_max_chars", 0) or 0) if a is not None else 0
        return {
            "global": g if g > 0 else store.GLOBAL_MEMORY_MAX_CHARS,
            "project": p if p > 0 else store.PROJECT_MEMORY_MAX_CHARS,
        }

    def memory_tone_ratio(self, aid: str = "") -> int:
        """感性占比（0~100）：全局记忆里分给感性区的百分比。"""
        store = self._core_store()
        a = self.get(aid) if aid else None
        raw = getattr(a, "memory_tone_ratio", store.TONE_RATIO_DEFAULT) if a is not None else store.TONE_RATIO_DEFAULT
        return store.clamp_tone_ratio(raw)

    def set_memory_tone_ratio(self, aid: str, ratio: int) -> Dict[str, Any]:
        """写感性占比（UI slider）并落盘；不触 system prompt 缓存失效也可，比例只影响说明书文本。"""
        a = self.get(aid)
        if a is None:
            return {"ok": False, "error": "not_found"}
        a.memory_tone_ratio = self._core_store().clamp_tone_ratio(ratio)
        self.update(a)
        return {"ok": True, "ratio": a.memory_tone_ratio}

    def memory_section_quotas(self, aid: str = "") -> Dict[str, int]:
        """各分区字符配额（注入/UI/蒸馏共用；空 schema 返回 {}）。"""
        store = self._core_store()
        sections = self.memory_sections(aid) if aid else []
        if not sections:
            return {}
        return store.section_quotas(sections, self.memory_tone_ratio(aid), self.memory_max_chars(aid)["global"])

    def memory_section_usage(self, aid: str) -> List[Dict[str, Any]]:
        """各区实际用量 vs 配额（只返回真正装不下的区，memory_read(scope=sections) 用）。

        口径与注入装包一致（正文 + 行头 id），且按同侧（理性/感性）池判断：
        某区超出自己的平分额度、但同侧池还有余量时，注入照样装得下，不该报超限
        逼模型去删条目。只有侧池本身超了才报警，并点名具体超出的区。
        """
        if not aid:
            return []
        costs = self._core_view().section_costs(self.memory_state(aid))
        sections = self.memory_sections(aid)
        quotas = self.memory_section_quotas(aid)
        tone_by = {
            str(s.get("name") or ""): ("emotional" if str(s.get("tone") or "") == "emotional" else "rational")
            for s in sections
        }
        side_total: Dict[str, int] = {}
        side_used: Dict[str, int] = {}
        for name, quota in quotas.items():
            tone = tone_by.get(name, "rational")
            side_total[tone] = side_total.get(tone, 0) + int(quota)
        for name, chars in costs.items():
            tone = tone_by.get(name, "rational")
            side_used[tone] = side_used.get(tone, 0) + int(chars)
        out: List[Dict[str, Any]] = []
        for name, chars in costs.items():
            tone = tone_by.get(name, "rational")
            quota = int(quotas.get(name) or 0)
            if quota and chars > quota and side_used.get(tone, 0) > side_total.get(tone, 0):
                out.append({"name": name, "chars": chars, "quota": quota, "over": chars - quota})
        out.sort(key=lambda x: -int(x.get("over") or 0))
        return out

    def memory_usage_chars(self, aid: str) -> Dict[str, int]:
        """全局记忆已用字符（注入成本口径，与 pack_injection 的 used 同源）。"""
        if not aid:
            return {"global": 0}
        return {"global": self._core_view().state_cost(self.memory_state(aid))}

    def memory_section_chars(self, aid: str) -> Dict[str, int]:
        """各区已用字符数（卡片角标用，含未超配额的区；注入成本口径）。"""
        if not aid:
            return {}
        return self._core_view().section_costs(self.memory_state(aid))

    def _section_active(self, aid: str, section: str) -> List[Dict[str, Any]]:
        """某区的 active 条目（与全文阅读视图的序号一致）。"""
        target = str(section or "")
        items = [
            dict(v["active"], id=k)
            for k, v in self.memory_state(aid)["entries"].items()
            if v.get("state") == "active"
            and v.get("active")
            and str(v["active"].get("section") or "") == target
        ]
        items.sort(key=lambda e: (not bool(e.get("pinned")), str(e.get("created_at") or "")))
        return items

    def memory_section_entries(self, aid: str, section: str) -> List[Dict[str, Any]]:
        """某区逐条账目（index 从 1 起，带 id）：超限时告诉模型删哪条，避免整篇重写。"""
        if not aid:
            return []
        out: List[Dict[str, Any]] = []
        for i, e in enumerate(self._section_active(aid, section), 1):
            text = str(e.get("text") or "")
            out.append({"index": i, "id": e["id"], "chars": len(text), "preview": text[:24]})
        return out

    @_memory_transaction
    def delete_memory_entry(self, aid: str, section: str, index: int) -> Dict[str, Any]:
        """按分区序号删除：映射到条目 id 后走事件存储（视图只是渲染结果，不能直改）。

        直改 MEMORY.md 的下场：下一次渲染会用事件重放的结果把它覆盖回去，删除静默失效。
        """
        try:
            idx = int(index)
        except (TypeError, ValueError):
            return {"ok": False, "error": "bad_index", "count": 0}
        items = self._section_active(aid, section)
        if idx < 1 or idx > len(items):
            return {"ok": False, "error": "bad_index", "count": len(items)}
        target = items[idx - 1]
        r = self.delete_memory_entry_by_id(aid, target["id"], "delete_by_index")
        if not r.get("ok"):
            return {"ok": False, "error": r.get("error") or "not_found", "count": len(items)}
        return {"ok": True, "removed": str(target.get("text") or ""), "id": target["id"]}

    def memory_paths(self, aid: str, workdir: str = "") -> Dict[str, str]:
        """该助手的记忆路径集合（UI 展示用）。"""
        store = self._core_store()
        aid_dir = self._assistant_dir(aid)
        out = {"global": str(store.global_memory_path(aid_dir))}
        if workdir:
            out["project_dir"] = str(store.project_dir(workdir, aid))
            out["project"] = str(store.project_memory_path(workdir, aid))
        return out

    @_memory_transaction
    def read_global_memory(self, aid: str) -> str:
        """全局记忆阅读视图。首次调用触发 v1→v2 迁移；视图落盘供人工查看。"""
        self._ensure_migrated(aid)
        state = self._core_entries().replay(self._assistant_dir(aid))
        return self._sync_global_view(aid, state)

    @_memory_transaction
    def read_versioned_entry(self, aid, entry_id):
        fp = self.memory_fingerprint(aid, "global")
        return self.memory_state(aid)["entries"].get(entry_id), fp

    @_memory_transaction
    def read_versioned_global(self, aid: str) -> tuple[str, str, int]:
        """在同一个助手事务内读取 Markdown、日志指纹与用量。"""
        text = self.read_global_memory(aid).strip()
        return text, self.memory_fingerprint(aid, "global"), self.memory_usage_chars(aid)["global"]

    def read_versioned_project(self, aid: str, workdir: str) -> tuple[str, str]:
        store = self._core_store()
        return store.read_versioned(store.project_memory_path(workdir, aid))

    def _sync_global_view(self, aid: str, state: Dict[str, Any]) -> str:
        """渲染并落盘 MEMORY.md；检测到外部手改时先导入事件再覆盖，不丢内容。"""
        import hashlib

        mod, view_mod = self._core_entries(), self._core_view()
        aid_dir = self._assistant_dir(aid)
        sections = self.memory_sections(aid)
        path = aid_dir / "MEMORY.md"
        vpath = mod.view_state_path(aid_dir)
        try:
            old = path.read_text(encoding="utf-8")
        except OSError:
            old = ""
        prev = ""
        try:
            prev = str(json.loads(vpath.read_text(encoding="utf-8")).get("hash") or "")
        except (OSError, ValueError):
            prev = ""
        cur = hashlib.sha1(old.encode("utf-8")).hexdigest() if old else ""
        if old.strip() and cur != prev and not old.startswith(view_mod.HEADER):
            parsed = self._core_migrate().parse_legacy(old, sections)
            known = {view_mod.norm_text(e["text"]) for e in mod.active_entries(state)}
            device = self.memory_device_id()
            added = 0
            for ev in parsed["events"]:
                key = view_mod.norm_text(ev["text"])
                if key in known:
                    continue
                entry = mod.new_entry(
                    ev["section"], ev["text"], origin="import", source={"kind": "external_edit"}
                )
                mod.append_event(aid_dir, device, {"op": "put", "id": entry["id"], "entry": entry})
                known.add(key)
                added += 1
            if parsed["legacy"]:
                merged = mod.replay(aid_dir)["legacy"] + parsed["legacy"]
                mod.write_legacy(aid_dir, merged)
            if added:
                state = mod.replay(aid_dir)
        md = view_mod.render_markdown(state, sections)
        if old != md:
            try:
                mod.write_text_atomic(path, md)
            except OSError:
                pass
        try:
            mod.write_text_atomic(
                vpath,
                json.dumps({"hash": hashlib.sha1(md.encode("utf-8")).hexdigest()}, ensure_ascii=False) + "\n",
            )
        except OSError:
            pass
        return md

    # ── 全局记忆 v2（事件存储）──

    def memory_device_id(self) -> str:
        """本机标识：放同步目录之外，避免两台设备共用一个 journal 文件。"""
        return self._core_entries().load_or_create_device_id(self.root.parent)

    @_memory_transaction
    def _ensure_migrated(self, aid: str) -> Dict[str, Any]:
        """首次访问：v1 MEMORY.md → v2 事件；幂等，失败不留标记。"""
        entries_mod = self._core_entries()
        aid_dir = self._assistant_dir(aid)
        if entries_mod.migrated_flag(aid_dir).exists():
            return {"migrated": False}
        old_text = ""
        try:
            old_text = (aid_dir / "MEMORY.md").read_text(encoding="utf-8")
        except OSError:
            old_text = ""
        if old_text.strip():
            parsed = self._core_migrate().parse_legacy(old_text, self.memory_sections(aid))
            device = self.memory_device_id()
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            try:
                (aid_dir / f"MEMORY.md.bak-{stamp}").write_text(old_text, encoding="utf-8")
            except OSError:
                pass
            for ev in parsed["events"]:
                entry = entries_mod.new_entry(
                    ev["section"], ev["text"], origin=ev.get("origin") or "import", source=ev.get("source")
                )
                entries_mod.append_event(aid_dir, device, {"op": "put", "id": entry["id"], "entry": entry})
            if parsed["legacy"]:
                entries_mod.write_legacy(aid_dir, parsed["legacy"])
        entries_mod.migrated_flag(aid_dir).parent.mkdir(parents=True, exist_ok=True)
        entries_mod.migrated_flag(aid_dir).write_text("1\n", encoding="utf-8")
        return {"migrated": True}

    def memory_state(self, aid: str) -> Dict[str, Any]:
        self._ensure_migrated(aid)
        return self._core_entries().replay(self._assistant_dir(aid))

    def _check_global_change(self, aid, previous, projected, section=""):
        """校验与提交在同一个助手锁内，超限旧库仍允许逐步缩减。"""
        if section:
            names = {s["name"] for s in self.memory_sections(aid)}
            if names and section not in names:
                return {"ok": False, "error": f"未知分区 {section}"}
        limit = self.memory_max_chars(aid)["global"]
        if projected > limit and projected > previous:
            return {
                "ok": False,
                "over": projected - limit,
                "error": f"写入被拒绝：{projected} 字超过上限 {limit}，请先合并旧条目",
            }
        return None

    @_memory_transaction
    def append_memory_entry(
        self, aid: str, section: str, text: str, origin: str = "agent", source=None
    ) -> Dict[str, Any]:
        """单条追加：最常用路径，不做整篇重写。"""
        self._ensure_migrated(aid)
        mod, view = self._core_entries(), self._core_view()
        entry = mod.new_entry(section, text, origin=origin, source=source)
        if not entry["text"]:
            return {"ok": False, "error": "content 不能为空"}
        state = self.memory_state(aid)
        active = mod.active_entries(state)
        for old in active:
            if (old["section"], old["text"]) == (entry["section"], entry["text"]):
                return {"ok": True, "id": old["id"], "entry": old, "duplicate": True, "chars": view.state_cost(state)}
        previous = view.state_cost(state)
        projected = view.parsed_cost([*active, entry])
        if error := self._check_global_change(aid, previous, projected):
            return error
        if entry["id"] in state["entries"]:
            entry["id"] = mod.new_id(state["entries"])
        mod.append_event(
            self._assistant_dir(aid), self.memory_device_id(), {"op": "put", "id": entry["id"], "entry": entry}
        )
        return {"ok": True, "id": entry["id"], "entry": entry, "chars": projected}

    @_memory_transaction
    def delete_memory_entry_by_id(self, aid: str, entry_id: str, reason: str = "") -> Dict[str, Any]:
        self._ensure_migrated(aid)
        mod = self._core_entries()
        aid_dir = self._assistant_dir(aid)
        state = mod.replay(aid_dir)
        if entry_id not in state["entries"]:
            return {"ok": False, "error": "not_found"}
        mod.append_event(aid_dir, self.memory_device_id(), {"op": "del", "id": entry_id, "reason": reason})
        return {"ok": True, "id": entry_id}

    @_memory_transaction
    def update_memory_entry(
        self, aid: str, entry_id: str, content: str, section: str = "", source=None
    ) -> Dict[str, Any]:
        """按 id 改：生成新版本，旧版本进 versions（superseded 但不丢）。"""
        self._ensure_migrated(aid)
        mod = self._core_entries()
        aid_dir = self._assistant_dir(aid)
        state = mod.replay(aid_dir)
        item = state["entries"].get(entry_id)
        if item is None or item.get("state") != "active" or not item.get("active"):
            return {"ok": False, "error": f"条目 {entry_id} 不存在或已删除"}
        old = item["active"]
        text = mod.strip_id_prefix(content)
        if not text:
            return {"ok": False, "error": "content 不能为空"}
        entry = dict(
            old,
            text=text,
            section=str(section or old.get("section") or ""),
            updated_at=mod.now_iso(),
            rev=int(old.get("rev") or 1) + 1,
        )
        if (text, entry["section"]) == (old["text"], old["section"]):
            return {"ok": True, "id": entry_id, "message": f"{entry_id} 内容未变化"}
        view = self._core_view()
        previous = view.state_cost(state)
        projected = view.parsed_cost([entry if e["id"] == entry_id else e for e in mod.active_entries(state)])
        if error := self._check_global_change(aid, previous, projected, section):
            return error
        if source:
            entry["source"] = dict(source)
        mod.append_event(
            aid_dir,
            self.memory_device_id(),
            {"op": "put", "id": entry_id, "entry": entry, "supersedes": entry_id},
        )
        return {"ok": True, "id": entry_id, "rev": entry["rev"], "message": f"已更新 {entry_id}"}

    @_memory_transaction
    def merge_memory_entries(self, aid: str, ids: list, content: str, section: str = "") -> Dict[str, Any]:
        """多条合并：源条目 superseded，生成一条新条目。"""
        self._ensure_migrated(aid)
        mod = self._core_entries()
        aid_dir = self._assistant_dir(aid)
        state = mod.replay(aid_dir)
        sources = [
            i for i in ids if i in state["entries"] and state["entries"][i].get("state") == "active"
        ]
        if len(set(sources)) < 2 or len(set(sources)) != len(ids):
            return {"ok": False, "error": "合并需要至少两个互不重复且仍生效的 id"}
        target_section = str(section or (state["entries"][sources[0]]["active"] or {}).get("section") or "")
        entry = mod.new_entry(target_section, content, origin="agent", source={"kind": "merge", "refs": sources})
        if not entry["text"]:
            return {"ok": False, "error": "content 不能为空"}
        view = self._core_view()
        previous = view.state_cost(state)
        retained = [e for e in mod.active_entries(state) if e["id"] not in sources]
        if error := self._check_global_change(aid, previous, view.parsed_cost([*retained, entry]), section):
            return error
        if entry["id"] in state["entries"]:
            entry["id"] = mod.new_id(state["entries"])
        mod.append_event(
            aid_dir,
            self.memory_device_id(),
            {"op": "merge", "id": entry["id"], "entry": entry, "sources": sources},
        )
        return {"ok": True, "id": entry["id"], "merged": len(sources), "message": f"已合并 {len(sources)} 条"}

    @_memory_transaction
    def apply_memory_plan(self, aid: str, ops: list, reason: str = "") -> Dict[str, Any]:
        """批量补丁：先在内存态校验全部 op，全通过才逐条落盘。"""
        self._ensure_migrated(aid)
        mod = self._core_entries()
        aid_dir = self._assistant_dir(aid)
        device = self.memory_device_id()
        state = mod.replay(aid_dir)
        events = []
        view = self._core_view()
        previous = view.state_cost(state)
        names = {s["name"] for s in self.memory_sections(aid)}
        for op in ops:
            if not isinstance(op, dict):
                return {"ok": False, "error": "plan 的每一项必须是对象"}
            kind = str(op.get("op") or "").strip().lower()
            entry_id = str(op.get("id") or "").strip()
            item = state["entries"].get(entry_id)
            if not item or item["state"] != "active":
                return {"ok": False, "error": f"条目 {entry_id} 不存在或已停用，整批未执行"}
            section = str(op.get("section") or "").strip()
            if kind in ("update", "move") and section and names and section not in names:
                return {"ok": False, "error": f"未知分区 {section}，整批未执行"}
            event = {"op": kind, "id": entry_id, "ts": mod.now_iso()}
            if kind == "update":
                text = mod.strip_id_prefix(op.get("content"))
                if not text:
                    return {"ok": False, "error": "update 的正文不能为空"}
                old = item["active"]
                entry = dict(
                    old, text=text, section=section or old.get("section", ""),
                    updated_at=event["ts"], rev=int(old.get("rev") or 1) + 1,
                )
                event.update(op="put", entry=entry, supersedes=entry_id)
            elif kind == "delete":
                event.update(op="del", reason=str(op.get("reason") or reason))
            elif kind == "move":
                if names and not section:
                    return {"ok": False, "error": "move 需要目标分区"}
                event["section"] = section
            elif kind == "pin":
                if not isinstance(op.get("pinned"), bool):
                    return {"ok": False, "error": "pin 需要布尔字段 pinned"}
                event["pinned"] = op["pinned"]
            else:
                return {"ok": False, "error": f"未知 op: {kind}，整批未执行"}
            mod.apply_event(state, event)
            events.append(event)
        if error := self._check_global_change(aid, previous, view.state_cost(state)):
            return error
        mod.append_events(aid_dir, device, events)
        return {"ok": True, "applied": len(events), "message": f"已应用 {len(events)} 项变更"}

    def preview_replace_chars(self, aid: str, content: str) -> int:
        """整篇替换后的注入成本预演（与 pack_injection 同口径）。

        预检必须按「写入后真正会被注入的东西」算：只比 content 的字符数会放行
        实际超限的写入（渲染后每条还要加 - [id] 行头）。
        """
        view_mod = self._core_view()
        state = self.memory_state(aid)
        plan = view_mod.diff_replace(state, content, self.memory_sections(aid))
        items = plan["kept"] + plan["updated"] + plan["added"]
        return int(view_mod.parsed_cost(items))

    @_memory_transaction
    def replace_global_memory(
        self, aid: str, content: str, confirm: bool = False, base: str = "", *, require_base: bool = False, dry_run: bool = False
    ) -> Dict[str, Any]:
        """整篇替换：解析为条目 diff，默认拒绝大量删除。"""
        self._ensure_migrated(aid)
        mod, view_mod = self._core_entries(), self._core_view()
        aid_dir = self._assistant_dir(aid)
        cur_base = mod.fingerprint(aid_dir)
        if base and base != cur_base:
            return {"ok": False, "error": "conflict", "cur_base": cur_base}
        state = mod.replay(aid_dir)
        sections = self.memory_sections(aid)
        if require_base and state["entries"] and not base:
            return {"ok": False, "error": "请先 memory_read(scope=global) 读取当前 base 再修改"}
        try:
            plan = view_mod.diff_replace(state, content, sections)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        projected = view_mod.parsed_cost(plan["kept"] + plan["updated"] + plan["added"])
        if error := self._check_global_change(aid, view_mod.state_cost(state), projected):
            return error
        if dry_run:
            return {"ok": True, "added": len(plan["added"]), "updated": len(plan["updated"]), "deleted": len(plan["removed"])}
        total = len(mod.active_entries(state)) or 1
        deleted = len(plan["removed"])
        if not confirm and deleted / total > 0.3:
            return {
                "ok": False,
                "error": "confirm_required",
                "removed": [e["text"][:40] for e in plan["removed"]],
                "kept": len(plan["kept"]),
                "added": len(plan["added"]),
            }
        events = []
        for item in plan["updated"]:
            entry = dict(item, updated_at=mod.now_iso(), rev=int(item.get("rev") or 1) + 1)
            events.append({"op": "put", "id": item["id"], "entry": entry, "supersedes": item["id"]})
        used_ids = set(state["entries"])
        for item in plan["added"]:
            entry = mod.new_entry(item["section"], item["text"], origin="agent", source={"kind": "replace"})
            if entry["id"] in used_ids:
                entry["id"] = mod.new_id(used_ids)
            used_ids.add(entry["id"])
            events.append({"op": "put", "id": entry["id"], "entry": entry})
        events.extend({"op": "del", "id": item["id"], "reason": "replace"} for item in plan["removed"])
        if plan["removed"] or plan["updated"]:
            self._snapshot_global_state(aid, state)
        mod.append_events(aid_dir, self.memory_device_id(), events)
        return {
            "ok": True,
            "chars": projected,
            "updated": len(plan["updated"]),
            "kept": len(plan["kept"]),
            "added": len(plan["added"]),
            "deleted": len(plan["removed"]),
        }

    def preview_global_memory_replace(self, aid: str, content: str, base: str) -> Dict[str, Any]:
        return self.replace_global_memory(aid, content, base=base, require_base=True, dry_run=True)

    def read_global_section(self, aid: str, name: str) -> str:
        """取全局记忆里某个分区的块（UI 点卡片查看用）；无此分区返回空串。"""
        store = self._core_store()
        return store.section_block_text(self.read_global_memory(aid), name)

    def write_global_memory(self, aid: str, content: str) -> bool:
        sections = self.memory_sections(aid)
        if sections and content.lstrip().startswith("- ") and "## " not in content:
            content = f"## {sections[0]['name']}\n{content}"
        r = self.replace_global_memory(aid, content, confirm=True)
        return bool(r.get("ok"))

    def read_project_memory(self, aid: str, workdir: str) -> str:
        return self._core_store().read_project_memory(workdir, aid)

    @_memory_transaction
    def write_project_memory(self, aid: str, workdir: str, content: str) -> bool:
        return self._core_store().write_project_memory(workdir, aid, content)

    def memory_fingerprint(self, aid: str, kind: str, workdir: str = "") -> str:
        """记忆版本指纹：global 用事件摘要（与视图渲染无关），project 仍用文件 stat。"""
        if kind == "global":
            self._ensure_migrated(aid)
            return self._core_entries().fingerprint(self._assistant_dir(aid))
        if kind == "project" and workdir:
            store = self._core_store()
            return store.memory_fingerprint(store.project_memory_path(workdir, aid))
        return ""

    @_memory_transaction
    def append_memory(self, aid: str, kind: str, text: str, workdir: str = "", section: str = "") -> Dict[str, Any]:
        """向全局/项目记忆追加一块（不覆盖已有内容）。

        global 走条目事件（section 必填于有分区时）；project 仍写 MEMORY.md 文本。
        """
        if kind == "global":
            return self.append_memory_entry(aid, section, text, origin="agent", source={"kind": "conversation"})
        if kind == "project" and workdir:
            store = self._core_store()
            return store.append_memory_file(
                store.project_memory_path(workdir, aid), text, section, limit=self.memory_max_chars(aid)["project"]
            )
        return {"ok": False, "error": "bad_kind"}

    # ── 全局记忆分区（用户可编辑 schema）──

    def memory_sections(self, aid: str) -> List[Dict[str, str]]:
        """读分区定义；文件缺失时落盘默认分区（首次打开即为可用骨架）。

        用户手动清空全部区（文件仍在）返回 []＝自由格式，不会被重新塞回默认值。
        """
        return self._core_store().ensure_default_sections(self._assistant_dir(aid))

    @_memory_transaction
    def set_memory_sections(self, aid: str, sections: List[Dict[str, str]]) -> Dict[str, Any]:
        """写分区定义；改名时同步改写 MEMORY.md 里的旧标题（避免制造孤儿）。

        改名识别：按列表位置对比新旧（UI 编辑只改 name/hint，不重排）。
        删除分区**不**动文件：孤儿标题保留，下次蒸馏重分配（用户决策 2026-10-25）。

        改完不失效 system prompt：分区名与配额都不在提示词里（已移入
        memory_read(scope=sections)），提示词只留一句「先读分区清单」的静态纪律。
        改名会同步改写 MEMORY.md 标题，但记忆内容走 SessionStart 快照，同样不影响提示词。
        """
        store = self._core_store()
        aid_dir = self._assistant_dir(aid)
        old = store.load_sections(aid_dir)
        r = store.save_sections(aid_dir, sections)
        if not r.get("ok"):
            return r
        new = store.load_sections(aid_dir)
        g_path = store.global_memory_path(aid_dir)
        text = store.read_text(g_path)
        renamed = []
        moves = []
        for i, old_item in enumerate(old):
            if i >= len(new):
                break
            old_name, new_name = old_item.get("name"), new[i].get("name")
            if old_name and new_name and old_name != new_name:
                renamed.append(f"{old_name}→{new_name}")
                moves.append((str(old_name), str(new_name)))
        if renamed and text.strip():
            for old_name, new_name in moves:
                text = store.rename_section_title(text, old_name, new_name)
            store.write_global_memory(aid_dir, text)
        if moves:
            # 事件层按 section 字段归属，改名必须显式搬移，否则条目会落在孤儿分区
            state = self.memory_state(aid)
            device = self.memory_device_id()
            for old_name, new_name in moves:
                for item in state["entries"].values():
                    active = item.get("active") or {}
                    if item.get("state") == "active" and str(active.get("section") or "") == old_name:
                        self._core_entries().append_event(
                            aid_dir, device, {"op": "move", "id": item["id"], "section": new_name}
                        )
        return {"ok": True, "count": len(new), "renamed": renamed}

    def memory_sections_block(self, aid: str) -> str:
        """分区清单 prompt 文本（蒸馏/说明书共用）；无分区返回空串。"""
        return self._core_store().sections_prompt_text(
            self.memory_sections(aid), self.memory_section_quotas(aid)
        )

    def default_memory_sections(self) -> List[Dict[str, str]]:
        """默认分区（UI 恢复默认用的唯一定义源）。"""
        return self._core_store().default_sections()


    def validate_global_memory(self, aid: str, content: str) -> Dict[str, Any]:
        """校验候选全局记忆是否符合分区 schema（空 schema 恒通过）。"""
        return self._core_store().validate_global_sections(content, self.memory_sections(aid))

    @_memory_transaction
    def write_memory_guarded(
        self,
        aid: str,
        kind: str,
        content: str,
        base: str = "",
        consolidate: bool = False,
        snapshot=None,
        workdir: str = "",
        before: str = "",
    ) -> Dict[str, Any]:
        """带护栏的整体替换（乐观锁 + 收缩确认 + 锁内快照）。"""
        store = self._core_store()
        if kind == "global":
            return self.replace_global_memory(aid, content, confirm=consolidate, base=base, require_base=True)
        if kind == "project" and workdir:
            return store.write_memory_guarded(
                store.project_memory_path(workdir, aid),
                content,
                base,
                consolidate,
                snapshot,
                before=before,
                limit=self.memory_max_chars(aid)["project"],
                require_base=True,
            )
        return {"ok": False, "error": "bad_kind"}

    def append_daily(
        self, aid: str, workdir: str, text: str, date: str = "", level: str = "INFO", summary: str = ""
    ) -> Dict[str, Any]:
        return self._core_store().append_daily(workdir, aid, text, date, level, summary)

    def list_daily(self, aid: str, workdir: str, limit: int = 7) -> List[Dict[str, Any]]:
        return self._core_store().list_daily(workdir, aid, limit)

    def read_daily(self, aid: str, workdir: str, date: str = "") -> str:
        return self._core_store().read_daily(workdir, aid, date)

    def read_daily_paged(
        self, aid: str, workdir: str, date: str = "", page: int = 1, per_page: int = 20, *, review_session=None
    ) -> Dict[str, Any]:
        return self._core_store().read_daily_paged(workdir, aid, date, page, per_page, review_session=review_session)

    def query_daily(
        self,
        aid: str,
        workdir: str,
        from_date: str = "",
        to_date: str = "",
        levels: Optional[List[str]] = None,
        search: str = "",
        summary_only: bool = False,
        page: int = 1,
        per_page: int = 20,
    ) -> Dict[str, Any]:
        return self._core_store().query_daily(
            workdir, aid, from_date, to_date, levels, search, summary_only, page, per_page
        )

    def daily_exists(self, aid: str, workdir: str, date: str = "") -> bool:
        return self._core_store().daily_exists(workdir, aid, date)

    def undistilled_daily_before(self, aid: str, workdir: str, before: str = "") -> List[str]:
        return self._core_store().undistilled_before(workdir, aid, before)

    def distill_batch_size(self) -> int:
        return self._core_store().DISTILL_BATCH

    def mark_daily_distilled(self, aid: str, workdir: str, date: str, *, review_session=None) -> Dict[str, Any]:
        return self._core_store().mark_distilled(workdir, aid, date, review_session=review_session)

    def distill_gate_block(self, aid: str, workdir: str) -> str:
        """新日首写门禁的蒸馏指令；无未蒸馏旧日志返回空串（工具层据此放行）。"""
        store = self._core_store()
        prompts = self._core_prompts()
        dates = store.undistilled_before(workdir, aid)
        if not dates:
            return ""
        return prompts.build_distill_gate(
            dates[: store.DISTILL_BATCH],
            str(store.project_memory_path(workdir, aid)),
            str(store.global_memory_path(self._assistant_dir(aid))),
            self.memory_sections(aid),
            self.memory_section_quotas(aid),
            self.memory_tone_ratio(aid),
        )

    # ── 快照 / 健康（用户侧恢复与状态，模型工具面不含）──

    def _snapshot_global_state(self, aid, state):
        store = self._core_store()
        a_dir = self._assistant_dir(aid)
        text = self._core_view().render_markdown(state, self.memory_sections(aid))
        return store.snapshot_memory(a_dir, "global", store.global_memory_path(a_dir), text=text)

    def snapshot_memory(self, aid: str, kind: str, workdir: str = "") -> Dict[str, Any]:
        """覆盖写前快照：global 取全局 MEMORY.md；project 取当前 workdir 的 MEMORY.md。"""
        store = self._core_store()
        a_dir = self._assistant_dir(aid)
        if kind == "global":
            return self._snapshot_global_state(aid, self.memory_state(aid))
        src = store.project_memory_path(workdir, aid)
        return store.snapshot_memory(a_dir, kind, src, workdir)

    def memory_snapshots(self, aid: str, kind: str, workdir: str = "") -> List[Dict[str, Any]]:
        return self._core_store().list_snapshots(self._assistant_dir(aid), kind, workdir)

    def read_memory_snapshot(self, aid: str, kind: str, name: str, workdir: str = "") -> str:
        return self._core_store().read_snapshot(self._assistant_dir(aid), kind, name, workdir)

    @_memory_transaction
    def restore_memory_snapshot(self, aid: str, kind: str, name: str, workdir: str = "") -> Dict[str, Any]:
        store = self._core_store()
        a_dir = self._assistant_dir(aid)
        target = store.global_memory_path(a_dir) if kind == "global" else store.project_memory_path(workdir, aid)
        if kind == "global":
            self.read_global_memory(aid)  # 使恢复前的反悔快照包含最新事件
        r = store.restore_snapshot(a_dir, kind, name, target, workdir)
        if kind == "global" and r.get("ok"):
            # 快照恢复了 MEMORY.md，需要重建事件层：清空事件后按恢复文本重新迁移
            self._core_entries().reset(a_dir)
            self._ensure_migrated(aid)
        return r

    def memory_health(self, aid: str, workdir: str = "") -> Dict[str, Any]:
        """健康聚合：未蒸馏天数 / 超限 / 上次蒸馏 / 快照数 / 漂移（UI 状态行 + 恢复弹窗数据源）。"""
        store = self._core_store()
        a_dir = self._assistant_dir(aid)
        lims = self.memory_max_chars(aid)
        g_chars = int(self.memory_usage_chars(aid)["global"])
        p_text = store.read_project_memory(workdir, aid).strip() if workdir else ""
        stale_days = 0
        last_distill = ""
        if workdir:
            pdir = store.project_dir(workdir, aid)
            if pdir.exists():
                undistilled = store.undistilled_before(workdir, aid)
                if undistilled:
                    d0 = datetime.strptime(undistilled[0], "%Y-%m-%d").date()
                    stale_days = (datetime.now().date() - d0).days
                newest = ""
                for f in pdir.glob("*.md"):
                    parsed = store.parse_daily_stem(f.stem)
                    if parsed and parsed[1] and parsed[0] > newest:
                        newest = parsed[0]
                last_distill = newest
        return {
            "stale_days": stale_days,
            "over_limit": {
                "global": g_chars > lims["global"],
                "project": bool(workdir) and len(p_text) > lims["project"],
            },
            "usage": {"global": [g_chars, lims["global"]], "project": [len(p_text), lims["project"]]},
            "last_distill": last_distill,
            "snapshot_counts": {
                "global": len(store.list_snapshots(a_dir, "global")),
                "project": len(store.list_snapshots(a_dir, "project", workdir)) if workdir else 0,
            },
            "drift": store.detect_workdir_drift(a_dir, workdir) if workdir else {"drifted": False},
        }

    def migrate_project_memory(self, aid: str, old_workdir: str, new_workdir: str) -> Dict[str, Any]:
        return self._core_store().migrate_project_memory(self._assistant_dir(aid), old_workdir, new_workdir)

    def dismiss_workdir_drift(self, aid: str, old_workdir: str) -> None:
        self._core_store().dismiss_drift(self._assistant_dir(aid), old_workdir)

    @_memory_transaction
    def clear_all_memory(self, aid: str, workdir: str = "") -> None:
        """清除该助手全部记忆（全局事件层 + 项目目录）；清除前强制快照（可恢复）；人工提示保留。"""
        store = self._core_store()
        a_dir = self._assistant_dir(aid)
        self.snapshot_memory(aid, "global")
        if workdir:
            store.snapshot_memory(a_dir, "project", store.project_memory_path(workdir, aid), workdir)
        self._core_entries().reset(a_dir)
        self._core_feedback().clear(self, aid)
        store.clear_memory(a_dir, workdir)

    # ── 经验 ──

    def experience_record(self, aid: str, category: str, content: str) -> Dict[str, Any]:
        return self._core_experience().record_entry(self._assistant_dir(aid), category, content)

    def experience_list(self, aid: str) -> List[Dict[str, Any]]:
        return self._core_experience().list_documents(self._assistant_dir(aid))

    def experience_read(self, aid: str, category: str) -> str:
        return self._core_experience().read_document(self._assistant_dir(aid), category)

    def experience_read_index(self, aid: str) -> str:
        return self._core_experience().read_index(self._assistant_dir(aid))

    def experience_delete(self, aid: str, category: str, index: int) -> Dict[str, Any]:
        return self._core_experience().delete_entry(self._assistant_dir(aid), category, index)

    @staticmethod
    def _current_workdir(pool=None) -> str:
        """当前应使用的项目工作目录（UI 查看/统计等无 tool_ctx 场景用）。

        pool（宿主 ctx 能力池）优先：宿主已按卡片形态解析窗口并裁剪授权
        （dock 卡=归属窗口，全局卡=当前选中 tab），插件只消费语义快照，
        全程不持有窗口对象。None（后台线程）时回退全局链路 caps_for
        （授权仍按 manifest 裁剪，host 由宿主按插件登记窗口/活跃窗口解析）。

        历史 bug（0.4.0）：manifest api_version=2 但 capabilities 漏声明
        window.current → caps_for 恒 None → 每次落到注册表 fallback 取
        「第一个注册窗口」的 workdir，多窗口下必然串味。故不再保留注册表
        直连兜底（也就不能再绕过声明裁剪）。
        """
        if pool is not None and "window.current" in pool:
            try:
                snap = pool["window.current"]
                snap = snap() if callable(snap) else snap
                if isinstance(snap, Mapping):
                    # 归属窗口明确未选项目时，不能回退到另一个活跃窗口。
                    return str(snap.get("workdir") or "")
            except Exception as e:
                logger.debug(f"[assistant_hub] 取能力池窗口快照失败，回退全局链: {e}")
        try:
            # 无池（后台线程等）：全局链路（授权仍按 manifest 声明裁剪）。
            # 卡片路径已由 _ctx_caps_pool() 实时刷新宿主 note_host。
            snap = _caps("window.current")
            if snap is not None:
                snap = snap()
            if snap and snap.get("workdir"):
                return str(snap["workdir"])
        except Exception as e:
            logger.debug(f"[assistant_hub] 全局链取窗口快照失败: {e}")
        return ""
