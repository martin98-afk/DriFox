"""跨前端的审批策略与会话生命周期。所有决策在宿主的串行队列上提交。"""

import math
import time

from loguru import logger

from .dependencies import dispatch, sandbox
from .dependencies import selection_api
ModelSelection = selection_api.ModelSelection
from .interaction.approval_review import APPROVAL_REVIEW_TIMEOUT_SEC, ApprovalReviewTask


class SessionApproval:
    """绑定一次请求。相同 call_id 在不同会话、不同回合甚至同一轮中都可以重用。"""

    def __init__(self, backend, sid, state):
        pending = state["pending"]
        self.backend = backend
        self.sid = sid
        self.rid = state["request_id"]
        self.cid = pending["call_id"]
        self.name = pending["name"]
        self.args = dict(pending.get("arguments") or {})
        self.workdir = backend.get_session_workdir(sid)
        self.timer = None
        self.expires = 0
        self.manual = False
        self.note = ""
        self.since = time.monotonic()

    def cancel(self):
        if self.timer:
            self.timer.cancel()
            self.timer = None
        self.expires = 0

    def current(self):
        if self.backend._session_approvals.get(self.sid) is not self:
            return False
        state = self.backend.session_snapshot(self.sid)
        pending = state.get("pending") or {}
        return (
            state.get("running")
            and state.get("request_id") == self.rid
            and pending.get("type") == "permission_requested"
            and pending.get("call_id") == self.cid
        )

    def snapshot(self):
        return {
            "manual": self.manual,
            "since": self.since,
            "workdir": self.workdir,
            "note": self.note,
            "remaining": max(0, math.ceil(self.expires - time.monotonic())),
            "expired": bool(self.expires and self.expires <= time.monotonic()),
        }

    def start(self):
        policy = sandbox.read_approval_policy()
        if policy["mode"] == "ai":
            self._review(policy)
        else:
            self._manual(policy)

    def _manual(self, policy):
        self.manual = True
        self.since = time.monotonic()
        seconds = policy["timeout_sec"]
        if seconds > 0:
            self.expires = self.since + seconds
            self.timer = dispatch.call_later(seconds * 1000, self._timeout)

    def _timeout(self):
        self.cancel()
        if not self.current():
            return
        policy = sandbox.read_approval_policy()
        action = policy["timeout_action"]
        if action == "ai":
            # 已显示的人工审批仍可抢先提交。
            self._review(policy)
            self._notify("review")
            return
        reason = "人工审批超时，按配置自动" + ("允许" if action == "allow" else "拒绝")
        self._submit(action, reason)

    def _notify(self, stage, **payload):
        self.backend._on_ui_session_event(
            self.sid, {"type": "approval_status", "stage": stage, "call_id": self.cid, **payload}
        )

    def _review(self, policy):
        def completed(result, error=None):
            dispatch.post(lambda: self._complete(result, error))

        try:
            engine = self.backend._engine_for_session(self.sid)
            worker = engine.get_current_worker() if engine else None
            config = getattr(worker, "llm_config", None) or self.backend._session_model_config_getter(self.sid)()
            if query := policy.get("ai_model"):
                catalog = ModelSelection({"config_id": (config or {}).get("config_id")})
                config = catalog._resolve_model_config_by_query(query) or config
            if not config:
                completed(None, "未配置可用模型")
                return
            task = ApprovalReviewTask(
                tool_name=self.name,
                arguments=self.args,
                workdir=self.workdir,
                llm_config=dict(config),
                callback=completed,
                impact=build_permission_impact(self.name, self.args, workdir=self.workdir or None),
                timeout=APPROVAL_REVIEW_TIMEOUT_SEC,
                context=getattr(worker, "_approval_context", None),
                session_id=self.sid,
            )
            self.backend._thread_pool.start(task)
        except Exception as exc:
            logger.warning(f"[Permission] 无法启动审核 {self.cid}: {type(exc).__name__}")
            completed(None, "无法启动审核")

    def _complete(self, result, error):
        if not self.current():
            return
        decision = result.get("decision") if isinstance(result, dict) else None
        if error or decision not in ("allow", "deny"):
            # 不把模型错误里的 URL、密钥等转发给其他客户端。
            self.note = "AI 审核失败，请人工决策"
            policy = sandbox.read_approval_policy()
            if policy["timeout_action"] == "ai":
                policy = dict(policy, timeout_sec=0)
            self._manual(policy)
            self._notify("manual")
            return
        reason = str(result.get("reason") or "")
        if self._submit(decision, reason):
            self._notify("result", decision=decision, reason=reason)

    def _submit(self, decision, reason):
        try:
            return self.backend.decide_tool_permission(self.cid, decision, "", reason, session_id=self.sid)
        except Exception as exc:
            logger.warning(f"[Permission] 自动审批未送达 {self.cid}: {type(exc).__name__}")
            if self.current():
                self.note = "自动审批未送达，请人工决策"
                self._manual({"timeout_sec": 0})
                self._notify("manual")
            return False


