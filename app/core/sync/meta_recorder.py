# -*- coding: utf-8 -*-
"""同步元数据记账器：把配置写入翻译成 LWW 条目表。

与 UI 解耦：只接收「某个配置项路径从旧值变成新值」，不依赖 Qt 信号。
真实接线见 ``bind_settings``（对 Settings 的全部 ConfigItem 挂 valueChanged）。

集合型配置项（见 lww.COLLECTION_KEYS）做前后 diff：新增条目打 t、
消失条目写墓碑、值变化的条目打 t。未登记的配置项整块作为一个条目。
"""

from __future__ import annotations

import hashlib
import json
import threading
from contextlib import contextmanager
from typing import Callable, Dict, List, Optional, TypedDict

from app.core.sync.lww import (
    COLLECTION_KEYS,
    Entry,
    LamportClock,
    element_key,
    entry_ts,
    is_tombstone,
    live,
    seeded,
    tombstone,
)

META_VERSION = 1

# 不得进入同步条目表的配置项路径：
# - System.SyncMeta：元数据自身（否则每次 dump 改变自身内容 → 无限自激）
# - LLM.SelectedModel：本机上次选中的模型，存 cache/app_state.json，不参与 LWW
# - Gitee.UserToken / UserRefreshToken / TokenExpiresAt：设备本地 OAuth 凭证。
#   上传时已被 ``_strip_gitee_token_bytes`` 从文件里剔除，但 SyncMeta 若不排除
#   它们，条目表里仍留着「本机 token 比云端新」的记录，每轮合并都被
#   ``lift_session_touched`` 抬到云端 clock 之上并回传 —— 日志里表现为
#   「本次会话有 N 个条目改动，已抬到远端版本之上: Gitee.TokenExpiresAt,
#   Gitee.UserRefreshToken, Gitee.UserToken」，纯噪声且会让多端互相制造假更新。
META_ITEM_PATHS = frozenset(
    {
        "System.SyncMeta",
        "LLM.SelectedModel",
        "Gitee.UserToken",
        "Gitee.UserRefreshToken",
        "Gitee.TokenExpiresAt",
    }
)


def value_hash(value: object) -> str:
    try:
        raw = json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)
    except Exception:
        raw = repr(value)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class SyncState(TypedDict):
    version: int
    clock: int
    entries: dict[str, Entry]


