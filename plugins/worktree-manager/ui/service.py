# -*- coding: utf-8 -*-
"""WorktreeService — 工作树管理服务（插件内聚）

迁移自 main_widget：worktree 检测/切换/恢复 + 分支标签检测/缓存。
前端经 service.worktree-manager:worktree 调用；
服务缺失时主程序门面 no-op，会话功能不受影响（降级语义见设计文档）。
"""

from __future__ import annotations

import os
import time
from typing import Any, Dict, Optional

from drifox_zero.sdk import use
from loguru import logger

ui_windows = use("service.qt_frontend:windows")


def _caps(cap_id):
    """取某能力（无 ctx 场景统一走 sdk 的 caps_for，host 由宿主解析）。

    原实现自建 ``host=None`` 池并自报 ``declared={cap_id, ...}``：等于插件给
    自己发权限，manifest 声明永不生效，``window.*`` 这类吃 host 的能力还恒为空。
    """
    from drifox_zero.sdk import caps_for

    return caps_for(cap_id)


def _cap(cap_id, host):
    """取某能力并**绑定到指定窗口**。

    与 ``_caps`` 的分界：``caps_for`` 用的是「插件最近交互过的窗口」，而
    service 的方法都带 ``mw`` 参数（宿主门面传入的具体窗口）；多窗口下二者
    可能不是同一个，写错窗口会出现「切了 A 窗口的工作目录，界面没反应」。
    """
    try:
        from drifox_zero.sdk import pool_for

        pool = pool_for("worktree-manager", surface="ui", host=host)
        if pool is None or cap_id not in pool:
            logger.warning(f"[WorktreeService] 能力 {cap_id} 不可用")
            return None
        return pool[cap_id]
    except Exception as e:
        logger.warning(f"[WorktreeService] 取能力 {cap_id} 失败: {e}")
        return None


