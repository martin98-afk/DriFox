# -*- coding: utf-8 -*-
"""subagents.py — 子代理实体层（可创建 / 可列举 / 可复用）

把「子代理」从一次性派发参数升级成**有身份的实体**：一个子代理记着自己的名字、
头像、人格、模型、权限与执行器，可以被反复派发、续聊、关闭，也能在 UI 里管理。

与 Agent 的关系
===============
``app.core.conversation.agent.Agent`` 仍是执行期的权威描述（谁跑、什么工具、
什么权限）。本模块负责**实体持久化**，构造时产出 Agent 兼容字段，供
``AgentManager`` 消费。字段同名同义，不做第二套语义。

存储
====
``<app_data>/assistant_hub/subagents/<id>/agent.yaml``
头像 ``.../<id>/avatars/assistant.{png,jpg,jpeg,webp,svg}``
人格直接引用 ``personas/<yuan>/persona.md``（与助手同一套，不复制）。
"""

from __future__ import annotations

import re
import shutil
import threading
import uuid
from copy import deepcopy
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml
from loguru import logger

from app.plugins.contracts.subagent import MODEL_TIERS

_ID_SAFE_RE = re.compile(r"[^a-z0-9_-]+")
_AVATAR_EXTS = ("png", "jpg", "jpeg", "webp", "svg")

_PALETTE = [
    "#7C3AED", "#DB2777", "#DC2626", "#EA580C", "#D97706", "#CA8A04",
    "#65A30D", "#16A34A", "#059669", "#0891B2", "#0284C7", "#2563EB",
    "#4F46E5", "#6D28D9", "#9333EA", "#475569",
]


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds")


def _pick_color(seed: str) -> str:
    h = sum(ord(c) for c in seed) if seed else 0
    return _PALETTE[h % len(_PALETTE)]


def _safe_id(name: str) -> str:
    """由名字生成稳定 id。

    中文/全非 ASCII 名字经 ASCII 归一后会变空，此时用 hash 前 6 位兜底，
    避免所有中文子代理都退化成同一个前缀。
    """
    raw = (name or "").strip()
    base = _ID_SAFE_RE.sub("-", raw.lower()).strip("-")
    short = uuid.uuid5(uuid.NAMESPACE_DNS, raw or "subagent").hex[:6]
    if not base:
        return f"sa-{short}"
    return f"{base}-{short}"


# 六档预置工具权限（与助手 tool_access 同语义，落成 Agent.permission 结构）
PERMISSION_PRESETS: Dict[str, Dict[str, Any]] = {
    "full": {},
    "coding": {k: "allow" for k in ("read", "glob", "grep", "bash", "write", "edit", "multi_edit")} | {"*": "deny"},
    "readonly": {k: "allow" for k in ("read", "glob", "grep", "get_diagnostics")} | {"*": "deny"},
    "minimal": {"*": "deny", "bash": "allow", "write": "allow", "edit": "allow"},
    "search": {"*": "deny", "websearch": "allow", "webfetch": "allow"},
    "none": {"*": "deny"},
}