class SyncMetaRecorder:
    def __init__(self, device: str = "") -> None:
        self.state: SyncState = {"version": META_VERSION, "clock": 0, "entries": {}}
        # 本设备标识：写进条目，供 t 相同时做确定性裁决
        self.device = device
        # path（group.name）→ 该配置项当前值，用于 diff 出集合条目的增删
        self.values: Dict[str, object] = {}
        self._clock = LamportClock(0)
        self._lock = threading.RLock()
        self._suppress_depth = 0
        # 本次会话（attach 之后）由本机真实写过的条目路径。
        # 云端 clock 可能高于本地（上次会话 clock 未落盘 / 旧版本残留），
        # 单纯 tick 出来的 t 未必能压过它；合并时用这份集合兜底。
        self._session_touched: set = set()

    # ── 生命周期 ─────────────────────────────────────────

    def attach(self, config: Dict[str, object], state: object) -> None:
        """装载现状：config 是 app.config 结构，state 是已存的元数据（JSON 串或 dict）。

        不自动补条目：补 t 的时机由调用方决定（见 ``seed_missing``）。合并场景下
        必须先 ``observe_clock(远端 clock)`` 再 seed，否则本地补出来的 t 会低于
        远端已有序号，导致「首次升级时远端全胜、本地独有改动被覆盖」。
        """
        with self._lock:
            self.values = _item_values(config)
            loaded = load_state(state)
            # 本地态路径的存量条目（升级前遗留 / 旧版上传的）一律丢弃：
            # 留着会让 dump 把它们重新写回 SyncMeta，切模型就触发一次上传
            entries = {k: v for k, v in (loaded.get("entries") or {}).items() if k not in META_ITEM_PATHS}
            self.state = {
                "version": META_VERSION,
                "clock": int(loaded.get("clock") or 0),
                "entries": entries,
            }
            self._clock = LamportClock(int(self.state["clock"] or 0))
            for entry in self._entries().values():
                self._clock.observe(entry.get("t"))

    def observe_clock(self, value: object) -> None:
        """把外部（远端）的 Lamport 计数纳入本机时钟，保证后续 tick 高于它。"""
        with self._lock:
            self._clock.observe(value)
            self._sync_clock()

    def seed_missing(self) -> None:
        """为还没有元数据的条目补 t（首次升级视为当前时刻的新增）。

        已存在元数据的条目一律不动，否则每次启动都会把 ts 顶到最新，
        导致其他设备的真实修改永远输给本机「什么都没改但 ts 更新」。

        种出的条目带种子标记（s=true）：本机不知道这条记录的历史，
        合并裁决时不得凭 observe_clock 抬高的 t 压过另一侧的显式墓碑，
        否则孤儿元素（数组有、条目表无）会在每次合并中凭空复活。
        """
        with self._lock:
            entries = self._entries()
            for path, value in self.values.items():
                kind = COLLECTION_KEYS.get(path)
                if kind == "dict":
                    for k, v in (value.items() if isinstance(value, dict) else []):
                        epath = f"{path}.{k}"
                        if epath not in entries:
                            entries[epath] = seeded(value_hash(v), self._clock.tick(), self.device)
                    continue
                if kind == "list":
                    for elem in value if isinstance(value, list) else []:
                        epath = f"{path}.{element_key(elem)}"
                        if epath not in entries:
                            entries[epath] = seeded(value_hash(elem), self._clock.tick(), self.device)
                    continue
                if path not in entries:
                    entries[path] = seeded(value_hash(value), self._clock.tick(), self.device)
            self.state["entries"] = entries
            self._sync_clock()

    def set_device(self, device: str) -> None:
        """补设设备标识（Settings 早期绑定时还拿不到，enable() 时补上）。

        只影响此后 tick 的新条目；存量条目已落盘，改写它们的 dv 会改变
        平局裁决结果，不做追溯。
        """
        if not device:
            return
        with self._lock:
            self.device = device

    def session_touched(self) -> set:
        """本次会话本机真实改过的条目路径（供合并时兜底抬高 t）。"""
        with self._lock:
            return set(self._session_touched)

    def lift_session_touched(self, floor: int) -> list:
        """把本次会话改过的条目 t 抬到 ``floor`` 之上，返回被抬高的路径。

        云端 clock 可能高于本地（上次会话 clock 未落盘、旧版本残留、崩溃），
        本地 tick 出来的序号压不过它，合并时本地刚改的值仍会被云端旧内容
        覆盖。对「本次会话确实写过」的条目抬起下界，是安全的：这些值就是
        用户刚刚的操作结果，本来就该赢过任何云端旧版本。
        """
        lifted: list = []
        with self._lock:
            entries = self._entries()
            for path in self._session_touched:
                cur = entries.get(path)
                if not isinstance(cur, dict) or is_tombstone(cur):
                    continue
                if entry_ts(cur) >= floor:
                    continue
                cur["t"] = floor
                lifted.append(path)
            if lifted:
                self._clock.observe(floor)
                self._sync_clock()
        return lifted

    def clear_session_touched(self) -> None:
        """清空「本会话改过」集合（一次成功上传/合并之后调用）。

        抬高只是为了让本机刚改的值压过云端更高的 clock；这些值已经随本次
        上传进了云端，再留着抬高记录会让下一轮合并重新制造一次平局冲突：
        两端都把各自的值抬到 remote_clock+1，谁都不收敛，配置在设备间来回覆盖。
        """
        with self._lock:
            self._session_touched.clear()

    @contextmanager
    def suppress(self):
        """抑制记账（下载合并写回内存时必须用，否则会把远端改动记成本机修改）。"""
        with self._lock:
            self._suppress_depth += 1
        try:
            yield
        finally:
            with self._lock:
                self._suppress_depth -= 1

    def begin_suppress(self) -> None:
        with self._lock:
            self._suppress_depth += 1

    def end_suppress(self) -> None:
        with self._lock:
            if self._suppress_depth > 0:
                self._suppress_depth -= 1

    def reset_suppress(self) -> None:
        """异常兜底：抑制计数归零，防止一次异常后记账器永久静默。"""
        with self._lock:
            self._suppress_depth = 0

    # ── 记录 ─────────────────────────────────────────────

    def on_item_changed(self, path: str, old: object, new: object) -> None:
        if self._suppress_depth:
            return
        if path in META_ITEM_PATHS:
            # 不上云的条目（元数据自身 / 本机模型选择 / 设备本地凭证）不得记账：
            # 进了 _session_touched 就会被 lift_session_touched 抬到云端 clock
            # 之上，每轮同步都制造一次「本机更新」的假象。
            return
        with self._lock:
            kind = COLLECTION_KEYS.get(path)
            if kind == "dict":
                self._diff_dict(path, old, new)
            elif kind == "list":
                self._diff_list(path, old, new)
            else:
                self._touch(path, new)
            self.values[path] = new
            self._sync_clock()

    def _touch(self, path: str, value: object) -> None:
        self._entries()[path] = live(value_hash(value), self._clock.tick(), self.device)
        self._session_touched.add(path)

    def _diff_dict(self, path: str, old: object, new: object) -> None:
        old_d = old if isinstance(old, dict) else {}
        new_d = new if isinstance(new, dict) else {}
        for k, v in new_d.items():
            if old_d.get(k) != v:
                self._touch(f"{path}.{k}", v)
        for k, v in old_d.items():
            if k not in new_d:
                _epath = f"{path}.{k}"
                self._entries()[_epath] = tombstone(value_hash(v), self._clock.tick(), self.device)
                self._session_touched.add(_epath)

    def _diff_list(self, path: str, old: object, new: object) -> None:
        old_l: List[object] = list(old) if isinstance(old, list) else []
        new_l: List[object] = list(new) if isinstance(new, list) else []
        old_map = {element_key(e): e for e in old_l}
        new_map = {element_key(e): e for e in new_l}
        for k, v in new_map.items():
            if old_map.get(k) != v:
                self._touch(f"{path}.{k}", v)
        for k, v in old_map.items():
            if k not in new_map:
                _epath = f"{path}.{k}"
                self._entries()[_epath] = tombstone(value_hash(v), self._clock.tick(), self.device)
                self._session_touched.add(_epath)

    def _sync_clock(self) -> None:
        self.state["clock"] = self._clock.value

    # ── 序列化 ───────────────────────────────────────────

    def _entries(self) -> Dict[str, Entry]:
        entries = self.state.get("entries")
        if not isinstance(entries, dict):
            entries = {}
            self.state["entries"] = entries
        return entries  # type: ignore[return-value]

    def entries(self) -> Dict[str, Entry]:
        with self._lock:
            return {
                str(k): dict(v)
                for k, v in self._entries().items()
                if isinstance(v, dict)
            }

    def dump(self) -> str:
        with self._lock:
            self._sync_clock()
            return json.dumps(self.state, ensure_ascii=False, sort_keys=True)

    def replace_entries(self, entries: Dict[str, Entry], clock: int) -> None:
        """合并完成后回写条目表（调用方负责给出合并后的 clock）。"""
        with self._lock:
            self.state["entries"] = {str(k): dict(v) for k, v in entries.items()}
            self._clock = LamportClock(max(int(clock or 0), self._clock.value))
            self._sync_clock()