def classify_permission_source(tool_name: str, arguments: dict, workdir=None) -> tuple:
    """判定审批来源 → (source_key, 人类可读文案)

    判定顺序与 ModelExchange._check_permission 一致：先沙箱（deny/confirm），
    再删除类，最后回落到工具权限策略。沙箱关闭时 sandbox_check_tool 立即
    返回 ALLOW，重算成本可忽略。
    workdir：相对路径判定的基准（与 worker 侧同源，避免进程 cwd 串味）。
    """
    args = dict(arguments or {})
    command = str(args.get("command") or "")
    try:
        from .dependencies import sandbox

        verdict = sandbox.sandbox_check_tool(tool_name, args, workdir=workdir)
        if verdict in ("confirm", "deny"):
            return "sandbox", "⚠ 安全中心拦截"
        if command and sandbox.is_delete_command(command):
            return "delete", "🗑 删除审批"
    except Exception as e:  # noqa: BLE001 - 判定失败回落策略来源
        logger.debug(f"[Permission] 来源判定失败({tool_name}): {e}")
    return "policy", "🔒 工具权限策略"

def grade_permission_risk(tool_name: str, arguments: dict, source: str) -> str:
    """风险档位：danger（不可逆高危）> warn（沙箱拦截）> info

    ⚠ danger 的语义是**不可逆高危**（删除类等），不是「工具有副作用」。
    工具注册表的 `danger="dangerous"` 含义是「会改东西」（写文件/执行命令/
    改待办/上传都能命中），bash、write、edit、read 等 10 个常规工具全是它，
    若直接映射为 danger 档：
    - 常规审批全部走 500ms 防误触闸门（每次都白等）
    - 全部禁用「当前会话」作用域 → 会话级豁免在这些工具上永久不可用
    故此处只认「删除类命令」这一真正不可逆的条件；工具有副作用的事实由
    来源文案（source_text）与影响范围（impact）表达，不靠风险档位重复。
    """
    try:
        from .dependencies import sandbox

        command = str((arguments or {}).get("command") or "")
        if command and sandbox.is_delete_command(command):
            return "danger"
    except Exception as e:  # noqa: BLE001 - 判定失败按 info（仅影响配色强度）
        logger.debug(f"[Permission] 风险判定失败({tool_name}): {e}")
    if source in ("sandbox", "delete"):
        return "warn"
    return "info"

def build_permission_impact(tool_name: str, arguments: dict, workdir=None) -> dict:
    """计算影响范围（新卡只渲染，解析全部在此完成）

    workdir：相对删除目标解析基准（与 worker 侧同源；不传时回退进程 cwd，
    会让相对路径目标显示成不存在的路径）。
    """
    args = dict(arguments or {})
    impact: dict = {"paths": [], "missing": [], "domains": [], "writes": False}
    command = str(args.get("command") or "")
    if command:
        try:
            from .dependencies import sandbox

            if sandbox.is_delete_command(command):
                targets = sandbox.delete_targets(command, workdir)
                impact["paths"] = [str(p) for p in (targets.get("existing") or [])]
                impact["missing"] = [str(p) for p in (targets.get("missing") or [])]
        except Exception as e:  # noqa: BLE001
            logger.debug(f"[Permission] 删除目标解析失败: {e}")
        # 域名提取：从命令里找 URL 形态
        try:
            import re

            urls = re.findall(r"https?://([^\s/\"']+)", command)
            if urls:
                impact["domains"] = sorted(set(urls))
        except Exception as e:  # noqa: BLE001
            logger.debug(f"[Permission] 域名提取失败: {e}")
    # 写操作判定：registry 分组（与 FileRecorder 追踪组同源字符串）
    try:
        from .dependencies import tools_registry

        if tool_name in tools_registry().tools_in_group("文件写入"):
            impact["writes"] = True
    except Exception as e:  # noqa: BLE001
        logger.debug(f"[Permission] 写操作判定失败({tool_name}): {e}")
    return impact