@dataclass
class SubAgent:
    """子代理实体（磁盘 agent.yaml 一一对应）。"""

    id: str
    name: str = ""
    description: str = ""          # 对外描述：模型据此选择用哪个子代理
    yuan: str = "none"             # 人格（personas/<id>）；none = 无人格
    color: str = "#7C3AED"
    avatar_path: str = ""          # 相对 avatars/，空表示色块
    model: str = ""                # 空表示跟随「子代理默认模型」（system-subagent 插件设置）
    thinking_level: str = ""       # 空表示模型默认
    steps: Optional[int] = None
    permission: Dict[str, Any] = field(default_factory=dict)
    executor: Optional[Dict[str, Any]] = None
    created_at: str = ""
    updated_at: str = ""

    model_tier: str = ""
    model_profile: str = ""

    # ── 序列化 ──

    def to_yaml(self) -> str:
        d = {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "yuan": self.yuan,
            "color": self.color,
            "avatar_path": self.avatar_path,
            "model": self.model,
            "thinking_level": self.thinking_level,
            "model_tier": self.model_tier,
            "model_profile": self.model_profile,
            "steps": self.steps,
            "permission": self.permission or {},
            "executor": self.executor or {},
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }
        return yaml.safe_dump(
            {k: v for k, v in d.items() if v is not None},
            allow_unicode=True,
            sort_keys=False,
        )

    @classmethod
    def from_yaml(cls, text: str, default_id: str = "") -> "SubAgent":
        data = yaml.safe_load(text)
        if not isinstance(data, dict):
            raise ValueError("无效的子代理预设")
        return cls(
            id=str(data.get("id") or default_id),
            name=str(data.get("name") or ""),
            description=str(data.get("description") or ""),
            yuan=str(data.get("yuan") or "none"),
            color=str(data.get("color") or "#7C3AED"),
            avatar_path=str(data.get("avatar_path") or ""),
            model=str(data.get("model") or ""),
            model_tier=str(data.get("model_tier") or ""),
            model_profile=str(data.get("model_profile") or ""),
            thinking_level=str(data.get("thinking_level") or ""),
            steps=data.get("steps"),
            permission=data.get("permission") if isinstance(data.get("permission"), dict) else {},
            executor=(data.get("executor") or None) if isinstance(data.get("executor"), dict) else None,
            created_at=str(data.get("created_at") or ""),
            updated_at=str(data.get("updated_at") or ""),
        )

    @classmethod
    def new(
        cls,
        name: str,
        description: str = "",
        yuan: str = "none",
        id: Optional[str] = None,
        model: str = "",
        permission: Optional[Dict[str, Any]] = None,
        steps: Optional[int] = None,
        executor: Optional[Dict[str, Any]] = None,
        model_tier: str = "",
        model_profile: str = "",
    ) -> "SubAgent":
        sid = id or _safe_id(name)
        now = _now_iso()
        return cls(
            id=sid,
            name=name or sid,
            description=description,
            yuan=yuan or "none",
            color=_pick_color(sid),
            model=model,
            permission=dict(permission or {}),
            steps=steps,
            executor=executor or None,
            model_tier=model_tier,
            model_profile=model_profile,
            created_at=now,
            updated_at=now,
        )

    # ── 转换 ──

    def to_agent_def(self) -> Dict[str, Any]:
        """产出 Agent.from_dict 兼容定义（执行期权威描述）。

        mode 恒 subagent：实体只作子代理，不进主代理列表。
        """
        return {
            "name": self.id,
            "display_name": self.name,
            "description": self.description or self.name,
            "mode": "subagent",
            "model_tier": self.model_tier,
            "model_profile": self.model_profile,
            "permission": dict(self.permission or {}),
            "model": self.model or None,
            "steps": self.steps,
            "color": self.color,
            "avatar": self.avatar_path or None,
            "executor": self.executor or None,
            "hidden": False,
            "inherit_history": False,
        }

    def display_line(self) -> str:
        """清单行：``id (name) — [model] — description``，对齐 hana 的花名册格式。"""
        head = f"{self.id} ({self.name})" if self.name and self.name != self.id else self.id
        parts = [head]
        if self.model:
            parts.append(f"[{self.model}]")
        if self.description:
            parts.append(self.description[:120])
        return " — ".join(parts)


