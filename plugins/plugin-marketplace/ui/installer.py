# -*- coding: utf-8 -*-
"""插件安装器 — 通过 git 拉取市场插件

设计要点：
- 临时下载到 cache 目录，避免触发 watchfiles 插件热更新
- 下载完成后再原子式 move 到 plugins 目录
- 支持版本检测与更新
- 支持多种 source 类型（兼容 Claude Code marketplace 格式）
"""

import ctypes
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from contextvars import ContextVar
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from drifox_zero.plugin_deps import PLUGIN_NAME_RE, normalize_declared, satisfies, topo_order
from drifox_zero.sdk import use
from loguru import logger

from . import cancel
from .archive_downloader import (
    ArchiveFetchError,
    download_tarball,
    extract_tarball_file,
    fetch_github_repo,
    parse_github_repo,
)
from .data import compare_versions
from .deps_installer import DepsInstaller
from .paths import _drifox_dir
from .proxy import get_proxy_config

extensions_manager = use("service.extension_host:manager")
extensions_plugin_management = use("service.extension_host:plugin_management")
tools_process_registry = use("service.tool_service:process_registry")
frontend_compat = use("service.foundation:frontend_compat")


def frontend_status(meta: dict, frontend: str = "pyqt5") -> dict:
    return frontend_compat.evaluate(meta, frontend)


def _frontend_allowed(installer, meta: dict) -> bool:
    status = frontend_status(meta)
    if not status["frontend_ok"]:
        installer.last_error = status["frontend_reason"]
        return False
    return True


# 仅审核当前安装目标，备用下载源沿用同一授权。并行任务和前置插件互不借用确认。
_verify_download: ContextVar[Callable[[dict | None], None] | None] = ContextVar("verify_download", default=None)


# 仅网络获取失败可以改走其他通道。摘要不符或下载完成后不能用备用源绕过提交检查。
_stop_fallback = ContextVar("stop_fallback", default=False)
_before_replace: ContextVar[Callable[[str], None] | None] = ContextVar("before_replace", default=None)


def plugin_control():
    from drifox_zero.sdk import caps_for

    control = caps_for("plugin.control", plugin="plugin-marketplace", surface="ui")
    if control is None:
        raise RuntimeError("插件市场缺少 plugin.control 能力")
    return control()


# ── 下载量统计上报 ──────────────────────────────────────────
# 安装/更新成功后向计数服务上报 +1（尽力而为，失败不影响安装结果）。
# 计数服务与 key 命名必须与市场端 tools/downloads_stats.py 保持一致：
#   COUNT_API_BASE + /hit/drifox-plugins-{插件名}
# 服务说明：经典 countapi.xyz 已不稳定，使用其开源替代 CountAPI
# （countapi.mileshilliard.com，免注册）。如需换服务，同步改市场端常量。

_COUNT_API_BASE = "https://countapi.mileshilliard.com/api/v1"
_COUNT_KEY_PREFIX = "drifox-plugins-"
_COUNT_UA = "DriFox/0.5 (+https://github.com/martin98-afk/drifox-plugins)"


class GitNotFoundError(RuntimeError):
    """git 可执行文件缺失（未安装或不在 PATH）

    由 ``_sparse_clone._run`` 的 ``Popen(["git", ...])`` 抛 ``FileNotFoundError``
    时转抛，供 UI 层识别「环境缺 git」并给出针对性引导（而非网络/源错误）。
    消息即最终展示文案。
    """


# git 传输停滞自断：连续 30s 平均速度 < 1KB/s 视为连接已死（代理失效/半开），
# git 自行断开报错。覆盖绝大多数网络挂死场景，避免走到总超时强杀。
_GIT_STALL_ARGS = ("-c", "http.lowSpeedLimit=1000", "-c", "http.lowSpeedTime=30")
# git 单命令总超时兜底（大仓库浅克隆 + 慢网络留足余量）
_GIT_CMD_TIMEOUT = 300.0


def _kill_process_tree(proc: subprocess.Popen) -> None:
    """杀掉子进程整棵进程树

    git clone https 会 fork git-remote-https 子进程并继承 stderr 管道写端：
    只杀主进程时孙进程仍活着，readline 阻塞不返回，取消永远不生效。
    POSIX 靠 start_new_session 让 git 成为进程组组长，killpg 一次杀全组；
    Windows 用 taskkill /T。
    """
    if sys.platform == "win32":
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        except Exception:
            pass
        return
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        try:
            proc.kill()
        except OSError:
            pass


# git 进度行（实测 2026-11，git 2.4x）：
#   remote: Counting objects:   5% (15/290)
#   Receiving objects:  45% (4521/10048), 3.42 MiB | 1.20 MiB/s
#   Resolving deltas: 100% (1234/1234), done.
#   Updating files: 100% (523/523), done.
# 注意 remote 前缀实测是小写，且阶段名后有两个空格，统一用 \s+ 兜住。
_GIT_PCT_RE = re.compile(
    r"^(?:remote:\s*)?(?P<stage>[A-Za-z][A-Za-z ]*?):\s+\d{1,3}%",
)
_GIT_STAGE_PCT_RE = re.compile(r"(\d{1,3})%")
_GIT_LABEL = {
    "Counting objects": "远端统计",
    "Compressing objects": "远端压缩",
    "Receiving objects": "接收对象",
    "Resolving deltas": "解析差异",
    "Updating files": "写入文件",
    "Checking out files": "检出文件",
}
# git 各阶段的进度区间：整条链从「远端统计」到「写入文件」，
# 按下表把各阶段自身的 0~100% 映射到整体 0~1
_GIT_STAGE_SPAN = {
    "Counting objects": (0.00, 0.12),
    "Compressing objects": (0.12, 0.20),
    "Receiving objects": (0.20, 0.85),
    "Resolving deltas": (0.85, 0.95),
    "Updating files": (0.95, 1.00),
    "Checking out files": (0.95, 1.00),
}


def _report_git_progress(line: str) -> None:
    """解析 git 的一行进度输出并上报（非进度行静默忽略）"""
    m = _GIT_PCT_RE.match(line)
    if not m:
        return
    stage = m.group("stage").strip()
    pm = _GIT_STAGE_PCT_RE.search(line)
    if pm is None:
        return
    pct = int(pm.group(1))
    lo, hi = _GIT_STAGE_SPAN.get(stage, (0.0, 1.0))
    fraction = lo + (hi - lo) * (pct / 100.0)
    label = _GIT_LABEL.get(stage, "下载中")
    cancel.report(min(fraction, 1.0), f"{label} {pct}%")


def report_plugin_install(plugin_name: str):
    """异步上报插件安装/更新计数（后台线程，绝不阻塞/影响安装流程）"""

    def _do():
        key = f"{_COUNT_KEY_PREFIX}{plugin_name}"
        req = urllib.request.Request(
            f"{_COUNT_API_BASE}/hit/{key}",
            headers={"User-Agent": _COUNT_UA},
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                resp.read()
            logger.debug(f"[Installer] 上报下载量成功: {plugin_name}")
        except Exception as e:
            logger.warning(f"[Installer] 上报下载量失败（不影响安装）: {plugin_name}: {e}")

    threading.Thread(target=_do, daemon=True, name=f"dl-report-{plugin_name}").start()


# ── 删除辅助 ──────────────────────────────────────────────


def _rmtree_readonly(path: Path, failures_out: list = None) -> bool:
    """强制删除目录树（含只读文件）

    git clone 生成的 ``.git/objects/pack/*.idx|pack|rev`` 默认带只读属性，
    ``shutil.rmtree`` 不会清除该属性，在 Windows 上调用 ``os.unlink`` 会
    抛出 ``WinError 5 拒绝访问``。本方法在 ``onexc`` 回调里先 chmod 清除
    只读属性，再重试删除。

    Windows 上被进程加载的 .pyd/.dll（如 gateway 插件 deps 的 Crypto）即使
    chmod 也无法删除；onexc 中重试失败会记录到 failures，**不静默吞掉**，
    调用方可据此感知"部分残留"并走兜底（pending-delete 下次启动清理）。

    Args:
        path: 要删除的目录
        failures_out: 可选；传入 list 时把删除失败的路径追加进去（供调用方
            感知具体残留，用于 pending-delete 记录）

    Returns:
        True 全部删除成功（或目录不存在）；False 有文件残留或整体失败
    """
    failures: list = [] if failures_out is None else failures_out

    if not path.exists():
        return True

    def _onerror(func, failed_path, excinfo):
        try:
            os.chmod(failed_path, stat.S_IWRITE)
            func(failed_path)
        except OSError:
            failures.append(str(failed_path))

    try:
        # Python 3.12+ 新 API；项目要求 3.14+
        shutil.rmtree(path, onexc=_onerror)
    except Exception as e:
        logger.error(f"[Installer] rmtree {path} failed: {e}")
        failures.append(str(path))
        return False
    if failures_out is None and failures:
        logger.warning(f"[Installer] rmtree {path} 残留 {len(failures)} 个文件（可能被占用）: {failures[:5]}")
        return False
    return True


def _move_file_delayed_delete(path_str: str) -> None:
    """排队在下次系统重启时删除文件（MoveFileExW + MOVEFILE_DELAY_UNTIL_REBOOT）

    仅 Windows 可用；被其它进程永久独占、连 rename 都失败时的最后兜底。
    可能因权限（需管理员/SE_RESTORE_NAME）失败，调用方应吞掉异常交回 pending-delete。
    """
    if sys.platform != "win32":
        raise OSError("仅 Windows 支持重启删除")
    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    MOVEFILE_DELAY_UNTIL_REBOOT = 0x4
    ok = kernel32.MoveFileExW(ctypes.c_wchar_p(path_str), None, MOVEFILE_DELAY_UNTIL_REBOOT)
    if not ok:
        raise ctypes.WinError()  # type: ignore[attr-defined]


def _relocate_locked_file(installer: "PluginInstaller", src: Path) -> bool:
    """把被进程占用（已加载的原生 .pyd/.dll）文件改名移出插件目录。

    Windows 上已加载的原生模块在进程存活期间**无法删除**，但其目录项可被同卷
    rename（映射视图不受影响），故 move 到隔离目录通常成功，从而把插件目录让空、
    解决「删不掉也装不上」的死锁。rename 仍失败（被其它进程独占）时退化到
    MoveFileEx(MOVEFILE_DELAY_UNTIL_REBOOT) 排队重启删除。
    """
    try:
        qdir: Path = installer._quarantine_dir
        qdir.mkdir(parents=True, exist_ok=True)
        # 保留相对层级，避免跨插件同名 .pyd 冲突（如多个 gateway 都 vendor Crypto）
        try:
            if src.is_relative_to(installer._plugins_dir):
                rel = src.relative_to(installer._plugins_dir)
            elif src.is_relative_to(installer._disabled_dir):
                rel = src.relative_to(installer._disabled_dir)
            else:
                rel = Path(src.name)
        except Exception:
            rel = Path(src.name)
        dst = qdir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))
        logger.info(f"[Installer] 占用文件已移出插件目录（重启后清理）: {src} -> {dst}")
        return True
    except Exception as e:
        try:
            _move_file_delayed_delete(str(src))
            logger.info(f"[Installer] 占用文件已排队重启删除: {src}")
            return True
        except Exception as e2:
            logger.debug(f"[Installer] 占用文件无法移出: {src}: {e} | {e2}")
            return False


