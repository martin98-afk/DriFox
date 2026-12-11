# -*- coding: utf-8 -*-
"""independent_worktree.py — 独立工作树模式 hook

事件：UserPromptSubmit（matcher="")，每条用户消息前读会话标记：
- 已勾选且 cwd 不在工作树 → 注入「先建树」指令（含分支命名规则与 scope=session）
- cwd 已落在工作树 → 注入「完成后合并并切回」提醒
- 曾 active 但已回到主仓库 → 判定任务收尾，清标记并停止注入

阶段状态由本 hook 自愈推进，不要求模型回写（见 ui/independent_worktree.py）。

实现说明：HookWorker 经 spec_from_file_location 独立加载本文件（无 package
上下文），禁止相对导入；状态模块按文件路径加载，与 UI 侧读写同一 JSON。
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any, Dict

from loguru import logger

_PLUGIN_ROOT = Path(__file__).resolve().parent.parent
_STATE_MODULE_NAME = "worktree_manager_independent_state"
_STATE_PATH = _PLUGIN_ROOT / "ui" / "independent_worktree.py"


def _state():
    """按路径加载状态模块（mtime 自检，插件热重载后自动换新）"""
    try:
        mtime = _STATE_PATH.stat().st_mtime
    except OSError:
        return None
    mod = sys.modules.get(_STATE_MODULE_NAME)
    if mod is not None and getattr(mod, "_source_mtime", -1.0) >= mtime:
        return mod
    try:
        spec = importlib.util.spec_from_file_location(_STATE_MODULE_NAME, str(_STATE_PATH))
        if spec is None or spec.loader is None:
            return None
        module = importlib.util.module_from_spec(spec)
        sys.modules[_STATE_MODULE_NAME] = module
        spec.loader.exec_module(module)
        module._source_mtime = mtime
        return module
    except Exception as e:  # noqa: BLE001 - 状态模块不可用则本 hook 静默
        logger.warning(f"[worktree-manager.hooks] 状态模块加载失败: {e}")
        return None


def _worktree_state(workdir: str):
    """从 project_root 自行探测工作树状态。

    不依赖宿主 ctx：``UserPromptSubmit`` 的 context 只有 ``message`` /
    ``session_id``（worktree 段只注入 PreUserMessage，见 engine.py 预构建段），
    依赖 ctx["worktree"] 会让本 hook 恒早退、功能静默失效。

    只用纯文件 API（零 git 子进程）：``get_repo_info_stale_while_revalidate``
    首次调用无缓存时返回 None（只起后台预热），而 hook 每条消息只调一次，
    用它会永远拿不到值。

    Returns:
        (in_worktree, git_root, main_repo_path)；非 git / 探测失败全空。
    """
    if not workdir:
        return False, "", ""
    try:
        from app.plugins.sdk import GitWorktreeDetector

        git_root = str(GitWorktreeDetector.detect_git(workdir) or "")
        if not git_root:
            return False, "", ""
        if not GitWorktreeDetector.is_worktree(git_root):
            return False, git_root, git_root
        main_repo = str(GitWorktreeDetector.get_main_repo_path(git_root) or "")
        return True, git_root, main_repo
    except Exception as e:  # noqa: BLE001 - 探测失败按不在工作树处理
        logger.debug(f"[worktree-manager.hooks] 工作树探测失败: {e}")
        return False, "", ""


def _main_repo(workdir: str) -> str:
    """主仓库根（ctx 已带 worktree 段时的兼容路径）"""
    if not workdir:
        return ""
    try:
        from app.plugins.sdk import GitWorktreeDetector

        return str(GitWorktreeDetector.get_main_repo_path(workdir) or "")
    except Exception:
        return ""


_CREATE_INSTRUCTION = """[独立工作树模式]
本次会话要求全部改动落在独立工作树，禁止直接修改主仓库。

步骤：
1. 先调 manage_worktree(action="list") 看现有工作树与分支。
2. 调 manage_worktree(action="create")：
   - branch_name = "dfx/" + 本次任务的英文摘要（全小写，只允许 [a-z0-9-]，空格转 -，连续 - 合并，首尾不留 -，≤32 字符且以字母或数字结尾）
   - description = 本次任务的中文原文（≤60 字）
   - scope = "session"（只切本窗口，不写项目库、不广播）
   - list 里已有同名分支时换名（加任务后缀），禁止挂载别人的分支
3. create 会自动把会话工作目录切到新工作树，之后所有读写都在树内。
4. 任务完成并验证通过后：
   - manage_worktree(action="merge", path="<工作树路径>") 合并回主仓库当前分支
   - 冲突按返回的冲突块解决并提交，不要 git merge --abort
   - 合并成功后 manage_worktree(action="switch", path="{main_repo}") 切回主仓库
5. 未完成前不要合并，也不要在主仓库另行改动。"""

_ACTIVE_REMINDER = """[独立工作树模式] 当前工作目录已落在工作树（{workdir}），所有改动留在树内。

任务完成并验证通过后：manage_worktree(action="merge", path="{workdir}") 合并回主仓库当前分支，冲突按返回的冲突块解决；成功后 manage_worktree(action="switch", path="{main_repo}") 切回主仓库。"""


def hook(event: str, context: Dict[str, Any]) -> str:
    """UserPromptSubmit hook：按会话阶段输出注入文本（无标记返回空串）"""
    state = _state()
    if state is None:
        return ""
    sid = str((context or {}).get("session_id") or "")
    phase = state.phase(sid)
    if not phase:
        return ""
    wt = (context or {}).get("worktree")
    if not isinstance(wt, dict):
        # UserPromptSubmit 的 ctx 不带 worktree 段（只有 PreUserMessage 带），
        # 自行探测：非 git 项目或探测失败直接跳过，不臆测建树。
        workdir = str((context or {}).get("project_root") or "")
        in_worktree, _git_root, main_repo = _worktree_state(workdir)
        if not main_repo:
            return ""
    else:
        # 兼容已带 worktree 段的调用方（PreUserMessage / 测试）
        workdir = str((context or {}).get("project_root") or wt.get("workdir") or "")
        in_worktree = bool(wt.get("is_worktree"))
        main_repo = _main_repo(workdir)

    if phase == state.PHASE_PENDING:
        if not in_worktree:
            return _CREATE_INSTRUCTION.format(main_repo=main_repo or "<主仓库根目录>")
        # 已经切进工作树（模型上一轮建完并切换成功）：推进阶段，避免重复要求建树
        state.set_phase(sid, state.PHASE_ACTIVE)
        phase = state.PHASE_ACTIVE

    if phase == state.PHASE_ACTIVE:
        if in_worktree:
            return _ACTIVE_REMINDER.format(
                workdir=workdir,
                main_repo=main_repo or "<主仓库根目录>",
            )
        # 已回到主仓库：合并收尾完成，关闭模式
        state.clear(sid)
        logger.info(f"[worktree-manager.hooks] 独立工作树任务收尾，模式关闭（会话 {sid[:8]}）")
        return ""

    return ""