class SubAgentStore:
    """子代理实体库（单例）。根目录与助手共用 ``assistant_hub``。"""

    _instance: Optional["SubAgentStore"] = None
    _lock = threading.Lock()

    def __init__(self, root: Path):
        self._root = Path(root)
        self._items: Dict[str, SubAgent] = {}
        self._loaded = False
        self.personas = None
        self._io_lock = threading.RLock()

    # ── 单例 ──

    @classmethod
    def get_instance(cls, root: Optional[Path] = None) -> "SubAgentStore":
        with cls._lock:
            if cls._instance is None:
                if root is None:
                    raise RuntimeError("SubAgentStore 首次创建需要 root")
                cls._instance = cls(root)
            elif root is not None and Path(root) != cls._instance._root:
                cls._instance._root = Path(root)
                cls._instance._loaded = False
            inst = cls._instance
        inst._ensure_loaded()
        return inst

    @classmethod
    def reset_instance(cls) -> None:
        with cls._lock:
            cls._instance = None

    # ── 路径 ──

    @property
    def root(self) -> Path:
        return self._root

    def _dir(self, sid: str) -> Path:
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", sid) or (self._root / sid).resolve().parent != self._root.resolve():
            raise ValueError("无效的预设 ID")
        return self._root / sid

    def _yaml_path(self, sid: str) -> Path:
        return self._dir(sid) / "agent.yaml"

    def _avatar_dir(self, sid: str) -> Path:
        return self._dir(sid) / "avatars"

    # ── 加载 ──

    def _ensure_loaded(self) -> None:
        with self._io_lock:
            if self._loaded:
                return
            self._items.clear()
            try:
                if self._root.exists():
                    for entry in sorted(self._root.iterdir()):
                        if not entry.is_dir():
                            continue
                        yp = entry / "agent.yaml"
                        if not yp.exists():
                            continue
                        try:
                            sa = SubAgent.from_yaml(yp.read_text(encoding="utf-8"), entry.name)
                        except Exception as e:
                            logger.warning(f"[subagents] 读取 {yp} 失败: {e}")
                            continue
                        if sa.id:
                            if sa.id == entry.name:
                                self._items[sa.id] = sa
            except Exception as e:
                logger.warning(f"[subagents] 扫描根目录失败: {e}")
            self._loaded = True

    def reload(self) -> None:
        self._loaded = False
        self._ensure_loaded()

    # ── 读写 ──

    def _definition(self, sa):
        definition = sa.to_agent_def()
        if sa.yuan != "none" and self.personas is not None:
            persona = self.personas().get(sa.yuan)
            if persona and persona.prompt:
                definition["prompt"] = f"{sa.description}\n\n{persona.prompt}"
        return definition

    def publish(self, sa):
        from app.plugins.registries.contribution_registry import ContributionRegistry

        ContributionRegistry.get_instance().register_agent("assistant_hub", self._definition(sa))

    def get(self, sid: str) -> Optional[SubAgent]:
        with self._io_lock:
            self._ensure_loaded()
            return deepcopy(self._items.get(sid))

    def find(self, ref: str) -> Optional[SubAgent]:
        ref = (ref or "").strip()
        with self._io_lock:
            self._ensure_loaded()
            match = self._items.get(ref) or next((sa for sa in self._items.values() if sa.name == ref), None)
            return deepcopy(match)

    def list(self) -> List[SubAgent]:
        with self._io_lock:
            self._ensure_loaded()
            return deepcopy(sorted(self._items.values(), key=lambda s: (s.created_at, s.id)))

    def save(self, sa: SubAgent, *, avatar: Optional[tuple[bytes, str]] = None) -> SubAgent:
        from app.plugins.registries.contribution_registry import ContributionRegistry

        with self._io_lock:
            self._ensure_loaded()
            if not sa.name.strip():
                raise ValueError("名字必填")
            if any({sa.name, sa.id} & {other.name, other.id} for other in self._items.values() if other.id != sa.id):
                raise ValueError("子代理名字或 ID 已被使用")
            if sa.model_tier and sa.model_tier not in MODEL_TIERS:
                raise ValueError("未知模型档位")
            if sa.steps is not None and (type(sa.steps) is not int or sa.steps < 1):
                raise ValueError("最大轮数须为正整数")
            sa = replace(sa, updated_at=_now_iso())
            target = self._yaml_path(sa.id)
            avatar_dir = self._avatar_dir(sa.id)
            staged = None
            if avatar is not None:
                data, ext = avatar
                ext = ext.lower().lstrip(".")
                if not data or ext not in _AVATAR_EXTS:
                    raise ValueError("请选择支持的头像文件")
                staged = avatar_dir / f"assistant-{uuid.uuid4().hex}.{ext}"
                sa.avatar_path = f"avatars/{staged.name}"
            definition = self._definition(sa)
            avatar_dir.mkdir(parents=True, exist_ok=True)
            temp = target.with_suffix(".tmp")
            previous = self._items.get(sa.id)
            try:
                if staged is not None and avatar is not None:
                    staged.write_bytes(avatar[0])
                temp.write_text(sa.to_yaml(), encoding="utf-8")
                temp.replace(target)
            except Exception:
                temp.unlink(missing_ok=True)
                if staged is not None:
                    staged.unlink(missing_ok=True)
                raise
            self._items[sa.id] = deepcopy(sa)
            ContributionRegistry.get_instance().register_agent("assistant_hub", definition)
            if previous and previous.avatar_path and previous.avatar_path != sa.avatar_path:
                try:
                    (avatar_dir / Path(previous.avatar_path).name).unlink(missing_ok=True)
                except OSError as exc:
                    logger.warning(f"[subagents] 清理旧头像失败: {exc}")
            return sa

    def create(self, *, avatar=None, **kwargs) -> SubAgent:
        if not str(kwargs.get("name") or "").strip():
            raise ValueError("名字必填")
        sa = SubAgent.new(**kwargs)
        with self._io_lock:
            if self.get(sa.id) is not None:
                raise ValueError(f"子代理已存在: {sa.id}")
            return self.save(sa, avatar=avatar)

    def update(self, original: SubAgent, *, avatar=None, **changes) -> SubAgent:
        with self._io_lock:
            if self.get(original.id) != original:
                raise ValueError("子代理已被修改或删除，请刷新后重新编辑")
            if "id" in changes:
                raise ValueError("子代理 ID 无法更改")
            return self.save(replace(original, **changes), avatar=avatar)

    def delete(self, sid: str) -> bool:
        with self._io_lock:
            self._ensure_loaded()
            if sid not in self._items:
                return False
            from app.plugins.registries.contribution_registry import ContributionRegistry

            d = self._dir(sid)
            if d.exists():
                shutil.rmtree(d)
            self._items.pop(sid)
            ContributionRegistry.get_instance().unregister_agent("assistant_hub", sid)
            return True

    # ── 头像 ──

    def avatar_path(self, sid: str) -> Optional[Path]:
        sa = self.get(sid)
        if sa is None or not sa.avatar_path:
            return None
        p = self._avatar_dir(sid) / Path(sa.avatar_path).name
        return p if p.exists() else None

    def save_avatar_bytes(self, sid: str, data: bytes, ext: str) -> Optional[Path]:
        sa = self.get(sid)
        if sa is None:
            return None
        try:
            self.update(sa, avatar=(data, ext))
        except (OSError, ValueError) as exc:
            logger.warning(f"[subagents] 写头像失败: {exc}")
            return None
        return self.avatar_path(sid)

    def clear_avatar(self, sid: str) -> bool:
        sa = self.get(sid)
        if sa is None:
            return False
        self.update(sa, avatar_path="")
        return True