def _rmtree_relocate(installer: "PluginInstaller", path: Path, failures_out: Optional[list] = None) -> bool:
    """rmtree 失败时把被占用的 .pyd/.dll 改名移出，再二次 rmtree 清空。

    解决 Windows 下已加载原生模块无法删除、导致插件目录删不掉也装不上的死锁。
    Returns: True 目标已清空/消失（占用文件已被移出隔离目录）。
    """
    failures: list = []
    if _rmtree_readonly(path, failures):
        return True
    # 第一轮失败：把锁定的文件（多为 .pyd/.dll）改名移出插件目录
    for f in list(failures):
        fp = Path(f)
        if fp.is_file() and _relocate_locked_file(installer, fp):
            failures.remove(f)
    # 文件移出后，残留多为空目录，二次 rmtree 清掉
    if path.exists():
        rem: list = []
        if _rmtree_readonly(path, rem):
            return True
        failures.extend(rem)
    else:
        return True
    if failures_out is not None:
        failures_out.extend(sorted(set(failures)))
    return False


def _resolve_github_url(repo: str) -> str:
    """将 owner/repo 格式解析为 GitHub HTTPS URL"""
    return f"https://github.com/{repo}.git"


def _resolve_git_subdir_url(url_or_repo: str) -> str:
    """解析 git-subdir 的 url 字段（支持 owner/repo 简写）"""
    if "/" in url_or_repo and not url_or_repo.startswith(("http://", "https://", "git@")):
        return f"https://github.com/{url_or_repo}.git"
    return url_or_repo