def _item_values(config: object) -> Dict[str, object]:
    out: Dict[str, object] = {}
    if not isinstance(config, dict):
        return out
    for group, items in config.items():
        if not isinstance(items, dict):
            continue
        for name, value in items.items():
            path = f"{group}.{name}"
            if path in META_ITEM_PATHS:
                # 元数据自身不进条目表：否则每次 dump 都改变自身内容 →
                # 下次 seed 发现 hash 变了 → 打新 t → 又改变内容，无限自激
                continue
            out[path] = value
    return out


def load_state(raw: object) -> SyncState:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw or "{}")
        except Exception:
            raw = {}
    if not isinstance(raw, dict):
        raw = {}
    entries = raw.get("entries")
    return {
        "version": META_VERSION,
        "clock": int(raw.get("clock") or 0),
        "entries": entries if isinstance(entries, dict) else {},
    }


def merge_clock(local: object, remote: object) -> int:
    """合并两份元数据的 Lamport 计数：取大者。"""
    try:
        a = load_state(local)["clock"]
    except Exception:
        a = 0
    try:
        b = load_state(remote)["clock"]
    except Exception:
        b = 0
    return max(a, b)


# ── Settings 接线 ───────────────────────────────────────

_recorder_singleton: Optional[SyncMetaRecorder] = None

def get_bound_recorder() -> Optional["SyncMetaRecorder"]:
    """返回已绑定的记账器（未绑定返回 None）。

    供 ``Settings.save()`` 落地时取权威条目表：内存里的 ``System.SyncMeta``
    是启动时的快照，记账器 tick 之后不会回写内存，直接用 ``toDict()`` 落盘
    会把条目表回滚到旧版本。
    """
    return _recorder_singleton


def bind_settings(cfg, device: str = "") -> SyncMetaRecorder:
    """把记账器接到 Settings 的全部 ConfigItem 上（幂等，全局单例）。

    只负责 app.config 内存侧的变化采集；合并下载写回内存时由调用方
    ``begin_suppress`` / ``end_suppress`` 抑制，避免把远端内容记成本机改动。
    """
    global _recorder_singleton
    if _recorder_singleton is not None:
        return _recorder_singleton

    from qfluentwidgets.common.config import ConfigItem

    rec = SyncMetaRecorder(device)
    rec.attach(cfg.toDict(serialize=False), getattr(cfg, "sync_meta").value)
    rec.seed_missing()

    for name in dir(type(cfg)):
        item = getattr(type(cfg), name)
        if not isinstance(item, ConfigItem) or item is getattr(cfg, "sync_meta", None):
            continue
        if item.key in META_ITEM_PATHS:
            continue  # 本地态/元数据自身不接线：不打 t、不进条目表
        item.valueChanged.connect(_make_handler(rec, item))

    _recorder_singleton = rec
    return rec


def _make_handler(rec: SyncMetaRecorder, item) -> Callable[[object], None]:
    def _handler(_new):
        try:
            path = item.key
            rec.on_item_changed(path, rec.values.get(path), item.value)
        except Exception:
            pass

    # 保持引用：Qt 信号连接不持有 Python 侧强引用时可能被回收
    item._drifox_sync_handler = _handler
    return _handler


def reset_recorder_singleton() -> None:
    """测试用：清空全局单例（生产路径不调用）。"""
    global _recorder_singleton
    _recorder_singleton = None