class WorktreeService:
    """工作树服务（插件注册到 UIPluginRegistry；无 Qt 对象成员，可安全单例）"""

    SERVICE_NAME = "worktree"

    # workdir→branch 类级缓存（原 OpenAIChatToolWindow._branch_cache 迁入）
    # ★ 缓存键是「工作目录」而非「仓库状态」：在同一目录内 git switch/checkout
    #   换了分支，键不变。没有时间维度的缓存在这条路径上永不失效，chip 会
    #   一直显示切走前的分支（与用户实际所在工作树的分支不符）。
    _branch_cache: Dict[str, str] = {}
    _branch_cache_ts: Dict[str, float] = {}
    _MAX_BRANCH_CACHE = 64
    _BRANCH_CACHE_TTL = 5.0  # 分支名对即时性敏感（同目录内 git switch），不宜照搬 30s

    # ── 会话联动 ──

    def get_current_worktree_path(self, mw: Any) -> str:
        """检测当前工作目录是否在 git worktree 中，返回 worktree 路径（空字符串表示不在）。

        迁移自 main_widget._get_current_worktree_path。
        """
        workdir = mw._current_workdir.get(mw._current_project)
        if not workdir or not os.path.isdir(str(workdir)):
            return ""
        from drifox_zero.sdk import GitWorktreeDetector

        git_root = GitWorktreeDetector.detect_git(str(workdir))
        if not git_root:
            return ""
        # worktree 的 .git 是文件，主仓库的 .git 是目录
        if GitWorktreeDetector.is_worktree(git_root):
            return git_root
        # 工作目录可能是 worktree 内的子目录，向上探测。
        # 与 git_root 同一路径时跳过（normcase 归一，Windows 大小写/斜杠差异
        # 会误判为不同路径 → 白跑一次 2 个 git 子进程）。
        if os.path.normcase(os.path.abspath(str(workdir))) != os.path.normcase(os.path.abspath(git_root)):
            if GitWorktreeDetector.is_worktree(str(workdir)):
                return str(workdir)
        return ""

    def get_session_worktree_kwargs(self, mw: Any) -> dict:
        """发消息/保存会话时的 worktree 元数据（空串=主仓库，清除旧关联）。"""
        return {"worktree_path": self.get_current_worktree_path(mw)}

    def on_session_loaded(self, mw: Any, session_record: dict) -> None:
        """会话加载联动：有关联 worktree 切过去；没有则回主仓库。

        迁移自 main_widget 会话加载段（原 L13546-13553 / L16044-16051 同逻辑）。
        规则：会话有 worktree_path → 切到该 worktree；
              会话没有 worktree_path → 切回主仓库（如果当前在 worktree 中）。
        """
        worktree_path = (session_record or {}).get("worktree_path", "") or ""
        current_wt = self.get_current_worktree_path(mw)
        if worktree_path and os.path.isdir(worktree_path) and worktree_path != current_wt:
            # 会话级：只把该窗口 cwd 切回它关联的工作树，不写 project_workdir 表。
            # 否则重开一个独立工作树会话会把整项目目录钉在工作树上（新窗口/
            # 其他会话跟着进树），与「会话级隔离」语义冲突。
            self.switch_to_worktree(mw, worktree_path, scope="session")
        elif not worktree_path and current_wt:
            self.restore_main_repo(mw)

    def _resolve_session_for_workdir(self, mw: Any, session_id: str) -> Any:
        """解析发起会话，防止路径持久化后才发现会话已不可用。"""
        sid = str(session_id or "")
        if not sid:
            return None
        backend = getattr(mw, "backend", None)
        session = None
        getter = getattr(backend, "get_current_session", None)
        if callable(getter):
            try:
                session = getter(sid)
            except TypeError:
                try:
                    session = getter()
                except Exception:  # noqa: BLE001 - backend/session 关闭时按不可用处理
                    session = None
            except Exception:  # noqa: BLE001 - backend/session 关闭时按不可用处理
                session = None
        if session is None:
            lookup = getattr(backend, "_session_by_id", None)
            if callable(lookup):
                try:
                    session = lookup(sid)
                except Exception:  # noqa: BLE001 - 会话不可用时报告失败
                    session = None
        if session is None or str(getattr(session, "session_id", "") or "") != sid:
            return None
        return session

    def _sync_session_workdir(
        self, mw: Any, session_id: str, project: str, worktree_path: str, session: Any = None
    ) -> bool:
        """更新发起会话的工作目录元数据，不改动窗口当前会话。"""
        sid = str(session_id or "")
        if not sid:
            return True
        backend = getattr(mw, "backend", None)
        session = session or self._resolve_session_for_workdir(mw, sid)
        if session is None or str(getattr(session, "session_id", "") or "") != sid:
            return False

        metadata = getattr(session, "metadata", None)
        if not isinstance(metadata, dict):
            metadata = {}
        metadata["workdir"] = worktree_path
        metadata["worktree_path"] = worktree_path if os.path.isfile(os.path.join(worktree_path, ".git")) else ""
        if project:
            metadata.setdefault("project", project)
            if not getattr(session, "originating_project", ""):
                session.originating_project = project
        session.metadata = metadata

        persist = getattr(backend, "_persist_runner_session", None)
        if callable(persist):
            persist(session)
        return True

    def switch_to_worktree(
        self,
        mw: Any,
        worktree_path: str,
        scope: str = "project",
        project: Optional[str] = None,
        session_id: str = "",
    ) -> bool:
        """切换到指定 worktree 或主仓库，幂等——已在目标目录则跳过。

        加载会话时自动调用：会话关联了哪个 worktree，就切到哪个 worktree。
        迁移自 main_widget._switch_to_worktree。

        Args:
            scope: "project"（默认）= 写 project_workdir 表 + 会话内同步（新窗口/
                重启后仍在该目录）；"session" = 只切本窗口 cwd，不写表不广播，
                供独立工作树模式实现会话级隔离。
            project: 发起请求的会话所属项目（并发会话下后台会话的工具调用，
                窗口当前可能显示另一个项目）。缺省 = 窗口当前项目。
            session_id: 发起请求的会话；工作目录写入该会话元数据，后台请求不改前台 cwd。

        Returns:
            是否已切到目标（已在目标也算 True）。工具侧请求是异步投递，
            调用方据返回值决定是否给用户失败反馈。
        """
        if not worktree_path or not os.path.isdir(worktree_path):
            return False
        # zombie 过滤只对 worktree 布局（.git 是文件）生效：主仓库 .git 是目录，
        # is_valid_worktree_link 对它必然 False。旧实现无差别拦截，导致
        # manage_worktree(switch) 切回主仓库时在这里静默 return，会话 cwd
        # 永久停在被删的 worktree 上。
        from drifox_zero.sdk import GitWorktreeDetector

        if os.path.isfile(os.path.join(worktree_path, ".git")) and not GitWorktreeDetector.is_valid_worktree_link(
            worktree_path
        ):
            logger.warning(
                f"[WorktreeService] 跳过切换到已失效的 worktree: {worktree_path}（项目: {project or mw._current_project}）"
            )
            return False
        project = str(project or mw._current_project or "")
        backend = getattr(mw, "backend", None)
        current_sid = str(getattr(backend, "_ui_session_id", "") or getattr(mw, "_current_session_id", "") or "")
        background_session = bool(session_id and str(session_id) != current_sid)
        session = self._resolve_session_for_workdir(mw, session_id) if session_id else None
        if session_id and session is None:
            return False

        # 跨项目请求（并发会话：后台会话的工具调用，窗口当前显示另一个项目）：
        # 只持久化发起会话所属项目的根目录，不得改写窗口当前项目的 cwd/缓存
        # （否则窗口当前项目根目录会被设成别的项目的工作树）。
        if project != str(getattr(mw, "_current_project", "") or ""):
            if str(scope or "project").lower() == "session":
                if background_session:
                    # 后台会话的 session 作用域只更新会话元数据，不能切前台 cwd。
                    return self._sync_session_workdir(mw, session_id, project, worktree_path, session)
                logger.warning(
                    f"[WorktreeService] 拒绝跨项目会话级切换: {worktree_path}（发起项目: {project}，"
                    f"窗口项目: {mw._current_project}）"
                )
                return False
            pwd = _cap("project.workdir", mw)
            if pwd is None:
                return False
            ok = bool(pwd["switch"](project, worktree_path))
            if ok and session_id:
                ok = self._sync_session_workdir(mw, session_id, project, worktree_path, session)
            if ok:
                logger.info(
                    f"[WorktreeService] 已持久化后台会话项目的工作目录: {worktree_path}"
                    f"（项目: {project}，窗口当前项目: {mw._current_project}）"
                )
            return ok

        # 幂等：已在目标 worktree 中则跳过（路径归一：Windows 大小写/斜杠差异会误判）
        cur_workdir = mw._current_workdir.get(project)
        if cur_workdir and os.path.normcase(os.path.abspath(str(cur_workdir))) == os.path.normcase(
            os.path.abspath(worktree_path)
        ):
            # 短路前仍刷一次分支标签：同目录内切过分支时 chip 可能陈旧，
            # 直接 return 会让它永远停在旧分支（模型重复 switch 也修不好）
            self.update_branch(mw)
            return self._sync_session_workdir(mw, session_id, project, worktree_path, session)

        session_scope = str(scope or "project").lower() == "session"
        if background_session:
            # 后台会话只能改自身上下文。project 作用域仍更新项目默认目录，
            # session 作用域只修改该会话元数据，两者都不触碰前台 executor。
            if not session_scope:
                pwd = _cap("project.workdir", mw)
                if pwd is not None and not pwd["switch"](project, worktree_path):
                    return False
            return self._sync_session_workdir(mw, session_id, project, worktree_path, session)

        # 1+2. 一次语义动作：写库（工作目录持久化）
        #      + 实例缓存 + tool_resources 同步 + 团队广播 + UI 同步。
        # 这几步原先在本插件里手拼，并直接摸 backend.memory_manager /
        # backend.tool_resources / _broadcast_team_workdir，属于宿主内部实现。
        if not session_scope:
            # session 作用域不得动项目库：否则新窗口/重启会跟着进工作树，
            # 「会话级隔离」失效。
            pwd = _cap("project.workdir", mw)
            if pwd is not None:
                pwd["switch"](project, worktree_path)
        wd = _cap("workdir.write", mw)
        if wd is not None:
            if session_scope:
                # 不广播：团队窗口的 workdir 不应被单个会话的临时工作树带走
                wd(worktree_path, broadcast=False)
            else:
                wd(worktree_path)
        if not self._sync_session_workdir(mw, session_id, project, worktree_path, session):
            return False
        self.update_branch(mw)

        # 3. 刷新右侧工作台工作树 UI
        try:
            wb = _caps("window.workbench")
            if wb is not None:
                wb["refresh"]()
        except Exception:
            pass

        logger.info(f"[WorktreeService] 已自动切换到 worktree: {worktree_path}（项目: {project}，作用域: {scope}）")
        # 团队广播已由 workdir.write 能力内部承担，此处不再重复调用
        return True

    def restore_main_repo(self, mw: Any) -> None:
        """从 worktree 切换回主仓库，幂等——已不在 worktree 中则跳过。

        加载主仓库会话时自动调用：会话没有关联 worktree，说明属于主仓库。
        迁移自 main_widget._restore_main_repo。
        """
        project = mw._current_project
        current_wt = self.get_current_worktree_path(mw)
        if not current_wt:
            # 已不在 worktree 中，无需切换
            return

        from drifox_zero.sdk import GitWorktreeDetector

        main_repo = GitWorktreeDetector.get_main_repo_path(current_wt)
        if not main_repo or not os.path.isdir(main_repo):
            logger.warning(f"[WorktreeService] 无法找到主仓库路径，跳过切换（当前 worktree: {current_wt}）")
            self.update_branch(mw)
            return

        # 幂等：已回到主仓库则跳过
        if mw._current_workdir.get(project) == main_repo:
            return

        pwd = _cap("project.workdir", mw)
        if pwd is not None:
            pwd["set_only"](project, main_repo)
        wd = _cap("workdir.write", mw)
        if wd is not None:
            wd(main_repo)

        self.update_branch(mw)

        try:
            wb = _caps("window.workbench")
            if wb is not None:
                wb["refresh"]()
        except Exception:
            pass

        logger.info(f"[WorktreeService] 已自动切换回主仓库: {main_repo}（项目: {project}）")
        # 团队广播已由 workdir.write 能力内部承担，此处不再重复调用

    # ── 分支标签 ──

    @classmethod
    def _branch_cache_get(cls, workdir: str) -> Optional[str]:
        """取缓存分支；过期即剔除并返回 None（None 与合法空分支 "" 区分）。"""
        if workdir not in cls._branch_cache:
            return None
        if time.monotonic() - cls._branch_cache_ts.get(workdir, 0.0) > cls._BRANCH_CACHE_TTL:
            cls._branch_cache.pop(workdir, None)
            cls._branch_cache_ts.pop(workdir, None)
            return None
        return cls._branch_cache[workdir]

    @classmethod
    def _branch_cache_set(cls, workdir: str, branch: str) -> None:
        if workdir not in cls._branch_cache and len(cls._branch_cache) >= cls._MAX_BRANCH_CACHE:
            # Python 3.7+ dict 保插入序：弹出最早插入的 key
            oldest = next(iter(cls._branch_cache))
            cls._branch_cache.pop(oldest, None)
            cls._branch_cache_ts.pop(oldest, None)
        cls._branch_cache[workdir] = branch
        cls._branch_cache_ts[workdir] = time.monotonic()

    @classmethod
    def invalidate_branch_cache(cls, workdir: str = "") -> None:
        """失效分支缓存（workdir 为空=全清）。

        触发点：工具侧 create/remove/merge/switch（工作树拓扑或分支已变，但缓存
        键仍是路径）。UI 侧主仓库切分支走 branch.refresh 能力（同一语义）。
        """
        if workdir:
            cls._branch_cache.pop(workdir, None)
            cls._branch_cache_ts.pop(workdir, None)
            return
        cls._branch_cache.clear()
        cls._branch_cache_ts.clear()

    @staticmethod
    def refresh_composer_entries(mw: Any) -> None:
        """工作目录 / 临时态变化后重算输入托盘插件条目（如「独立工作树」的 git 显隐）"""
        try:
            tray = getattr(mw, "_project_tray", None)
            parent = tray.parentWidget() if tray is not None else None
            notify = getattr(parent, "notify_entries_refresh", None)
            if callable(notify):
                notify()
        except Exception:
            pass

    @staticmethod
    def _display_workdir(mw: Any) -> str:
        projection = getattr(mw, "_display_project_workdir", None)
        return projection() if callable(projection) else (mw._resolve_project_workdir() or "")

    def update_branch(self, mw: Any, *, after_turn=False, workspace_roots=None) -> None:
        """刷新分支标签（原 main_widget._update_branch 迁入）。

        检测状态（request_id/signals）挂在 per-window 的 BranchChip 上，
        窗口销毁随之回收，服务单例无 per-window 残留。
        """
        # _sync_working_directory 末尾调用本方法：此时工作目录已落定，
        # 重算托盘插件条目显隐（独立工作树：无 git / 临时会话时隐藏）
        self.refresh_composer_entries(mw)
        bw = getattr(mw, "_branch_widget", None)
        if bw is None:
            return
        workdir = self._display_workdir(mw)
        from drifox_zero.sdk import WorkspaceSelector

        # 轮次结束只复核 Git 分支。目录绑定变更、切换项目等普通刷新仍重新读取工作区。
        key = (mw._current_project, workdir, bool(getattr(mw, "_is_temp_scope", False)))
        was_multiple = getattr(bw, "_multiple_workspaces", False)
        if not after_turn or getattr(bw, "_workspace_key", None) != key:
            roots = workspace_roots if workspace_roots is not None else WorkspaceSelector.roots(
                mw._current_project, workdir, getattr(mw, "backend", None), mw)
            bw._multiple_workspaces = len(roots) > 1
            bw._workspace_key = key

        # Phase A（同步、即时）：tooltip 先显示项目名 + 工作目录
        tooltip = mw._current_project
        if workdir:
            tooltip += f"\n{workdir}"
        mw._project_avatar.setToolTip(tooltip)

        # 先隐藏分支标签，等后台检测完成再决定显示。
        # 例外：同一目录刷新（切会话/轮次结束）保留旧文字 —— 旧文字本来就对应
        # 这个目录，没有串显风险；每轮闪一下比短暂陈旧更恼人。
        if not (workdir and getattr(bw, "_rendered_workdir", None) == workdir):
            bw.setVisible(False)

        if bw._multiple_workspaces and not bw.isVisible():
            self._apply_branch_to_ui(mw, workdir, "")
        elif was_multiple and not bw._multiple_workspaces:
            bw.setVisible(False)
        if not workdir or not os.path.isdir(workdir):
            return

        # 缓存命中：直接应用，避免重复 git 调用（类级缓存，跨窗口共享；带 TTL）
        cached = self._branch_cache_get(workdir)
        if cached is not None:
            self._apply_branch_to_ui(mw, workdir, cached)
            return

        # 发起后台检测：自增 request_id 使在飞旧任务过期（per-widget 状态）
        bw._detect_request_id = getattr(bw, "_detect_request_id", 0) + 1
        if getattr(bw, "_detect_signals", None) is None:
            from .branch_chip import BranchDetectSignals

            bw._detect_signals = BranchDetectSignals()
            bw._detect_signals.finished.connect(bw.on_branch_detected)
        from PyQt5.QtCore import QThreadPool

        from .branch_chip import BranchDetectTask

        task = BranchDetectTask(workdir, bw._detect_request_id, bw._detect_signals)
        QThreadPool.globalInstance().start(task)

    def on_branch_detected(self, mw: Any, request_id: int, workdir: str, branch: str, ok: bool) -> None:
        """后台 git 分支检测完成回调。

        ★ 修复缺陷1：ok=False（git 超时/文件锁/异常）不写缓存，保持隐藏待下次重检，
        杜绝「偶发失败 → 空结果进缓存 → 标签永久消失」。
        ★ 修复缺陷2：写缓存用任务携带的 workdir（不再重新 resolve）；
          UI 应用前校验当前 workdir 仍指向任务 workdir，防止切换竞态串显。
        """
        bw = getattr(mw, "_branch_widget", None)
        if bw is None:
            return
        if request_id != getattr(bw, "_detect_request_id", -1):
            return  # 过期结果：用户已切换，丢弃
        if not ok:
            return
        self._branch_cache_set(workdir, branch)
        if request_id != getattr(bw, "_detect_request_id", -1):
            return  # 缓存写完后再校验一次（并发切换）
        if self._display_workdir(mw) != workdir:
            return  # 当前 workdir 已变：只缓存，不上屏
        self._apply_branch_to_ui(mw, workdir, branch)

    def _apply_branch_to_ui(self, mw: Any, workdir: str, branch: str) -> None:
        """应用分支结果到 tooltip 和分支标签。迁移自 main_widget._apply_branch_to_ui。"""
        tooltip = mw._current_project
        if workdir:
            tooltip += f"\n{workdir}"
        if branch:
            tooltip += f"\n🌿 {branch}"
        mw._project_avatar.setToolTip(tooltip)

        bw = mw._branch_widget
        bw._rendered_workdir = workdir
        if branch:
            display = branch if len(branch) <= 20 else branch[:8] + "…" + branch[-8:]
            bw.setText(display)
            bw.setToolTip(f"分支: {branch}\n点击切换分支或工作树")
            bw.setVisible(True)
        elif getattr(bw, "_multiple_workspaces", False):
            bw.setText("工作区")
            bw.setToolTip("选择工作区并切换分支或工作树")
            bw.setVisible(True)
        else:
            bw.setVisible(False)

    def copy_branch_state(self, target: Any, source: Any) -> None:
        """复制/分支窗口继承源窗口分支标签状态（原 main_widget._copy_branch_from 迁入）。

        复制窗口与源窗口共享完全相同的项目与工作目录，git 分支必然一致，
        跳过同步 git 子进程调用，直接复制源窗口已渲染的 UI 状态。

        ★ 修复缺陷3：源标签不可见（正在检测中）时安排 200ms 后重检，
        缓存命中零 git 开销，无缓存则一次后台检测，消除复制瞬态永久隐藏。
        """
        from PyQt5.QtCore import QTimer

        try:
            from PyQt5 import sip

            src_bw = getattr(source, "_branch_widget", None)
            tgt_bw = getattr(target, "_branch_widget", None)
            if src_bw is None or tgt_bw is None:
                return
            if sip.isdeleted(source) or sip.isdeleted(src_bw):
                return
            branch_visible = src_bw.isVisible()
            tgt_bw.setText(src_bw.text())
            tgt_bw.setVisible(branch_visible)
            tgt_bw.setToolTip(src_bw.toolTip())
            # 连同「已渲染目录」一起继承：否则 200ms 后的重检会把标签当成
            # 换目录而隐藏一次（复制窗口闪一下）
            tgt_bw._rendered_workdir = getattr(src_bw, "_rendered_workdir", None)
            # 同步项目 avatar tooltip（含完整项目名、路径、分支）
            if hasattr(target, "_project_avatar") and hasattr(source, "_project_avatar"):
                target._project_avatar.setToolTip(source._project_avatar.toolTip())
            # 无条件排一次重检：源标签正在检测（不可见）时要恢复显示；可见时也
            # 可能是陈旧文本（源窗口在同一 workdir 内切过分支），缓存命中零 git 开销
            QTimer.singleShot(200, lambda: self.update_branch(target))
        except Exception:
            logger.exception("[WorktreeService] copy_branch_state 复制分支状态失败")


