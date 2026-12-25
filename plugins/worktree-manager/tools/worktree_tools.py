# -*- coding: utf-8 -*-
"""worktree-manager 插件工具 — 大模型工作树管理（单一工具 manage_worktree，action 分发）

对齐 manage_skill 的单工具多 action 风格：
- list   → 列出全部工作树（路径/分支/领先落后，标注主仓库与当前会话）+ merge-tree 冲突预判
- create → 创建工作树（默认基于 HEAD 新建分支，分支已存在则挂载；目录固定主仓库 .worktrees/ 下）
- remove → 删除工作树（串行 remove → prune → branch 删除；有未提交改动默认拒绝，force=true 强制；
           分支含未合并提交时默认保留分支，keep_branch=true 直接保留）
- merge  → 把工作树分支合并回主仓库当前分支（target_branch 校验 + 双向 dirty 预检 + 可自定义信息）；
           冲突时返回冲突文件与冲突块内容，不 abort，保留冲突现场由模型用文件工具解决后提交
- switch → 把当前会话的工作目录切到指定工作树（或主仓库根）；
           工具面没有 workdir.write 能力，经 change_bridge 投递回主线程执行

写操作成功/冲突后：
1. 清 GitWorktreeDetector 相关缓存（否则 UI 刷新仍读旧数据）
2. 经 WorktreeChangeBridge 发跨线程信号 → SystemWorktreePage 主线程 refresh_data()

安全约束：remove 拒绝删除主仓库与当前会话工作目录所在的工作树；merge 拒绝合并主仓库自身。
"""

import os
import subprocess
import sys
from typing import Optional, Tuple

from loguru import logger

from app.plugins.sdk import ToolResult
from app.plugins.sdk import GitWorktreeDetector, WorktreeInfo

# Windows 下隐藏 cmd 窗口（对齐 worktree_section._CREATION_FLAGS）
_CREATION_FLAGS = 0
if sys.platform == "win32":
    _CREATION_FLAGS = subprocess.CREATE_NO_WINDOW

_GROUP = "Git 工作树"
_bridge_getter_cache = None  # change_bridge.get_bridge 缓存（fallback 副本复用）


def _run_git(args: list, cwd: str, timeout: int = 15) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git"] + args,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        creationflags=_CREATION_FLAGS,
        cwd=cwd,
    )


def _norm(p: str) -> str:
    """路径归一：abspath + normcase（Windows 大小写不敏感，混用会使前缀/相等比较漏判）"""
    return os.path.normcase(os.path.abspath(p))


def _dirty_files(cwd: str) -> list:
    """git status --porcelain 列未提交/未跟踪项；命令失败视为不脏（不阻断主流程）"""
    r = _run_git(["status", "--porcelain"], cwd, timeout=10)
    if r.returncode != 0:
        return []
    return [ln for ln in (r.stdout or "").splitlines() if ln.strip()]


# 说明字段最大长度（与 UI 侧 worktree_section.DESCRIPTION_MAX_LEN 对齐）
_DESC_MAX_LEN = 60


def _read_worktree_description(wt_path: str) -> str:
    """读工作树说明（git config worktree.<name>.description），失败返回空串"""
    if not wt_path or not os.path.isdir(wt_path):
        return ""
    try:
        r = _run_git(["config", f"worktree.{os.path.basename(wt_path)}.description"], wt_path, timeout=5)
        if r.returncode == 0:
            return (r.stdout or "").strip()
    except Exception:
        pass
    return ""


def _write_worktree_description(wt_path: str, text: str) -> bool:
    """写工作树说明；空文本表示删除配置项。写失败不影响主流程。"""
    if not wt_path or not os.path.isdir(wt_path):
        return False
    key = f"worktree.{os.path.basename(wt_path)}.description"
    try:
        if text:
            r = _run_git(["config", key, text], wt_path, timeout=5)
        else:
            r = _run_git(["config", "--unset", key], wt_path, timeout=5)
        return r.returncode == 0
    except Exception:
        return False


def _write_worktree_creator(wt_path: str, creator: str) -> bool:
    """写工作树创建者标记（human/ai），工作树页据此显示 AI 标签；写失败不影响主流程。"""
    if not wt_path or not os.path.isdir(wt_path) or creator not in ("human", "ai"):
        return False
    key = f"worktree.{os.path.basename(wt_path)}.creator"
    try:
        return _run_git(["config", key, creator], wt_path, timeout=5).returncode == 0
    except Exception:
        return False