class PluginInstaller:
    """插件安装器

    支持多种 source 类型：
    - git-subdir（DriFox）：{"type": "git-subdir", "url": "...", "path": "...", "ref": "..."}
    - github（Claude Code）：{"source": "github", "repo": "owner/repo", "ref": "..."}
    - url（Claude Code）：{"source": "url", "url": "https://...", "ref": "..."}
    - 相对路径："./plugins/xxx"（暂不支持自动安装，仅本地市场有效）
    """

    def __init__(self):
        drifox = _drifox_dir()
        self._plugins_dir = drifox / "plugins"
        self._disabled_dir = drifox / "plugins-disabled"
        self._cache_dir = drifox / "cache" / "install_tmp"
        # 仓库归档缓存（按 commit sha 内容寻址，跨插件/跨安装复用）。
        # 刻意与 install_tmp 平级而非其子目录：install_tmp 是「每次安装用完即清」
        # 的临时区（既有测试断言其为空），归档缓存是跨安装长期复用的持久区。
        self._archive_cache_dir = drifox / "cache" / "repo_archives"
        # 被占用（已加载原生 .pyd/.dll）文件的隔离目录：rmtree 删不掉时
        # 把文件同卷 rename 到这里，让插件目录让空；重启后由 _cleanup_pending_delete 清掉。
        self._quarantine_dir = drifox / ".plugin_quarantine"
        # 项目根 plugins/ 目录（系统插件）
        self._system_dir = Path(__file__).resolve().parent.parent.parent.parent / "plugins"
        # 已安装插件状态缓存（{name: version|None}），TTL 防频繁磁盘扫描
        self._inst_map_cache: Optional[dict] = None
        self._inst_map_ts: float = 0.0
        self._user_status_cache: dict | None = None
        # 插件状态缓存（{name: "enabled"|"disabled"|"system"|"builtin_enabled"|"builtin_disabled"}）
        self._status_map_cache: Optional[dict] = None
        self._status_map_ts: float = 0.0
        # manifest 缓存（{name: manifest dict}，get_installed_map 扫描时填充，
        # 供 UI 图标/详情复用，避免重复读盘）
        self._manifest_cache: dict = {}
        # 最近一次安装/更新失败原因（供 UI 记录区展示；成功/未执行时为空）
        self.last_error: str = ""
        # 最近一次依赖自动安装结果（{plugin, success, missing, log}，供 UI 兑底提示）
        self.last_deps_result: Optional[dict] = None
        # 清理上次卸载残留（进程重启后 DLL/.pyd 句柄已释放，可正常删除）
        self._cleanup_pending_delete()

    # 缓存字段组锁：worker 线程写（invalidate/预填充）、GUI 主线程读
    # （get_installed_map/get_status_map）。多字段（_inst_map_cache /
    # _inst_map_ts / _manifest_cache / _status_map_cache / _status_map_ts）
    # 非原子更新，锁保证读方看不到"半写"中间态。类级默认：兼容测试用
    # PluginInstaller.__new__ 手赋属性的构造方式（不执行 __init__）。
    _cache_lock = threading.Lock()

    # GitHub 仓库归档缓存根目录（__init__ 赋值为 .drifox/cache/repo_archives）。
    # 类级默认 None = 未启用归档通道（走 git）。测试用 __new__ 手构实例时
    # 不赋值即自动离线，绝不发起外网请求；生产实例由 __init__ 显式开启。
    _archive_cache_dir: Optional[Path] = None

    # ── 批量状态查询 ──────────────────────────────────────

    _INST_MAP_TTL = 30.0  # 秒：渲染/筛选频繁调用时避免重复扫描磁盘。
    # 30s：打开市场/搜索/筛选高频命中；目录变更路径（安装/更新/卸载/启停）
    # 均已调用 invalidate_installed_cache() 主动失效，外部手动改目录的感知
    # 延迟上限 30s（或点「刷新」强制）。

    def cache_fresh(self) -> bool:
        """两个批量缓存（installed/status）是否都在 TTL 内

        供市场卡决定是否需要起后台预热线程：缓存新鲜时主线程渲染直接命中，
        零扫描零线程。
        """
        now = time.time()
        with self._cache_lock:
            return (
                self._inst_map_cache is not None
                and self._status_map_cache is not None
                and now - self._inst_map_ts < self._INST_MAP_TTL
                and now - self._status_map_ts < self._INST_MAP_TTL
            )

    def _user_manifests(self):
        for base, status in ((self._plugins_dir, "enabled"), (self._disabled_dir, "disabled")):
            try:
                with os.scandir(base) as entries:
                    for entry in entries:
                        if not entry.is_dir():
                            continue
                        version, manifest = self._read_version_full(Path(entry.path))
                        if manifest is not None:  # 无有效清单的卸载残留不算已安装插件
                            yield entry.name, status, version, manifest
            except OSError:
                continue

    def get_installed_map(self, use_cache: bool = True) -> dict:
        """批量扫描已安装插件，返回 {插件名: 版本号或 None}

        扫描范围：用户启用（.drifox/plugins）+ 用户禁用（.drifox/plugins-disabled）
        + 系统插件（项目根 plugins/）。系统插件仅当与用户插件不重名时计入，
        避免覆盖用户同名插件的版本号。

        Args:
            use_cache: 是否使用短 TTL 缓存（安装/更新/卸载后应传 False 或调用失效）

        Returns:
            {name: version_or_None}，version 读取失败为 None
        """
        now = time.time()
        with self._cache_lock:
            if use_cache and self._inst_map_cache is not None and now - self._inst_map_ts < self._INST_MAP_TTL:
                return self._inst_map_cache

        result: dict = {}
        manifest_cache: dict = {}
        user_status = {}
        for name, status, version, manifest in self._user_manifests():
            result[name] = version
            manifest_cache[name] = manifest
            user_status[name] = status
        # 系统插件（项目根 plugins/）：与用户插件重名时跳过。
        # getattr 兜底：兼容测试用 __new__ 手赋属性的构造（无 _system_dir 时跳过）。
        system_dir = getattr(self, "_system_dir", None)
        if system_dir is not None and system_dir.is_dir():
            try:
                for entry in os.scandir(system_dir):
                    if not entry.is_dir() or entry.name in result:
                        continue
                    version, manifest = self._read_version_full(Path(entry.path))
                    if manifest is None:
                        continue
                    result[entry.name] = version
                    manifest_cache[entry.name] = manifest
            except OSError:
                pass

        with self._cache_lock:
            self._manifest_cache = manifest_cache
            self._inst_map_cache = result
            self._inst_map_ts = now
            self._user_status_cache = user_status
            self._status_map_cache = None
        return result

    def get_status_map(self, use_cache: bool = True) -> dict:
        """批量扫描插件状态，返回 {插件名: "enabled"|"disabled"|"system"|"builtin_enabled"|"builtin_disabled"}

        与 get_installed_map 的扫描范围一致：
        - .drifox/plugins → enabled
        - .drifox/plugins-disabled → disabled
        - 项目根 plugins/（不重名）→ 按 manifest type 区分：
          type=system → system（真系统插件）；type!=system → builtin_enabled/
          builtin_disabled（内置非 system 插件，按 Settings.disabled_plugins 判定）
        """
        now = time.time()
        with self._cache_lock:
            if use_cache and self._status_map_cache is not None and now - self._status_map_ts < self._INST_MAP_TTL:
                return self._status_map_cache
            # 版本扫描已区分启用、禁用目录。只查状态或显式绕过缓存时才单独扫描。
            cached = getattr(self, "_user_status_cache", None)
            if use_cache and cached is not None and now - self._inst_map_ts < self._INST_MAP_TTL:
                result = cached.copy()
                scanned_at = self._inst_map_ts
            else:
                result = None
                scanned_at = now

        if result is None:
            result = {name: status for name, status, _, _ in self._user_manifests()}
        # getattr 兜底：兼容测试用 __new__ 手赋属性的构造（无 _system_dir 时跳过）。
        system_dir = getattr(self, "_system_dir", None)
        if system_dir is not None and system_dir.is_dir():
            disabled_set = self._load_disabled_names()
            core_names = self._non_disableable_names()
            try:
                for entry in os.scandir(system_dir):
                    if not entry.is_dir() or entry.name in result:
                        continue
                    # 名单制分类：黑名单（system/plugin-marketplace）→ 核心插件（仅更新，
                    # 不可禁用）；其余（含 manifest type=system 的内置插件）→ 可禁用/启用
                    if entry.name in core_names:
                        result[entry.name] = "system"
                    else:
                        result[entry.name] = "builtin_disabled" if entry.name in disabled_set else "builtin_enabled"
            except OSError:
                pass

        with self._cache_lock:
            # 状态计算期间若有新一轮扫描完成，不能再写回上一轮的数据。
            if cached is getattr(self, "_user_status_cache", None):
                self._status_map_cache = result
                self._status_map_ts = scanned_at
        return result

    @staticmethod
    def _non_disableable_names() -> set:
        """不可禁用的插件由宿主决定，市场只读取名单。"""
        return set(extensions_plugin_management.core_plugin_names())

    @classmethod
    def _read_version_full(cls, plugin_dir: Path) -> Tuple[Optional[str], Optional[dict]]:
        """读取版本号 + manifest（一次 IO，供版本与图标/详情复用）"""
        manifest = cls._read_manifest_at(plugin_dir)
        return (manifest.get("version"), manifest) if isinstance(manifest, dict) else (None, None)

    @staticmethod
    def _read_manifest_at(plugin_dir: Path) -> Optional[dict]:
        """读取插件目录 manifest（.drifox-plugin 优先，其次 .claude-plugin），失败返回 None"""
        for sub in (".drifox-plugin", ".claude-plugin"):
            mp = plugin_dir / sub / "plugin.json"
            if mp.exists():
                try:
                    return json.loads(mp.read_text(encoding="utf-8"))
                except Exception:
                    return None
        return None

    @staticmethod
    def _load_disabled_names() -> set:
        """读配置项 disabled_plugins（内置插件禁用判定）"""
        try:
            from drifox_zero.sdk import caps_for

            read = caps_for("config.read")
            if read is None:
                return set()
            return set(read("disabled_plugins") or [])
        except Exception:
            return set()

    def _set_managed_enabled(self, name: str, enabled: bool) -> bool:
        """通过 PluginManager 启用/禁用内置插件（写 Settings + 联动 UI/工具注册）

        仅内置非 system 插件（项目根 plugins/ 且 manifest type != system）使用：
        不移动文件（目录随主程序分发），改由 PluginManager.disable_plugin /
        enable_plugin 写 enabled_plugins/disabled_plugins 配置并联动卸载/加载
        UI 组件、重扫工具注册。_iter_enabled_plugins 按 enabled 集过滤，
        禁用后该插件资源自动不加载。

        在后台 worker 线程调用：disable_plugin 内部 _unload_plugin_ui 对
        UIPluginRegistry 幂等（UI 已由 cards 主线程先行卸载/未加载时直接返回），
        不触碰 Qt 控件。
        """
        try:


            pm = extensions_manager()
            if pm.get_plugin(name) is None:
                logger.warning(f"[Installer] PluginManager 中不存在插件，无法{'启用' if enabled else '禁用'}: {name}")
                return False
            if enabled:
                # [双通道拆除] load_components=False：worker 只写配置；组件加载与
                # plugin_changed 由主线程补载链（cards._on_manage_done → 全组件
                # 口径）完成。原 worker 完整加载 + 主线程补载 = UI 组件被完整
                # exec 两轮。
                pm.enable_plugin(name, load_components=False)
            else:
                pm.disable_plugin(name, load_components=False)
            self.invalidate_installed_cache()
            logger.info(f"[Installer] {'Enabled' if enabled else 'Disabled'} builtin plugin {name} (settings)")
            return True
        except Exception as e:
            logger.error(f"[Installer] set managed {'enable' if enabled else 'disable'} {name} failed: {e}")
            return False

    def get_manifest_map(self) -> dict:
        """已安装插件的 manifest（{name: manifest}，最近一次扫描结果）。

        供插件市场工具做兼容性判定（平台 / 宿主版本）与详情展示，避免
        逐插件重读磁盘。调用前先调 get_installed_map 触发扫描（否则可能
        为空字典）。
        """
        with self._cache_lock:
            return dict(self._manifest_cache)

    def invalidate_installed_cache(self):
        """使缓存失效（清空后立即在调用线程重填，语义=清后立即重填）

        调用方均为后台安装/更新/卸载 worker 线程（install/update/remove/
        disable/enable 成功路径）。清空后立刻在本线程触发一次全量扫描填充
        TTL 缓存：主线程完成回调（_on_install_done → _refresh_row_states）
        在 TTL 窗口内命中缓存，跳过全量磁盘扫描（消灭安装/卸载后
        主线程 os.scandir + 逐插件读 manifest 的卡顿根因）。

        若未来有主线程调用本方法，重填扫描会在主线程同步执行——
        调用方需保证本方法只从后台线程进入。
        """
        with self._cache_lock:
            self._inst_map_cache = None
            self._inst_map_ts = 0.0
            self._user_status_cache = None
            self._status_map_cache = None
            self._status_map_ts = 0.0
            self._manifest_cache = {}
        # 清空后立即重填（仍在后台线程）：get_installed_map 填充 inst+manifest
        # 缓存，get_status_map 填充 status 缓存。任一失败不阻塞（主线程回调
        # 有 TTL miss 兜底自行扫描）。
        try:
            self.get_installed_map(use_cache=False)
            self.get_status_map()
        except Exception as e:
            logger.warning(f"[Installer] 缓存预填充失败（主线程回调将兜底扫描）: {e}")

    # ── 安装 ─────────────────────────────────────────────

    def resolve_plugin_deps(
        self,
        plugin_meta: dict,
        *,
        find_meta=None,
        max_depth: int = 8,
        use_cache: bool = False,
    ) -> Tuple[List[dict], List[str]]:
        """解析前置插件，返回按拓扑序（前置先）排列的待安装清单。

        Args:
            plugin_meta: 目标插件的市场元数据
            find_meta: ``(name) -> meta|None`` 的市场查询函数；缺省用本地市场缓存
            max_depth: 递归深度上限（防恶意深链）

        Returns:
            (plan, missing)：plan 为待安装插件元数据列表（不含已装且满足约束的），
            missing 为市场里找不到的前置插件名（非空表示无法完成安装）。
        """
        if find_meta is None:
            # 一次安装内复用同一个查询函数：MarketplaceData.get_plugin 每次都
            # 遍历整张清单，前置多时重复遍历纯属浪费
            _memo: Dict[str, Optional[dict]] = {}

            def find_meta(n: str) -> Optional[dict]:
                if n not in _memo:
                    _memo[n] = self._default_find_meta(n)
                return _memo[n]

        root_name = str(plugin_meta.get("name") or "")
        if not root_name:
            return [], []

        installed = self.get_installed_map(use_cache=use_cache)
        # 收集：name -> meta（含目标自身）
        metas: Dict[str, dict] = {root_name: plugin_meta}
        edges: Dict[str, List[str]] = {}
        missing: List[str] = []
        # 已装且版本满足的前置不再安装，但仍参与拓扑（作为已知节点）
        satisfied: Dict[str, str] = {}

        def _walk(meta: dict, depth: int) -> None:
            name = str(meta.get("name") or "")
            if not name or depth > max_depth:
                if depth > max_depth:
                    logger.warning(f"[Installer] 前置依赖递归超过 {max_depth} 层，已截断: {name}")
                return
            declared = normalize_declared(meta, name)
            edges.setdefault(name, [])
            for dep_name, dep in declared.items():
                if dep_name in edges.get(name, []):
                    continue
                edges[name].append(dep_name)
                local_ver = installed.get(dep_name)
                if local_ver is not None and satisfies(local_ver, dep.constraint):
                    satisfied[dep_name] = local_ver
                    continue
                if dep_name in metas:
                    continue  # 已在计划内（防环，环由 topo_order 兜底）
                dep_meta = find_meta(dep_name)
                if dep_meta is None:
                    if not dep.optional:
                        missing.append(dep_name)
                    continue
                metas[dep_name] = dep_meta
                _walk(dep_meta, depth + 1)

        _walk(plugin_meta, 0)

        # 拓扑序：前置在前；目标自身一定在最后
        order = topo_order(list(metas), edges)
        plan = [metas[n] for n in order if n != root_name and n not in satisfied]
        return plan, missing

    def _default_find_meta(self, name: str) -> Optional[dict]:
        """从本地市场缓存里找插件元数据（不触发网络拉取）。"""
        try:
            from .data import get_marketplace

            return get_marketplace().get_plugin(name)
        except Exception as e:
            logger.debug(f"[Installer] 市场查询 {name} 失败（按缺失处理）: {e}")
            return None

    def find_dependents(self, name: str) -> List[str]:
        """反查哪些**启用中**的插件声明依赖 ``name``。

        扫描范围：用户启用（plugins/）+ 用户禁用（plugins-disabled/）+ 系统插件。
        禁用中的插件声明了依赖也不算——禁用无副作用，不该阻止对方被禁用/卸载。

        Returns:
            依赖方插件名列表（升序）；空列表表示无启用中的依赖方。
        """
        disabled = self._load_disabled_names()
        out: List[str] = []
        seen: set = set()
        for base in (self._plugins_dir, self._disabled_dir):
            if not base.is_dir():
                continue
            try:
                entries = list(os.scandir(base))
            except OSError:
                continue
            for entry in entries:
                if not entry.is_dir() or entry.name in seen or entry.name == name:
                    continue
                seen.add(entry.name)
                manifest = self._read_manifest_at(Path(entry.path))
                if not manifest:
                    continue
                # 禁用目录里的插件天然是禁用态
                if base == self._disabled_dir or entry.name in disabled:
                    continue
                if self._declares_dep(manifest, entry.name, name):
                    out.append(entry.name)
        system_dir = getattr(self, "_system_dir", None)
        if system_dir is not None and system_dir.is_dir():
            try:
                entries = list(os.scandir(system_dir))
            except OSError:
                entries = []
            for entry in entries:
                if not entry.is_dir() or entry.name in seen or entry.name == name:
                    continue
                seen.add(entry.name)
                if entry.name in disabled:
                    continue
                manifest = self._read_manifest_at(Path(entry.path))
                if manifest and self._declares_dep(manifest, entry.name, name):
                    out.append(entry.name)
        return sorted(out)

    @staticmethod
    def _declares_dep(manifest: dict, self_name: str, target: str) -> bool:
        """manifest 是否声明依赖 target（解析失败按未声明处理）。"""
        try:
            return target in normalize_declared(manifest, self_name)
        except Exception:
            return False

    def check_dependents(self, name: str, *, force: bool = False) -> Optional[str]:
        """禁用/卸载前的依赖方检查。

        Returns:
            None = 放行；字符串 = 拒绝原因（调用方直接展示）。
            force=True 时放行并记 warning。
        """
        dependents = self.find_dependents(name)
        if not dependents:
            return None
        joined = "、".join(dependents)
        if force:
            logger.warning(f"[Installer] 强制禁用/卸载 {name}（被 {joined} 依赖，用户已确认）")
            return None
        return f"{name} 被 {joined} 依赖，禁用后这些插件会因前置缺失而停止加载。确认要禁用请加 force"

    def install_with_dependencies(
        self, plugin_meta: dict, *, find_meta=None, verify_manifest=None, dependency_checks=None
    ) -> bool:
        """安装插件并先装其前置插件（按拓扑序，前置先落位）。

        失败语义：任一前置装不上即中止，``last_error`` 写明缺谁；已装成功的前置
        保留不回滚（回滚会删掉用户可能本来就在用的插件）。

        与 :meth:`install` 的关系：本方法只做「编排」，单插件安装仍走 install()，
        因此工具调用点与既有测试不受影响。
        """
        name = str(plugin_meta.get("name") or "")
        if not name:
            return False
        if not _frontend_allowed(self, plugin_meta):
            return False
        plan, missing = self.resolve_plugin_deps(plugin_meta, find_meta=find_meta)
        if missing:
            self.last_error = (
                f"{name} 缺少前置插件：{', '.join(missing)}（当前市场源里找不到，请先添加包含它们的市场源）"
            )
            logger.warning(f"[Installer] {self.last_error}")
            return False

        # 清单或本地版本在排队期间变化时，不给新进入计划的插件借用主插件授权。
        if dependency_checks is not None and any(meta["name"] not in dependency_checks for meta in plan):
            self.last_error = "前置插件列表变化，请重新审查"
            return False
        if any(not _frontend_allowed(self, dep_meta) for dep_meta in plan):
            return False
        total = len(plan) + 1
        for idx, dep_meta in enumerate(plan, start=1):
            dep_name = str(dep_meta.get("name") or "")
            cancel.report(None, f"安装前置 {dep_name}（{idx}/{total}）")
            # 已装但版本不满足约束 → 走 update（install 会因目录存在而直接跳过）
            local_ver = self.get_installed_version(dep_name)
            action = "更新" if local_ver is not None else "安装"
            logger.info(
                f"[Installer] {action} {name} 的前置插件 {dep_name}（{idx}/{total}，本地 v{local_ver or '无'}）"
            )
            check = (dependency_checks or {}).get(dep_name)
            if check is None and local_ver is None and verify_manifest is None:
                # 工具安装走原有危险操作审批，实际下载不能比索引声称的权限更宽。
                from .review import index_verifier

                check = index_verifier(dep_meta)
            with _verify_download.set(check):
                ok = self.update(dep_meta) if local_ver is not None else self.install(dep_meta)
            if not ok:
                self.last_error = f"{name} 的前置插件 {dep_name} {action}失败：{self.last_error or '未知错误'}"
                logger.warning(f"[Installer] {self.last_error}")
                return False
            # 前置装完仍处于禁用态时，依赖门禁会继续拦截目标插件，此处提前说清
            if self.get_status_map().get(dep_name, "").endswith("disabled"):
                self.last_error = f"{name} 的前置插件 {dep_name} 处于禁用状态，请先在插件市场启用它"
                logger.warning(f"[Installer] {self.last_error}")
                return False

        if plan:
            cancel.report(None, f"安装 {name}")
        if verify_manifest is None:
            from .review import index_verifier

            verify_manifest = index_verifier(plugin_meta)
        with _verify_download.set(verify_manifest):
            return self.install(plugin_meta)

    def install(self, plugin_meta: dict) -> bool:
        """安装插件（自动识别 source 类型）

        Args:
            plugin_meta: marketplace.json 中的插件元数据

        Returns:
            True 安装成功
        """
        name = plugin_meta.get("name", "")
        if not isinstance(name, str) or not PLUGIN_NAME_RE.fullmatch(name):
            self.last_error = "无效的插件名"
            return False
        if not _frontend_allowed(self, plugin_meta):
            return False

        target = self._plugins_dir / name
        if target.exists():
            if self._read_manifest_at(target) is not None:
                logger.info(f"[Installer] Plugin {name} already exists, skipping install")
                return True
            # 残留目录（卸载不净/无关文件夹，无 plugin.json）→ 不视为已安装，
            # 先清理再安装，否则点「安装」会一直跳过、永远装不上。
            logger.info(f"[Installer] 插件 {name} 存在残留目录（无 manifest），先清理再安装")
            # 等待 adapter 完全停止 + 摘除 registry def，释放 SDK/.pyd 句柄
            self._stop_gateway_platforms(name, wait=True)
            self._purge_plugin_module_cache(name)
            # 被进程加载的 .pyd/.dll 无法在运行中删除：_rmtree_relocate 会把它们
            # 同卷 rename 到隔离目录（让空插件目录），再二次 rmtree 清空；
            # 仍失败则 gc + 短暂等待后重试（给 stop 协程/GC 释放句柄的窗口）。
            import gc

            cleaned = False
            for _attempt in range(3):
                if _rmtree_relocate(self, target):
                    cleaned = True
                    break
                gc.collect()
                time.sleep(0.5)
            if not cleaned:
                logger.warning(f"[Installer] 残留目录清理失败（文件被占用），安装中止: {target}")
                return False

        success = self._install_with_fallback(name, plugin_meta, target)
        if success:
            cancel.report(None, "安装依赖")
            self._install_deps_quietly(name, target)
            self.last_error = ""
            self.invalidate_installed_cache()
        else:
            if not self.last_error:
                self.last_error = f"Install {name} failed"
        return success

    def update(self, plugin_meta: dict) -> bool:
        """更新插件 — 先下载新版，下载成功后再替换旧版（失败保留旧版）

        流程（点击更新即触发）：
        1. 下载新版到 cache 目录（不触碰旧版；网络失败时旧版完好可用）
        2. 下载成功 → 旧版备份移入 cache → 新版移入目标目录 → 删除备份
        替换环节失败 → 回滚旧版，插件保持可用状态（不出现
        「旧版已删、新版未装」的未安装窗口）。

        禁用中的插件（目录在 plugins-disabled/）原地更新：目标目录指向
        禁用目录，更新后插件仍保持禁用（修复此前更新把新版装到 plugins/
        导致双副本 + 禁用状态被破坏的问题）。

        Args:
            plugin_meta: marketplace.json 中的插件元数据

        Returns:
            True 更新成功
        """
        name = plugin_meta.get("name", "")
        if not isinstance(name, str) or not PLUGIN_NAME_RE.fullmatch(name):
            self.last_error = "无效的插件名"
            return False
        if not _frontend_allowed(self, plugin_meta):
            return False

        target = self._plugins_dir / name
        # 禁用中的插件（目录在 plugins-disabled/）原地更新：目标指向禁用目录，
        # 保持禁用状态（修复此前新版装到 plugins/ 导致双副本 + 禁用失效）。
        # getattr 兜底：兼容测试用 __new__ 手赋属性的构造（无 _disabled_dir 时跳过）
        disabled_dir = getattr(self, "_disabled_dir", None)
        if not target.exists() and disabled_dir is not None and (disabled_dir / name).exists():
            target = disabled_dir / name
        elif not target.exists():
            # 内置插件更新：一律装用户根（.drifox/plugins/<name>），经 user>system
            # 加载优先级覆盖内置版本；不原地改写主仓 plugins/。卸载影子副本即回退内置版。
            pass
        remote_ver = plugin_meta.get("version", "0.0.0")

        # 目标目录已存在 → 走 _download_and_move 的备份替换分支；
        # 不存在（更新前被手动删除）→ 等同安装。
        success = self._install_with_fallback(name, plugin_meta, target)
        if success:
            cancel.report(None, "安装依赖")
            self._install_deps_quietly(name, target)
            logger.info(f"[Installer] Updated plugin {name} -> v{remote_ver}")
            self.last_error = ""
            self.invalidate_installed_cache()
        else:
            if not self.last_error:
                self.last_error = f"Update {name} failed"
        return success

    def _install_deps_quietly(self, name: str, target: Path) -> None:
        """安装/更新成功后自动装 dependencies.pip 声明的依赖（失败不阻断）

        设计决策 C：自动 + 手动兑底 —— 失败/无网时仅记录，不回滚插件本体，
        缺失依赖由设置卡/市场详情的「安装依赖」按钮手动重试（调 DepsInstaller）。
        结果缓存在 self.last_deps_result 供 UI 读取展示。
        """
        try:
            manifest = self._read_manifest_at(target)
            if not manifest:
                return
            from drifox_zero.deps_loader import resolve_pip_deps

            if not resolve_pip_deps(manifest):
                return  # 无 pip 依赖声明，零开销
            logger.info(f"[Installer] 自动安装插件依赖: {name}")
            result = DepsInstaller().install(target, manifest)
            self.last_deps_result = {
                "plugin": name,
                "success": result.success,
                "missing": result.missing,
                "log": result.log,
            }
            if not result.success:
                logger.warning(f"[Installer] {name} 依赖安装不完整（不阻断安装）: {result.missing}")
        except Exception as e:
            logger.warning(f"[Installer] {name} 依赖自动安装异常（不阻断安装）: {e}")

    # ── Source 类型分发 ──────────────────────────────────

    def _preferred_sources(self, plugin_meta: dict) -> list:
        """按优先级返回 source 候选：tarball（当前平台）→ 原始 source

        tarball 是主通道（包内含 deps，下载单包不再访问整仓），失败时回落
        git 通道保证旧市场源/未发布产物仍可安装。
        """
        sources: list = []
        tb = plugin_meta.get("tarball")
        if isinstance(tb, dict):
            try:
                from drifox_zero.deps_loader import current_platform_key

                plat = current_platform_key()
            except Exception:
                plat = ""
            entry = (tb.get(plat) if plat else None) or tb.get("default")
            if isinstance(entry, dict) and entry.get("url"):
                sources.append(
                    {
                        "type": "tarball",
                        "url": entry["url"],
                        "sha256": entry.get("sha256", ""),
                        "mirrors": entry.get("mirrors") or [],
                    }
                )
        base = plugin_meta.get("source")
        if base:
            sources.append(base)
        return sources

    def _install_with_fallback(self, name: str, plugin_meta: dict, target: Path) -> bool:
        """按候选顺序安装：tarball 优先，失败回落 git-subdir（双轨兼容）"""
        sources = self._preferred_sources(plugin_meta)
        if not sources:
            self.last_error = f"{name}: 无可用 source"
            return False
        mp_source = plugin_meta.get("_marketplace_source")
        last_err = ""
        for idx, src in enumerate(sources):
            with _stop_fallback.set(False):
                if self._install_by_source(name, src, target, mp_source):
                    return True
                last_err = self.last_error or ""
                if _stop_fallback.get():
                    return False
            if idx < len(sources) - 1:
                logger.warning(f"[Installer] {name} source#{idx} 失败，回落下一通道: {last_err}")
        self.last_error = last_err or f"Install {name} failed"
        return False

    def _install_by_source(self, name: str, source, target: Path, marketplace_source: dict = None) -> bool:
        """根据 source 类型分发安装逻辑"""
        # 字符串 source → 相对路径
        if isinstance(source, str):
            if source.startswith("./"):
                return self._install_relative(name, source, target, marketplace_source)
            else:
                logger.error(f"[Installer] 不支持的 source 格式: {source}")
            return False

        if not isinstance(source, dict):
            logger.error(f"[Installer] 不支持的 source 类型: {type(source)}")
            return False

        # C1：下载执行前二次校验同一白名单（防 sources 文件被手改绕过 UI）
        from .marketplace_manager import validate_marketplace_source

        ok, reason = validate_marketplace_source(source)
        if not ok:
            logger.warning(f"[MarketplaceGuard] install 前二次校验拒绝: {name} {reason}")
            return False

        # 识别 source 类型：优先 Claude Code 的 "source" 字段，其次 DriFox 的 "type" 字段
        src_type = source.get("source") or source.get("type", "")

        if src_type == "github":
            return self._install_github(name, source, target)
        elif src_type == "url":
            return self._install_git_url(name, source, target)
        elif src_type == "git-subdir":
            return self._install_git_subdir(name, source, target)
        elif src_type == "tarball":
            return self._install_tarball(name, source, target)
        else:
            logger.error(f"[Installer] 不支持的 source 类型: {src_type}")
            return False

    def _install_github(self, name: str, source: dict, target: Path) -> bool:
        """从 GitHub 仓库安装插件（Claude Code 格式）"""
        repo = source.get("repo", "")
        if not repo:
            return False
        ref = source.get("ref", "main")
        url = _resolve_github_url(repo)
        # 整个仓库就是插件
        return self._download_and_move(name, url, ".", ref, target)

    def _install_git_url(self, name: str, source: dict, target: Path) -> bool:
        """从 Git URL 安装插件（Claude Code 格式）"""
        url = source.get("url", "")
        if not url:
            return False
        ref = source.get("ref", "main")
        # url 类型通常整个仓库就是插件
        return self._download_and_move(name, url, ".", ref, target)

    def _install_git_subdir(self, name: str, source: dict, target: Path) -> bool:
        """从 git-subdir 类型安装插件（兼容 DriFox 旧格式）"""
        raw_url = source.get("url", "")
        url = _resolve_git_subdir_url(raw_url)
        subpath = source.get("path", "")
        ref = source.get("ref", "main")
        if not url or not subpath:
            return False
        return self._download_and_move(name, url, subpath, ref, target)

    def _install_tarball(self, name: str, source: dict, target: Path) -> bool:
        """从单插件 tarball 安装（新分发通道：包内含源码 + 当前平台 deps）

        包结构 = 插件目录内容（.drifox-plugin/plugin.json 在包根），与 git 通道
        解压后的结构一致，因此复用 _download_and_move 的备份替换/回滚/manifest
        校验/重载链路。sha256 存在时必须匹配，否则拒装（防篡改/传输损坏）。
        """
        url = str(source.get("url") or "").strip()
        if not url:
            return False
        sha256 = str(source.get("sha256") or "").strip()
        mirrors = source.get("mirrors")
        mirrors = [str(m) for m in mirrors if m] if isinstance(mirrors, list) else []
        return self._download_and_move(name, url, ".", "", target, expected_sha256=sha256, mirrors=mirrors)

    def _install_relative(self, name: str, relative_path: str, target: Path, marketplace_source: dict = None) -> bool:
        """从相对路径安装插件（从市场仓库中提取子目录）

        将相对路径转换为 git-subdir 安装：
        - 相对路径如 "./plugin-builder" 或 "./plugins/xxx"
        - 从 marketplace_source 推断仓库 URL
        - 使用 sparse clone 只下载该子目录
        """
        if not marketplace_source:
            logger.warning(f"[Installer] 无法安装相对路径插件 {name}：缺少市场源信息")
            return False

        # C1：相对路径安装依赖市场源，同样过白名单
        from .marketplace_manager import validate_marketplace_source

        ok, reason = validate_marketplace_source(marketplace_source)
        if not ok:
            logger.warning(f"[MarketplaceGuard] 相对路径安装前校验拒绝: {name} {reason}")
            return False

        # 去掉 "./" 前缀得到子目录路径
        subpath = relative_path.lstrip("./")
        if not subpath:
            logger.error(f"[Installer] 无效的相对路径: {relative_path}")
            return False

        src_type = marketplace_source.get("source", "")
        ref = marketplace_source.get("ref", "main")

        if src_type == "github":
            repo = marketplace_source.get("repo", "")
            url = _resolve_github_url(repo)
        elif src_type == "url":
            url = marketplace_source.get("url", "")
            # 如果是 raw URL (marketplace.json 直链)，无法 clone
            if "/raw.githubusercontent.com/" in url or url.endswith(".json"):
                logger.warning(f"[Installer] 无法从 URL 类型市场安装相对路径插件: {url}")
                return False
        else:
            logger.warning(f"[Installer] 不支持的市场源类型用于相对路径: {src_type}")
            return False

        if not url:
            return False

        logger.info(f"[Installer] 相对路径安装: {name} ← {url} / {subpath}")
        return self._download_and_move(name, url, subpath, ref, target)

    # ── 核心下载逻辑 ─────────────────────────────────────

    def _fetch_into_cache(
        self,
        name: str,
        url: str,
        subpath: str,
        ref: str,
        cache_tmp: Path,
        expected_sha256: str = "",
        mirrors: Optional[list] = None,
    ) -> Path:
        """把仓库/单插件包内容取到 cache_tmp，返回插件源目录路径

        三通道，**顺序不可颠倒**（2026-09 实测定序）：

        0. 单插件 tarball —— expected_sha256 非空或 URL 以 .tar.gz/.tgz 结尾时
           走此通道：下载单包（含当前平台 deps）+ sha256 校验 + 流式解压，
           不再访问整仓。
        1. git 稀疏克隆 —— 首选。只取目标子目录，实测同仓插件 7.4s 完成
           （drifox-plugins 仓库 116 个插件同源，稀疏克隆只拉 0.07MB）。
        2. GitHub 归档 tarball —— 仅在 git 可执行文件缺失时兜底。纯标准库
           无需 git，但必须下整仓（实测 59.9MB / 45s），代价明显更高。

        Returns:
            插件源目录（subpath="." 时为仓库根/包根，否则为子目录）
        """
        clean_url = url.split("?", 1)[0].lower()
        cancel.check()
        if expected_sha256 or clean_url.endswith((".tar.gz", ".tgz")):
            return self._fetch_tarball(name, url, cache_tmp, expected_sha256, mirrors)
        proxy = get_proxy_config()
        git_url, git_extra = proxy.git_clone_args(url)
        candidates = self._build_clone_candidates(url, git_url, git_extra, proxy)
        last_err: Optional[Exception] = None
        for i, (cu, ce) in enumerate(candidates):
            if i > 0:
                logger.info(f"[Installer] retry #{i}: {cu}")
            if cache_tmp.exists() and not _rmtree_readonly(cache_tmp):
                # Windows 下 git 残留句柄会让删除静默失败，沿用同名目录
                # 重试必报「already exists」→ 换新目录名（真实案例：
                # 2026-09 使用者 attempt #0 checkout 失败后 retry 全灭）
                logger.warning(f"[Installer] 残留下载目录删除失败，改用新目录: {cache_tmp}")
                cache_tmp = self._cache_dir / f"{name}_{int(time.time())}_r{i}"
            shutil.rmtree(cache_tmp, ignore_errors=True)
            cache_tmp.mkdir(parents=True, exist_ok=True)
            cancel.report(None, "克隆仓库")
            try:
                self._sparse_clone(cu, subpath, ref, cache_tmp, extra_args=ce)
                return cache_tmp if subpath in (".", "") else cache_tmp / subpath
            except GitNotFoundError:
                # git 可执行文件缺失：换任何 URL 都不会成功，直接转归档通道
                logger.info(f"[Installer] 未检测到 git，改用归档通道: {name}")
                return self._fetch_via_archive(name, url, subpath, ref, cache_tmp)
            except cancel.InstallCancelled:
                # 取消必须透传：不能当候选失败继续试下一个 URL
                raise
            except Exception as e:
                last_err = e
                logger.warning(f"[Installer] attempt #{i} failed ({cu}): {self._format_git_err(e)}")
        if last_err is not None:
            # 所有候选都失败：抛最后一个错误（带 stderr），让外层 logger.error 记录
            raise last_err
        return cache_tmp if subpath in (".", "") else cache_tmp / subpath

    def _fetch_tarball(
        self,
        name: str,
        url: str,
        cache_tmp: Path,
        expected_sha256: str = "",
        mirrors: Optional[list] = None,
    ) -> Path:
        """下载单插件 tarball → sha256 校验 → 流式解压，返回插件源目录

        Args:
            url: 主下载 URL（GitHub Release asset）
            expected_sha256: 期望哈希；为空则不校验（兼容无哈希的旧清单）
            mirrors: 备用 URL（主 URL 与加速站候选全失败后依次尝试）

        Raises:
            ArchiveFetchError: 下载/校验/解压失败（调用方回落 git 通道或报错）
        """
        proxy = get_proxy_config()
        direct_urls = [url] + [str(m) for m in (mirrors or []) if m]
        archive_path = cache_tmp / "_plugin.tar.gz"
        sha = download_tarball(direct_urls, archive_path, proxy=proxy)
        if expected_sha256 and sha.lower() != expected_sha256.lower():
            _stop_fallback.set(True)
            raise ArchiveFetchError(
                f"tarball sha256 不匹配: 期望 {expected_sha256[:12]}… 实际 {sha[:12]}…（可能被篡改或传输损坏）"
            )
        extracted = cache_tmp / "_extracted"
        shutil.rmtree(extracted, ignore_errors=True)
        cancel.report(None, "解压中")
        extract_tarball_file(archive_path, "", extracted)
        logger.info(f"[Installer] tarball 下载完成: {name} ← {url} ({sha[:12]}…)")
        return extracted

    def _fetch_via_archive(self, name: str, url: str, subpath: str, ref: str, cache_tmp: Path) -> Path:
        """git 缺失时的兜底：从 GitHub 归档 tarball 取插件（纯标准库，无需 git）

        非 github host 或未启用归档缓存时抛出 GitNotFoundError 原样上抛 ——
        让 last_error 精确指向「环境缺 git」，由 UI 引导安装。

        Raises:
            GitNotFoundError: 无法通过归档通道获取（调用方据此提示装 git）
        """
        coords = parse_github_repo(url)
        archive_root = getattr(self, "_archive_cache_dir", None)
        if coords is None or archive_root is None:
            raise GitNotFoundError(
                "未检测到 git 可执行文件（git 未安装或不在 PATH），"
                "且该插件源无法通过归档通道获取，请先安装 git 后再安装插件"
            )
        archive_dir = cache_tmp / "_archive"
        shutil.rmtree(archive_dir, ignore_errors=True)
        try:
            src = fetch_github_repo(
                coords[0],
                coords[1],
                ref,
                subpath=subpath,
                cache_root=archive_root,
                dest_dir=archive_dir,
                proxy=get_proxy_config(),
            )
        except Exception as e:
            # 归档也失败（加速站不支持归档端点 / 仓库过大超时等）：
            # 回退到 git 缺失提示，让用户走安装 git 的引导
            shutil.rmtree(archive_dir, ignore_errors=True)
            logger.warning(f"[Installer] 归档通道亦不可用: {name}: {e}")
            raise GitNotFoundError(
                "未检测到 git 可执行文件（git 未安装或不在 PATH），"
                f"归档备用通道也未能获取插件（{e}），请先安装 git 后再安装插件"
            ) from e
        logger.info(f"[Installer] 归档通道下载成功（无需 git）: {name} ← {coords[0]}/{coords[1]}@{ref}")
        return src

    @staticmethod
    def _preserve_mcp_modes(target: Path, staged: Path) -> None:
        """只在已验收的新版临时目录中合入连接方式，重载前生效，回滚时旧版保持原样。"""
        previous, candidate = target / ".mcp.json", staged / ".mcp.json"
        if target.is_symlink() or staged.is_symlink():
            return
        if any(f.is_symlink() or not f.is_file() for f in (previous, candidate)):
            return
        try:
            installed = json.loads(previous.read_bytes())
            incoming = json.loads(candidate.read_bytes())
            changed = extensions_plugin_management.merge_mcp_modes(installed, incoming)
        except (ValueError, RecursionError):
            logger.warning(f"[Installer] {target.name} 的 MCP 配置格式异常，保留新版配置")
            return
        if changed:
            with tempfile.NamedTemporaryFile(dir=staged, delete=False) as tmp:
                tmp.write(json.dumps(incoming, indent=2, ensure_ascii=False).encode("utf-8"))
            os.replace(tmp.name, candidate)

    def _download_and_move(
        self,
        name: str,
        url: str,
        subpath: str,
        ref: str,
        target: Path,
        expected_sha256: str = "",
        mirrors: Optional[list] = None,
    ) -> bool:
        """从源下载插件并移动到目标目录

        Args:
            name: 插件名
            url: 源 URL（git 仓库或 tarball 包）
            subpath: 仓库内子目录路径（"." 表示整个仓库/包根）
            ref: 分支/标签（tarball 通道为空）
            target: 目标安装目录
            expected_sha256: 非空时校验下载内容哈希（tarball 通道）
            mirrors: tarball 备用 URL（主 URL 失败后依次尝试）
        """
        ui_released = False
        try:
            self._suppress_backend_watcher()
            self._plugins_dir.mkdir(parents=True, exist_ok=True)
            self._cache_dir.mkdir(parents=True, exist_ok=True)
            # 目标已存在 → 备份替换（update 语义）；否则新装（install 语义）
            was_existing = target.exists()

            # === 1. 下载到 cache 目录 ===
            cache_tmp = Path(tempfile.mkdtemp(prefix=f"{name}_", dir=self._cache_dir))
            try:
                sub_src = self._fetch_into_cache(
                    name,
                    url,
                    subpath,
                    ref,
                    cache_tmp,
                    expected_sha256=expected_sha256,
                    mirrors=mirrors,
                )
            except Exception:
                shutil.rmtree(cache_tmp, ignore_errors=True)
                raise

            # 在移走旧目录、安装依赖和触发宿主加载之前核对实际清单。
            _stop_fallback.set(True)
            verify = _verify_download.get()
            from .review import permissions, record_grants, record_path

            actual = self._read_manifest_at(sub_src)
            if verify is not None:
                verify(actual)
            else:
                if isinstance(actual, dict) and (issue := permissions.grant_issue(target, name, actual)):
                    raise PermissionError(f"{name} 的下载清单需要重新审查，{issue}")
                # 所有未单独确认的更新（含工具、批量与定时更新）最多沿用旧版声明。
                baseline = self._read_manifest_at(target)
                if not target.exists() and (system := getattr(self, "_system_dir", None)):
                    baseline = self._read_manifest_at(system / name)
                if baseline is not None:
                    from .review import summarize, verifier

                    verifier(name, summarize(baseline))(actual)
                elif isinstance(actual, dict) and "stdio" in permissions.footprint(actual):
                    raise PermissionError(f"{name} 使用外部运行时，请先在插件市场确认运行时和入口")
            if not isinstance(actual, dict) or actual.get("name", name) != name:
                raise ValueError(f"{name} 的下载清单 plugin.json 缺失或名称不符")
            if not _frontend_allowed(self, actual):
                raise ValueError(self.last_error)

            def commit_grants():
                if self._read_manifest_at(target) != actual:
                    raise ValueError(f"{name} 的下载清单 plugin.json 在提交前发生变化")
                if verify is not None or record_path(target).exists():
                    record_grants(target, actual)

            # 解压阶段也允许取消：seal 之前再 check 一次，否则解压期间点的取消
            # 会被 seal 静默吞掉（用户看到「取消中…」却装成功了）
            cancel.check()

            # 下载完成 → 进入落位/替换阶段（不可中断：中途取消会让插件目录
            # 处于「旧版已移走、新版未落位」的半状态）
            cancel.seal()
            if (before := _before_replace.get()) and target.parent != getattr(self, "_disabled_dir", None):
                before(name)
                ui_released = True
            cancel.report(0.99, "落位中")

            # === 2. 确定源目录 ===
            if not sub_src.exists():
                shutil.rmtree(cache_tmp, ignore_errors=True)
                raise RuntimeError(f"Subpath {subpath} not found in clone")

            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists():
                self._preserve_mcp_modes(target, sub_src)
                # 更新场景：旧版已在 → 先备份到 cache，新版落位成功后再删
                # 旧版；替换失败回滚旧版（下载已完成，失败只可能来自本地
                # IO/句柄，回滚保证插件不落入「旧版已删、新版未装」状态）。
                # 备份在 cache 目录（.drifox/cache），不触发插件目录监听。
                backup = cache_tmp.with_name(f"{name}_old_{cache_tmp.name[len(name) + 1 :]}")
                # 释放旧目录的模块/字节码句柄（Windows 下 move 可能失败）
                self._purge_plugin_module_cache(name)
                self._robust_move(str(target), str(backup))
                try:
                    self._robust_move(str(sub_src), str(target))
                    # manifest 校验（新版落位后、旧版备份删除前）：缺 manifest
                    # 视为无效内容 → 移走无效版并 raise，走下方既有回滚还原旧版
                    try:
                        commit_grants()
                    except Exception:
                        _rmtree_readonly(target)
                        raise
                except Exception:
                    # 替换失败 / 内容无效 → 回滚旧版
                    try:
                        if backup.exists() and not target.exists():
                            shutil.move(str(backup), str(target))
                    except Exception as rb_e:
                        logger.error(f"[Installer] 回滚旧版失败: {name}: {rb_e}")
                    shutil.rmtree(cache_tmp, ignore_errors=True)
                    raise
                if not _rmtree_readonly(backup):
                    logger.warning(f"[Installer] 旧版备份清理失败（残留 cache）: {backup}")
            else:
                self._robust_move(str(sub_src), str(target))
                # manifest 校验（新装）：缺 manifest → 拒装，不残留无效目录
                try:
                    commit_grants()
                except Exception:
                    _rmtree_readonly(target)
                    raise

            # === 3. 清理 cache ===
            shutil.rmtree(cache_tmp, ignore_errors=True)

            logger.info(f"[Installer] Installed plugin {name} -> {target}")
            # 安装/更新成功 → 上报下载量（后台线程，失败不影响安装结果）
            report_plugin_install(name)
            # 恢复 backend watcher 并精准重载目标插件（仅加载该插件，不触发全量）
            self._resume_backend_watcher(
                reload=True, plugin_name=name, action="updated" if was_existing else "installed"
            )
            return True

        except cancel.InstallCancelled:
            # 用户取消：走同一套清理（删缓存与残骸），但不写 last_error / 不记失败
            try:
                self._resume_backend_watcher(reload=False)
            except Exception:
                pass
            try:
                if "cache_tmp" in dir() and cache_tmp.exists():
                    shutil.rmtree(cache_tmp, ignore_errors=True)
            except Exception:
                pass
            raise
        except Exception as e:
            # 验证失败不碰当前 UI。已经释放旧 UI 时，回滚后只恢复这个插件。
            try:
                if ui_released:
                    self._resume_backend_watcher(reload=True, plugin_name=name, action="updated")
                else:
                    self._resume_backend_watcher(reload=False)
            except Exception:
                pass
            try:
                if "cache_tmp" in dir() and cache_tmp.exists():
                    shutil.rmtree(cache_tmp, ignore_errors=True)
            except Exception:
                pass
            self.last_error = self._format_git_err(e)
            logger.error(f"[Installer] Download {name} failed: {self.last_error}")
            return False

    def _sparse_clone(
        self,
        url: str,
        subpath: str,
        ref: str,
        cache_dir: Path,
        extra_args: Optional[list] = None,
        timeout: Optional[float] = None,
    ):
        """克隆仓库指定子目录到 cache_dir

        对 subpath="." 的情况，全量浅克隆（不用 sparse-checkout）。
        extra_args: git 前置参数（如 ['-c', 'http.proxy=...']），
        插在 git 与子命令之间。
        timeout: 单条 git 命令总超时秒数（默认 _GIT_CMD_TIMEOUT）。超时后
            强杀整棵进程树并抛 CalledProcessError，防止 git 对半开连接无限
            等待导致安装任务永久卡在「安装中…」。

        失败时把 git 的 stderr 一起抛（不要直接 ``check=True`` —— 那样
        ``CalledProcessError.stderr`` 是 ``None``，外层日志看不到真实错误）。
        """
        kwargs = {}
        if sys.platform == "win32":
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        else:
            # 独立进程组：取消/超时时 killpg 才能把 git-remote-https 等
            # 子进程一并杀掉，否则它们持有 stderr 管道写端让 readline 永不返回
            kwargs["start_new_session"] = True
        extra = list(extra_args or []) + list(_GIT_STALL_ARGS)
        cmd_timeout = _GIT_CMD_TIMEOUT if timeout is None else float(timeout)

        def _run(cmd):
            try:
                proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, **kwargs)
            except FileNotFoundError:
                # git 可执行文件不存在（未安装或不在 PATH）：转抛专门异常，
                # 让 UI 层能识别并引导用户安装，而非显示误导性的网络/源错误。
                raise GitNotFoundError(
                    "未检测到 git 可执行文件（git 未安装或不在 PATH），请先安装 git 后再安装插件"
                ) from None

            kill_reason = {"value": ""}
            stdout_pipe = proc.stdout
            stderr_pipe = proc.stderr

            def _kill_tree(reason: str):
                kill_reason["value"] = kill_reason["value"] or reason
                _kill_process_tree(proc)

            token = cancel.current()
            abort_key = None
            if token is not None:
                abort_key = token.add_abort(proc, lambda: _kill_tree("cancel"))
            # 总超时看门狗：stderr 无输出时 readline 会永久阻塞，靠独立定时器打断
            watchdog = threading.Timer(cmd_timeout, lambda: _kill_tree("timeout"))
            watchdog.daemon = True
            watchdog.start()

            # stdout 必须并行抽干：只读 stderr 时 stdout 的管道缓冲写满会让
            # git 阻塞在 write 上，形成经典死锁
            out_buf: list = []

            def _drain_stdout():
                if stdout_pipe is None:
                    return
                try:
                    out_buf.append(stdout_pipe.read())
                except Exception:
                    pass

            drainer = threading.Thread(target=_drain_stdout, daemon=True, name="git-stdout-drain")
            drainer.start()

            err_lines: list = []
            try:
                if stderr_pipe is not None:
                    # universal newlines 下 git 的 '\r' 进度刷新也会被切成行
                    for line in iter(stderr_pipe.readline, ""):
                        line = line.strip()
                        if not line:
                            continue
                        # --progress 会刷出成百上千行进度（每 1% 一行），只留尾部
                        # 若干行用于报错文案；进度行本身交给 _report_git_progress
                        err_lines.append(line)
                        if len(err_lines) > 200:
                            del err_lines[:100]
                        _report_git_progress(line)
                proc.wait()
            finally:
                watchdog.cancel()
                if abort_key is not None and token is not None:
                    token.remove_abort(abort_key)
                drainer.join(timeout=5)

            out = (out_buf[0] if out_buf else "") or ""
            err = "\n".join(err_lines[-20:])
            if kill_reason["value"] == "cancel":
                raise cancel.InstallCancelled("已取消")
            if kill_reason["value"] == "timeout":
                tail = err_lines[-3:]
                raise subprocess.CalledProcessError(
                    124,
                    cmd,
                    output=out,
                    stderr=(
                        f"git 命令超过 {cmd_timeout:.0f}s 未完成，已强制终止"
                        f"（网络停滞或仓库过大）" + ("; ".join(tail) if tail else "")
                    ),
                ) from None
            if proc.returncode != 0:
                raise subprocess.CalledProcessError(
                    proc.returncode,
                    cmd,
                    output=out,
                    stderr=err,
                )

        if subpath in (".", ""):
            # 整个仓库：直接浅克隆（--progress 强制输出进度：stderr 是管道时
            # git 默认静默，解析不到百分比）
            _run(
                [
                    "git",
                    *extra,
                    "clone",
                    "--progress",
                    "--depth=1",
                    "--single-branch",
                    "--branch",
                    ref,
                    url,
                    str(cache_dir),
                ]
            )
        else:
            # 子目录：稀疏克隆（--branch 必须显式指定，否则只会拉默认分支，
            # 导致 ref=pyside6 的清单装出 main 的源码）
            _run(
                [
                    "git",
                    *extra,
                    "clone",
                    "--progress",
                    "--depth=1",
                    "--filter=blob:none",
                    "--sparse",
                    "--branch",
                    ref,
                    url,
                    str(cache_dir),
                ]
            )
            _run(["git", *extra, "-C", str(cache_dir), "sparse-checkout", "set", subpath])

    @staticmethod
    def _format_git_err(e: Exception) -> str:
        """从 git 异常里抽出 stderr/returncode 拼成一行可读消息"""
        if isinstance(e, GitNotFoundError):
            return str(e)
        if isinstance(e, subprocess.CalledProcessError):
            stderr = (e.stderr or "").strip()
            if stderr:
                # stderr 可能多行，只保留最后几行（关键错误通常在末尾）
                lines = stderr.splitlines()[-5:]
                return f"exit={e.returncode} stderr={'; '.join(lines)}"
            return f"exit={e.returncode} (no stderr)"
        return f"{type(e).__name__}: {e}"

    def _robust_move(self, src: str, dst: str, *, retries: int = 3, delay: float = 2.0) -> None:
        """带 Windows 句柄锁重试的目录/文件移动。

        针对 Windows 下杀软实时扫描刚 clone 的文件、或 git 子进程句柄未释放导致的
        PermissionError [WinError 5] / OSError，做有限次重试给外部释放锁的窗口。每次
        重试前清理目标端可能残留的半成品（copytree 中途失败会在 dst 留下不完整目录），
        避免二次 copytree 因 dst 已存在而报错。最终仍失败且源仍在时，清理 dst 残骸后
        上抛，交由调用方回滚 / 清理 cache_tmp。
        """
        last: Optional[Exception] = None
        for attempt in range(retries):
            if attempt > 0 and os.path.exists(dst):
                # 清掉上次可能残留的半成品目标，确保重试干净
                try:
                    if os.path.isdir(dst) and not os.path.islink(dst):
                        _rmtree_readonly(Path(dst))
                    else:
                        os.remove(dst)
                except OSError:
                    pass
            try:
                shutil.move(src, dst)
                return
            except (PermissionError, OSError) as e:
                last = e
                # 仅对「文件被外部进程锁住」类错误重试（WinError 5 = 拒绝访问）；
                # 路径不存在等其它 OSError 直接上抛，避免无效重试
                is_locked = isinstance(e, PermissionError) or (
                    isinstance(e, OSError) and getattr(e, "winerror", None) == 5
                )
                if is_locked and attempt < retries - 1:
                    logger.warning(f"[Installer] move 被外部锁阻塞（{e}），{delay}s 后重试 ({attempt + 1}/{retries})")
                    time.sleep(delay)
                    continue
                # 最终失败：源仍在说明 dst 是 copytree 残骸，清理之
                if os.path.exists(src) and os.path.exists(dst):
                    try:
                        if os.path.isdir(dst) and not os.path.islink(dst):
                            _rmtree_readonly(Path(dst))
                    except OSError:
                        pass
                raise
        if last is not None:
            raise last

    def _suppress_backend_watcher(self, duration: float = 180.0) -> None:
        """安装期间抑制 backend 插件热重载 watcher，避免半安装插件被提前 import 报错。

        委托模块级引用计数 API（plugins.extension_host.host.suppress_plugin_watcher）：
        - 多个 worker（安装/卸载/启停并发，市场并发上限 >1）各自 suppress 时，
          引用计数叠加，**先结束的 worker 不会解除后结束 worker 的抑制**；
          最后一个 resume 才真正放开 watcher（并发批量装卸时杜绝事件风暴 + 半成品
          import + 主线程重载风暴 = 卡死）。
        - 截止时间戳兼容旧调用方直接写 PluginHostService._suppress_watcher_until
          （如 config_sync），两路叠加任一命中即抑制。

        旧实现直接写 PluginHostService._suppress_watcher_until（非引用计数），
        并发场景先完成方把抑制清零 → watcher 在其余 worker 大规模写/删插件目录时
        复活 → 事件风暴。此为迁移遗留缺陷。
        """
        try:
            plugin_control()["suppress_watcher"](duration)
        except Exception as e:
            logger.debug(f"[Installer] 无法抑制 backend watcher（不影响安装）: {e}")

    def _resume_backend_watcher(
        self, reload: bool = False, plugin_name: Optional[str] = None, action: Optional[str] = None
    ) -> None:
        """恢复 backend watcher；安装/启停成功时精准重载目标插件（不触发全量）

        委托模块级引用计数 API（resume_plugin_watcher）释放一次抑制。只有引用
        计数归零时 watcher 才真正解除抑制（多 worker 并发时最后一个结束者生效）。

        旧实现 reload=True 时调 reload_plugin_subsystems() 全量重载——卸载/安装
        一个插件会把全部插件的 hooks 注销重注册、全部 agents 重载（数十个插件
        联动抖动）。现改为 reload_plugin_targeted(plugin_name) 只处理目标插件。

        目标服务：PluginHostService（应用级单例）。
        旧实现从 ChatBackend._active_instances 取 ChatBackend 实例并调用 reload_plugin_targeted，
        但该方法已上移 PluginHostService，ChatBackend 上无此属性（PluginHostService 迁移遗留）。

        Args:
            action: PluginChanged hook 动作语义（installed/updated/disabled/enabled/uninstalled），
                None 时由 backend 按插件注册表状态自动推断
        """
        try:
            plugin_control()["resume_watcher"]()
        except Exception:
            return
        if not reload:
            return
        try:
            if not plugin_control()["reload"](plugin_name, action=action, wait=False):
                logger.warning(f"[Installer] 主线程投递重载失败({plugin_name})，插件 UI 需重启或重新启停后恢复")
        except Exception as e:
            logger.warning(f"[Installer] 触发插件重载失败（不影响安装）: {e}")

    @staticmethod
    def _toggle_git_suffix(url: str) -> str:
        """URL 带 .git 末尾则去掉，不带则补上（仅作用于 path，保留 query/fragment）"""
        if not url:
            return url
        suffix = ""
        path = url
        for sep in ("?", "#"):
            if sep in path:
                idx = path.find(sep)
                suffix = path[idx:]
                path = path[:idx]
                break
        if path.endswith(".git"):
            return path[:-4] + suffix
        return path + ".git" + suffix

    def _build_clone_candidates(self, orig_url: str, proxy_url: str, proxy_extra: list, proxy) -> list:
        """构造按优先级排列的 clone 候选列表（URL, extra_args）。

        顺序：
        1. 用户配置的代理 URL（git_clone_args 已自动补 .git）
        2. 代理 URL 但去掉 .git（部分加速站对无 .git 友好，反向试一次）
        3. 裸直连 + .git（最后保底，国内通常失败）
        4. 裸直连原 URL（兜底）
        """
        candidates: list = [(proxy_url, list(proxy_extra))]
        toggled = self._toggle_git_suffix(proxy_url)
        if toggled != proxy_url:
            candidates.append((toggled, list(proxy_extra)))
        direct_with_git = self._toggle_git_suffix(orig_url)
        if orig_url != direct_with_git:
            candidates.append((direct_with_git, []))
        candidates.append((orig_url, []))
        # 去重保序
        seen, out = set(), []
        for u, e in candidates:
            key = (u, tuple(e))
            if key in seen:
                continue
            seen.add(key)
            out.append((u, e))
        return out

    # ── 卸载前释放引用 ──────────────────────────────────

    def _detach_plugin_deps(self, name: str) -> None:
        """把插件注入过的 deps 路径从 sys.path 摘除（卸载/禁用后调用，幂等）。

        磁盘目录已删但 sys.path 里留着路径：僵尸项长期占据，同名目录一旦被
        复用旧依赖就“复活”；插件 A 的包被插件 B 隐式 import 的能力也不会随
        卸载消失。三个根都扫：用户插件、禁用区、内置插件目录。
        """
        try:
            from drifox_zero.deps_loader import remove_deps_from_path
        except Exception as e:
            logger.debug(f"[Installer] 导入 deps_loader 失败（跳过摘除）: {e}")
            return
        bases = [self._plugins_dir, self._disabled_dir]
        system_dir = getattr(self, "_system_dir", None)
        if system_dir is not None:
            bases.append(system_dir)
        for base in bases:
            try:
                remove_deps_from_path(base / name)
            except Exception as e:
                logger.debug(f"[Installer] 摘除 {name} deps 失败（忽略）: {e}")

    def _deps_conflict_with_enabled(self, name: str, manifest: dict) -> str:
        """待启用插件与已启用插件的依赖版本要求是否不可调和。

        Returns:
            非空 = 冲突说明（调用方据此拒绝启用）；空 = 无冲突或无法判定。
        """
        try:
            from drifox_zero.deps_loader import find_deps_conflicts, resolve_pip_deps


            specs = resolve_pip_deps(manifest)
            if not specs:
                return ""
            decl = {name: specs}
            for other in extensions_manager().get_enabled_plugins():
                if other.name == name or other.load_blocked:
                    continue
                other_specs = resolve_pip_deps(other.manifest)
                if other_specs:
                    decl[other.name] = other_specs
            if len(decl) < 2:
                return ""
            reasons = []
            for pkg, a, b in find_deps_conflicts(decl):
                if name not in (a, b):
                    continue
                reasons.append(f"{pkg} 与 {b if a == name else a} 要求不可调和")
            return "；".join(reasons)
        except Exception as e:
            # 检查本身失败不阻断启用（宁可能装上但跑错版本，也不要因门禁自身故障拦死）
            logger.debug(f"[Installer] 依赖冲突检查失败（放行）: {e}")
            return ""

    @staticmethod
    def _purge_plugin_module_cache(name: str):
        """移动目录前按真实来源摘除纯 Python 模块。UI 注册及资源由主线程卸载。"""
        import importlib
        from importlib.machinery import EXTENSION_SUFFIXES, ExtensionFileLoader
        from types import ModuleType

        if not name or name in (".", "..") or any(c in name for c in ("/", "\\", ":", "\x00")):
            return

        data = _drifox_dir()
        roots = {}
        for folder in ("plugins", "plugins-disabled"):
            base = data / folder
            plugin_dir = base / name
            try:
                if not plugin_dir.is_dir() or plugin_dir.is_symlink() or plugin_dir.is_junction():
                    continue
                resolved = plugin_dir.resolve(strict=True)
                if resolved.parent != base.resolve(strict=True):
                    continue
                for path in (plugin_dir, resolved):
                    roots[os.path.normcase(os.path.abspath(path)) + os.sep] = resolved
            except OSError:
                continue
        if not roots:
            return

        # 不按 ui_plugin_ 或 drifox_rt_ 前缀猜测归属。连字符折叠和同名前缀都可能命中别的插件。
        # 先按完整目录段筛选，仅对候选做真实路径解析，避免对整个解释器逐文件访问磁盘。
        prefixes = tuple(roots)
        directories = set(roots.values())
        native_suffixes = tuple(EXTENSION_SUFFIXES)
        for key, module in sys.modules.copy().items():
            if not isinstance(module, ModuleType):
                continue
            attrs = vars(module)
            source = attrs.get("__file__")
            if not isinstance(source, str) or not source:
                continue
            if not os.path.normcase(os.path.abspath(source)).startswith(prefixes):
                continue
            # 原生扩展驻留进程，删除缓存既不能解锁动态库，又可能导致二次初始化崩溃。
            if isinstance(attrs.get("__loader__"), ExtensionFileLoader) or source.endswith(native_suffixes):
                continue
            try:
                real = Path(source).resolve()
            except OSError, ValueError:
                continue
            if any(real.is_relative_to(root) for root in directories) and sys.modules.get(key) is module:
                sys.modules.pop(key, None)

        # 正常更新不在后台线程触发全进程 GC。落位失败时仍由安装路径负责重试。
        importlib.invalidate_caches()
        for root in directories:
            cache = root / "ui" / "__pycache__"
            try:
                if cache.is_dir() and cache.resolve(strict=True) == cache:
                    _rmtree_readonly(cache)
            except OSError as exc:
                logger.debug(f"[Installer] 无法清理 {cache}: {exc}")

    # ── 卸载残留兜底（pending-delete） ────────────────────
    # Windows 上被进程加载的 .pyd/.dll（gateway 插件 deps 的 Crypto 等）无法
    # 在运行中删除：rmtree 删掉其余文件后该文件残留。记录到清单，进程重启后
    # 句柄释放，下次访问 installer 时自动清理。

    _PENDING_DELETE_FILE = ".pending-delete.json"

    def _pending_delete_path(self) -> Path:
        return self._plugins_dir / self._PENDING_DELETE_FILE

    def _load_pending_delete(self) -> dict:
        """读取残留清单 {path_str: timestamp}"""
        try:
            p = self._pending_delete_path()
            if p.exists():
                data = json.loads(p.read_text(encoding="utf-8"))
                return data if isinstance(data, dict) else {}
        except Exception as e:
            logger.debug(f"[Installer] 读取残留清单失败: {e}")
        return {}

    def _record_pending_delete(self, paths) -> None:
        """记录卸载残留目录（进程重启后清理）"""
        try:
            self._plugins_dir.mkdir(parents=True, exist_ok=True)
            existing = self._load_pending_delete()
            existing.update({str(p): time.time() for p in paths})
            self._pending_delete_path().write_text(json.dumps(existing, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception as e:
            logger.warning(f"[Installer] 记录残留目录失败: {e}")

    def _cleanup_pending_delete(self) -> int:
        """清理上次卸载残留（进程重启后 DLL/.pyd 句柄已释放）

        Returns:
            成功清理的残留目录数
        """
        pending = self._load_pending_delete()
        if not pending:
            return 0
        cleaned = 0
        remaining: dict = {}
        for path_str, ts in pending.items():
            p = Path(path_str)
            if not p.exists():
                cleaned += 1
                continue
            if p.is_file() or p.is_symlink():
                # rmtree 只接受目录；清单可能含文件级残留（rmtree 报告的失败文件）
                try:
                    p.unlink()
                    cleaned += 1
                except OSError:
                    remaining[path_str] = ts
            else:
                if _rmtree_readonly(p):
                    cleaned += 1
                else:
                    remaining[path_str] = ts
        try:
            if remaining:
                self._pending_delete_path().write_text(
                    json.dumps(remaining, ensure_ascii=False, indent=2), encoding="utf-8"
                )
            else:
                self._pending_delete_path().unlink(missing_ok=True)
        except Exception:
            pass
        # 隔离目录（上次卸载时被锁 .pyd/.dll rename 到此；重启后句柄已释放）一并清掉
        try:
            if self._quarantine_dir.exists():
                _rmtree_readonly(self._quarantine_dir)
        except Exception:
            pass
        if cleaned:
            logger.info(f"[Installer] 启动清理 {cleaned} 个卸载残留目录")
        return cleaned

    # ── 卸载 ─────────────────────────────────────────────

    def remove(self, name: str) -> bool:
        """删除插件目录（更新/卸载共用）

        卸载整树会产生成百上千 delete 事件；若 watcher 不抑制，会风暴触发
        卸载重载链（registry 摘除 + commands 全量重建 + plugin_changed 广播到
        全部窗口），并与市场并发 worker（并发上限 3）交错时互相污染——旧实现
        仅 enable/disable/install/update 抑制 watcher，**卸载不抑制**，多个插件
        同时卸载时主线程被重复清理链反复阻塞（卡死）。

        现整个删除动作持引用计数式抑制（多 worker 并发时最后一个结束者才真正
        放开 watcher），结束后精准重载目标插件一次（仅清理该插件，不触发全量）。
        """
        self._suppress_backend_watcher()
        removed = False
        try:
            # 0. 停止并摘除该插件注册的 gateway 平台 adapter：adapter 依赖的 SDK
            #    （如 lark_oapi → Crypto）被进程加载后 .pyd/.dll 句柄占用，不摘除
            #    会导致 rmtree 删不干净（残留 deps 目录）。stop_plugin_platforms
            #    内部先调度 stop（释放 WS 连接线程）再 pop 摘除实例引用；
            #    wait=True 确保 stop 完成后再删，最大限度避免 .pyd 占用。
            self._stop_gateway_platforms(name, wait=True)
            # 清理模块缓存（UI 注册表卸载由 GUI 线程在主线程先行完成）
            self._purge_plugin_module_cache(name)
            # L1：摘除 deps 注入路径（目录马上要删，不留僵尸 sys.path 项）
            self._detach_plugin_deps(name)
            leftover: list = []
            for base in (self._plugins_dir, self._disabled_dir):
                target = base / name
                if target.exists():
                    # _rmtree_relocate：先正常删，删不掉的被锁 .pyd/.dll 同卷改名移出
                    # 插件目录（让空），再二次 rmtree 清空；仅当文件被其它进程永久独占、
                    # 连 rename 都不行时才残留到 leftover（记录待重启清理）。
                    if _rmtree_relocate(self, target, leftover):
                        removed = True
                        logger.info(f"[Installer] Removed plugin {name}")
            if leftover:
                # 部分文件被其它进程永久独占、连 rename 都失败 → 记录待下次启动/重启清理。
                # 占用文件已被尽可能移出，目录通常已让空，市场侧不再显示为插件，
                # 用户视角卸载已完成；残留仅占磁盘，重启后自动清掉。
                self._record_pending_delete(leftover)
                logger.warning(
                    f"[Installer] 插件 {name} 部分文件残留（可能被其它进程占用），已记录待下次启动清理: {leftover[:5]}"
                )
            if removed:
                self.invalidate_installed_cache()
            return True
        finally:
            # 卸载成功后精准重载目标插件（走 __manifest__ 删除路径，仅清理该插件
            # 组件并广播 plugin_changed action=uninstalled）；未真正删除（残留/目录
            # 不存在）时不重载。
            self._resume_backend_watcher(reload=removed, plugin_name=name, action="uninstalled" if removed else None)

    @staticmethod
    def _stop_gateway_platforms(name: str, wait: bool = False) -> None:
        """卸载/清理前停止插件注册的 gateway 平台（摘除 adapter 引用 + 停止连接）

        Args:
            name: 插件名
            wait: True 时阻塞等待 adapter.stop() 完成（释放 SDK/WS 线程引用，
                避免随后 rmtree 时 deps 的 .pyd/.dll 仍被占用）
        """
        try:
            plugin_control()["stop_gateways"](name, wait=wait)
        except Exception as e:
            logger.warning(f"[Installer] 停止 gateway 平台({name})失败: {e}")

    def uninstall(self, name: str, *, force: bool = False) -> bool:
        """卸载插件（删除本地目录）

        force=False 时若存在启用中的依赖方则拒绝，last_error 写明被谁依赖。
        """
        blocked = self.check_dependents(name, force=force)
        if blocked:
            self.last_error = blocked
            logger.warning(f"[Installer] 拒绝卸载 {name}: {blocked}")
            return False
        # 先回收该插件通过 process.start 启动的后台进程：进程可执行文件可能
        # 在插件目录内，先杀防文件占用/残留孤儿
        self._kill_plugin_processes(name)
        if not self.remove(name):
            return False
        from .review import record_path

        record_path(self._plugins_dir / name).unlink(missing_ok=True)
        logger.info(f"[Installer] Uninstalled plugin {name}")
        return True

    @staticmethod
    def _kill_plugin_processes(name: str) -> None:
        """回收插件名下的 process.start 后台进程（幂等，失败不阻断卸载/禁用）。"""
        try:


            tools_process_registry.ProcessRegistry.get_instance().kill_plugin(name)
        except Exception as e:
            logger.warning(f"[Installer] 回收插件后台进程({name})失败: {e}")

    # ── 启用 / 禁用 ──────────────────────────────────────

    def disable(self, name: str, *, force: bool = False) -> bool:
        """禁用已启用的插件

        - 用户插件（.drifox/plugins/）：移动到 plugins-disabled 目录
        - 内置非 system 插件（项目根 plugins/ 且 manifest type != system）：
          通过 PluginManager 写 Settings 禁用（不移动文件，目录随主程序分发）
        真系统插件（manifest type == system）不可禁用。

        force=False 时若存在启用中的依赖方则拒绝，last_error 写明被谁依赖。
        """
        blocked = self.check_dependents(name, force=force)
        if blocked:
            self.last_error = blocked
            logger.warning(f"[Installer] 拒绝禁用 {name}: {blocked}")
            return False
        src = self._plugins_dir / name
        if src.exists():
            # 用户插件：move 到 plugins-disabled
            # 先回收该插件的后台进程（防禁用后残留孤儿进程）
            self._kill_plugin_processes(name)
            # 清理模块缓存（UI 注册表卸载由主线程先行完成，此处不碰 GUI）
            self._purge_plugin_module_cache(name)
            # L1：禁用后不再加载，deps 路径也从 sys.path 摘除（重新启用时再注入）
            self._detach_plugin_deps(name)
            # 抑制 backend watcher：避免移动期间 watcher 抢跑 import 插件的 deps
            # （如 gateway 插件的 Crypto 等 .pyd），造成 WinError 5 拒绝访问
            self._suppress_backend_watcher()
            try:
                self._disabled_dir.mkdir(parents=True, exist_ok=True)
                self._robust_move(str(src), str(self._disabled_dir / name))
                self.invalidate_installed_cache()
                logger.info(f"[Installer] Disabled plugin {name}")
                # 恢复 watcher 并精准重载目标插件（仅清理该插件，不触发全量）
                self._resume_backend_watcher(reload=True, plugin_name=name, action="disabled")
                return True
            except Exception as e:
                logger.error(f"[Installer] Disable {name} failed: {e}")
                # 恢复 watcher（不重载），避免抑制窗口残留
                self._resume_backend_watcher(reload=False)
                return False
        # 内置插件（项目根 plugins/ 且非黑名单）→ 配置禁用
        system_dir = getattr(self, "_system_dir", None)
        if system_dir is not None and (system_dir / name).is_dir():
            if name not in self._non_disableable_names():
                return self._set_managed_enabled(name, enabled=False)
        return False

    def enable(self, name: str) -> bool:
        """启用已禁用的插件

        - 用户插件（plugins-disabled/）：移回 plugins/
        - 内置插件（项目根 plugins/ 且非黑名单）：
          通过 PluginManager 写 Settings 启用
        """
        src = self._disabled_dir / name
        # L2：启用前统一做依赖冲突检查（用户插件与内置插件两个启用通道都覆盖）
        manifest = self._read_manifest_at(src) if src.exists() else None
        if manifest is None:
            system_dir = getattr(self, "_system_dir", None)
            if system_dir is not None:
                manifest = self._read_manifest_at(system_dir / name)
        if manifest:
            conflict = self._deps_conflict_with_enabled(name, manifest)
            if conflict:
                self.last_error = f"{name} 依赖冲突，无法启用：{conflict}"
                logger.warning(f"[Installer] {self.last_error}")
                return False
        if src.exists():
            # 释放 deps 模块句柄（gateway 插件 vendor 的 Crypto 等 .pyd 被进程
            # 加载后会占用文件，移动前清理可降低 WinError 5 概率）
            self._purge_plugin_module_cache(name)
            # 抑制 backend watcher：避免移动期间 watcher 抢跑 import 插件的 deps
            # （如 gateway 插件的 Crypto 等 .pyd），造成 WinError 5 拒绝访问
            self._suppress_backend_watcher()
            try:
                self._plugins_dir.mkdir(parents=True, exist_ok=True)
                self._robust_move(str(src), str(self._plugins_dir / name))
                self.invalidate_installed_cache()
                logger.info(f"[Installer] Enabled plugin {name}")
                # 恢复 watcher 并精准重载目标插件（仅加载该插件，不触发全量）
                self._resume_backend_watcher(reload=True, plugin_name=name, action="enabled")
                return True
            except Exception as e:
                logger.error(f"[Installer] Enable {name} failed: {e}")
                # 恢复 watcher（不重载），避免抑制窗口残留
                self._resume_backend_watcher(reload=False)
                return False
        # 内置插件 → 配置启用
        system_dir = getattr(self, "_system_dir", None)
        if system_dir is not None and (system_dir / name).is_dir():
            if name not in self._non_disableable_names():
                return self._set_managed_enabled(name, enabled=True)
        return False

    # ── 状态查询 ─────────────────────────────────────────

    def is_installed(self, name: str) -> bool:
        """检查插件是否已安装（走批量缓存，避免逐次磁盘 IO）"""
        return name in self.get_installed_map()

    def get_installed_version(self, name: str) -> Optional[str]:
        """读取已安装插件的本地版本号（走批量缓存）

        Args:
            name: 插件名称

        Returns:
            版本号字符串，如 "1.0.0"，如果未安装或读取失败返回 None
        """
        return self.get_installed_map().get(name)

    def check_update(self, plugin_meta: dict) -> Tuple[bool, Optional[str], Optional[str]]:
        """检查插件是否有可用更新

        Args:
            plugin_meta: marketplace.json 中的插件元数据

        Returns:
            (has_update: bool, local_version: Optional[str], remote_version: Optional[str])
        """
        name = plugin_meta.get("name", "")
        if not name:
            return (False, None, None)

        local_ver = self.get_installed_version(name)
        if local_ver is None:
            return (False, None, None)

        remote_ver = plugin_meta.get("version")
        if not remote_ver:
            return (False, local_ver, None)

        has_update = compare_versions(local_ver, remote_ver) < 0
        return (has_update, local_ver, remote_ver)


_instance: Optional[PluginInstaller] = None


def get_installer() -> PluginInstaller:
    global _instance
    if _instance is None:
        _instance = PluginInstaller()
    return _instance