# ── 工具侧切换请求的接收器 ─────────────────────────────
# manage_worktree 工具面没有 workdir.write / project.workdir（catalog 标 _UI，
# tool 面无 provider），工具请求的切换只能投递回主线程。信号携带发起会话
# session_id，本接收器按会话定位窗口后复用 switch_to_worktree（host 绑定
# 该窗口）——禁止回落「当前活跃窗口」：排队延迟期间用户可能已浏览到别的
# 项目页面，回落会把路径持久化进错误项目的 project_workdir 表。

from PyQt5.QtCore import QObject, pyqtSlot  # noqa: E402

_switch_receiver: Optional["_SwitchReceiver"] = None


def _resolve_tab_manager():
    """延迟解析 TabManagerWindow 单例（测试可 monkeypatch 本函数）。"""
    try:
        resolve = _caps("window.host")
        return resolve() if resolve else None
    except Exception:
        return None


def _find_window_by_id(window_id: str):
    """按 window_id 定位窗口（首选）：窗口生命周期内稳定，跨重启也一致。

    ★ 实测缺陷：按 session_id 查 ``_current_session_id`` 会在「建树后用户又切了
    会话」时查不到窗口——建树工具异步投递到主线程时，窗口当前会话已换成新建的
    空白会话，而发起工具调用的旧会话已不在任何窗口上。
    """
    if not window_id:
        return None
    tm = _resolve_tab_manager()
    if tm is not None:
        for win in getattr(tm, "_windows", []) or []:
            if getattr(win, "_window_id", "") == window_id and not getattr(win, "_is_destroyed", False):
                return win
    # Tab 模式未开启 / 窗口不在 Tab 管理器里：扫全局窗口注册表
    try:


        for win in ui_windows.alive_window_instances():
            if getattr(win, "_window_id", "") == window_id and not getattr(win, "_is_destroyed", False):
                return win
    except Exception as e:  # noqa: BLE001 - 注册表不可用则按未找到处理
        logger.debug(f"[WorktreeService] 窗口注册表查询失败: {e}")
    return None


