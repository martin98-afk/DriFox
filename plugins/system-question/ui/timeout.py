# -*- coding: utf-8 -*-
"""system-question 超时控制器：按插件配置驱动提问卡超时策略。

职责边界
--------
宿主只提供 ``question.control`` 能力（订阅生命周期 / 读快照 / 代答 / 倒计时），
「多久算超时」「超时后跳过还是让模型代答」全部由本插件决定 —— 宿主不含任何
提问超时逻辑。

线程纪律
--------
- QTimer 只能在主线程创建/销毁（start/stop 由 register_ui/unload_ui 调用）；
- AI 代答的模型调用在后台线程执行，结果经 ``_aiResult`` 信号回主线程再提交答案；
- 订阅按窗口惰性建立（tick 每秒扫一次窗口表），窗口消失只丢订阅，不丢会话计时。

计时口径
--------
按会话维护；起点是提问发生时刻（服务侧 `asked_at`，单调时钟），
后台会话提问也立即计时；切回前台重建卡只按剩余秒数刷新倒计时。
`page`（翻页）重置该会话截止时间；同 `tool_call_id` 的重复 `asked` 不重置。
"""

from __future__ import annotations

import threading
import time
from typing import Any, Dict, List, Optional

from drifox_zero.sdk import use
from loguru import logger
from PyQt5.QtCore import QObject, QTimer, pyqtSignal

ui_registry = use("service.qt_frontend:registry")

_TICK_MS = 1000
_CONFIG_PLUGIN = "system-question"


class _WindowSession:
    """单会话的提问挂起与订阅/计时状态（会话级；session_id 为键）。"""

    def __init__(self, session_id: str, pool: Any, window_id: str = ""):
        self.session_id = session_id
        self.window_id = window_id or session_id
        self.pool = pool
        self.callback = None
        self.deadline: Optional[float] = None
        # 用户焦点暂停时冻结的剩余秒数（非 None 表示计时暂停中）
        self.paused_left: Optional[float] = None
        self.sec = 0
        self.action = "none"
        self.model_query = ""
        self.tool_call_id = ""
        self.page_index = 0


