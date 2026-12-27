# -*- coding: utf-8 -*-
"""子智能体运行面板的窗口桥接

职责：把「每窗口一个 SubAgentManager」的事件流投影到该窗口最新 assistant 卡片上的
内嵌运行面板。三件事：

1. **窗口发现**：管理器由 ``SubAgentHost`` 按窗口创建，本桥只按 window_id 取实例
   （1s 心跳重取，管理器换实例即重绑；其余全部走信号）。
2. **状态投影**：运行中任务的状态记在桥里（``_tasks``），行只是投影。迁卡后新卡
   上新面板从桥里全量补齐，不依赖旧面板实例。
3. **动作回落**：行内「进入会话」「停止」交给窗口宿主（``SubAgentHost``）执行。
"""

import time
from typing import Any, Dict, List, Optional, Tuple

from drifox_zero.sdk import use
from loguru import logger
from PyQt5.QtCore import QObject, QTimer

extensions_capabilities = use("service.extension_host:capabilities")

try:  # 无包上下文（测试按单文件加载本模块）时钩子不可用，退回仅运行态投影
    from .run_panel import register_panel_created_hook, unregister_panel_created_hook
except ImportError:  # pragma: no cover - 仅单文件加载路径
    register_panel_created_hook = None  # type: ignore[assignment]
    unregister_panel_created_hook = None  # type: ignore[assignment]

PANEL_ID = "subagent_run"
_SELF_PLUGIN = "system-subagent"
_HEARTBEAT_MS = 1000
# task_id → 行 key 映射保留上限（追问沿用的 thread_id 映射，防长期运行无限累积）
_MAX_TASK_ROWS = 2048
# 跨会话完成态保留上限：等窗口切回任务所属会话后补投影收尾，防无限累积
_MAX_RETAINED_FINISHED = 64

_PHASE_LABELS = {
    "compacting": "正在整理上下文",
    "waiting_model": "等待模型响应",
    "generating": "模型输出中",
    "planning_tools": "正在准备工具",
    "running_tools": "正在执行工具",
}


def _alive(widget: Any) -> bool:
    """widget 是否存活（已 deleteLater 的 wrapper 一律按不存活处理）"""
    if widget is None:
        return False
    try:
        from PyQt5 import sip

        return not sip.isdeleted(widget)
    except Exception:
        return True


class _Binding:
    """单个窗口的 manager 绑定：连接表 + 宿主引用"""

    __slots__ = ("window_id", "main_widget", "manager", "connections")

    def __init__(self, window_id: str, main_widget: Any, manager: Any):
        self.window_id = window_id
        self.main_widget = main_widget
        self.manager = manager
        # 管理器与运行中的执行器可以比本次 UI 加载活得更久，按任务单独撤销订阅。
        self.connections: Dict[str, List[Tuple[Any, str, Any]]] = {}

    def connect(self, source, name: str, slot, task_id: str = "") -> None:
        signal = getattr(source, name, None)
        if signal is None:
            return
        try:
            signal.connect(slot)
            # Qt 发送者可能先于完成通知释放，不能缓存悬空的 pyqtBoundSignal。
            self.connections.setdefault(task_id, []).append((source, name, slot))
        except RuntimeError, TypeError:
            logger.warning(f"[system-subagent] 信号连接失败 {signal}")

    def disconnect(self, task_id: str) -> None:
        for source, name, slot in self.connections.pop(task_id, []):
            try:
                if _alive(source):
                    getattr(source, name).disconnect(slot)
            except RuntimeError, TypeError, AttributeError:
                pass