def _resolve_main_repo(tool_ctx: dict, path: str = "") -> Tuple[Optional[str], str]:
    """定位主仓库根目录。

    优先 path，缺省用 tool_ctx["workdir"]；若目标在 worktree 中则回溯主仓库。
    返回 (主仓库根目录 | None, 错误消息)。
    """
    base = (path or (tool_ctx or {}).get("workdir") or "").strip()
    if not base or not os.path.isdir(base):
        return None, f"工作目录无效: {base or '(空)'}，请先在会话中设置项目工作目录"
    # git 未安装时 detect_git 恒返回 None，报「不在 git 仓库中」会误导用户去查路径
    if not GitWorktreeDetector._is_git_available():
        return None, "系统未安装 git，工作树功能不可用；工作目录本身不受影响（可在工作树页更换）"
    git_root = GitWorktreeDetector.detect_git(base)
    if not git_root:
        return None, f"{base} 不在 git 仓库中，工作树功能仅对 git 项目可用"
    if GitWorktreeDetector.is_worktree(git_root):
        main = GitWorktreeDetector.get_main_repo_path(git_root)
        if not main or not os.path.isdir(main):
            return None, f"无法从 worktree 回溯主仓库: {git_root}"
        return main, ""
    return git_root, ""


def _invalidate_info_cache(repo_root: str) -> None:
    """清掉 get_repo_info/detect_git 等缓存（worktree 增删后必须调用）

    `_info_cache` 用**全清**：键是 `(path, with_counts)` 元组，按 `info.root ==
    repo_root` 精确匹配会漏两类条目——
    1. 会话在子工作树里时，以子工作树路径为键探测得到的 `info.root` 是子工作树
       自身（不是主仓库根），主仓库增删工作树后这条缓存不会失效；
    2. None 哨兵条目没有 root 属性。
    漏清的后果是 `get_repo_info` 在 30s TTL 内直接返回旧列表，新建的工作树
    刷不出来。缓存条目数等于被探测过的路径数（个位数），全清代价可忽略。
    """
    GitWorktreeDetector._info_cache.clear()
    for key in list(GitWorktreeDetector._detect_cache):
        if os.path.abspath(key) == os.path.abspath(repo_root):
            GitWorktreeDetector._detect_cache.pop(key, None)
    # [PERF-close] list_worktrees/get_current_branch 的 30s 结果缓存：
    # worktree 增删后列表与分支都可能变化，随本函数一并失效（缓存条目少，
    # 全清后 30s 内自然重建）
    GitWorktreeDetector._worktrees_cache.clear()
    GitWorktreeDetector._branch_cache.clear()
    # ⚠️ 必须清 is_worktree 缓存：它已改用 `_DETECT_CACHE_TTL`（300s），
    # 若不清，删除 worktree 后 5 分钟内该路径仍被判为 worktree → 会话的
    # `worktree_path` 落库错误（写进已删除的目录）。
    # 缓存条目数等于被探测过的路径数（实践中个位数），全清代价可忽略。
    GitWorktreeDetector._is_worktree_cache.clear()