def _open_windows() -> list:
    """新建页在发出首条消息前只挂在 _draft_window，不占正式标签页。"""
    tm = _resolve_tab_manager()
    windows = list(getattr(tm, "_windows", None) or [])
    draft = getattr(tm, "_draft_window", None)
    if draft is not None and all(win is not draft for win in windows):
        windows.append(draft)
    if not windows:
        try:


            windows = list(ui_windows.alive_window_instances())
        except Exception:
            return []
    return [win for win in windows if not getattr(win, "_is_destroyed", False)]


def _find_window_by_session(session_id: str):
    """按会话 id 在打开的窗口中定位宿主窗口（window_id 缺失时的回退通道）。"""
    if not session_id:
        return None
    for win in _open_windows():
        if getattr(win, "_current_session_id", "") == session_id:
            return win
    return None


def _notify_switch_failed(path: str, reason: str) -> None:
    """工具侧切换失败时给用户可见反馈。

    ``manage_worktree(switch)`` 只能异步投递，工具返回值里没有真实结果；
    失败若只落日志，会话 cwd 会静默停在旧目录（后续工具全部报路径无效）。
    """
    try:
        from drifox_zero.sdk import InfoBar, InfoBarPosition

        parent = _resolve_tab_manager()
        if parent is None:
            return
        InfoBar.warning(
            "切换工作目录失败",
            f"{reason}：{path}",
            parent=parent,
            duration=5000,
            position=InfoBarPosition.BOTTOM,
        )
    except Exception as e:  # noqa: BLE001 - 提示失败不能炸主线程
        logger.debug(f"[WorktreeService] 切换失败提示未送达: {e}")