class SubAgentRunBridge(QObject):
    """把子智能体运行态推到消息卡内嵌面板（每窗口一份绑定）。"""

    def __init__(self, registry: Any, host: Any, parent: Optional[QObject] = None):
        super().__init__(parent)
        self._registry = registry
        self._host = host
        self._bindings: Dict[str, _Binding] = {}
        # task_id → 运行中任务记录（完成后即出表，行留在面板上）
        self._tasks: Dict[str, Dict[str, Any]] = {}
        # task_id → 面板行 key（同子线程的追问/重试/恢复沿用 thread_id，归到同一行）
        self._task_rows: Dict[str, str] = {}
        # 面板构造钩子（start 注册 / stop 注销；历史回填的面板也经它接线）
        self._panel_hook: Optional[Any] = None

        self._heartbeat = QTimer(self)
        self._heartbeat.setInterval(_HEARTBEAT_MS)
        self._heartbeat.timeout.connect(self._sync_windows)

    # ── 生命周期 ──

    def start(self) -> None:
        """启动心跳并立刻做一次扫描（插件在窗口已就绪时加载，别等 1s）。"""
        if register_panel_created_hook is not None:
            self._panel_hook = self._wire_panel
            register_panel_created_hook(self._panel_hook)
        self._sync_windows()
        self._heartbeat.start()

    def stop(self) -> None:
        """停心跳 + 解绑全部 manager + 清面板（热重载/退出）"""
        self._heartbeat.stop()
        for binding in list(self._bindings.values()):
            self._unbind(binding)
        self._bindings.clear()
        self._tasks.clear()
        self._task_rows.clear()
        hook, self._panel_hook = self._panel_hook, None
        if hook is not None and unregister_panel_created_hook is not None:
            unregister_panel_created_hook(hook)
        try:
            self._registry.detach_card_inline_panel(PANEL_ID)
        except Exception:
            pass

    # ── 窗口扫描与绑定 ──

    def _iter_windows(self):
        """遍历存活窗口：优先用注册表的窗口表（system-timer 同款先例）。"""
        windows = getattr(self._registry, "_window_main_widgets", None) or {}
        for window_id, mw in list(windows.items()):
            if _alive(mw):
                yield window_id, mw

    def _sync_windows(self) -> None:
        """心跳：窗口增减 / manager 变更时重建绑定。"""
        seen = set()
        try:
            for window_id, mw in self._iter_windows():
                seen.add(window_id)
                manager = self._host.manager_for(window_id)
                binding = self._bindings.get(window_id)
                if binding is not None and (binding.manager is manager and binding.main_widget is mw):
                    continue
                if binding is not None:
                    self._unbind(binding)
                    self._bindings.pop(window_id, None)
                if manager is not None:
                    self._bind(window_id, mw, manager)
        except Exception as e:  # noqa: BLE001 - 心跳异常不能打断 UI
            logger.warning(f"[system-subagent] 运行面板窗口同步失败: {e}")

        # 窗口已关闭：解绑（面板随卡片一起销毁）
        for window_id in [wid for wid in self._bindings if wid not in seen]:
            self._unbind(self._bindings.pop(window_id, None))

        try:
            self._flush_window_tasks()
        except Exception as e:  # noqa: BLE001 - 补投影异常不能打断心跳
            logger.debug(f"[system-subagent] 运行面板补投影失败: {e}")

    def _window_session_id(self, window_id: str) -> str:
        """窗口当前显示的会话 id（UI 绑定会话；取不到返回空串）。"""
        binding = self._bindings.get(window_id)
        mw = binding.main_widget if binding is not None else None
        if not _alive(mw):
            return ""
        backend = getattr(mw, "backend", None)
        if backend is None:
            return ""
        sid = str(getattr(backend, "_ui_session_id", "") or "")
        if sid:
            return sid
        try:
            session = backend.get_current_session()
        except Exception:  # noqa: BLE001
            session = None
        return str(getattr(session, "session_id", "") or "")

    def _flush_window_tasks(self) -> None:
        """心跳补投影：窗口切回任务所属会话后，把挂起的行/完成态补到当前卡片。

        只处理「任务所属会话 == 窗口当前会话」的记录，避免在当前会话卡片上
        无端创建空面板；跨会话完成的记录在此处收尾后出表。
        """
        for window_id in list(self._bindings):
            current_sid = self._window_session_id(window_id)
            if not current_sid:
                continue
            for task_id, rec in list(self._tasks.items()):
                if rec.get("window_id") != window_id:
                    continue
                if str(rec.get("session_id") or "") != current_sid:
                    continue
                panel = self._panel_or_project(window_id, task_id)
                if panel is None:
                    continue
                if rec.get("finished"):
                    try:
                        panel.finish_task(self._row_key(task_id), bool(rec.get("success", True)))
                    except RuntimeError, AttributeError:
                        pass
                    self._tasks.pop(task_id, None)

    def _bind(self, window_id: str, main_widget: Any, manager: Any) -> None:
        binding = _Binding(window_id, main_widget, manager)

        binding.connect(
            manager,
            "task_started",
            lambda tid, name, desc: self._on_task_started(window_id, tid, name, desc),
        )
        binding.connect(manager, "task_finished", lambda tid, result: self._on_task_finished(window_id, tid, result))
        binding.connect(
            manager,
            "delivery_status",
            lambda tid, status: self._on_delivery_status(window_id, tid, status),
        )
        self._bindings[window_id] = binding
        logger.debug(f"[system-subagent] 运行面板已绑定窗口 {window_id}")

        # 先订阅，再补当前任务。UI 热重载只会创建新桥，不会重发 task_started。
        for task_id, executor in list(getattr(manager, "_running_tasks", {}).items()):
            self._on_task_started(
                window_id,
                task_id,
                getattr(executor, "agent_name", ""),
                getattr(executor, "task_description", ""),
                restore=True,
            )

    def _unbind(self, binding: Optional[_Binding]) -> None:
        if binding is None:
            return
        for key in list(binding.connections):
            binding.disconnect(key)
        for task_id, task in list(self._tasks.items()):
            if task["window_id"] == binding.window_id:
                self._tasks.pop(task_id)
                self._task_rows.pop(task_id, None)

    # ── manager 事件 ──

    def _row_key(self, task_id: str) -> str:
        """task_id → 面板行 key（同子线程续聊沿用 thread_id，缺省 task_id 自身）。"""
        return self._task_rows.get(task_id, task_id)

    def _thread_id_for_task(self, manager: Any, task_id: str) -> str:
        """任务所属子线程 id；取不到（无 thread_store 的旧路径/替身）回退 task_id。"""
        mapping = getattr(manager, "_task_thread_ids", None)
        if mapping is not None:
            try:
                tid = str(mapping.get(task_id) or "")
            except Exception:  # noqa: BLE001 - 映射读取失败按独立线程
                tid = ""
            if tid:
                return tid
        store = getattr(manager, "thread_store", None)
        if store is not None:
            try:
                tid = str(store.thread_for_turn(task_id) or "")
            except Exception:  # noqa: BLE001 - 存储查询失败按独立线程
                tid = ""
            if tid:
                return tid
        return task_id

    def _on_task_started(
        self, window_id: str, task_id: str, agent_name: str, task_description: str, *, restore: bool = False
    ) -> None:
        binding = self._bindings.get(window_id)
        if binding is None or task_id in self._tasks:
            return
        manager = binding.manager
        executor = getattr(manager, "_running_tasks", {}).get(task_id)
        if restore and executor is None:
            return

        model_name = ""
        if executor is not None:
            llm_cfg = getattr(executor, "llm_config", {}) or {}
            model_name = str(llm_cfg.get("模型名称", "") or llm_cfg.get("model", "") or "")

        # 任务所属会话：优先任务锁定值（execute_task 写入 executor），拿不到回退窗口当前会话
        session_id = str(getattr(executor, "_task_session_id", "") or "") if executor is not None else ""
        if not session_id:
            session_id = self._window_session_id(window_id)

        # 行身份 = 子线程 id：追问/重试/恢复换 task_id 但沿用 thread_id，
        # 归到同一行更新状态，不新增子代理行。
        row_key = self._thread_id_for_task(manager, task_id)
        self._task_rows[task_id] = row_key
        if len(self._task_rows) > _MAX_TASK_ROWS:
            for stale in list(self._task_rows)[: _MAX_TASK_ROWS // 2]:
                self._task_rows.pop(stale, None)

        self._tasks[task_id] = {
            "window_id": window_id,
            "session_id": session_id,
            "row_key": row_key,
            "agent_name": getattr(executor, "display_name", "") or agent_name,
            "description": task_description,
            "model_name": model_name,
            "tool_count": 0,
            "context": "",
            "finished": False,
            "success": True,
            "phase": "",
            "phase_detail": "",
            "status": "",
            # 计时基线（优先 executor 真起点）：迁卡后新行按此回拨，耗时连续不归零
            "started_at": float(getattr(executor, "start_time", None) or time.time()),
        }

        if executor is not None:
            binding.connect(
                executor,
                "tool_call_started",
                lambda tid, name, args: self._on_tool_call(window_id, tid),
                task_id,
            )
            binding.connect(
                executor,
                "token_usage_updated",
                lambda tid, pt, ct, tt: self._on_token_usage(window_id, tid, tt),
                task_id,
            )
            binding.connect(
                executor,
                "retry_status",
                lambda tid, msg: self._on_retry_status(window_id, tid, msg),
                task_id,
            )
            binding.connect(
                executor,
                "activity_updated",
                lambda tid, phase, detail: self._on_activity_updated(window_id, tid, phase, detail),
                task_id,
            )
            if restore:
                self._restore_progress(task_id, executor)

        self._project(window_id, task_id)

    def _restore_progress(self, task_id: str, executor: Any) -> None:
        """只读取在途任务的摘要，不查询日志或发起新任务。"""
        rec = self._tasks[task_id]
        phase = getattr(executor, "_activity_phase", "")
        detail = getattr(executor, "_activity_detail", "")
        rec.update(phase=phase, phase_detail=detail, status=detail or _PHASE_LABELS.get(phase, phase))
        summary = getattr(executor, "get_summary", None)
        if callable(summary):
            try:
                info = summary()
                rec["tool_count"] = int(info.get("tool_call_count") or 0)
                rec["context"] = str(info.get("context_usage") or "")
            except Exception as exc:
                logger.debug(f"[system-subagent] 恢复运行摘要失败 {task_id}: {exc}")

    def _on_tool_call(self, window_id: str, task_id: str) -> None:
        rec = self._tasks.get(task_id)
        if rec is None:
            return
        rec["tool_count"] = int(rec.get("tool_count", 0)) + 1
        panel = self._panel_or_project(window_id, task_id)
        if panel is not None:
            try:
                panel.set_task_tool_count(self._row_key(task_id), rec["tool_count"])
            except RuntimeError, AttributeError:
                pass

    def _on_token_usage(self, window_id: str, task_id: str, total_tokens: int) -> None:
        rec = self._tasks.get(task_id)
        if rec is None:
            return
        # 显示单次 API 调用的 token 数（累加会随多次工具调用无限膨胀）
        rec["context"] = f"{total_tokens / 1000:.1f}K tokens" if total_tokens >= 1000 else f"{total_tokens} tokens"
        panel = self._panel_or_project(window_id, task_id)
        if panel is not None:
            try:
                panel.set_task_context(self._row_key(task_id), rec["context"])
            except RuntimeError, AttributeError:
                pass

    def _on_retry_status(self, window_id: str, task_id: str, message: str) -> None:
        """API 重试状态 → 面板行提示位。

        重试期间主线程收不到其他事件，行内只剩计时器在动；把状态写出来
        才能区分「真在跑」和「在退避等待」。
        """
        rec = self._tasks.get(task_id)
        if rec is not None:
            rec["status"] = message or ""
        panel = self._panel_or_project(window_id, task_id)
        if panel is not None:
            try:
                panel.set_task_status(self._row_key(task_id), message)
            except RuntimeError, AttributeError:
                pass

    def _on_activity_updated(self, window_id: str, task_id: str, phase: str, detail: str) -> None:
        """执行器阶段 → 面板行状态，阶段文案比单一旋转图标更可观察。"""
        rec = self._tasks.get(task_id)
        if rec is None:
            return
        phase = str(phase or "").strip()
        detail = str(detail or "").replace("\r", " ").replace("\n", " ").strip()
        rec["phase"] = phase
        rec["phase_detail"] = detail
        # 重试文案优先保留，下一次阶段事件再恢复正常阶段提示。
        # worker 上报的 detail 已含完整状态文案，直接展示，避免与阶段标签重复。
        text = detail or _PHASE_LABELS.get(phase, phase or "运行中")
        rec["status"] = text
        panel = self._panel_or_project(window_id, task_id)
        if panel is not None:
            try:
                panel.set_task_status(self._row_key(task_id), text)
            except RuntimeError, AttributeError:
                pass

    def _on_task_finished(self, window_id: str, task_id: str, result: str) -> None:
        rec = self._tasks.get(task_id)
        if rec is None:
            return
        success = True
        binding = self._bindings.get(window_id)
        if binding is not None:
            binding.disconnect(task_id)
            # 主程序的归档槽（mark_task_finished）会先把 executor 从 _running_tasks
            # 弹出，槽序在主程序之后时读不到 executor；先查归档表里的 error。
            entry = getattr(binding.manager, "_finished_tasks", {}).get(task_id) or {}
            error = entry.get("error")
            if not error:
                executor = getattr(binding.manager, "_running_tasks", {}).get(task_id)
                error = getattr(executor, "_execution_error", None) if executor else None
            success = not error
        rec["finished"] = True
        rec["success"] = success
        panel = self._panel_or_project(window_id, task_id)
        if panel is not None:
            try:
                panel.finish_task(self._row_key(task_id), success)
            except RuntimeError, AttributeError:
                pass
            # 完成后即出表：面板行保留展示，新批次不再迁移旧行（跟最新卡语义）
            self._tasks.pop(task_id, None)
            return
        # 跨会话（窗口当前不是任务所属会话）：保留完成态，切回该会话后由心跳补投影收尾
        finished_ids = [tid for tid, r in self._tasks.items() if r.get("finished")]
        while len(finished_ids) > _MAX_RETAINED_FINISHED:
            self._tasks.pop(finished_ids.pop(0), None)

    def _on_delivery_status(self, window_id: str, task_id: str, status: str) -> None:
        panel = self._panel(window_id)
        if panel is not None:
            try:
                panel.set_task_delivery_status(self._row_key(task_id), status)
            except RuntimeError, AttributeError:
                pass

    # ── 投影 ──

    def _panel(self, window_id: str, session_id: str = ""):
        """取该窗口最新卡片上的运行面板（不存在则触发创建/迁卡）。

        session_id 非空时校验窗口当前会话：窗口已切到别的会话就返回 None，
        不把任务行挂到别的会话卡片上（也不摘除原会话卡片上的面板）。
        """
        binding = self._bindings.get(window_id)
        mw = binding.main_widget if binding is not None else None
        if not _alive(mw):
            return None
        if session_id:
            current_sid = self._window_session_id(window_id)
            if current_sid and current_sid != session_id:
                return None
        try:
            panel = self._registry.attach_card_inline_panel(PANEL_ID, main_widget=mw)
        except Exception as e:  # noqa: BLE001 - 宿主卡片异常不拖垮任务链
            logger.debug(f"[system-subagent] 面板挂载失败: {e}")
            return None
        if panel is None:
            return None
        self._wire_panel(panel, window_id)
        return panel

    def _wire_panel(self, panel: Any, window_id: str = "") -> None:
        """接面板的动作信号（每实例一次；window_id 由点击时现场解析，历史面板没有该入参）

        判重只认实例属性：按 id 记集合会在面板销毁后 id 复用时漏接新面板。
        """
        if getattr(panel, "_drifox_run_bridge_wired", False):
            if window_id:
                try:
                    panel._drifox_bridge_window_id = window_id
                except RuntimeError, AttributeError:
                    pass
            return
        try:
            panel.enterSessionRequested.connect(lambda tid, name, _p=panel: self._on_panel_enter_session(_p, tid, name))
            panel.stopRequested.connect(lambda tid, _p=panel: self._on_panel_stop_requested(_p, tid))
            panel._drifox_run_bridge_wired = True
            if window_id:
                panel._drifox_bridge_window_id = window_id
        except (RuntimeError, AttributeError) as e:
            logger.debug(f"[system-subagent] 面板信号接线失败: {e}")
            return

    def _resolve_window_id(self, panel: Any) -> str:
        """解析面板所属窗口：显式绑定 → 父链宿主窗口 → 桥接窗口表的当前卡 → 活跃窗口。"""
        wid = str(getattr(panel, "_drifox_bridge_window_id", "") or "")
        if wid:
            return wid
        try:
            node = panel.parent()
        except RuntimeError, AttributeError:
            node = None
        for _ in range(64):
            if node is None:
                break
            wid = getattr(node, "_window_id", None)
            if wid:
                return str(wid)
            try:
                node = node.parent()
            except RuntimeError, AttributeError:
                node = None
        for wid, binding in list(self._bindings.items()):
            card = getattr(binding.main_widget, "_current_assistant_card", None)
            getter = getattr(card, "get_inline_panel", None)
            if not callable(getter):
                continue
            try:
                if getter(PANEL_ID) is panel:
                    return wid
            except RuntimeError, AttributeError:
                continue
        try:


            mw = extensions_capabilities.active_main_widget()
            if mw is not None:
                return str(getattr(mw, "_window_id", "") or "")
        except Exception:  # noqa: BLE001 - 无窗口解析能力按未知窗口
            pass
        return ""

    def _on_panel_enter_session(self, panel: Any, task_id: str, agent_name: str) -> None:
        self._on_enter_session(self._resolve_window_id(panel), task_id, agent_name)

    def _on_panel_stop_requested(self, panel: Any, task_id: str) -> None:
        self._on_stop_requested(self._resolve_window_id(panel), task_id)

    def _project(self, window_id: str, task_id: str, panel: Any = None) -> Any:
        """把桥里的任务状态全量投影到当前面板（幂等）。

        panel 缺省时自行取（含迁卡）；调用方已拿到面板则直接传入，避免重复 attach。
        """
        rec = self._tasks.get(task_id)
        if rec is None:
            return panel
        if panel is None:
            panel = self._panel(window_id, str(rec.get("session_id") or ""))
        if panel is None:
            return None
        row_key = str(rec.get("row_key") or self._row_key(task_id))
        try:
            # 迁卡只传递同一运行任务的交互状态，历史消息各自独立。
            rec["view_state"] = panel.restore_task_view(row_key, rec.get("view_state"))
            started_at = rec.get("started_at")
            elapsed_seconds = max(0, int(time.time() - started_at)) if started_at else 0
            if panel.has_task(row_key):
                # 同一子代理续聊：复用原行并切回运行中，不新增子代理行
                panel.reopen_task(
                    row_key,
                    rec["agent_name"],
                    rec["description"],
                    rec["model_name"],
                    elapsed_seconds,
                    current_task_id=task_id,
                )
            else:
                panel.add_task(
                    row_key,
                    rec["agent_name"],
                    rec["description"],
                    rec["model_name"],
                    elapsed_seconds,
                    current_task_id=task_id,
                )
            if rec["tool_count"]:
                panel.set_task_tool_count(row_key, rec["tool_count"])
            if rec["context"]:
                panel.set_task_context(row_key, rec["context"])
            if rec.get("status"):
                panel.set_task_status(row_key, rec["status"])
            if rec["finished"]:
                panel.finish_task(row_key, rec["success"])
        except (RuntimeError, AttributeError) as e:
            logger.debug(f"[system-subagent] 面板投影失败 {task_id}: {e}")
        return panel

    def _panel_or_project(self, window_id: str, task_id: str):
        """取面板；若该行不在当前面板上（迁卡后的新卡），先全量补齐再返回。"""
        rec = self._tasks.get(task_id)
        session_id = str(rec.get("session_id") or "") if rec is not None else ""
        panel = self._panel(window_id, session_id)
        if panel is None:
            return None
        row_key = str(rec.get("row_key") or self._row_key(task_id)) if rec is not None else self._row_key(task_id)
        try:
            if not panel.has_task(row_key):
                self._project(window_id, task_id, panel)
        except RuntimeError, AttributeError:
            return None
        return panel

    # ── 动作：交给窗口宿主（管理器在插件内，不再回落 main_widget） ──

    def _on_enter_session(self, window_id: str, task_id: str, agent_name: str) -> None:
        try:
            self._host.show_session(window_id, task_id, agent_name)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[system-subagent] 进入会话失败: {e}")

    def _on_stop_requested(self, window_id: str, task_id: str) -> None:
        try:
            self._host.stop_task(window_id, task_id)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[system-subagent] 停止子代理失败: {e}")