class QuestionTimeoutController(QObject):
    """提问超时控制器（模块级单例，见 get_controller/create_controller）。"""

    # (会话、回合、提问编号和事件序号, 答案文本)；答案文本为空表示 AI 代答失败（调用方按跳过处理）
    _aiResult = pyqtSignal(object, str)

    def __init__(self) -> None:
        super().__init__()
        self._timer: Optional[QTimer] = None
        self._sessions: Dict[str, _WindowSession] = {}
        self._subscribed_windows: Dict[str, Dict[str, Any]] = {}
        self._active_pool: Any = None
        self._ai_pending: set = set()
        self._aiResult.connect(self._on_ai_result)

    # ── 生命周期（仅主线程） ──

    def start(self) -> None:
        if self._timer is not None:
            return
        self._timer = QTimer()
        self._timer.setInterval(_TICK_MS)
        self._timer.timeout.connect(self._on_tick)
        self._timer.start()
        self._ensure_subscriptions()
        logger.info("[system-question] 超时控制器已启动（tick=1000ms）")

    def stop(self) -> None:
        if self._timer is not None:
            self._timer.stop()
            self._timer = None
        for session in list((self.__dict__.get("_sessions") or {}).values()):
            self._safe_api(session, "stop_countdown", session_id=session.session_id)
        (self.__dict__.get("_sessions") or {}).clear()
        for record in list((self.__dict__.get("_subscribed_windows") or {}).values()):
            try:
                record["api"]["unsubscribe"](record["callback"])
            except Exception:  # noqa: BLE001 - 窗口销毁中静默
                pass
        (self.__dict__.get("_subscribed_windows") or {}).clear()
        self._active_pool = None
        self._ai_pending.clear()

    # ── 窗口订阅 ──

    def _windows(self) -> Dict[str, Any]:
        try:


            registry = ui_registry()
            if registry is None:
                return {}
            return registry.chat_window_snapshot()
        except Exception as e:  # noqa: BLE001 - 窗口表不可用时跳过本轮
            logger.debug(f"[system-question] 窗口表不可用: {e}")
            return {}

    def _ensure_subscriptions(self) -> None:
        """确保每个对话窗口有一条 question.control 订阅（会话级事件经此下发）。

        窗口消失只丢订阅记录，不丢会话计时状态：切走/窗口关闭时后台会话的
        提问仍在挂起，超时仍要按提问发生时刻触发。
        """
        windows = {str(k): v for k, v in (self._windows() or {}).items()}
        subs = self.__dict__.setdefault("_subscribed_windows", {})
        for window_id in list(subs):
            if window_id not in windows:
                record = subs.pop(window_id, None)
                try:
                    if record is not None:
                        record["api"]["unsubscribe"](record["callback"])
                except Exception:  # noqa: BLE001 - 窗口销毁中静默
                    pass
        for window_id, widget in windows.items():
            if window_id in subs:
                continue
            # 全局卡片宿主（__global__ 容器等）不是对话窗口，没有提问控制能力。
            # 直接订阅会在 provider 抛 RuntimeError，且订阅失败不登记，于是下一秒
            # 重复尝试、WARNING 每秒刷屏。按能力方法预检，跳过这类宿主。
            # 析构中的 PyQt 包装对象 hasattr 可能抛 RuntimeError，一并吞掉跳过。
            try:
                capable = hasattr(widget, "question_control_subscribe")
            except Exception:  # noqa: BLE001 - 窗口析构中跳过本轮
                continue
            if not capable:
                continue
            pool = self._build_pool(widget)
            if pool is None or "question.control" not in pool:
                continue

            def _callback(event: str, payload: dict, _wid: str = window_id) -> None:
                self._on_question_event(_wid, event, payload)

            try:
                api = pool["question.control"]
                if not api["subscribe"](_callback):
                    continue
            except Exception as e:  # noqa: BLE001 - 单窗口订阅失败不影响其余
                logger.warning(f"[system-question] 订阅提问事件失败（{window_id}）: {e}")
                continue
            subs[window_id] = {"pool": pool, "api": api, "callback": _callback}
            self._active_pool = pool
            logger.debug(f"[system-question] 已订阅窗口 {window_id} 的会话级提问事件")

    def _pool_for(self, window_id: str) -> Any:
        subs = self.__dict__.get("_subscribed_windows") or {}
        record = subs.get(str(window_id or ""))
        if record is not None:
            return record.get("pool")
        if subs:
            first = next(iter(subs.values()), None)
            return first.get("pool") if first else None
        return self.__dict__.get("_active_pool")

    @staticmethod
    def _build_pool(widget: Any) -> Any:
        try:
            from drifox_zero.sdk import pool_for

            return pool_for(_CONFIG_PLUGIN, surface="ui", host=widget)
        except Exception as e:  # noqa: BLE001
            logger.debug(f"[system-question] 能力池构建失败: {e}")
            return None

    # ── 配置 ──

    @staticmethod
    def _read_policy(pool: Any = None) -> Dict[str, Any]:
        """读本插件自己的配置（action / sec / model）。

        走插件配置能力（plugin.config.read）：取值优先级（env → 存储值 → schema
        默认）与设置卡回显由宿主统一，插件不再直连 PluginConfigStore。
        """
        read = pool.get("plugin.config.read") if hasattr(pool, "get") else None
        if not callable(read):
            logger.warning("[system-question] 能力池缺少 plugin.config.read，按不超时处理")
            return {"action": "none", "sec": 120, "model": ""}
        try:
            action = str(read("question_timeout_action", "none") or "none").strip()
            try:
                sec = int(float(read("question_timeout_sec", 120)))
            except TypeError, ValueError:
                sec = 120
            model = str(read("question_timeout_model", "") or "").strip()
        except Exception as e:  # noqa: BLE001 - 配置读取失败按不超时处理
            logger.debug(f"[system-question] 配置读取失败，按不超时处理: {e}")
            return {"action": "none", "sec": 120, "model": ""}
        if action not in ("none", "skip", "ai"):
            action = "none"
        sec = min(max(sec, 10), 3600)
        return {"action": action, "sec": sec, "model": model}

    # ── 事件 ──

    def _on_question_event(self, window_id: str, event: str, payload: dict) -> None:
        payload = dict(payload or {})
        sid = str(payload.get("session_id") or window_id or "")
        if not sid:
            return
        sessions = self.__dict__.setdefault("_sessions", {})
        session = sessions.get(sid)
        if session is None:
            if event != "asked":
                return
            pool = self._pool_for(window_id)
            if pool is None:
                return
            session = _WindowSession(sid, pool, window_id=str(payload.get("window_id") or window_id or ""))
            sessions[sid] = session
        else:
            pool = self._pool_for(window_id)
            if pool is not None:
                session.pool = pool
        if event == "asked":
            call_id = str(payload.get("tool_call_id") or payload.get("call_id") or "")
            if (
                call_id
                and session.tool_call_id == call_id
                and (session.deadline is not None or session.paused_left is not None)
            ):
                # 同一提问的重复通知（服务事件 + 切回重建卡）：不重置截止时间，
                # 只刷新前台卡倒计时剩余秒数（切回前台后从提问发生时刻继续算）。
                if session.paused_left is not None:
                    return  # 用户焦点暂停中：冻结的剩余秒数不被重算
                remaining = session.deadline - time.monotonic()
                if remaining > 0:
                    self._safe_api(session, "countdown", int(remaining + 0.999), session_id=sid)
                return
            policy = self._read_policy(session.pool)
            session.action = policy["action"]
            session.sec = policy["sec"]
            session.model_query = policy["model"]
            session.tool_call_id = call_id
            session.page_index = 0
            session.paused_left = None
            if session.action == "none":
                session.deadline = None
                self._safe_api(session, "stop_countdown", session_id=sid)
                return
            # 计时起点 = 提问发生时刻（服务侧记录）；无该字段（旧路径）才回退当前时刻
            asked_at = payload.get("asked_at")
            base = float(asked_at) if isinstance(asked_at, (int, float)) else time.monotonic()
            session.deadline = base + float(session.sec)
            remaining = session.deadline - time.monotonic()
            if remaining > 0:
                self._safe_api(session, "countdown", int(remaining + 0.999), session_id=sid)
            return
        if event == "page":
            # 每题独立计时：真正的翻页（页号变化）才重置。
            # 首题渲染/切回重建卡也会发 page(index=0)：同页不算翻页，不重置——
            # 否则后台会话已流逝的计时被抹掉，表现成「点开会话才开始计时」。
            raw_index = payload.get("index")
            try:
                page_index = int(raw_index) if raw_index is not None else None
            except TypeError, ValueError:
                page_index = None
            if page_index is not None and page_index == session.page_index:
                return
            if page_index is not None:
                session.page_index = page_index
            if session.action != "none":
                session.paused_left = None  # 新一页重新起算，清掉上一页的焦点暂停
                session.deadline = time.monotonic() + float(session.sec)
                self._safe_api(session, "countdown", session.sec, session_id=sid)
            return
        if event == "focus":
            self._on_focus_event(session, payload)
            return
        if event == "closed":
            session.deadline = None
            session.paused_left = None
            session.tool_call_id = ""
            session.action = "none"  # 下一题的计时策略由新的 asked 事件重定
            self._safe_api(session, "stop_countdown", session_id=sid)
            sessions.pop(sid, None)

    def _on_focus_event(self, session: _WindowSession, payload: dict) -> None:
        """用户焦点进出提问卡：进入时冻结剩余秒数并停徽标，离开时按剩余续跑。"""
        if session.action == "none":
            return
        if payload.get("active"):
            if session.deadline is None:
                return
            left = session.deadline - time.monotonic()
            if left <= 0:
                return  # 已到期：下一拍 tick 照常触发超时，不冻结
            session.paused_left = left
            session.deadline = None
            self._safe_api(session, "stop_countdown", session_id=session.session_id)
            return
        if session.paused_left is None:
            return
        left = session.paused_left
        session.paused_left = None
        if left <= 0:
            return
        session.deadline = time.monotonic() + left
        self._safe_api(session, "countdown", int(left + 0.999), session_id=session.session_id)

    def _on_tick(self) -> None:
        self._ensure_subscriptions()
        now = time.monotonic()
        for session in list((self.__dict__.get("_sessions") or {}).values()):
            if session.deadline is None or now < session.deadline:
                continue
            session.deadline = None  # 先摘掉，防同一会话重复触发
            self._fire_timeout(session)

    # ── 超时动作 ──

    def _fire_timeout(self, session: _WindowSession) -> None:
        try:
            api = session.pool["question.control"]
            snap = api["snapshot"](session_id=session.session_id) or {}
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[system-question] 读取提问快照失败（{session.session_id}）: {e}")
            return
        call_id = str(snap.get("tool_call_id") or "")
        if not call_id:
            return  # 问题已被用户处理
        if session.tool_call_id and call_id != session.tool_call_id:
            return  # 快照属于别的提问（迟到事件）
        if session.action == "ai":
            identity = self._identity(session.session_id, snap)
            if identity in self._ai_pending:
                return
            self._ai_pending.add(identity)
            threading.Thread(
                target=self._run_ai_answer,
                args=(session.session_id, snap, session.model_query, session.sec, session.pool),
                daemon=True,
            ).start()
            return
        # skip（含未知 action）
        self._submit(session, snap, self._build_skip_text(snap, session.sec))

    @staticmethod
    def _identity(session_id, snap):
        return session_id, snap.get("request_id"), snap.get("tool_call_id"), snap.get("interaction_seq")

    def _submit(self, session: _WindowSession, snap: dict, text: str) -> None:
        identity = {key: snap[key] for key in ("request_id", "interaction_seq") if key in snap}
        try:
            ok = session.pool["question.control"]["answer"](
                text, session_id=session.session_id, call_id=session.tool_call_id, **identity
            )
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[system-question] 提交超时答案失败（{session.session_id}）: {e}")
            return
        if ok is False:
            logger.debug(f"[system-question] 超时答案未送达（可能已处理）session={session.session_id[:8]}")
        session.tool_call_id = ""

    @staticmethod
    def _build_skip_text(snap: dict, sec: int) -> str:
        questions = snap.get("questions") or []
        answers = snap.get("answers") or {}
        parts = []
        for index, q in enumerate(questions):
            q_text = q.get("question", f"问题{index + 1}") if isinstance(q, dict) else f"问题{index + 1}"
            answered = answers.get(index)
            if answered:
                parts.append(f"问题「{q_text}」的回答：\n{answered}")
            else:
                parts.append(f"问题「{q_text}」的回答：\n（用户未在 {sec} 秒内回答，已跳过）")
        return "\n---\n".join(parts)

    # ── AI 代答 ──

    def _run_ai_answer(self, session_id: str, snap: dict, model_query: str, sec: int, pool: Any) -> None:
        text = ""
        try:
            text = self._ask_model(snap, model_query, pool, session_id=session_id)
        except Exception as e:  # noqa: BLE001 - 代答失败降级跳过
            logger.warning(f"[system-question] AI 代答失败（{session_id}）: {e}")
            text = ""
        self._aiResult.emit(self._identity(session_id, snap), text)

    def _on_ai_result(self, identity: tuple, text: str) -> None:
        session_id = identity[0]
        self._ai_pending.discard(identity)
        sessions = self.__dict__.get("_sessions") or {}
        session = sessions.get(session_id)
        if session is None or not session.tool_call_id:
            return  # 会话已关 / 用户已答 / 已被其它路径收尾
        try:
            snap = session.pool["question.control"]["snapshot"](session_id=session.session_id) or {}
        except Exception:  # noqa: BLE001
            return
        if self._identity(session_id, snap) != identity or not snap.get("tool_call_id"):
            return
        if session.tool_call_id and str(snap.get("tool_call_id")) != session.tool_call_id:
            return
        if not text:
            # 代答失败 → 退回跳过语义，保证主模型不会无限等
            self._submit(session, snap, self._build_skip_text(snap, session.sec))
            return
        self._submit(session, snap, self._build_ai_text(snap, text, session.sec))

    @staticmethod
    def _build_context_block(pool: Any, session_id: str = "") -> str:
        """会话上下文：最近一条用户消息（用户目标）+ 最近几条消息摘要。

        经 session.read 能力取（需 manifest 声明）；任何失败静默返回空串，
        prompt 退回无上下文形态——上下文是代答质量的增强项，不得阻断代答链。
        """
        try:
            if not (isinstance(pool, dict) or hasattr(pool, "get")) or "session.read" not in pool:
                return ""
            read = pool["session.read"]
            if not callable(read):
                return ""
            try:
                data = read(session_id=session_id) if session_id else read()
            except TypeError:
                data = read()
            data = data or {}
            msgs = [m for m in (data.get("messages") or []) if isinstance(m, dict)]

            def _text(m: dict) -> str:
                c = m.get("content")
                if isinstance(c, str):
                    return c
                if isinstance(c, list):
                    return " ".join(
                        str(b.get("text") or b.get("content") or "") for b in c if isinstance(b, dict)
                    ).strip()
                return ""

            lines = []
            goal = ""
            for m in reversed(msgs):
                if m.get("role") == "user":
                    goal = _text(m).strip()
                    break
            if goal:
                lines.append("用户目标：" + goal[:500])
            parts = []
            for m in msgs[-6:]:
                role = "用户" if m.get("role") == "user" else "助手"
                t = _text(m).strip()[:80]
                if t:
                    parts.append(f"{role}：{t}")
            if parts:
                lines.append("最近对话：\n" + "\n".join(parts))
            if not lines:
                return ""
            return "任务上下文（据此判断用户最可能的意图）：\n" + "\n".join(lines) + "\n\n"
        except Exception:  # noqa: BLE001 - 上下文失败不阻断代答
            return ""

    def _ask_model(self, snap: dict, model_query: str, pool: Any, session_id: str = "") -> str:
        """调模型为未答问题作答，返回模型原始输出（JSON 文本）。

        走宿主的 model.complete 能力：请求头（OpenCode 的 x-opencode-session、
        服务商伪装头）由宿主 resolve_extra_headers 统一组装，插件不再自建 client。
        """
        complete = pool.get("model.complete") if hasattr(pool, "get") else None
        if not callable(complete):
            logger.warning("[system-question] 能力池缺少 model.complete，AI 代答不可用")
            return ""
        questions = snap.get("questions") or []
        answers = snap.get("answers") or {}
        lines = []
        for index, q in enumerate(questions):
            if index in answers:
                continue
            text = str(q.get("question") or "") if isinstance(q, dict) else str(q)
            labels = []
            for opt in (q.get("options") or []) if isinstance(q, dict) else []:
                if isinstance(opt, dict) and opt.get("label"):
                    labels.append(str(opt["label"]))
                elif isinstance(opt, str):
                    labels.append(opt)
            line = f"{index}. {text}"
            if labels:
                line += f"（可选：{' / '.join(labels[:8])}）"
            lines.append(line)
        if not lines:
            return ""

        prompt = (
            "你是桌面 AI 助手的代理。主 AI 向用户提了问题，用户超时未回答，请代用户给出最合理的回答。\n\n"
            + self._build_context_block(pool, session_id)
            + "待回答问题（index 为题目序号）：\n"
            + "\n".join(lines)
            + "\n\n"
            "输出格式（程序解析，必须严格遵守）：\n"
            "你的回复第一个字符必须是 {，最后一个字符必须是 }。\n"
            '格式：{"answers": [{"index": 0, "answer": "回答内容"}]}\n'
            "有选项时优先输出选项 label；answer 不超过 100 字；任何解释性文字都会导致解析失败。"
        )

        try:
            return str(complete(prompt, model_query=model_query or "", session_id=session_id) or "")
        except TypeError:
            return str(complete(prompt, model_query=model_query or "") or "")

    @staticmethod
    def _build_ai_text(snap: dict, raw: str, sec: int = 0) -> str:
        """把模型输出的 answers JSON 渲染成提问卡提交格式。"""
        import json

        questions = snap.get("questions") or []
        answers = snap.get("answers") or {}
        ai_answers: Dict[int, str] = {}
        try:
            data = json.loads(raw.strip()[raw.strip().find("{") : raw.strip().rfind("}") + 1])
            for item in data.get("answers") or []:
                if not isinstance(item, dict):
                    continue
                try:
                    index = int(item.get("index"))
                except TypeError, ValueError:
                    continue
                answer = str(item.get("answer") or "").strip()
                if answer:
                    ai_answers[index] = answer
        except Exception:  # noqa: BLE001 - 解析失败按全跳过处理
            ai_answers = {}

        parts: List[str] = []
        for index, q in enumerate(questions):
            q_text = q.get("question", f"问题{index + 1}") if isinstance(q, dict) else f"问题{index + 1}"
            answered = answers.get(index)
            if answered:
                parts.append(f"问题「{q_text}」的回答：\n{answered}")
            elif index in ai_answers:
                parts.append(f"问题「{q_text}」的回答：\n[AI 代答] {ai_answers[index]}")
            else:
                parts.append(f"问题「{q_text}」的回答：\n（用户未在 {sec} 秒内回答，已跳过）")
        return "\n---\n".join(parts)

    @staticmethod
    def _safe_api(session: _WindowSession, name: str, *args, **kwargs) -> None:
        try:
            api = session.pool["question.control"]
            api[name](*args, **kwargs)
        except Exception:  # noqa: BLE001
            pass


# ── 模块级单例（ui/__init__.py 管生命周期） ──

_controller: Optional[QuestionTimeoutController] = None


def get_controller() -> Optional[QuestionTimeoutController]:
    return _controller


def create_controller() -> QuestionTimeoutController:
    global _controller
    if _controller is None:
        _controller = QuestionTimeoutController()
    return _controller


def destroy_controller() -> None:
    global _controller
    if _controller is not None:
        _controller.stop()
        _controller = None