class _SwitchReceiver(QObject):
    """bridge.switchRequested → 主线程执行会话工作目录切换

    跨线程安全：工具线程 emit，Qt 以 QueuedConnection 派发到本槽（receiver
    属主线程，创建时挂在 bridge 上保活）。
    """

    def __init__(self, service: "WorktreeService"):
        super().__init__()
        self._service = service

    @pyqtSlot(str, str, str, str, str)
    def on_switch_requested(
        self, path: str, session_id: str, scope: str = "project", window_id: str = "", project: str = ""
    ) -> None:
        try:
            # 定位优先级：window_id（稳定）→ session_id（回退）→ 放弃
            win = _find_window_by_id(window_id) or _find_window_by_session(session_id)
            if win is None:
                logger.warning(
                    f"[WorktreeService] 工具请求切换 {path} 失败: 无法定位发起窗口 "
                    f"（window_id={window_id or '(空)'} session_id={session_id or '(空)'}），"
                    "已放弃切换（避免污染当前活跃窗口）"
                )
                _notify_switch_failed(path, "无法定位发起窗口")
                return
            # 发起会话项目：优先用工具上下文携带的 project；缺失时按 session_id 解析
            # （并发会话下窗口当前项目可能已切到别的项目，不能用窗口当前项目代替）
            target_project = str(project or "")
            if not target_project and session_id:
                get_project = getattr(getattr(win, "backend", None), "get_session_project", None)
                if callable(get_project):
                    try:
                        target_project = str(get_project(session_id) or "")
                    except Exception:  # noqa: BLE001 - 解析失败回落窗口当前项目
                        target_project = ""
            kwargs = {"scope": scope or "project"}
            if session_id:
                kwargs["session_id"] = session_id
            if target_project:
                kwargs["project"] = target_project
            if not self._service.switch_to_worktree(win, path, **kwargs):
                _notify_switch_failed(path, "目标路径不可用或已被 git 移除")
        except Exception as e:  # noqa: BLE001 - 切换失败不能炸主线程
            logger.warning(f"[WorktreeService] 工具请求切换失败: {e}")
            _notify_switch_failed(path, "切换过程异常，详情见日志")

    @pyqtSlot(str, str, str, str, str)
    def on_workspace_switch_requested(self, project, source, target, window_id, session_id):
        win = _find_window_by_id(window_id) or _find_window_by_session(session_id)
        if win is None or not project:
            _notify_switch_failed(target, "无法定位发起工作区")
            return
        win._replace_additional_workspace(project, source, target)

    @pyqtSlot(str)
    def on_worktree_changed(self, summary: str) -> None:
        """菜单或工具修改仓库后，同一路径的分支也可能改变，所有窗口都要重检。"""
        try:
            WorktreeService.invalidate_branch_cache()
            for win in _open_windows():
                try:
                    self._service.update_branch(win)
                except Exception as e:  # noqa: BLE001 - 单窗口失败不影响其他窗口
                    logger.debug(f"[WorktreeService] 工具变更后刷新分支标签失败: {e}")
        except Exception as e:  # noqa: BLE001 - 刷新失败不能炸主线程
            logger.warning(f"[WorktreeService] 工具变更后刷新分支标签失败: {e}")


def _install_switch_receiver(service: "WorktreeService") -> None:
    """连接 bridge 信号 → 主线程处理（幂等：重复调用不重复连）

    switchRequested：切换会话工作目录；changed：工具侧写操作后分支标签失效重检。
    """
    global _switch_receiver
    from .change_bridge import get_bridge

    bridge = get_bridge()
    if _switch_receiver is not None:
        return
    _switch_receiver = _SwitchReceiver(service)
    _switch_receiver.setParent(bridge)  # 挂在 bridge 上保活，随 app 退出销毁
    bridge.switchRequested.connect(_switch_receiver.on_switch_requested)
    bridge.workspaceSwitchRequested.connect(_switch_receiver.on_workspace_switch_requested)
    bridge.changed.connect(_switch_receiver.on_worktree_changed)
    logger.info("[WorktreeService] 工具侧切换/变更信号通道已接入")