def _load_get_bridge():
    """加载 change_bridge.get_bridge（跨模块单例）。

    本文件由 tool loader 以裸模块（无 __package__）加载，相对导入不可用；
    插件目录名带连字符也无法作为包 import。加载顺序：
    1. UI loader 已把 change_bridge 以 ui_plugin_worktree_manager.change_bridge
       注册进 sys.modules → 直接复用（避免两份同名 PyQt 类共存导致信号解析冲突）
    2. 未命中（UI 未加载）→ 按文件路径 exec 副本（bridge 实例挂在
       QCoreApplication 上，模块副本不同不影响单例同一性）

    注意：不得向 sys.modules 写入任何键——tool loader 的 AST 安全网会因
    「动态键无法静态确认落点」拒载整个工具模块（不区分作用域）。
    """
    global _bridge_getter_cache
    if _bridge_getter_cache is not None:
        return _bridge_getter_cache

    ui_mod = sys.modules.get("ui_plugin_worktree_manager.change_bridge")
    if ui_mod is not None and hasattr(ui_mod, "get_bridge"):
        _bridge_getter_cache = ui_mod.get_bridge
        return _bridge_getter_cache

    import importlib.util
    from pathlib import Path

    p = Path(__file__).resolve().parent.parent / "ui" / "change_bridge.py"
    spec = importlib.util.spec_from_file_location("_worktree_change_bridge_loader", p)
    if spec is None or spec.loader is None:
        raise ImportError(f"无法加载 change_bridge: {p}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    _bridge_getter_cache = mod.get_bridge
    return _bridge_getter_cache


def _notify_changed(summary: str) -> None:
    """跨线程通知 UI 刷新（emit → 主线程 QueuedConnection）"""
    try:
        _load_get_bridge()().changed.emit(summary)
    except Exception as e:  # UI 未加载（纯后端调用等）：刷新通知可缺省
        logger.debug(f"[worktree_tools] UI 刷新通知未送达: {e}")

def _request_switch(
    path: str, session_id: str = "", scope: str = "project", window_id: str = "", project: str = ""
) -> None:
    """请求把发起会话的工作目录切到 path（emit → 主线程异步执行）。

    工具面没有 workdir.write / project.workdir 能力（catalog 标 _UI），切换
    只能投递回主线程，由 WorktreeService 接收端定位窗口后执行。

    定位优先用 window_id：窗口生命周期内稳定；session_id 会随用户切会话而变
    （实测建树后模型下一轮调用时窗口已换会话，按 session 查不到窗口，切换
    静默失败、后续工具仍写主仓库）。两者都缺才放弃。

    project 是发起会话所属项目：并发会话下窗口当前项目可能已切走，接收端
    必须按它持久化/同步，不能拿窗口当前项目代替。

    scope="session" 时只切该窗口 cwd（不写 project_workdir 表、不团队广播），
    独立工作树模式据此实现会话级隔离。
    """
    try:
        _load_get_bridge()().switchRequested.emit(
            os.path.abspath(path),
            session_id or "",
            scope if scope in ("project", "session") else "project",
            window_id or "",
            project or "",
        )
    except Exception as e:  # UI 未加载：无主线程可投递
        logger.debug(f"[worktree_tools] 切换请求未送达（无 UI 事件循环）: {e}")
        raise


def _switch_binding(ctx: dict, target: str, scope: str, additional: str = "") -> None:
    session = ctx.get("session_id") or ""
    window = ctx.get("window_id") or ""
    project = ctx.get("project") or ""
    if additional and scope != "session":
        _load_get_bridge()().workspaceSwitchRequested.emit(project, additional, target, window, session)
    else:
        _request_switch(target, session, scope, window, project)


def _find_registered_worktree(tool_ctx: dict, path: str) -> Tuple[Optional[str], Optional[WorktreeInfo], str]:
    """校验 path 是当前项目主仓库登记的工作树。

    返回 (主仓库根, WorktreeInfo, 错误消息)；target 主仓库时也返回（is_main=True 由调用方裁决）。
    """
    raw = (path or "").strip()
    wt_path = os.path.abspath(raw)
    if not wt_path or not os.path.isdir(wt_path):
        return None, None, f"工作树路径无效或不存在: {raw or '(空)'}"
    repo_root, err = _resolve_main_repo(tool_ctx or {}, path=wt_path)
    if err or repo_root is None:
        return None, None, err or "无法定位主仓库"
    info = GitWorktreeDetector.get_repo_info(repo_root)
    if info is None:
        return None, None, f"获取仓库信息失败: {repo_root}"
    target = next((wt for wt in info.worktrees if _norm(wt.path) == _norm(wt_path)), None)
    if target is None:
        return repo_root, None, f"{wt_path} 不是仓库 {repo_root} 登记的工作树（可用 action=list 查询）"
    return repo_root, target, ""


def _merge_preview(repo_root: str, branch: str) -> str:
    """merge-tree 预判 branch 合入主仓库 HEAD 的冲突情况（git ≥2.38，失败静默降级）"""
    r = _run_git(["merge-tree", "--write-tree", "--name-only", "HEAD", branch], repo_root, timeout=15)
    if r.returncode == 0:
        return "合并预判: 无冲突，可直接合并"
    if r.returncode == 1:
        files = [ln for ln in (r.stdout or "").splitlines()[1:] if ln.strip()]
        if not files:
            return "合并预判: 存在冲突（文件列表不可用）"
        shown = ", ".join(files[:5]) + ("…" if len(files) > 5 else "")
        return f"合并预判: 将冲突 {len(files)} 个文件 ({shown})"
    return "合并预判: 不可用（git 版本过低或仓库状态异常）"


# ── action: list ──


def _action_list(tool_ctx: dict, kwargs: dict) -> ToolResult:
    # path 兜底：会话 cwd 可能指向已删除的工作树（remove 后未切回），此时
    # ctx.workdir 无效，工作树功能仍应由显式 path 可用。
    base = str(kwargs.get("path") or "").strip()
    repo_root, err = _resolve_main_repo(tool_ctx or {}, path=base)
    if err or repo_root is None:
        return ToolResult(False, error=err or "无法定位主仓库")
    info = GitWorktreeDetector.get_repo_info(repo_root)
    if info is None or not info.worktrees:
        return ToolResult(False, error=f"获取仓库信息失败: {repo_root}")

    # 「当前会话」取最长前缀匹配：worktree 建在主仓库 .worktrees/ 下，
    # 用 startswith(wt.path) 会同时命中主仓库，把 worktree 里的 cwd 误标到主仓库上。
    current_workdir = _norm((tool_ctx or {}).get("workdir") or "")
    extra = {_norm(path) for path in tool_ctx.get("additional_workspaces", ())}
    current_wt = None
    if current_workdir:
        longest = -1
        for wt in info.worktrees:
            p = _norm(wt.path)
            if (current_workdir == p or current_workdir.startswith(p + os.sep)) and len(p) > longest:
                longest = len(p)
                current_wt = wt
    lines = []
    for wt in info.worktrees:
        tags = []
        if wt.is_main:
            tags.append("主仓库")
        if current_wt is wt:
            tags.append("当前会话")
        if _norm(wt.path) in extra:
            tags.append("附加工作区")
        desc = "" if wt.is_main else _read_worktree_description(wt.path)
        if desc:
            tags.append("AI 创建")
        tag = f" [{','.join(tags)}]" if tags else ""
        delta = ""
        if not wt.is_main and (wt.ahead_main or wt.behind_main):
            delta = f" (领先主仓库 {wt.ahead_main} / 落后 {wt.behind_main} 提交)"
        preview = ""
        if not wt.is_main and wt.branch and wt.branch != "(detached)":
            preview = f"\n  {_merge_preview(repo_root, wt.branch)}"
        desc_line = f"\n  说明: {desc}" if desc else ""
        lines.append(f"- {wt.path}{tag}\n  分支: {wt.branch}{delta}{desc_line}{preview}")
    return ToolResult(True, content=f"仓库 {repo_root} 共 {len(info.worktrees)} 个工作树:\n" + "\n".join(lines))


# ── action: create ──


def _action_create(tool_ctx: dict, kwargs: dict) -> ToolResult:
    branch_name = str(kwargs.get("branch_name") or "").strip()
    if not branch_name:
        return ToolResult(False, error="create 需要 branch_name（分支名）")
    description = str(kwargs.get("description") or "").strip()
    if not description:
        return ToolResult(
            False,
            error="create 需要 description：一句话说明这个工作树要做什么（≤60 字，会显示在工作树页供用户辨认）",
        )
    description = description[:_DESC_MAX_LEN]
    base_branch = str(kwargs.get("base_branch") or "").strip()
    dir_name = str(kwargs.get("dir_name") or "").strip() or branch_name.replace("/", "-")

    base = str(kwargs.get("path") or "").strip()
    additional = ""
    if base and _norm(base) != _norm(tool_ctx.get("workdir") or ""):
        additional = next((p for p in tool_ctx.get("additional_workspaces", ()) if _norm(p) == _norm(base)), "")
        if not additional:
            return ToolResult(False, error="create 的 path 必须是当前会话工作目录或已绑定的附加工作区")
    repo_root, err = _resolve_main_repo(tool_ctx or {}, path=base)
    if err or repo_root is None:
        return ToolResult(False, error=err or "无法定位主仓库")
    worktree_dir = os.path.join(repo_root, ".worktrees", dir_name.replace("/", "-"))
    if os.path.exists(worktree_dir):
        return ToolResult(False, error=f"目标目录已存在: {worktree_dir}")

    # 分支已存在 → 挂载已有分支；否则 -b 新建（对齐 UI 语义并支持已有分支）
    exists = _run_git(["rev-parse", "--verify", f"refs/heads/{branch_name}"], repo_root).returncode == 0
    if exists:
        cmd = ["worktree", "add", worktree_dir, branch_name]
    else:
        cmd = ["worktree", "add", "-b", branch_name, worktree_dir, base_branch or "HEAD"]

    try:
        r = _run_git(cmd, repo_root, timeout=30)
    except Exception as e:
        return ToolResult(False, error=f"git worktree add 执行失败: {e}")
    if r.returncode != 0:
        return ToolResult(False, error=r.stderr.strip() or f"git worktree add 失败 (rc={r.returncode})")

    _invalidate_info_cache(repo_root)
    _write_worktree_description(worktree_dir, description)
    _write_worktree_creator(worktree_dir, "ai")
    # 对齐 UI 行为（worktree_section._pending_switch_path）：建完自动切过去。
    # 不切的话新工作树是个孤儿——模型还得再调一次才能进去干活。
    # 切换失败不回滚 create：工作树已建好，模型换 switch action 或手动切都行。
    try:
        _switch_binding(tool_ctx, worktree_dir, kwargs.get("scope") or "project", additional)
    except Exception as e:  # noqa: BLE001 - UI 未就绪时切换请求可缺省
        logger.warning(f"[worktree_tools] 自动切换请求未送达: {e}")
    _notify_changed(f"created {worktree_dir}")
    logger.info(f"[worktree_tools] 已创建工作树: {worktree_dir} (分支 {branch_name}，说明 {description})")
    return ToolResult(
        True,
        content=(
            f"工作树已创建: {worktree_dir}\n"
            f"分支: {branch_name}（{'已有分支挂载' if exists else '新建分支'}）\n"
            f"说明: {description}"
        ),
    )


# ── action: remove ──


def _action_remove(tool_ctx: dict, kwargs: dict) -> ToolResult:
    keep_branch = bool(kwargs.get("keep_branch") or False)
    force = bool(kwargs.get("force") or False)
    repo_root, target, err = _find_registered_worktree(tool_ctx, kwargs.get("path", ""))
    if err:
        return ToolResult(False, error=err)
    assert target is not None and repo_root is not None
    wt_path = os.path.abspath(target.path)
    if target.is_main:
        return ToolResult(False, error=f"{wt_path} 是主仓库，拒绝删除")
    current_workdir = _norm((tool_ctx or {}).get("workdir") or "")
    if any(_norm(p) == _norm(wt_path) or _norm(p).startswith(_norm(wt_path) + os.sep)
           for p in tool_ctx.get("additional_workspaces", ())):
        return ToolResult(False, error=f"{wt_path} 仍绑定为附加工作区，请先切换该工作区")
    if current_workdir and current_workdir.startswith(_norm(wt_path)):
        return ToolResult(False, error=f"{wt_path} 是当前会话的工作目录，拒绝删除；请先切换工作目录或改用 UI 操作")

    # 防数据丢失：有未提交改动默认拒绝删除
    dirty = _dirty_files(wt_path)
    if dirty and not force:
        shown = "\n".join(dirty[:10])
        more = f"\n…共 {len(dirty)} 项" if len(dirty) > 10 else ""
        return ToolResult(
            False,
            error=f"工作树有未提交改动，删除将丢失（{len(dirty)} 项）:\n{shown}{more}\n确认丢弃请传 force=true",
        )

    # 串行 remove → prune → branch 删除（顺序依赖硬约束，对齐 UI _delete_worktree_job）
    try:
        cmd = ["worktree", "remove"] + (["--force"] if force else []) + [wt_path]
        r = _run_git(cmd, repo_root, timeout=30)
        if r.returncode != 0 and force:
            # 双重 --force：处理锁定等残留场景
            r = _run_git(["worktree", "remove", "--force", "--force", wt_path], repo_root, timeout=30)
        if r.returncode != 0:
            return ToolResult(False, error=r.stderr.strip() or f"git worktree remove 失败 (rc={r.returncode})")
        _run_git(["worktree", "prune"], repo_root, timeout=10)
    except Exception as e:
        return ToolResult(False, error=f"git worktree remove 执行失败: {e}")

    # 分支删除：先 -d 探测未合并提交，被拒且无 force 时保留分支
    branch_note = f"分支 {target.branch} 已保留" if keep_branch else ""
    if not keep_branch and target.branch and target.branch != "(detached)":
        br = _run_git(["branch", "-d", target.branch], repo_root, timeout=15)
        if br.returncode == 0:
            branch_note = f"分支 {target.branch} 已删除"
        elif force:
            br2 = _run_git(["branch", "-D", target.branch], repo_root, timeout=15)
            branch_note = (
                f"分支 {target.branch} 已强制删除"
                if br2.returncode == 0
                else f"分支删除失败: {br2.stderr.strip()}"
            )
        else:
            branch_note = f"分支 {target.branch} 含未合并提交，已保留（确认丢弃可传 force=true 重删或手动 git branch -D）"

    _invalidate_info_cache(repo_root)
    _notify_changed(f"removed {wt_path}")
    logger.info(f"[worktree_tools] 已删除工作树: {wt_path}（{branch_note or '无分支关联'}）")
    return ToolResult(True, content=f"工作树已删除: {wt_path}\n{branch_note or '无分支关联'}")


# ── action: merge ──


def _extract_conflicts(file_path: str, max_chunks: int = 5, max_chars: int = 2500) -> str:
    """读冲突文件，抽取 <<<<<<< ... >>>>>>> 冲突块文本（限额防刷屏）"""
    try:
        with open(file_path, "r", encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
    except OSError:
        return "（无法读取文件内容，可能为二进制或已被删除）"

    chunks, buf, in_chunk = [], [], False
    for line in lines:
        if line.startswith("<<<<<<<"):
            in_chunk, buf = True, [line]
        elif in_chunk:
            buf.append(line)
            if line.startswith(">>>>>>>"):
                if len(chunks) < max_chunks and sum(len(b) for b in chunks) + len(buf) < max_chars:
                    chunks.append("\n".join(buf))
                in_chunk = False
                if len(chunks) >= max_chunks:
                    break
    if not chunks:
        return "（未见冲突标记，可能已被部分解决）"
    out = "\n".join(chunks)
    if len(chunks) >= max_chunks:
        out += f"\n…（冲突块超过 {max_chunks} 个，已截断；完整内容用 read 工具查看该文件）"
    return out


def _action_merge(tool_ctx: dict, kwargs: dict) -> ToolResult:
    repo_root, target, err = _find_registered_worktree(tool_ctx, kwargs.get("path", ""))
    if err:
        return ToolResult(False, error=err)
    assert target is not None and repo_root is not None
    if target.is_main:
        return ToolResult(False, error=f"{target.path} 是主仓库，无可合并的工作树分支")
    branch = target.branch
    if not branch or branch == "(detached)":
        return ToolResult(False, error=f"工作树 {target.path} 处于 detached HEAD 状态，无分支可合并")

    # 目标分支校验：git merge 只能合并进主仓库当前 checkout 的分支
    target_branch = str(kwargs.get("target_branch") or "").strip()
    head_ref_r = _run_git(["symbolic-ref", "--short", "HEAD"], repo_root, timeout=10)
    head_branch = (head_ref_r.stdout or "").strip()
    if target_branch and target_branch != head_branch:
        return ToolResult(
            False,
            error=(
                f"目标分支 {target_branch} 不是主仓库当前 checkout 的分支（当前 {head_branch or 'detached HEAD'}）；"
                "git merge 只能合并进当前分支，请先在主仓库切换"
            ),
        )

    # 双向 dirty 预检：主仓库脏易撞车；工作树脏则未提交改动不进入合并
    main_dirty = _dirty_files(repo_root)
    if main_dirty:
        return ToolResult(False, error=f"主仓库有 {len(main_dirty)} 项未提交改动，先提交或 stash 再合并")
    wt_dirty = _dirty_files(os.path.abspath(target.path))
    if wt_dirty:
        return ToolResult(False, error=f"工作树有 {len(wt_dirty)} 项未提交改动，先提交再合并，否则这些改动不进入合并结果")

    message = str(kwargs.get("message") or "").strip()
    try:
        cmd = ["merge", branch]
        if message:
            cmd += ["-m", message]
        r = _run_git(cmd, repo_root, timeout=60)
    except Exception as e:
        return ToolResult(False, error=f"git merge 执行失败: {e}")

    if r.returncode == 0:
        _invalidate_info_cache(repo_root)
        _notify_changed(f"merged {branch}")
        logger.info(f"[worktree_tools] 已合并 {branch} → 主仓库 {repo_root}")
        msg = (r.stdout or "").strip().splitlines()
        tail = "\n".join(msg[-3:]) if msg else ""
        return ToolResult(True, content=f"分支 {branch} 已合并到主仓库当前分支。\n{tail}".strip())

    # 冲突判定：合并中断且存在未合并路径（区分冲突与普通失败如本地更改挡路）
    status = _run_git(["diff", "--name-only", "--diff-filter=U"], repo_root, timeout=10)
    conflict_files = [ln for ln in (status.stdout or "").splitlines() if ln.strip()]
    if not conflict_files:
        # merge 失败也可能已改动索引/工作树（如自动合并了部分文件后中断、
        # 或本地更改挡路时 MERGE_HEAD 已写入），缓存必须失效再返回。
        _invalidate_info_cache(repo_root)
        return ToolResult(False, error=r.stderr.strip() or r.stdout.strip() or f"git merge 失败 (rc={r.returncode})")

    # 冲突：保留现场（不 abort），返回冲突文件与冲突块内容，由模型继续解决
    parts = [f"合并 {branch} 产生冲突，共 {len(conflict_files)} 个文件（冲突现场已保留）："]
    budget = 6000
    for fp in conflict_files:
        full = os.path.join(repo_root, fp)
        chunk = _extract_conflicts(full) if budget > 0 else "（输出预算已用尽，用 read 工具查看）"
        budget -= len(chunk)
        parts.append(f"\n### {fp}\n{chunk}")
    parts.append(
        "\n处理指引：用 read/edit 工具解决上述文件中的冲突标记（<<<<<<< / ======= / >>>>>>>），"
        "然后 bash 执行 git add <文件> && git commit 完成合并；"
        "放弃合并则 bash 执行 git merge --abort。"
    )
    _invalidate_info_cache(repo_root)
    _notify_changed(f"merge-conflict {branch}")
    logger.warning(f"[worktree_tools] 合并 {branch} 冲突: {len(conflict_files)} 个文件待解决")
    return ToolResult(False, error="\n".join(parts))


# ── action: switch ──

def _action_switch(tool_ctx: dict, kwargs: dict) -> ToolResult:
    """把当前会话的工作目录切到指定工作树（或主仓库根）。

    切换是主线程动作（窗口实例缓存 + UI 联动），工具线程只负责校验与投递：
    经 change_bridge.switchRequested 派发到主线程，由 WorktreeService 走
    能力池执行。异步生效，下一次工具调用的 ctx.workdir 已是新值。
    """
    repo_root, target, err = _find_registered_worktree(tool_ctx, kwargs.get("path", ""))
    if err:
        return ToolResult(False, error=err)
    assert target is not None and repo_root is not None
    target_path = os.path.abspath(target.path)

    current_workdir = _norm((tool_ctx or {}).get("workdir") or "")
    if current_workdir and current_workdir == _norm(target_path):
        # 已在该工作树：仍通知一次变更，让主线程清分支缓存并重检 chip。
        # 同一目录内切过分支时 chip 可能陈旧，直接返回会让它一直不修。
        try:
            _notify_changed(f"switch-noop {target_path}")
        except Exception:  # noqa: BLE001 - 纯通知，失败不影响结果
            pass
        return ToolResult(True, content=f"当前会话已在 {target_path}，无需切换")

    scope = kwargs.get("scope") or "project"
    extra = tool_ctx.get("additional_workspaces", ())
    source = ""
    if extra and scope != "session":
        if any(_norm(p) == _norm(target_path) for p in extra):
            return ToolResult(True, content=f"{target_path} 已绑定为附加工作区，无需切换")
        # 同一仓库可绑定多个工作树，不能猜测要覆盖哪一个目录。
        roots = [tool_ctx["workdir"], *extra]
        matches = [p for p in roots if _norm(_resolve_main_repo(tool_ctx, p)[0] or "") == _norm(repo_root)]
        if len(matches) != 1:
            return ToolResult(False, error="无法唯一确定目标仓库的工作区，请在工作树页选择工作区后切换")
        if matches[0] in extra:
            source = matches[0]
    try:
        _switch_binding(tool_ctx, target_path, scope, source)
        if source:
            return ToolResult(True, content=f"已请求切换附加工作区 {source} → {target_path}，主目录保持不变")
    except Exception as e:
        return ToolResult(False, error=f"切换请求投递失败（宿主 UI 未就绪）: {e}")
    tag = "主仓库" if target.is_main else f"工作树（分支 {target.branch}）"
    logger.info(f"[worktree_tools] 已请求切换会话工作目录 → {target_path} ({tag})")
    return ToolResult(
        True,
        content=(
            f"切换请求已发出：{target_path}（{tag}）。"
            "主线程将按发起会话定位窗口后异步完成持久化与界面同步；"
            "若窗口未找到（如会话已关闭）将放弃切换，不影响其他项目。"
        ),
    )

# ── action 分发 ──

_ACTIONS = {
    "list": _action_list,
    "create": _action_create,
    "remove": _action_remove,
    "merge": _action_merge,
    "switch": _action_switch,
}


def _worktree_manage_impl(tool_ctx, **kwargs) -> ToolResult:
    action = (kwargs.get("action") or "").lower()
    handler = _ACTIONS.get(action)
    if handler is None:
        return ToolResult(False, error=f"未知 action: {kwargs.get('action')!r}（支持 list/create/remove/merge/switch）")
    return handler(tool_ctx or {}, kwargs)


# ── schema ──

_WORKTREE_MANAGE_SCHEMA = {
    "type": "function",
    "function": {
        "name": "manage_worktree",
        "description": (
            "管理 Git 工作树。list=状态+冲突预判；create=新建或挂载已有分支并切换；switch=异步切换；"
            "remove=禁删主树/当前树；merge=合入主仓库当前分支，两侧先查未提交改动，冲突留现场，解决后提交。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["list", "create", "remove", "merge", "switch"],
                    "description": "工作树操作",
                },
                "path": {
                    "type": "string",
                    "description": "remove/merge/switch 必填；list 可指定仓库；create 可指定已绑定的工作区目录，默认当前工作目录",
                },
                "branch_name": {"type": "string", "description": "create 必填，已存在则挂载"},
                "description": {
                    "type": "string",
                    "description": "create 必填，用途 ≤60 字",
                },
                "base_branch": {
                    "type": "string",
                    "description": "新分支起点，默认 HEAD",
                },
                "dir_name": {"type": "string", "description": "目录名，默认分支名，/ 转 -"},
                "scope": {
                    "type": "string",
                    "enum": ["project", "session"],
                    "description": (
                        "创建或切换：project 持久化并同步窗口（默认）；session 仅本窗口，独立模式必选"
                    ),
                },
                "keep_branch": {
                    "type": "boolean",
                    "description": "移除时保留分支，默认删分支",
                },
                "force": {
                    "type": "boolean",
                    "description": "强删含未提交改动的工作树，默认拒绝",
                },
                "target_branch": {
                    "type": "string",
                    "description": "须为主仓库当前分支",
                },
                "message": {
                    "type": "string",
                    "description": "合并提交说明，默认由 Git 生成",
                },
            },
            "required": ["action"],
        },
    },
}


def _preview_manage(tool_args: dict) -> str:
    action = (tool_args.get("action") or "").lower()
    if action == "create":
        branch = tool_args.get("branch_name", "")
        desc = str(tool_args.get("description") or "").strip()
        return f"创建工作树 {branch}（{desc}）" if desc else f"创建工作树 {branch}".strip()
    if action == "remove":
        return f"删除工作树 {tool_args.get('path', '')}".strip()
    if action == "merge":
        return f"合并工作树 {tool_args.get('path', '')}".strip()
    if action == "switch":
        return f"切换到 {tool_args.get('path', '')}".strip()
    return "查看工作树列表"


def register(registry) -> None:
    registry.register(
        "manage_worktree",
        _WORKTREE_MANAGE_SCHEMA,
        impl=_worktree_manage_impl,
        danger="dangerous",
        icon="manage_worktree",
        cn_name="管理工作树",
        group=_GROUP,
        description="工作树增删查、合并与切换（list/create/remove/merge/switch）",
        aliases=["ManageWorktree"],
        preview=_preview_manage,
        metadata={"project_workspaces": True, "discovery_intent": "worktree"},
    )
