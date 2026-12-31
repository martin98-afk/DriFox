# -*- coding: utf-8 -*-
"""
云端配置同步服务 (ConfigSyncService)

个人账户同步完整供应商配置、API Key、模型参数和常用偏好。
"""

import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import uuid
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Protocol, Tuple

import httpx
from loguru import logger
from ..dependencies import dispatch

# 待上传变更的延迟重试：30s 起指数退避，封顶 300s（dirty 悬空兜底）
_UPLOAD_RETRY_BASE = 30.0
_UPLOAD_RETRY_MAX = 300.0
# 初始同步中断后的自动重试：60s 起指数退避，上限 3 次
_INITIAL_SYNC_RETRY_MAX = 3
_INITIAL_SYNC_RETRY_BASE = 60.0

from . import fingerprint as fp
from .lww import Entry
from .meta_recorder import SyncState
from ..dependencies import frontend_sync
from ..dependencies import base_configuration
from ..dependencies import base_paths

# ── 常量 ──────────────────────────────────────────────────
REMOTE_PATH = "drifox/app.config"
USER_CUSTOM_REMOTE_PATH = "drifox/user-custom.zip"
SHA_CACHE_FILE = ".preferences_versions.json"
# 双开互斥锁文件（OS 级文件锁，进程退出自动释放）
SYNC_OWNER_LOCK_FILE = ".sync_owner.lock"
# 被其他实例占着时多久重试一次接管（主实例退场后自动接棒）
SYNC_OWNER_RETRY_MS = 60 * 1000
DEBOUNCE_MS = 10000
# 远端变更轮询间隔（毫秒）
POLL_INTERVAL_MS = 5 * 60 * 1000
# 初始同步启动延迟（毫秒）：把 enable() 后立即发起的网络链（实测 ~8.8s）
# 移到启动空闲窗口之后，避免与 tab 创建/首次会话争抢 I/O。
INITIAL_SYNC_DELAY_MS = 8000

# 🛡️ T4-TOP10：等待旧 watch 线程退出的 join 超时（秒）。
# 原 3s 使主线程最坏阻塞 3s（enable/disable 的 UI 事件路径）。
# watchfiles 的 stop_event 机制通常 <100ms 即退出；停止语义由 stop_event.set()
# 保证（置位后 watchfiles 不再 yield 新变更），join 仅回收线程资源——
# 超时后 daemon 线程自然消亡（watchfiles 迭代器 + Event 无外部资源需清理），
# 不会造成"旧线程还在跑导致重复 watch"（stop_event 已置位）。
_WATCH_JOIN_TIMEOUT = 1.0

LOCAL_GROUPS = ("PersonalInfo",)


def _clean_config(data, *, outbound=False):
    # 仅上传当前版本已声明的配置组；不因版本差异删除本机未知配置。
    from ..dependencies import ui_configuration

    allowed = {
        field.group for cls in base_configuration.Settings.__mro__ for field in vars(cls).values()
        if isinstance(field, ui_configuration.ConfigItem) and field.group not in LOCAL_GROUPS
    }
    for name in (data.keys() - allowed if outbound else LOCAL_GROUPS):
        data.pop(name, None)
    system = data.get("System")
    if isinstance(system, dict) and system.get("SyncMeta"):
        meta = json.loads(system["SyncMeta"])
        entries = meta.get("entries", {})
        meta["entries"] = {key: value for key, value in entries.items() if key.partition(".")[0] in allowed}
        system["SyncMeta"] = json.dumps(meta, ensure_ascii=False, sort_keys=True)
    return data


def _get_config_path() -> Path:
    """获取 app.config 文件路径"""
    return base_paths.get_app_data_dir() / "app.config"


def _get_backup_path() -> Path:
    """获取绑定前备份路径"""
    return base_paths.get_app_data_dir() / "app.config.pre_bind"


def _get_user_custom_path() -> Path:
    """获取 user-custom 插件目录路径"""
    return base_paths.get_app_data_dir() / "plugins" / "user-custom"


def _get_user_custom_backup_path() -> Path:
    """获取 user-custom 绑定前备份路径（放 .drifox/ 根目录，避免触发插件 watch）"""
    return base_paths.get_app_data_dir() / "user-custom.pre_bind"


def _should_reload_plugins(window_until: float, now: Optional[float] = None) -> bool:
    """本轮同步是否落在「解压过 user-custom」的时间窗内。

    只有解压 user-custom 才可能产生插件目录变更。app.config 单下时插件目录没动，
    此时若还去消费 watcher pending，会把启动期遗留的一条陈旧标记当成真变更，
    触发一次 rescan 全量扫描（76 个插件目录重新解析），纯开销。
    """
    return (time.time() if now is None else now) < float(window_until or 0.0)


class _SyncOwnerLock:
    """双开互斥：同一个数据目录只允许一个进程启用云同步。

    为什么必须互斥：两个进程共用同一份 app.config / .sync_shas.json 时，
    - 一方写盘立刻被另一方的 watcher 当成「用户改动」触发上传；
    - device_tag 从共享的 sha 缓存继承，两台「设备」标识相同，LWW 平局
      裁决（比 dv 字典序）失效，退化为「本地优先 + 冲突」；
    - 结果是主题等配置在两个实例之间被反复覆盖、每轮都多一次回传。
    同步模型本就假定一个数据目录只有一个写入者，这里用 OS 级字节锁把该
    约束显式化：锁由系统在进程退出时释放，不需要 pid 存活探测与过期清理。
    """

    def __init__(self, path: Path) -> None:
        self._path = path
        self._fd: Optional[int] = None

    def acquire(self) -> bool:
        """抢锁；已被其他进程持有时返回 False（不阻塞）。"""
        if self._fd is not None:
            return True
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(str(self._path), os.O_CREAT | os.O_RDWR)
        except OSError as e:
            # 锁文件不可用不应连累同步本身：降级为旧行为（允许同步）
            logger.warning(f"[ConfigSync] 同步互斥锁打开失败，降级为允许同步: {e}")
            return True
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            try:
                os.close(fd)
            except OSError:
                pass
            return False
        try:
            # 仅用于排查「谁在同步」；锁的语义由 OS 保证，不依赖这段内容
            os.write(fd, f"pid={os.getpid()} since={int(time.time())}\n".encode("utf-8"))
            os.lseek(fd, 0, os.SEEK_SET)
        except OSError:
            pass
        self._fd = fd
        return True

    def release(self) -> None:
        fd = self._fd
        self._fd = None
        if fd is None:
            return
        try:
            if os.name == "nt":
                import msvcrt

                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            os.close(fd)
        except OSError:
            pass


# ─────────────────────────────────────────────────────────────
# 可注册同步内容（SyncContentProvider）
#
# 从 v0.4 起开放「可注册同步内容」通道：任何模块 / 插件可以注册一个
# provider（本地目录 + 远端路径），同步时会被统一打包上传 / 解压下载，
# 用于跨设备同步插件业务数据（如 assistant_hub 的助手信息与记忆）。
#
# 用法：
#   from plugins.integrations.sync.config_sync import register_sync_content_provider
#   register_sync_content_provider(
#       provider_id="assistant_hub",
#       label="助手信息与记忆",
#       local_dir=str(assistant_hub_root),   # 本地目录绝对路径
#       remote_path="drifox/ext/assistant_hub.zip",  # 远端仓库内路径（可选）
#   )
# ─────────────────────────────────────────────────────────────

# 远端扩展内容统一根目录
EXT_SYNC_REMOTE_ROOT = "drifox/ext"


class SyncFileAdapter(Protocol):
    """插件声明的相对路径、远端位置和文件格式操作。"""

    local_file: Path
    remote_path: str
    base_name: str

    def digest(self, payload: bytes) -> str: ...

    def apply_remote(self, local_path: Path, content: bytes, base_content: bytes | None) -> None: ...


@dataclass
class SyncContentProvider:
    """可注册的同步内容提供者

    目录提供者由宿主打包与合并。单文件提供者由插件声明路径并实现指纹与合并。
    """

    provider_id: str = ""
    label: str = ""
    local_dir: str = ""  # 本地目录绝对路径
    remote_path: str = ""  # 远端仓库内路径（缺省自动生成）
    enabled: bool = True
    file_adapter: SyncFileAdapter | None = None

    def path(self, data_dir: Path) -> Path:
        if self.file_adapter is not None:
            return data_dir / self.file_adapter.local_file
        return Path(self.local_dir)


# 模块级注册表（插件/模块在初始化时注册，进程生命周期内常驻）
_sync_content_providers: Dict[str, SyncContentProvider] = {}


def register_sync_content_provider(
    provider_id: str,
    label: str = "",
    local_dir: str = "",
    remote_path: str = "",
    enabled: bool = True,
    *,
    plugin_name: str = "",
) -> bool:
    """注册一个可同步内容 provider（幂等，重名覆盖）

    Args:
        provider_id: 唯一 ID（如 "assistant_hub"）
        label: 人类可读名称（同步日志用）
        local_dir: 本地目录绝对路径（打包内容根）
        remote_path: 远端仓库内路径；缺省自动生成 ``drifox/ext/<id>.zip``
        enabled: 是否参与同步

    Returns:
        是否注册成功
    """
    provider_id = (provider_id or "").strip()
    if not provider_id:
        logger.warning("[ConfigSync] register_sync_content_provider: provider_id 为空，忽略")
        return False
    if not local_dir:
        logger.warning(f"[ConfigSync] register_sync_content_provider: {provider_id} local_dir 为空，忽略")
        return False
    if not remote_path:
        remote_path = f"{EXT_SYNC_REMOTE_ROOT}/{provider_id}.zip"
    provider = SyncContentProvider(
        provider_id=provider_id,
        label=label or provider_id,
        local_dir=str(Path(local_dir).resolve()),
        remote_path=remote_path,
        enabled=enabled,
    )
    if plugin_name:
        return frontend_sync.sync_directory(plugin_name, provider)
    _sync_content_providers[provider_id] = provider
    logger.info(f"[ConfigSync] 注册同步内容: {provider_id} ({provider.label}) → {provider.remote_path}")
    return True


def list_sync_content_providers() -> List[SyncContentProvider]:
    """列出全部已注册的同步内容 provider（enabled 优先）"""
    directories = _sync_content_providers.copy()
    directories.update((p.provider_id, p) for p in (frontend_sync.sync_directories() if frontend_sync else ()))
    items = list(directories.values())
    for name, adapter in (frontend_sync.sync_files() if frontend_sync else {}).items():
        items.append(SyncContentProvider(name, name, remote_path=adapter.remote_path, file_adapter=adapter))
    items.sort(key=lambda p: (not p.enabled, p.provider_id))
    return items


def _file_adapter(unit: str) -> SyncFileAdapter:
    # 即使插件在同步中途被卸载，也不能降级成无合并策略的单文件覆盖。
    return frontend_sync.sync_files()[unit.removeprefix("ext:")]


def _replace_bytes(path: Path, payload: bytes) -> None:
    """原子保存已确认的同步基准。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete_on_close=False) as stream:
        stream.write(payload)
        stream.close()
        Path(stream.name).replace(path)


class ConfigSyncService:
    """
    云端配置同步服务（单例）

    用法:
        svc = ConfigSyncService.get_instance()
        svc.resume_if_bound()      # 恢复已连接的账户
        svc.disable()              # 停止同步
    """

    _instance: Optional["ConfigSyncService"] = None

    # 信号
    stateChanged = dispatch.Event()  # idle / syncing / error / disabled
    syncDone = dispatch.Event()  # success, message
    _configChanged = dispatch.Event()  # 文件变更通知（watch 线程 → 主线程）
    _reloadSettings = dispatch.Event()  # 请求在主线程重新加载 Settings（后台线程 → 主线程）
    # save 写盘保护兜底窗口（ms）：置保护后超过此时长仍未被重载链 finally
    # 复位，则由主线程 定时器 强制解除。类属性便于测试注入短窗口。
    SUPPRESSION_FAILSAFE_MS = 60_000
    # 云端配置已在主线程全部写回 ConfigItem 内存后发射（syncDone 之前）。
    # 供窗口级 UI（如模型选择按钮）按云端值做一次性刷新，避免依赖
    # valueChanged（llm_selected_model 无监听器）而错过更新。
    settingsRestored = dispatch.Event()
    _resumeReady = dispatch.Event()
    _preferencesReady = dispatch.Event()
    _avatarReady = dispatch.Event()
    profileChanged = dispatch.Event()
    # 上传/初始同步重试调度（后台线程 → 主线程；_do_upload 在后台线程失败时
    # 不能直接 定时器，经信号桥回主线程定时）
    _uploadRetryTick = dispatch.Event()
    _initialSyncRetryTick = dispatch.Event()

    def __init__(self):
        if ConfigSyncService._instance is not None:
            raise RuntimeError("ConfigSyncService 是单例，请使用 get_instance()")
        super().__init__()
        self._state: str = "disabled"
        self._drive = None
        self._generation = 0
        self._initial_lock = threading.Lock()
        self._config_path: Path = _get_config_path().resolve()
        self._backup_path: Path = _get_backup_path().resolve()
        self._user_custom_path: Path = _get_user_custom_path().resolve()
        self._user_custom_backup_path: Path = _get_user_custom_backup_path().resolve()
        self._debounce_timer: Optional[dispatch.Timer] = None
        self._initial_sync_timer: Optional[dispatch.Timer] = None  # 初始同步延迟计时器（enable 时创建）
        self._upload_lock = threading.Lock()
        self._watch_stop: Optional[threading.Event] = None
        self._watch_thread: Optional[threading.Thread] = None
        self._suppress_until: float = 0.0
        # 抑制上传的时间窗口（Unix 时间戳）。
        # 写者：watch 后台线程（pause_upload / _do_download）、主线程（_do_download）。
        # 读者：主线程（_on_config_changed_main）。
        # 线程安全：CPython float 赋值原子；写者总是写 time.time() + offset
        # 生成单调递增值，读者读到任一中间状态都不会缩短抑制窗口。
        self._upload_thread: Optional[threading.Thread] = None  # 后台上传线程引用
        self._config_dirty: bool = False  # app.config 有待上传的变更
        self._custom_dirty: bool = False  # user-custom 有待上传的变更
        self._config_remote_sha: Optional[str] = None  # 远端 app.config SHA 缓存
        self._custom_remote_sha: Optional[str] = None  # 远端 user-custom.zip SHA 缓存
        self._ext_remote_sha: Dict[str, str] = {}  # 远端 provider zip SHA 缓存 {provider_id: sha}
        self._legacy_file_shas: dict[str, str] = {}
        self._ext_dirty: Dict[str, bool] = {}  # provider 内容待上传标记 {provider_id: bool}
        # 已确认为「本机曾与远端成功同步过」的单元集合（持久化）。
        # 用于区分两种「无 base sha」：
        #   - 真新机/解绑重绑 → 云端权威（本地是绑定前快照，不能反压云端）
        #   - 老状态文件没有该字段 / 仅 sha 为 None → 本机仍是同一台设备，
        #     应按正常 LWW 合并，否则本地刚改的值会被云端旧内容覆盖。
        self._merge_bases: set = set()
        # 各同步单元「上次与远端一致时的本地内容指纹」（unit → hex），
        # 用于 zero-network 判断「内容没变就不要上传」。
        self._content_hashes: Dict[str, str] = {}
        # app.config 三方合并基准：上次与本端一致时的业务配置副本
        # （cache/sync_base/app.config.base.json）。合并时逐条目值三方判定：
        # 只有远端动了值的条目直接采纳远端——网页带外编辑（改值不 bump t/h、
        # clock 倒退）在纯 LWW 下必败，2026-11-16 网页改主题被启动合并覆盖。
        # 三方合并基准：单文件存内容副本，目录存 {相对路径: 文件 sha256} 清单
        self._sync_base_dir: Path = base_paths.get_app_data_dir().resolve() / "cache" / "preferences_unbound"
        self._device_tag: str = ""  # 冲突副本命名用设备标识（首次生成后持久化）
        # 待归档到远端的冲突文件 [(本地路径, 远端路径)]：冲突时对方版本既留本地
        # conflicts/，也推到远端独立目录，两台机器都能找回，且不混入业务 zip。
        self._conflict_archive: List[Tuple[Path, str]] = []
        self._poll_timer: Optional[dispatch.Timer] = None  # 运行期远端变更轮询
        self._poll_busy: bool = False
        # 同步链路共享 HTTP 客户端（keep-alive 连接池）：下载/轮询此前每个请求
        # 新建 client（一次下载 5~10 次 TLS 握手），上传路径早已共享。httpx.Client
        # 线程安全，空闲连接由 keepalive_expiry 自动回收，disable() 时显式 close。
        self._http_client: Optional[httpx.Client] = None
        self._http_client_lock = threading.Lock()
        self._sha_cache_path: Path = base_paths.get_app_data_dir().resolve() / SHA_CACHE_FILE
        self._pending_sync_message: Optional[str] = None  # 延迟 syncDone 消息（Settings 在主线程重载完成后发射）
        # 本轮下载确实解压了 user-custom 时置为「当前时间 + 10s」：只有落在这个
        # 时间窗内的 Settings 重载才去消费 watcher pending 并排插件重载。app.config
        # 单下时插件目录没变，消费启动期遗留的陈旧 pending 会白跑一次全量 rescan。
        self._plugin_reload_window_until: float = 0.0
        self._initial_sync_completed: bool = False  # 初始同步是否已完成（禁止初始同步前上传）
        self._suppress_retry_scheduled: bool = False  # 抑制窗口结束后的重试已调度
        self._resume_pending: bool = False  # 启动恢复已发起（防重复取 token）
        # dirty 悬空兜底：上传被抑制/失败后的延迟重试（见 _schedule_upload_retry）
        self._upload_retry_timer: Optional[dispatch.Timer] = None
        self._upload_retry_failures: int = 0
        # 双开互斥：同一数据目录只允许一个进程启用云同步；被占用时定时重试接管
        self._owner_lock = _SyncOwnerLock(base_paths.get_app_data_dir().resolve() / SYNC_OWNER_LOCK_FILE)
        self._enable_retry_timer: Optional[dispatch.Timer] = None
        self._owner_blocked_logged: bool = False
        # 初始同步中断后的有限次自动重试（见 _schedule_initial_sync_retry）
        self._initial_sync_retry_timer: Optional[dispatch.Timer] = None
        self._initial_sync_retry_count: int = 0
        self._uploadRetryTick.connect(self._on_upload_retry_tick)
        self._initialSyncRetryTick.connect(self._on_initial_sync_retry_tick)

        # 从磁盘恢复持久化的 SHA 缓存（避免每次重启全量下载）
        self._load_sha_cache()

        # 跨线程桥：watchfiles 线程 → 主线程
        self._configChanged.connect(self._on_config_changed_main)
        # 跨线程桥：后台线程请求重新加载 Settings → 主线程执行
        self._reloadSettings.connect(self._reload_settings_on_main_thread)
        # 跨线程桥：启动恢复取 token（后台线程）→ 主线程 enable
        self._resumeReady.connect(self._finish_resume)
        self._preferencesReady.connect(self._finish_preferences)
        self._avatarReady.connect(self._set_avatar)
        self.avatar = None
        self._manual_pending = False
        self._sync_again = False
        self._auto_timer = dispatch.Timer(self.request_sync, 3600000, repeat=True)

    # ── 单例 ──────────────────────────────────────────────

    @classmethod
    def get_instance(cls) -> "ConfigSyncService":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    # ── 公开 API ──────────────────────────────────────────

    def _credential_name(self):
        return "preferences/" + fp.sha256_bytes(str(self._config_path).encode())[:24]

    def _persist_account(self, account):
        from ..dependencies import secret_store

        store = secret_store.SecretStore()
        data = account.dump()
        return store.available and store.set(self._credential_name(), data)

    def _write_binding(self, connected: bool) -> None:
        # 调用方持有同步所有权锁。只存一个本机布尔值，不保存账号或凭据。
        _replace_bytes(self._config_path.with_name(".repo-connected"), b"1" if connected else b"0")
        cfg = base_configuration.Settings.get_instance()
        cfg.set(cfg.personal_cloud_connected, connected, save=False)
        cfg.preferences_base_hash.value = ""
        try:
            cfg.save()
        except OSError:
            logger.warning("[ConfigSync] 本机绑定已保存，app.config 镜像更新失败")

    def connect_account(self, account):
        if self._state != "disabled" or self._resume_pending or not self._owner_lock.acquire():
            return False
        try:
            cfg = base_configuration.Settings.get_instance()
            bound = cfg.local_cloud_binding()
            if bound is True or (bound is None and cfg.personal_cloud_connected.value):
                self._owner_lock.release()
                return False
            if not self._persist_account(account):
                self._owner_lock.release()
                return False
            try:
                self._write_binding(True)
            except OSError:
                from ..dependencies import secret_store
                secret_store.SecretStore().delete(self._credential_name())
                raise
            self.enable(account)
            # 绑定要先读取账号已有的配置，自动开关只控制后续定时同步。
            self.request_sync()
            return True
        except Exception:
            self._owner_lock.release()
            return False

    def disconnect_account(self):
        from ..dependencies import secret_store

        if self._state == "syncing" or self._upload_lock.locked() or self._initial_lock.locked() or self._poll_busy or self._pending_sync_message:
            self.syncDone.emit(False, "同步正在进行，请稍后再断开。")
            return
        if not self._owner_lock.acquire():
            self.syncDone.emit(False, "请在正在同步的窗口中断开连接。")
            return
        try:
            self._write_binding(False)
        except OSError:
            if self._drive is None and not self._resume_pending:
                self._owner_lock.release()
            self.syncDone.emit(False, "无法保存断开状态，请检查本机数据目录的写入权限。")
            return
        secret_store.SecretStore().delete(self._credential_name())
        base_configuration.Settings.get_instance().clear_pending_cloud_keys()
        self.disable()

    def resume_if_bound(self):
        if self._state != "disabled" or self._resume_pending:
            return False
        if not base_configuration.Settings.get_instance().personal_cloud_connected.value:
            return False
        if not self._owner_lock.acquire():
            self._schedule_enable_retry()
            return False
        # 等待其他进程释放锁期间，用户可能已经主动断开。
        cfg = base_configuration.Settings.get_instance()
        if cfg.local_cloud_binding() is False:
            cfg.set(cfg.personal_cloud_connected, False, save=False)
            self._owner_lock.release()
            return False
        self._resume_pending = True
        generation = self._generation

        def load():
            from .repository import Account
            from ..dependencies import secret_store

            try:
                account = Account.load(secret_store.SecretStore().get(self._credential_name()))
            except Exception:
                account = None
            self._resumeReady.emit(account, generation)

        threading.Thread(target=load, name="PreferencesResume", daemon=True).start()
        return True

    def _finish_resume(self, account, generation):
        if self._generation != generation:
            return
        self._resume_pending = False
        if self._state != "disabled":
            return
        if not account or not base_configuration.Settings.get_instance().personal_cloud_connected.value:
            self._owner_lock.release()
            self.syncDone.emit(False, "本机凭据不可用，请断开后重新登录。")
            return
        # 兼容旧版：仅在原绑定标志有效且凭据成功恢复后迁移。
        if base_configuration.Settings.get_instance().local_cloud_binding() is None:
            try:
                _replace_bytes(self._config_path.with_name(".repo-connected"), b"1")
            except OSError:
                logger.warning("[ConfigSync] 无法迁移本机绑定标志，继续沿用 app.config")
        self.enable(account)

        should_sync = self._manual_pending or base_configuration.Settings.get_instance().personal_cloud_auto.value
        self._manual_pending = False
        if should_sync:
            self.request_sync()

    @property
    def profile(self):
        return self._drive.account if self._drive else None

    def _set_avatar(self, generation, raw):
        if generation == self._generation and raw:
            self.avatar = bytes(raw)
            self.profileChanged.emit()

    def _load_avatar(self, account):
        from .repository import avatar_bytes

        generation = self._generation
        path = self._sync_base_dir / "avatar"

        def load():
            try:
                if path.is_file() and path.stat().st_size <= 2**20:
                    self._avatarReady.emit(generation, path.read_bytes())
                url = account.avatar
                if not url and generation == self._generation:
                    if account.provider == "GitHub":
                        url = f"https://github.com/{account.login}.png"
                    else:
                        with httpx.Client(timeout=8) as client:
                            response = client.get(f"https://gitee.com/api/v5/users/{account.login}")
                            if response.status_code == 200:
                                url = response.json().get("avatar_url")
                data = avatar_bytes(url) if url else None
                if data and generation == self._generation:
                    self._avatarReady.emit(generation, data)
                    path.parent.mkdir(parents=True, exist_ok=True)
                    _replace_bytes(path, data)
            except Exception:
                logger.debug("[ConfigSync] 头像暂不可用")

        threading.Thread(target=load, daemon=True).start()

    def set_auto(self, enabled):
        if enabled and self._drive:
            self._auto_timer.start()
        else:
            self._auto_timer.stop()

    def request_sync(self, *, after_change=False):
        from .repository import SyncError, preferences, transfer
        from .provider_vault import ProviderVault

        if self._state == "disabled":
            self._manual_pending = True
            if not self.resume_if_bound() and not self._resume_pending:
                self.syncDone.emit(False, "请在已登录的同步窗口中操作。")
            return
        if self._state == "syncing":
            self._sync_again |= after_change
            return
        if not self._drive:
            return
        generation = self._generation
        drive = self._drive
        try:
            cfg = base_configuration.Settings.get_instance()
            cfg._unlock_prompt_claimed = False
            local = preferences(cfg.toDict())
            vault = ProviderVault(cfg)
            expected_base = cfg.preferences_base_hash.value
        except SyncError as exc:
            self.syncDone.emit(False, str(exc))
            return
        path = self._sync_base_dir / "base.json"
        self._set_state("syncing")
        if self._auto_timer.active:
            self._auto_timer.start()

        def work():
            result, error = None, ""
            try:
                result = transfer(drive, local, path, vault, expected_base=expected_base)
            except SyncError as exc:
                error = str(exc)
            except Exception:
                error = "同步未完成，请检查网络和私有仓库权限。"
            self._preferencesReady.emit(generation, (local, vault), result, error)

        threading.Thread(target=work, name="PreferencesSync", daemon=True).start()

    @staticmethod
    def _apply_preference_changes(cfg, changes):
        """仓库同步直接写内存，不经过旧的文件重载链。仅在桌面有主题变更时协调刷新。"""
        from ..dependencies import theme_mode

        theme_items = (cfg.ui_theme_style, cfg.ui_theme_mode, cfg.ui_light_mode, cfg.themeMode)
        sync_theme = any(item in theme_items for item, _ in changes) and dispatch.frontend_attached() and theme_mode
        with theme_mode.sync_theme_preferences() if sync_theme else contextlib.nullcontext():
            for item, value in changes:
                # Qt 和 UI 的生效深浅都是本机派生值。自动模式探测失败时
                # effective_light() 要回退本机原生效值，不能先被另一台设备覆盖。
                if sync_theme and (item is cfg.themeMode or item is cfg.ui_light_mode):
                    continue
                cfg.set(item, value, save=False)

    def _finish_preferences(self, generation, snapshot, result, error):
        if generation != self._generation or not self._drive:
            return
        local, vault = snapshot
        if result is not None:
            from .repository import SyncError, encode, preferences, restore_providers
            from ..dependencies import ui_configuration

            try:
                cfg = base_configuration.Settings.get_instance()
                now = preferences(cfg.toDict())
                from ..dependencies import secret_store

                cloud_secret_mode = str(result.get("General", {}).get("SecretMode") or "")
                current_secret_mode = str(cfg.secret_mode.value or "")
                current_providers = cfg.llm_saved_providers.value
                has_local_plain_keys = isinstance(current_providers, dict) and any(
                    isinstance(info, dict)
                    and bool(str(info.get("API_KEY") or ""))
                    and not secret_store.is_ciphertext(str(info.get("API_KEY") or ""))
                    for info in current_providers.values()
                )
                # switch_secret_mode 拒绝无密码切到 password 的判据是「存在非空
                # API_KEY（含密文）或 _cipher_backup」，与 has_local_plain_keys 不同：
                # 本机残留跨设备密文时也必须延迟迁移，否则 switch 失败直接报同步失败。
                has_local_keys = isinstance(current_providers, dict) and any(
                    isinstance(info, dict) and bool(str(info.get("API_KEY") or ""))
                    for info in current_providers.values()
                )
                mode_snapshot = local.get("General", {}).get("SecretMode")
                if current_secret_mode != mode_snapshot or (vault.password and cfg._secret_password != vault.password):
                    # 只记下已完成的上传，不能用旧快照覆盖刚选择的加密方式。
                    if self._sync_again and cloud_secret_mode == mode_snapshot:
                        payload = encode(result, vault.blob)
                        _replace_bytes(self._sync_base_dir / "base.json", payload)
                        cfg.preferences_base_hash.value = fp.sha256_bytes(payload)
                    raise SyncError("同步期间加密设置已改变，请重新同步。")
                preserve_plain_password_keys = (
                    cloud_secret_mode == secret_store.MODE_PASSWORD and not cfg._secret_password and has_local_plain_keys
                )
                defer_secret_mode = preserve_plain_password_keys or (
                    cloud_secret_mode == secret_store.MODE_PASSWORD
                    and not cfg._secret_password
                    and (has_local_keys or bool(cfg._cipher_backup))
                ) or (
                    cloud_secret_mode in (secret_store.MODE_KEYRING, secret_store.MODE_PASSWORD, secret_store.MODE_NONE)
                    and current_secret_mode != cloud_secret_mode
                    and bool(cfg._cipher_backup)
                )
                secret_mode_change = ""
                changes = []
                providers_applied = False
                for cls in base_configuration.Settings.__mro__:
                    for item in vars(cls).values():
                        if not isinstance(item, ui_configuration.ConfigItem) or item.name not in result.get(item.group, {}):
                            continue
                        old = local.get(item.group, {}).get(item.name)
                        value = result[item.group][item.name]
                        if item is cfg.llm_saved_providers:
                            providers_applied = True
                            if cfg._cipher_backup:
                                continue
                            if now.get(item.group, {}).get(item.name) != old:
                                raise SyncError("同步期间供应商配置已更改，请重新同步。")
                            records = vault.apply(cfg, restore_providers(item.value, value, remove_missing=True))
                            if records != item.value:
                                changes.append((item, records))
                        elif item is cfg.secret_mode:
                            if value != old and now.get(item.group, {}).get(item.name) == old:
                                if not defer_secret_mode:
                                    secret_mode_change = item.serializer.deserialize(value)
                            continue
                        elif value != old and now.get(item.group, {}).get(item.name) == old:
                            changes.append((item, item.serializer.deserialize(value)))
                if not providers_applied:
                    # SavedProviders 元数据可能因本地地址等原因不进入偏好文件，
                    # 但其 API_KEY 仍属于密钥包，必须对本机全部供应商配置执行回填。
                    records = vault.apply(cfg, cfg.llm_saved_providers.value or {})
                    if records != cfg.llm_saved_providers.value:
                        changes.append((cfg.llm_saved_providers, records))
                if changes or secret_mode_change:
                    # 合并结果落盘前先整份快照：冲突取云端时，本地值不能只
                    # 存在于内存里（backups/sync 保留最近 5 份）。
                    self._backup_local_unit("app.config", self._config_path)
                self._apply_preference_changes(cfg, changes)
                # 云端有密钥包时，新机先切到密码模式，锁住的只是密钥本身。
                # 同模式重试也必须保留记录，不能依赖解锁后的下一轮网络请求。
                waiting = cloud_secret_mode == secret_store.MODE_PASSWORD and bool(vault.blob) and not vault.password
                pending = waiting or defer_secret_mode
                pending_blob = str(vault.blob or "") if waiting else ""
                pending_changed = cfg._provider_vault_ciphertext != pending_blob
                cfg._provider_vault_ciphertext = pending_blob
                cfg._pending_cloud_secret_mode = cloud_secret_mode if defer_secret_mode else ""
                cfg._pending_cloud_provider_records = (
                    result.get("LLM", {}).get("SavedProviders", {}) if pending else None
                )
                cfg._secrets_locked = bool(pending or cfg._cipher_backup)
                # 首次锁定、尚未应用或落盘失败的配置都不能作为下一次推断删除的依据。
                payload = encode(result, vault.blob)
                confirmed_hash = "" if cfg.secrets_locked else fp.sha256_bytes(payload)
                base_changed = cfg.preferences_base_hash.value != confirmed_hash
                cfg.preferences_base_hash.value = confirmed_hash
                mode_saved = False
                if secret_mode_change:
                    ok, message = cfg.switch_secret_mode(
                        secret_mode_change,
                        old_password=str(cfg._secret_password or ""),
                    )
                    if not ok:
                        raise SyncError(message or "无法采用云端 API Key 加密方式。")
                    mode_saved = True
                if changes or secret_mode_change or pending_changed or base_changed:
                    # password 模式缺少密码时，seal_secrets 会清空无备份的明文 key。
                    # 先保留整份本机配置，等用户输入密码后再加密并保存。
                    if not preserve_plain_password_keys and not mode_saved:
                        cfg.save()
                    if changes or secret_mode_change or pending_changed:
                        self.settingsRestored.emit()
                if confirmed_hash:
                    _replace_bytes(self._sync_base_dir / "base.json", payload)
            except SyncError as exc:
                error = str(exc)
            except Exception:
                error = "配置应用失败，未确认同步，请重试。"
        self._initial_sync_completed = not error
        self._set_state("error" if error else "idle")
        if self._sync_again:
            self._sync_again = False
            self.request_sync()
            return
        if not error and base_configuration.Settings.get_instance().secrets_locked:
            self.syncDone.emit(True, "已下载配置，请输入密码解锁 API Key。")
        elif error:
            self.syncDone.emit(False, error)
        else:
            self.syncDone.emit(True, time.strftime("用户配置已同步 · %H:%M") + vault.status(base_configuration.Settings.get_instance()))

    def backup_local(self) -> bool:
        """绑定前：备份本地 app.config → app.config.pre_bind，备份 user-custom → user-custom.pre_bind"""
        ok = True

        # 备份 app.config
        cfg = self._config_path
        bak = self._backup_path
        if cfg.exists():
            try:
                shutil.copy2(str(cfg), str(bak))
                logger.info(f"[ConfigSync] 已备份本地配置 → {bak.name}")
            except Exception as e:
                logger.error(f"[ConfigSync] app.config 备份失败: {e}")
                ok = False
        else:
            logger.warning("[ConfigSync] 本地配置文件不存在，跳过备份")

        # 备份 user-custom 插件
        uc = self._user_custom_path
        uc_bak = self._user_custom_backup_path
        if uc.exists():
            try:
                # 清除上一次备份（如有）
                if uc_bak.exists():
                    shutil.rmtree(str(uc_bak))
                shutil.copytree(str(uc), str(uc_bak))
                logger.info(f"[ConfigSync] 已备份 user-custom 插件 → {uc_bak.name}")
            except Exception as e:
                logger.error(f"[ConfigSync] user-custom 备份失败: {e}")
                ok = False
        else:
            logger.info("[ConfigSync] user-custom 插件目录不存在，跳过备份")

        return ok

    def restore_local(self) -> bool:
        """解绑后：恢复备份 app.config.pre_bind → app.config，恢复 user-custom.pre_bind → user-custom"""
        ok = True

        # 恢复 app.config
        bak = self._backup_path
        cfg = self._config_path
        if bak.exists():
            try:
                with base_configuration.Settings.write_transaction(cfg):
                    _replace_bytes(cfg, bak.read_bytes())
                logger.info(f"[ConfigSync] 已恢复本地配置 ← {bak.name}")
                os.remove(str(bak))
            except Exception as e:
                logger.error(f"[ConfigSync] app.config 恢复失败: {e}")
                ok = False
        else:
            logger.info("[ConfigSync] 无 app.config 备份，跳过恢复")

        # 恢复 user-custom 插件
        uc_bak = self._user_custom_backup_path
        uc = self._user_custom_path
        if uc_bak.exists():
            try:
                # [PERF] 原子恢复：先复制到临时目录（不在插件 watch 路径内），
                # 再 rename 到目标路径（单次目录操作），避免 shutil.copytree
                # 逐个文件触发 ChatBackend 插件重载（如 49+ 次文件事件）。
                _tmp_restore = base_paths.get_app_data_dir() / "user-custom.restore"
                if _tmp_restore.exists():
                    shutil.rmtree(str(_tmp_restore))
                shutil.copytree(str(uc_bak), str(_tmp_restore))
                if uc.exists():
                    shutil.rmtree(str(uc))
                shutil.move(str(_tmp_restore), str(uc))
                logger.info(f"[ConfigSync] 已恢复 user-custom 插件 ← {uc_bak.name}")
                shutil.rmtree(str(uc_bak))
            except Exception as e:
                logger.error(f"[ConfigSync] user-custom 恢复失败: {e}")
                ok = False
        else:
            logger.info("[ConfigSync] 无 user-custom 备份，跳过恢复")

        return ok

    def enable(self, account):
        from .repository import Repository

        if self._state != "disabled":
            logger.warning("[ConfigSync] 已在运行中，忽略重复 enable")
            return

        # 双开互斥：另一实例持锁时本进程不启动任何 watcher/上传。两个进程共享
        # 同一份 app.config 与 device_tag，同时跑同步会让主题等配置在两边来回覆盖。
        # 排到重试队列：主实例退出（OS 释放锁）后自动接管。
        if not self._owner_lock.acquire():
            if not self._owner_blocked_logged:
                self._owner_blocked_logged = True
                logger.info("[ConfigSync] 另一实例正在同步，本实例跳过（双开共用同一数据目录）")
            self._schedule_enable_retry()
            return
        self._owner_blocked_logged = False
        if self._enable_retry_timer is not None:
            self._enable_retry_timer.stop()

        self._initial_sync_completed = False
        self._drive = Repository(self._get_http_client(), account, self._persist_account)
        self._sync_base_dir = base_paths.get_app_data_dir().resolve() / "cache" / "preferences_base" / account.key
        self._set_state("idle")
        self._load_avatar(account)
        self.profileChanged.emit()
        self.set_auto(base_configuration.Settings.get_instance().personal_cloud_auto.value)

    def disable(self, clear_state: bool = True):
        """停止同步。

        Args:
            clear_state: True（默认）= 解绑语义，清空 SHA 缓存与合并基准，
                避免解绑重绑后误用旧基准；False = 仅停止（进程退出路径），
                保留磁盘上的 SHA 缓存与合并基准，否则下次启动会误判成
                「新机首次同步」，把本地配置整份交给云端裁决。
        """
        self._auto_timer.stop()
        self._manual_pending = False
        self._sync_again = False
        self.avatar = None
        self._stop_watching()
        self._stop_polling()
        self._generation += 1
        self._resume_pending = False
        if self._drive:
            self._drive.closed = True
        self._drive = None
        self.profileChanged.emit()
        self._close_http_client()
        if self._enable_retry_timer is not None:
            self._enable_retry_timer.stop()
        self._owner_lock.release()
        if self._debounce_timer:
            self._debounce_timer.stop()
            self._debounce_timer = None
        # 停止延迟启动的初始同步计时器（延迟窗口内解绑不再发起同步）
        if self._initial_sync_timer:
            self._initial_sync_timer.stop()
            self._initial_sync_timer = None
        # 撤销待触发的重试计时器（回调自身也检查 disabled，双保险）
        for _rt in (self._upload_retry_timer, self._initial_sync_retry_timer):
            if _rt is not None:
                _rt.stop()
        self._config_dirty = self._custom_dirty = False
        self._ext_dirty.clear()
        self._conflict_archive.clear()
        if not clear_state:
            self._set_state("disabled")
            return
        # 清除 SHA 缓存（磁盘 + 内存），防止解绑后重新绑定时误判跳过下载
        self._config_remote_sha = None
        self._custom_remote_sha = None
        self._ext_remote_sha = {}
        self._legacy_file_shas.clear()
        self._content_hashes = {}
        self._merge_bases = set()
        self._initial_sync_completed = False

        try:
            if self._sha_cache_path.exists():
                self._sha_cache_path.unlink()
        except Exception:
            pass
        # 合并基准随解绑一起丢弃：重新绑定后从 union 合并开始（保守、不丢内容）
        try:
            if self._sync_base_dir.exists():
                shutil.rmtree(str(self._sync_base_dir), ignore_errors=True)
        except Exception:
            pass
        self._set_state("disabled")

    def _apply_session_touched(self, local_entries: Dict[str, Entry], remote_clock: int) -> list:
        """把本次会话真实改过的条目抬到远端 clock 之上，返回被抬高的路径。

        为什么需要：Lamport 时钟是每设备独立计数，云端 clock 完全可能高于本地
        （上次会话 clock 未落盘、旧版本残留、进程崩溃）。此时本地 tick 出来的
        序号压不过云端，合并时本地刚改的值仍会被云端旧内容覆盖。

        只抬「本次会话确实写过」的条目，语义安全：这些值就是用户刚做的操作结果，
        本就该赢过任何云端旧版本。没有绑定记账器（测试桩 / 降级）时不动。
        """
        rec = getattr(self, "_meta_recorder", None)
        if rec is None:
            return []
        floor = int(remote_clock) + 1
        rec.observe_clock(remote_clock)
        lifted = rec.lift_session_touched(floor)
        if lifted:
            # 就地抬高 merge 入参，调用方拿的 local_entries 也要看到新 t
            for path in lifted:
                entry = rec.entries().get(path)
                if entry:
                    local_entries[path] = entry
        return lifted

    def _has_merge_base(self, unit: str) -> bool:
        """本机是否曾与远端就该单元成功同步过（决定合并是否云端权威）。

        只看 SHA 缓存是否为 None 会把「同一台设备重启」误判成新机：老版本
        状态文件没有持久化该字段、或 sha 恰好为空时，本地全新改动就被云端
        旧内容覆盖。这里改用持久化的 _merge_bases 集合，只有确实从未同步过
        （新机首次绑定 / 解绑重绑）才认定云端权威。
        """
        return unit in self._merge_bases or bool(self._get_cached_remote_sha(unit))

    def upload(self) -> bool:
        """强制立即上传当前配置、user-custom 和已注册的插件内容到远端（公开方法，供手动重试）

        初始同步未完成时（_initial_sync_completed=False），说明首次检查远端因网络异常中断，
        此时不盲目上传本地配置，而是重新触发 _initial_sync 走完整检查流程：
          - 远端有配置 → 下载覆盖本地
          - 远端无配置 → 上传本地到远端
        """
        if not self._initial_sync_completed:
            logger.info("[ConfigSync] 初始同步未完成，手动重试触发完整同步流程")
            t = threading.Thread(target=self._initial_sync, daemon=True)
            t.start()
            return True

        self._config_dirty = True
        self._custom_dirty = True
        # 手动强制上传：所有 provider 一并全量推送
        for p in list_sync_content_providers():
            self._ext_dirty[p.provider_id] = True
        return self._do_upload()

    def download(self) -> bool:
        """强制从远端下载配置并覆盖本地（公开方法）"""
        return self._do_download()

    def pause_upload(self, seconds: float = 5.0):
        """
        临时抑制上传触发（公开方法，供其他模块在「即将写 app.config」前调用）。

        使用场景：例如 本机凭据 刷新会写 app.config，但写盘本身不应该触发
        一次新的云端上传。调用此方法在指定秒数内忽略 watcher 触发的上传。

        抑制窗口结束后，仍会通过 _flush_suppressed_changes 兜底检查是否有
        真正的用户配置变更需要上传（与现有 _do_download 的抑制机制一致）。

        Args:
            seconds: 抑制时长（秒），默认 5s（足以覆盖 watcher 触发 + 防抖窗口）
        """
        new_until = time.time() + seconds
        if new_until > self._suppress_until:
            self._suppress_until = new_until
            logger.debug(f"[ConfigSync] 抑制上传 {seconds}s（至 {self._suppress_until:.0f}）")

    # ── 状态管理 ──────────────────────────────────────────

    def _set_state(self, state: str):
        self._state = state
        self.stateChanged.emit(state)

    # ── 文件监听 ──────────────────────────────────────────

    def _start_watching(self):
        # 确保旧线程已完全退出后再启动新线程，避免新旧线程同时监听导致重复触发
        self._stop_watching()
        self._watch_stop = threading.Event()
        self._watch_thread = threading.Thread(target=self._watch_loop, args=(self._watch_stop,), daemon=True)
        self._watch_thread.start()
        logger.info("[ConfigSync] 文件监听已启动")

    def _stop_watching(self):
        if self._watch_stop:
            self._watch_stop.set()
        # 等待旧线程真正退出（watchfiles 的 stop_event 机制使其快速响应）
        old_thread = self._watch_thread
        if old_thread and old_thread.is_alive():
            # 🛡️ T4-TOP10：join 超时 3s → 1s，主线程最坏阻塞上限显著降低。
            # 停止语义由上方 stop_event.set() 保证（watchfiles 置位后不再产生
            # 新变更通知，不会重复触发）；join 仅回收线程资源，超时后 daemon
            # 线程自然消亡（见 _WATCH_JOIN_TIMEOUT 注释）。
            old_thread.join(timeout=_WATCH_JOIN_TIMEOUT)
        self._watch_stop = None
        self._watch_thread = None
        logger.info("[ConfigSync] 文件监听已停止")

    def _watch_paths(self, providers):
        paths = [self._config_path if self._config_path.exists() else self._config_path.parent]
        if self._user_custom_path.is_dir():
            paths.append(self._user_custom_path)
        for provider in providers:
            target = provider.path(self._config_path.parent)
            if provider.file_adapter is not None:
                target = target.parent
                target.mkdir(parents=True, exist_ok=True)
            if target.is_dir():
                paths.append(target)
        return tuple(dict.fromkeys(paths))

    def _watch_loop(self, stop):
        from watchfiles import watch

        while not stop.is_set():
            try:
                providers = [p for p in list_sync_content_providers() if p.enabled]
                paths = self._watch_paths(providers)
                logger.debug(f"[ConfigSync] 监听同步路径 {paths}")
                for changes in watch(*paths, stop_event=stop, yield_on_timeout=True, rust_timeout=2000):
                    if stop.is_set():
                        return
                    providers = [p for p in list_sync_content_providers() if p.enabled]
                    if changes:
                        self._handle_watch_changes(changes, providers)
                    if self._watch_paths(providers) != paths:
                        break
            except Exception as e:
                logger.warning(f"[ConfigSync] 文件监听失败，稍后重试: {e}")
                stop.wait(2)

    def _handle_watch_changes(self, changes, providers):
        # [PERF] 批处理：watchfiles 每次迭代可能包含多个文件变更（如解压 user-custom 插件时
        # 37+ 个文件同时出现）。只在整批处理完成后发射一次 _configChanged 信号，避免
        # 大量跨线程信号拥塞主线程事件队列导致 UI 卡顿。
        needs_notify = False
        custom_logged = False

        for _, changed_path in changes:
            changed_p = Path(changed_path)
            # app.config 变更
            if changed_p == self._config_path:
                if not self._config_dirty:
                    logger.info(f"[ConfigSync] 检测到配置变更: {changed_path}")
                self._config_dirty = True
                needs_notify = True
                continue
            # user-custom 目录下文件变更（排除目录本身 mtime 变化）
            if (
                self._user_custom_path.exists()
                and changed_p != self._user_custom_path
                and changed_p.is_relative_to(self._user_custom_path)
            ):
                self._custom_dirty = True
                needs_notify = True
                if not custom_logged:
                    logger.info("[ConfigSync] 检测到用户插件变更（批量）")
                    custom_logged = True
                continue
            # 可注册同步内容（provider）目录下文件变更 → 标记对应 provider 待上传
            for _p in providers:
                target = _p.path(self._config_path.parent)
                matches = changed_p == target if _p.file_adapter else target in changed_p.parents
                if matches:
                    if not self._ext_dirty.get(_p.provider_id):
                        logger.info(f"[ConfigSync] 检测到同步内容变更: {_p.provider_id} ({changed_path})")
                    self._ext_dirty[_p.provider_id] = True
                    needs_notify = True
                    break

        if needs_notify:
            self._on_config_changed()

    def _on_config_changed(self):
        """文件变更回调（watchfiles 线程）→ 通过信号桥接到主线程"""
        self._configChanged.emit()

    def _on_config_changed_main(self):
        """主线程：重置防抖计时器。timeout 后由后台线程执行上传，不阻塞 UI。"""
        if self._state == "disabled":
            return
        if time.time() < self._suppress_until:
            # 抑制窗口内不启动防抖，但调度一次窗口结束后的检查
            # 防止窗口内仅有的一次变更被永久丢失
            if not self._suppress_retry_scheduled:
                self._suppress_retry_scheduled = True
                remaining = self._suppress_until - time.time() + 0.5
                if 0 < remaining < 3600:
                    logger.debug(f"[ConfigSync] 抑制窗口内，{remaining:.0f}s 后检查待上传变更")
                    dispatch.call_later(int(remaining * 1000), self._flush_suppressed_changes)
            return
        self._start_debounce_timer()

    def _start_debounce_timer(self):
        """启动防抖计时器（仅在有脏标记时）"""
        if not self._debounce_timer:
            return
        if not self._has_dirty_units():
            return
        logger.debug(f"[ConfigSync] 防抖计时器启动，{DEBOUNCE_MS}ms 后上传")
        self._debounce_timer.start(DEBOUNCE_MS)

    def _flush_suppressed_changes(self):
        """抑制窗口结束：处理被延迟的变更（由 dispatch.call_later 调用）"""
        self._suppress_retry_scheduled = False
        if self._state == "disabled":
            return
        # 抑制窗口可能已被新的下载刷新，再次检查
        if time.time() < self._suppress_until:
            return
        if not self._initial_sync_completed:
            self._schedule_initial_sync_retry()
            return
        self._start_debounce_timer()

    def _on_debounce_timeout(self):
        """防抖到期 → 检查抑制窗口 → 启动后台上传线程"""
        if time.time() < self._suppress_until:
            logger.debug("[ConfigSync] 下载后抑制窗口内，取消本次上传")
            self._schedule_upload_retry()
            return
        if not self._initial_sync_completed:
            logger.debug("[ConfigSync] 初始同步未完成，跳过防抖上传（已安排初始同步重试）")
            self._schedule_initial_sync_retry()
            return
        logger.debug("[ConfigSync] 防抖到期，启动后台上传线程")
        t = threading.Thread(target=self._do_upload, daemon=True)
        t.start()
        self._upload_thread = t

    # ── dirty 悬空兜底重试 ────────────────────────────────
    # 修复背景：防抖上传被抑制窗口/初始同步未完成拦截、上传网络失败回滚
    # dirty 后，原本没有任何重试触发——脏标记一直挂着但永远传不出去。
    # 典型后果：用户启用插件组件写下的墓碑滞留本地，云端旧 live 条目在
    # 多设备 LWW 合并时胜出，插件组件「启动后被自动禁用」反复复发。

    def _schedule_upload_retry(self):
        """请求重试待上传变更（任意线程可调；去重与定时在主线程槽内）"""
        self._uploadRetryTick.emit()

    def _on_upload_retry_tick(self):
        if self._state == "disabled":
            return
        if self._upload_retry_timer is not None and self._upload_retry_timer.active:
            return  # 已在重试等待中
        if self._upload_retry_timer is None:
            self._upload_retry_timer = dispatch.Timer(self._fire_upload_retry)
        delay = min(
            _UPLOAD_RETRY_BASE * (2 ** min(self._upload_retry_failures, 4)),
            _UPLOAD_RETRY_MAX,
        )
        logger.debug(f"[ConfigSync] {delay:.0f}s 后重试待上传变更")
        self._upload_retry_timer.start(int(delay * 1000))

    def _fire_upload_retry(self):
        if self._state == "disabled":
            return
        if not self._has_dirty_units():
            self._upload_retry_failures = 0  # 无待上传变更（已被其他路径消化）
            return
        self._on_debounce_timeout()

    def _schedule_enable_retry(self):
        """被其他实例占着同步权：定时重试接管（主实例退出后自动接棒）"""
        if self._enable_retry_timer is not None and self._enable_retry_timer.active:
            return
        if self._enable_retry_timer is None:
            self._enable_retry_timer = dispatch.Timer(self._retry_enable)
        self._enable_retry_timer.start(SYNC_OWNER_RETRY_MS)

    def _retry_enable(self):
        if self._state != "disabled":
            return
        # 先廉价探锁：主实例还在就直接排下一轮，避免每 60s 触发一次 OAuth 取
        # token（refresh_token 轮换在多进程下容易互踩）
        if not self._owner_lock.acquire():
            self._schedule_enable_retry()
            return
        self._owner_lock.release()
        # 走 resume_if_bound 重新取有效 token，避免拿着上一次 enable 的过期凭证
        self._resume_pending = False
        self.resume_if_bound()

    def _schedule_initial_sync_retry(self):
        """请求重试初始同步（任意线程可调；上限 3 次、60s 起指数退避）"""
        self._initialSyncRetryTick.emit()

    def _on_initial_sync_retry_tick(self):
        if self._state == "disabled" or self._initial_sync_completed:
            return
        if self._initial_sync_retry_count >= _INITIAL_SYNC_RETRY_MAX:
            logger.warning("[ConfigSync] 初始同步自动重试次数用尽；网络恢复后可手动重试同步")
            return
        if self._initial_sync_retry_timer is not None and self._initial_sync_retry_timer.active:
            return  # 已在重试等待中
        if self._initial_sync_retry_timer is None:
            self._initial_sync_retry_timer = dispatch.Timer(self._fire_initial_sync_retry)
        self._initial_sync_retry_count += 1
        delay = _INITIAL_SYNC_RETRY_BASE * (2 ** (self._initial_sync_retry_count - 1))
        logger.info(
            f"[ConfigSync] 初始同步未完成，{delay:.0f}s 后自动重试"
            f"（第 {self._initial_sync_retry_count}/{_INITIAL_SYNC_RETRY_MAX} 次）"
        )
        self._initial_sync_retry_timer.start(int(delay * 1000))

    def _fire_initial_sync_retry(self):
        if self._state == "disabled" or self._initial_sync_completed:
            return
        threading.Thread(target=self._initial_sync, daemon=True).start()

    # ── 主线程 Settings 重载 ──────────────────────────────

    def _reload_settings_on_main_thread(self):
        """在主线程重新加载 Settings（响应 _reloadSettings 信号）

        由 _reloadSettings（后台线程发射）桥接到主线程执行，
        避免大量 valueChanged 信号从非主线程发射导致 UI 卡顿。

        云端 single source of truth：下载后信任云端 app.config（含 本机字段），
        token 三字段为设备本地独立凭证，不会被云端覆盖（见 _download_file 合并）。

        本方法不使用 cfg.load() —— QConfig.load() 被 @exceptionHandler() 装饰，
        任何一个 ConfigItem 反序列化异常都会导致整个 load 静默失败、所有值保持原样。
        改为全量手动从文件同步，确保 100% 生效。
        """
        try:
            cfg = base_configuration.Settings.get_instance()

            # 记录同步前主题值，用于写回后判断「主题是否真的变化」→ 决定是否显式全量刷新。
            # （修复 bug#6：UI 完整主题刷新链路依赖 LLMSettingsCard 实例存在，而它懒构建。
            #  若同步发生在该卡片构建前，写回 ui_theme_style.value 无监听者，界面控件
            #  图标/样式不会全量刷新，只更新配置值。通过 dispatch_refresh 兜底显式刷新。）
            _old_theme_id = cfg.ui_theme_style.value
            # 字体/字号旧值：写回可能发生在 LLMSettingsCard 构建前（懒构建），
            # valueChanged 无监听者 → 只更新配置值不刷 UI。写回后由
            # _delayed_theme_refresh 按变更项显式驱动窗口刷新（与主题兜底同机制）。
            # getattr 防御：测试桩/降级场景缺失属性时置 None，兜底自动跳过该项。
            _old_ui_font = getattr(getattr(cfg, "ui_font_family", None), "value", None)
            _old_font_family = getattr(cfg, "llm_font_family", None)
            _old_font_family = _old_font_family.value if _old_font_family is not None else None
            _old_font_size = getattr(cfg, "ui_font_size", None)
            _old_font_size = _old_font_size.value if _old_font_size is not None else None
            # 云端 ThemeMode 与内存不一致（跨设备深/浅色同步场景）。
            # 不直接写内存（见下方写回循环特判），由 _delayed_theme_refresh 的
            # setTheme 正规链完成切换。
            _cloud_theme_mode_differs = False

            # ── 主题先注册，再恢复配置 ──
            # 下方全量手动同步会把 ui_theme_style 从云端 app.config 写回内存；其 value setter
            # 会调用 OptionsValidator.correct()：此时当前主题不在验证器选项里（自定义主题由本次
            # 下载的 user-custom 插件提供，刚解压落地但 theme_manager 尚未重新扫描），correct()
            # 会把值静默改写成 options[0]（默认主题），使自定义主题永久丢失。
            # 因此先 load 主题并刷新验证器，确保自定义主题已注册后再写 ui_theme_style。
            try:
                from ..dependencies import appearance

                if appearance:
                    appearance.reload_themes()
                base_configuration.update_theme_options()
            except Exception as _te:
                logger.warning(f"[ConfigSync] 下载后主题注册失败: {_te}")

            # ── 全量手动从磁盘同步（绕过 @exceptionHandler 的静默吞异常问题） ──
            # 本机字段（Bound/UserOwner/UserRepo）随云端同步；token 三字段为
            # 设备本地独立凭证（云端不含，上传剔除/下载合并保留本地），此处写回
            # 内存的是本地 token 值，不被云端覆盖。
            try:
                import json as _json
                from ..dependencies import ui_configuration

                with open(cfg.file, encoding="utf-8") as _f:
                    _file_data = _json.load(_f)

                # 密钥回填：keyring 化后落盘文件不含明文密钥，写回内存前
                # 从 OS 凭证库取回；密码模式则用本机密码解密密文。
                # 密钥态判定（locked/备份清理）统一推迟到写回循环之后：
                # _has_locked_cipher 检查内存值，写回前判定拿到的是同步前旧值
                _secret_mode = ""
                _secret_pwd = ""
                _secret_backup: dict = {}
                try:
                    from ..dependencies import secret_store

                    # 密钥模式以**云端文件**为准：写回循环在下方，此刻 cfg.secret_mode
                    # 还是本机旧值。跨设备首次同步时本机默认 keyring、云端 password，
                    # 按旧值判定会走错回填分支 → 密文既不备份也不置 locked，表现为
                    # 「同步后不弹解锁、服务商密钥不可用、只能重设密码、重启才恢复」。
                    _cloud_mode = str((_file_data.get("General") or {}).get("SecretMode") or "")
                    if _cloud_mode in (secret_store.MODE_KEYRING, secret_store.MODE_PASSWORD, secret_store.MODE_NONE):
                        _secret_mode = _cloud_mode
                    else:
                        _secret_mode = str(cfg.secret_mode.value or secret_store.MODE_KEYRING)
                    if _secret_mode == secret_store.MODE_PASSWORD:
                        _secret_backup = secret_store.collect_ciphertexts(_file_data)
                        _secret_pwd = cfg._secret_password or secret_store.SecretStore().get(secret_store.MASTER_PASSWORD_ACCOUNT)
                        secret_store.unwrap_secrets(_file_data, secret_store.SecretStore(), mode=_secret_mode, password=_secret_pwd)
                    else:
                        secret_store.unwrap_secrets(_file_data, secret_store.SecretStore(), mode=_secret_mode)
                    # 🔒 本机权威：云端该项为空或仍是密文（解不开 / keyring 剥离 /
                    # 跨模式残留），而内存已有明文 key → 用内存值覆盖回写内容。
                    # 任何模式下都要走这一步：云端 keyring 模式剥空的 API_KEY 若不
                    # 保护，会把本机明文覆盖成空，等价丢密钥（历史 bug：同步后
                    # API Key 无效、重启才恢复）。
                    from .repository import note_imported_login

                    _mem_saved = cfg.llm_saved_providers.value
                    _cloud_saved = (_file_data.get("LLM") or {}).get("SavedProviders")
                    if isinstance(_mem_saved, dict) and isinstance(_cloud_saved, dict):
                        for _cid, _info in _cloud_saved.items():
                            if not isinstance(_info, dict):
                                continue
                            _cur_key = str(_info.get("API_KEY") or "")
                            if _cur_key and not secret_store.is_ciphertext(_cur_key):
                                note_imported_login(_mem_saved.get(_cid), _info)
                                continue
                            _mem_info = _mem_saved.get(_cid)
                            _mem_key = str(_mem_info.get("API_KEY") or "") if isinstance(_mem_info, dict) else ""
                            if _mem_key and not secret_store.is_ciphertext(_mem_key):
                                _info["API_KEY"] = _mem_key
                except Exception as _se:
                    # 回填异常时清零模式标记：写回后的密钥态判定整体跳过，
                    # 保留 Settings 现有 locked/备份态，避免误清备份或误置 locked
                    logger.warning(f"[SecretStore] 同步回填失败: {_se}")
                    _secret_mode = ""

                # 写回内存阶段全部静默：这些 value 变化来自云端合并结果，
                # 若记账器当成用户改动，本机会把远端内容记成自己的新版本，
                # 导致下一次同步时其他设备被它覆盖。
                _rec = getattr(self, "_meta_recorder", None)
                if _rec is not None:
                    _rec.begin_suppress()
                # 🐛 屏蔽写回循环中的 valueChanged 联动：UI.LightMode 键序在
                # ThemeMode/ThemeStyle 之前，中途赋值会同步触发
                # _on_light_mode_changed → apply_light(save=True)，用旧值
                # ThemeStyle 判深浅并把半同步态落盘成矛盾文件（浅色模式+
                # 深色主题），二次重载读到矛盾即把云端主题打回本地旧主题。
                # 深浅对齐由循环后统一的 apply_light 兜底。
                from ..dependencies import theme_mode
                if theme_mode and dispatch.frontend_attached():
                    theme_mode.begin_sync_apply()
                try:
                    for _section_name, _section_data in _file_data.items():
                        for _key, _value in _section_data.items():
                            _matched = None
                            for _name in dir(cfg.__class__):
                                _item = getattr(cfg.__class__, _name)
                                if isinstance(_item, ui_configuration.ConfigItem) and _item.group == _section_name and _item.name == _key:
                                    _matched = _name
                                    break
                            if _matched:
                                # 🐛 特判：全局主题模式不直接写内存。
                                # 直接 .value= 绕过 qconfig.set()，qconfig.theme 内部态
                                # （图标/QSS 生成依据）不会同步更新；且 150ms 后
                                # _delayed_theme_refresh → dispatch_refresh → setTheme
                                # 因 themeMode.value 已被提前改写而命中 qconfig.set
                                # 的幂等短路（值相同直接 return）→ themeChanged 不发射、
                                # updateStyleSheet 用旧主题重刷 → 图标与界面控件
                                # 组件字体颜色停留旧主题（同步后「半切换」）。此处跳过
                                # 写回、仅记录差异，把内存切换交给 setTheme 正规链
                                # （磁盘文件已是云端权威值，无需内存补写）。
                                if _section_name == "QFluentWidgets" and _key == "ThemeMode":
                                    if getattr(cfg, _matched).serialize() != _value:
                                        _cloud_theme_mode_differs = True
                                    continue
                                # 开机自启是设备本地属性：HKLM Run 项指向本机 exe 路径，
                                # 云端值不参与覆盖。若强行写回，值变化会联动
                                # SwitchSettingCard → LLMSettingsCard._on_toggled →
                                # request_auto_start_update，运行中突然弹 UAC 提权框
                                if _section_name == "General" and _key == "AutoStart":
                                    continue
                                # 🚀 P5d：diff 短路——内存值已等于云端值时跳过赋值，
                                # 省掉 setter + valueChanged 信号发射完整监听链路径
                                # （隔天同步时多数配置未变，仅此项即可消除主线程 200-500ms 占用）
                                if getattr(cfg, _matched).value != _value:
                                    getattr(cfg, _matched).value = _value
                    if _rec is not None:
                        _rec.end_suppress()
                finally:
                    if theme_mode and dispatch.frontend_attached():
                        theme_mode.end_sync_apply()

                # 🔒 密钥态判定必须在写回循环之后（基于新内存值）：
                # - 无锁定条目且密码在手上 → 清备份（解锁成功即清，防设置卡误读「等待解锁」）；
                # - 无锁定条目但密码为空（Windows 凭据偶发读取失败）且内存有可用 key →
                #   保留备份：落盘时 seal_secrets 用备份密文原样回写，防止无密码明文落盘；
                # - 有锁定条目 → 保留备份并置 locked，提示用户输入密码。
                if _secret_mode == "password":  # 与 secret_store.MODE_PASSWORD 同值，防 import 失败时未绑定
                    cfg._cipher_backup = _secret_backup
                    cfg._secrets_locked = cfg._has_locked_cipher()
                    if not cfg._secrets_locked and _secret_pwd:
                        cfg._cipher_backup = {}
                logger.debug("[ConfigSync] 全量配置已从文件同步到内存（含本地 本机凭据）")
            except Exception as _e:
                if self._meta_recorder is not None:
                    self._meta_recorder.reset_suppress()
                logger.warning(f"[ConfigSync] 从文件同步配置项失败: {_e}")

            # ── 外观模式对齐：云端 ThemeMode 落地后按模式重算生效深浅 ──
            # 跨设备系统深浅不一定相同：auto 模式不能沿用云端那台机器的
            # LightMode。save=False —— 磁盘是云端权威值，这里只对齐内存，
            # 下次正常保存再落盘。主题被改写时强制走一次主题刷新（old 置 None）。
            try:
                from ..dependencies import theme_mode

                # 记账抑制：这是把云端值落到本机的衍生写入，不是用户改动。
                # 不抑制会让 UI.LightMode / UI.ThemeStyle 进 _session_touched，
                # 下一次合并又被抬到云端之上（双开时直接变成主题互搏）。
                with self._suppress_recorder():
                    if theme_mode and dispatch.frontend_attached() and theme_mode.apply_light(theme_mode.effective_light(), save=False):
                        _old_theme_id = None
            except Exception as _tme:
                logger.debug(f"[ConfigSync] 外观模式对齐失败: {_tme}")

            # ── 主题显式全量刷新（修复 bug#6） ──
            # 完整主题刷新链路（ui_theme_style.valueChanged → LLMSettingsCard._on_config_changed
            # → configChanged → 各窗口批量刷新，含 setTheme/Colors/图标资源）
            # 依赖 LLMSettingsCard 实例已构建（懒构建：3500ms 延迟或打开设置面板才建）。
            # 若同步发生在构建前，写回 ui_theme_style.value 无监听者，界面只更新配置值、
            # 界面控件图标/样式不全量刷新（"只刷一半"）。此处用 theme_manager 的
            # dispatch_refresh 兜底：遍历所有已注册窗口刷新 target（含 setTheme/Colors/图标）。
            # 仅当主题值确实变化才触发，避免无谓开销；dispatch_refresh 幂等（窗口侧
            # _last_color_theme_id 保护），与 LLMSettingsCard 链路的 30ms debounce 批量
            # 刷新不冲突（后者随后执行时颜色块会被幂等跳过）。
            # 🚀 P5d：主题刷新拆到下一事件循环分片（150ms 后），避免单次事件循环内
            # 写回 + 全窗口 refresh_theme 连续 1-2s 阻塞主线程；主题注册仍保持先于
            # ui_theme_style 写回（上方），顺序约束不变。
            try:
                dispatch.call_later(
                    150,
                    lambda cfg=cfg, old=_old_theme_id, tm_diff=_cloud_theme_mode_differs, off=_old_font_family, ofs=_old_font_size: self._delayed_theme_refresh(
                        cfg, old, tm_diff, off, ofs, _old_ui_font
                    ),
                )
            except Exception as _te:
                logger.warning(f"[ConfigSync] 下载后主题全量刷新调度失败: {_te}")

            logger.info("[ConfigSync] Settings 已重新加载（主线程，全量手动同步，token 本地独立）")

            # 🚀 P5e：消费同步窗口内被抑制的 watcher user-custom 变更 → 合并触发一次
            # 插件子系统重载（rescan + agents/commands 等），替代 watcher 逐事件热重载链
            # （2.5-4s × N）。若 pending 已置位（watcher 在下载解压期间捕获到变更），
            # 延迟 8s 执行一次（#F7/F32b：原 200ms 落在启动忙窗，rescan 全价 ~512ms
            # 阻塞主线程；挪出忙窗后走 F32a 短路，代价趋零）；另安排 12s 兜底——
            # watchfiles 2s 防抖可能使 pending 晚于本方法置位（解压完成 → emit → 主线程
            # 重载期间 watcher 尚未处理事件），12s 后补查一次，确保 agents/commands
            # 最终加载、事件不丢。
            #
            # 只在「本轮确实解压了 user-custom」的时间窗内触发：app.config 单下时
            # 插件目录没有任何变化，此时消费 pending 只会拿启动期遗留的一条陈旧标记
            # 去跑一次 rescan 全量扫描（76 个插件目录全部重新解析），纯开销。
            try:
                from ..dependencies import extensions_host

                if _should_reload_plugins(self._plugin_reload_window_until):
                    svc = extensions_host.PluginHostService.get_instance()
                    if getattr(svc, "_watcher_pending_reload", False):
                        svc._watcher_pending_reload = False
                        dispatch.call_later(8000, self._trigger_merged_plugin_reload)
                        logger.info("[ConfigSync] 检测到同步期间被抑制的插件变更，8s 后合并重载")
                    # 配套延长 watcher 抑制截止：延迟消费期内解压尾巴事件照旧转 pending
                    # 而不穿透热重载链；8.5s 覆盖 8s 合并消费点（max 叠加语义，见 :43）
                    extensions_host.PluginHostService.suppress_watcher_for_sync(8.5)
                    dispatch.call_later(12000, self._consume_watcher_pending)
            except Exception as _pe:
                logger.warning(f"[ConfigSync] 合并插件重载调度失败: {_pe}")
        except Exception as e:
            logger.warning(f"[ConfigSync] Settings 重载失败: {e}")
        finally:
            # 内存已与磁盘合并结果对齐（或重载失败但已尽力），解除合并写盘
            # 保护：此后 save() 落盘的就是合并后的值，不再有覆盖风险。
            self._release_save_suppression()

        # 云端配置已全部写回 ConfigItem 内存 → 通知窗口级 UI 按云端值刷新
        # （如模型选择按钮：llm_selected_model.valueChanged 无监听器，须显式驱动刷新）
        try:
            self.settingsRestored.emit()
        except Exception as e:
            logger.warning(f"[ConfigSync] settingsRestored 通知失败: {e}")

        # 发射被延迟的 syncDone（_do_download 中设置的 _pending_sync_message）
        if self._pending_sync_message:
            msg = self._pending_sync_message
            self._pending_sync_message = None
            self._set_state("idle")
            self.syncDone.emit(True, msg)

    def _delayed_theme_refresh(
        self, cfg, old_theme_id, cloud_theme_mode_differs=False, old_font_family=None, old_font_size=None, old_ui_font=None
    ):
        """延迟分片：写回完成后 ~150ms 执行外观显式刷新（修复 bug#6 兜底）

        🚀 P5d：从 _reload_settings_on_main_thread 拆出的独立 定时器 分片，
        避免单次事件循环内写回 + dispatch_refresh（全窗口 refresh_theme）
        连续 1-2s 阻塞主线程。仅当外观值确实变化才刷新（diff 短路）。

        cloud_theme_mode_differs：云端 ThemeMode 与本地不一致
        （themeMode 未直写内存，见 _reload_settings_on_main_thread 写回循环特判）。
        此时也触发 dispatch_refresh → setTheme 正规链：themeMode 内存值仍为旧值，
        set 不被幂等短路 → themeChanged 发射 + qconfig.theme 同步 + 图标/QSS 刷新。

        old_font_family/old_font_size：写回前字体族/字号档位。LLMSettingsCard
        未构建（懒构建）时写回 llm_font_family/ui_font_size 无 valueChanged 监听者，
        此处兜底按变更类型驱动窗口刷新：仅字体变 → 精确 scope；与主题同变 →
        scope=None 一次全量（避免同批 theme/font/font_size 三连刷）。
        """
        # 记账抑制：dispatch_refresh → setTheme 会写 QFluentWidgets.ThemeMode，
        # 窗口刷新也可能回写派生配置。这些是同步应用链的衍生写入，记成本机
        # 改动会在下一次合并被抬到云端之上，导致多端反复冲突。
        _rec = getattr(self, "_meta_recorder", None)
        if _rec is not None:
            _rec.begin_suppress()
        try:
            theme_changed = bool(cfg.ui_theme_style.value != old_theme_id or cloud_theme_mode_differs)
            _ff_changed = old_font_family is not None and cfg.llm_font_family.value != old_font_family
            if old_ui_font is not None and cfg.ui_font_family.value != old_ui_font:
                _ff_changed = True
            _fs_changed = old_font_size is not None and cfg.ui_font_size.value != old_font_size
            if not theme_changed and not _ff_changed and not _fs_changed:
                return
            if theme_changed:
                from ..dependencies import appearance

                if appearance:
                    appearance.refresh_theme()
                logger.info(
                    f"[ConfigSync] 主题已从 {old_theme_id} → {cfg.ui_theme_style.value}"
                    + ("（含深浅模式）" if cloud_theme_mode_differs else "")
                    + "，显式全量刷新"
                )
            if _ff_changed or _fs_changed:
                # 字体/字号兜底：scope 选取——单变精确刷，双变或与主题同批 → 全量
                # （字体族变化需重渲消息卡 viewer，scope=None 全量语义最安全）
                if theme_changed or (_ff_changed and _fs_changed):
                    _font_scope: Optional[str] = None
                elif _ff_changed:
                    _font_scope = "font_family"
                else:
                    _font_scope = "font_size"
                from ..dependencies import appearance

                if appearance:
                    appearance.refresh_fonts(_font_scope)
                _new_ff = getattr(cfg, "llm_font_family", None)
                _new_fs = getattr(cfg, "ui_font_size", None)
                logger.info(
                    f"[ConfigSync] 字体/字号已从（{old_font_family!r}, {old_font_size!r}）"
                    f"→（{(_new_ff.value if _new_ff is not None else None)!r}, "
                    f"{(_new_fs.value if _new_fs is not None else None)!r}），scope={_font_scope!r} 刷新"
                )
        except Exception as _te:
            logger.warning(f"[ConfigSync] 下载后外观全量刷新失败: {_te}")
        finally:
            if _rec is not None:
                _rec.end_suppress()

    def _consume_watcher_pending(self):
        """延迟兜底：watchfiles 2s 防抖使 pending 晚置位时的补消费（幂等）"""
        try:
            from ..dependencies import host_service

            svc = host_service()
            svc.consume_watcher_pending()
        except Exception:
            pass

    # ── Token 同步 ──────────────────────────────────────────

    def _mark_dir_meta_migration(self) -> bool:
        """升级迁移：目录单元还没有条目表时标记待上传，返回是否标记了任何单元。

        旧版本上传的 zip 没有 ``.__drifox_sync__.json``，包内无墓碑可依据，
        目录删除只能退化成 union（远端缺什么就补回来）。这里在首次同步后主动
        安排一次上传，把带元数据的新包推上去，迁移从此完成。
        """
        marked = False
        for unit, local_path in self._unit_local_paths():
            if unit.startswith("ext:file:") or not isinstance(local_path, Path) or not local_path.is_dir():
                continue
            if self._dir_meta_path(unit).exists():
                continue
            if unit == "user-custom":
                self._custom_dirty = True
            elif unit.startswith("ext:"):
                self._ext_dirty[unit.split(":", 1)[1]] = True
            else:
                continue
            marked = True
            logger.info(f"[ConfigSync] {unit} 缺同步元数据，安排一次迁移上传")
        return marked

    def _start_initial_sync(self):
        """延迟窗口结束（主线程回调）：启动初始同步线程"""
        self._initial_sync_timer = None
        if self._state == "disabled":
            logger.debug("[ConfigSync] 启动延迟窗口内已解绑，跳过初始同步")
            return
        t = threading.Thread(target=self._initial_sync, daemon=True)
        t.start()

    def _initial_sync(self):
        if not self._drive or not self._initial_lock.acquire(blocking=False):
            return
        self._set_state("syncing")
        try:
            exists = self._check_remote_file(REMOTE_PATH)
            if exists is None:
                raise RuntimeError("无法确定云端状态")
            if exists:
                ok = self._do_download()
            else:
                self._config_dirty = self._custom_dirty = True
                for provider in list_sync_content_providers():
                    self._ext_dirty[provider.provider_id] = True
                ok = self._do_upload(initial_sync=True)
            if not ok:
                raise RuntimeError("同步未完成")
            self._initial_sync_completed = True
            if self._mark_dir_meta_migration() or self._mark_pending_uploads():
                self._schedule_upload_retry()
            if not self._pending_sync_message:
                self._set_state("idle")
                self.syncDone.emit(True, "用户配置同步完成。")
        except Exception as exc:
            from .repository import SyncError

            self._set_state("error")
            self.syncDone.emit(False, str(exc) if isinstance(exc, SyncError) else "同步未完成，已保留本机数据，请稍后重试。")
            self._schedule_initial_sync_retry()
        finally:
            self._initial_lock.release()

    def _check_remote_file(self, remote_path: str) -> bool | None:
        return self._drive.stat(remote_path) is not None

    def _do_upload(self, initial_sync: bool = False) -> bool:
        """上传有变更的项到远端（基于 _config_dirty / _custom_dirty 脏标记）。

        防抖触发时只上传被标记的项；
        手动 upload() / 首次同步强制全量（两项都标记）。

        Args:
            initial_sync: 是否由 _initial_sync 调用。为 True 时跳过
                         _initial_sync_completed 检查（初始同步本身就是建立首次同步状态）。
        """
        if not self._drive:
            return False

        # 初始同步未完成时禁止上传，防止未确认远端状态就覆盖云端配置
        if not initial_sync and not self._initial_sync_completed:
            logger.warning("[ConfigSync] 初始同步未完成，禁止上传（防止覆盖远端现有配置）")
            return False

        # 抑制窗口检查已在 _on_config_changed_main / _on_debounce_timeout 中执行，
        # 不在 _do_upload 中重复检查——否则会误拦截 _initial_sync 的显式上传。
        # provider（插件业务数据）只有 _ext_dirty，不能只看三个文件脏标记，
        # 否则 watch 捕获到的 provider 变更会被这里直接吞掉。
        if not self._has_dirty_units():
            logger.debug("[ConfigSync] 无可上传的变更，跳过")
            return True

        # ★ 先获取锁，再清脏标记：防止锁被占用时脏标记永久丢失
        acquired = self._upload_lock.acquire(blocking=False)
        if not acquired:
            logger.debug("[ConfigSync] 上传已在进行中，跳过")
            return False

        upload_config = self._config_dirty
        upload_custom = self._custom_dirty
        self._config_dirty = False
        self._custom_dirty = False

        try:
            config_ok = True
            custom_ok = True

            # [PERF] 所有单元共享同一 httpx.Client（keep-alive 连接池）：
            # 实例级懒建，跨上传/下载/轮询复用同一连接池（见 _get_http_client）
            client = self._get_http_client()
            # ── 1. 上传 app.config（仅脏时） ──
            if upload_config:
                if not self._config_path.exists():
                    logger.warning("[ConfigSync] 无法上传：配置文件不存在")
                    config_ok = False
                else:
                    config_ok = self._upload_unit(
                        "app.config",
                        REMOTE_PATH,
                        self._config_path,
                        client,
                        force=initial_sync,
                    )

            # ── 2. 上传 user-custom 插件（仅脏时，压缩后上传） ──
            if upload_custom and self._user_custom_path.exists():
                custom_ok = self._upload_unit(
                    "user-custom",
                    USER_CUSTOM_REMOTE_PATH,
                    self._user_custom_path,
                    client,
                    force=initial_sync,
                )

            # ── 3. 上传插件同步内容（仅脏时） ──
            # 插件/模块通过 register_sync_content_provider 注册的业务目录
            # （如 assistant_hub 的助手信息与记忆）。
            # ⚠️ 不与 app.config 搭车：provider 只在自己的脏标记置位时上传，
            # 否则改一个配置开关就会把 1.6MB 的 assistant_hub 全量重推。
            ext_ok = True
            for provider in self._providers_for_transfer():
                if not provider.enabled:
                    continue
                local_dir = provider.path(self._config_path.parent)
                if not local_dir.exists():
                    continue
                provider_id = provider.provider_id
                if not (self._ext_dirty.get(provider_id, False) or initial_sync):
                    continue
                self._ext_dirty[provider_id] = False
                ok = False
                try:
                    ok = self._upload_unit(
                        f"ext:{provider_id}", provider.remote_path, local_dir, client, force=initial_sync
                    )
                finally:
                    if not ok:
                        self._ext_dirty[provider_id] = True
                if not ok:
                    ext_ok = False
                    logger.warning(f"[ConfigSync] 同步内容上传失败: {provider_id}")

            # 🛡️ 失败项回滚脏标记：上传失败（网络抖动/401）时本次变更不得丢失，
            # 恢复 dirty 供下次防抖重试；与 ext provider 的失败保留语义对齐
            if not config_ok:
                self._config_dirty = True
            if not custom_ok:
                self._custom_dirty = True

            if config_ok and custom_ok and ext_ok:
                self._upload_retry_failures = 0
                self._set_state("idle")
                return True

            # 失败项已回滚脏标记 → 安排延迟重试，防止 dirty 悬空（墓碑滞留本地）
            self._upload_retry_failures += 1
            self._schedule_upload_retry()
            self._set_state("error")
            return False
        except httpx.TimeoutException:
            logger.error("[ConfigSync] 上传超时")
            # 异常路径 try 内的回滚不会执行：恢复脏标记再安排重试
            if upload_config:
                self._config_dirty = True
            if upload_custom:
                self._custom_dirty = True
            self._upload_retry_failures += 1
            self._schedule_upload_retry()
            self._set_state("error")
            return False
        except httpx.ConnectError:
            logger.error("[ConfigSync] 网络连接失败")
            if upload_config:
                self._config_dirty = True
            if upload_custom:
                self._custom_dirty = True
            self._upload_retry_failures += 1
            self._schedule_upload_retry()
            self._set_state("error")
            return False
        except Exception as e:
            logger.error(f"[ConfigSync] 上传异常: {e}")
            if upload_config:
                self._config_dirty = True
            if upload_custom:
                self._custom_dirty = True
            self._upload_retry_failures += 1
            self._schedule_upload_retry()
            self._set_state("error")
            return False
        finally:
            self._upload_lock.release()

    @staticmethod
    def _business_view(data: object) -> Optional[dict]:
        """app.config 业务视图：剔除 System.SyncMeta 与 设备本地字段的深拷贝。

        SyncMeta 是同步自身写入的记账元数据（每轮上传 clock 递增），把它算进
        指纹会让「上传前 flush → watch 报变更 → 再上传」形成自激循环；
        三方合并基准也应存业务视图（值判定口径与业务值一致）。
        """
        try:
            if not isinstance(data, dict):
                return None
            trimmed = json.loads(json.dumps(data, ensure_ascii=False))  # 深拷贝
            system = trimmed.get("System")
            if isinstance(system, dict):
                system.pop("SyncMeta", None)
            _clean_config(trimmed, outbound=True)
            return trimmed
        except Exception:
            return None

    def _config_business_hash(self, data: object) -> Optional[str]:
        """app.config 业务内容指纹（业务视图规范化 sha256）。解析失败回退 None。"""
        view = self._business_view(data)
        if view is None:
            return None
        try:
            payload = json.dumps(view, ensure_ascii=False, sort_keys=True).encode("utf-8")
            return fp.sha256_bytes(payload)
        except Exception:
            return None

    # ── 三方合并基准（业务配置副本）──────────────────────

    def _base_config_path(self) -> Path:
        return self._sync_base_dir / "app.config.base.json"

    def _load_base_cfg(self) -> Optional[dict]:
        """读三方合并基准业务副本；不存在/损坏返回 None（退化为纯 LWW）"""
        try:
            p = self._base_config_path()
            if not p.exists():
                return None
            data = json.loads(p.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except Exception as e:
            logger.debug(f"[ConfigSync] 三方基准副本读取失败: {e}")
            return None

    def _save_base_config(self, data: object) -> None:
        """写三方合并基准业务副本（剔除 SyncMeta/token）；失败静默（退化为纯 LWW）"""
        try:
            view = self._business_view(data)
            if view is None:
                return
            p = self._base_config_path()
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(view, ensure_ascii=False, sort_keys=True), encoding="utf-8")
            os.replace(str(tmp), str(p))
        except Exception as e:
            logger.debug(f"[ConfigSync] 三方基准副本写入失败: {e}")

    def _update_base_config_from_payload(self, payload: bytes) -> None:
        """上传成功后：远端此刻就是这份 payload，其业务视图即新基准"""
        try:
            self._save_base_config(json.loads(payload.decode("utf-8")))
        except Exception as e:
            logger.debug(f"[ConfigSync] 从上传 payload 更新基准失败: {e}")

    def _upload_unit(
        self,
        unit: str,
        remote_path: str,
        local_path: Path,
        client: httpx.Client,
        force: bool = False,
    ) -> bool:
        """上传单个同步单元。

        三道闸门，任意一道拦下都不发写请求：
        1. 本地内容指纹 == 上次同步时的指纹 → 没变化，跳过（watch 误报/touch 清零）。
        2. 待上传字节的 git blob sha == base 版本 sha → 远端已是这份内容，跳过。
        3. 远端 sha 与 base 不同 → 别的设备改过，先三方合并再决定是否上传。
        """
        if unit == "app.config":
            # 元数据必须先落盘再算指纹：否则本次上传的 app.config 缺最新条目表，
            # 其他设备拿到的墓碑/时间戳滞后一次同步。
            self._flush_sync_meta()
        if not unit.startswith("ext:file:") and isinstance(local_path, Path) and local_path.is_dir():
            # 首次升级迁移：目录单元还没有本地条目表时强制走一次上传，让云端 zip
            # 带上 .__drifox_sync__.json。否则包内永远没有墓碑数据，目录删除只能
            # 退化成 union（远端缺什么就补回来），重写等于白做。
            if not self._dir_meta_path(unit).exists():
                force = True
        h_local = self._unit_content_hash(unit, local_path)
        if not force and h_local and self._content_hashes.get(unit) == h_local:
            logger.debug(f"[ConfigSync] {unit} 内容未变化，跳过上传")
            return True

        payload = self._build_unit_payload(unit, local_path)
        if payload is None:
            logger.warning(f"[ConfigSync] {unit} 内容构建失败，跳过")
            return False

        base_sha = self._get_cached_remote_sha(unit)
        live_sha = self._get_remote_file_sha(remote_path, client)
        # 注意 base_sha 为 None 也必须走合并：新机器首次绑定、sha 缓存被清、
        # 解绑重绑都会让本机没有基准，而远端可能有别的设备写入的内容。
        # 这里若直接 PUT，等于把远端内容整体覆盖掉，是真实内容丢失路径。
        if live_sha and live_sha != base_sha:
            logger.info(
                f"[ConfigSync] {unit} 远端有本机未知的内容 "
                f"(base={(base_sha or '无')[:8]} → live={live_sha[:8]})，先合并再上传"
            )
            merged_sha = self._resolve_unit_divergence(unit, remote_path, local_path, client, live_sha)
            if merged_sha is None:
                logger.warning(f"[ConfigSync] {unit} 远端合并失败，本次不上传（保留本地内容）")
                return False
            live_sha = merged_sha
            h_local = self._unit_content_hash(unit, local_path)
            payload = self._build_unit_payload(unit, local_path)
            if payload is None:
                return False
        put_sha = live_sha if live_sha is not None else base_sha
        ok, new_sha = self._put_file(payload, remote_path, put_sha, client, label=unit)
        if not ok:
            return False
        self._commit_uploaded_payload(unit, new_sha or live_sha, h_local, payload)
        return True

    def _flush_sync_meta(self) -> None:
        """把记账器当前的条目表写进磁盘 app.config 的 System.SyncMeta。

        只改磁盘上的这一个键，不走 ``cfg.save()``：整份 save 用内存值重建文件，
        若此刻 Settings 尚未重载（合并写盘后、主线程重载前），会把刚合并出来的
        内容用旧内存值覆盖回去。内存侧由 ``_reload_settings_on_main_thread``
        统一从文件重载。
        """
        rec = getattr(self, "_meta_recorder", None)
        if rec is None:
            return
        raw = rec.dump()
        try:

            with base_configuration.Settings.write_transaction(self._config_path):
                with open(self._config_path, encoding="utf-8") as f:
                    data = json.load(f)
                system = data.get("System")
                if not isinstance(system, dict):
                    system = {}
                    data["System"] = system
                if system.get("SyncMeta") == raw:
                    return
                # 自己写盘自己抑制：否则这次写盘会触发 watch → 防抖 → 上传，
                # 而上传开头又会 flush → 写盘 → watch……30~60s 周期自激。
                # 抑制期内 watch 事件进 _flush_suppressed_changes 兜底检查，
                # 业务指纹（已排 SyncMeta）未变时闸门 1 直接拦下。
                self.pause_upload(10.0)
                system["SyncMeta"] = raw
                _replace_bytes(self._config_path, json.dumps(data, ensure_ascii=False, indent=2).encode())
        except Exception as e:
            logger.debug(f"[ConfigSync] 同步元数据落盘失败: {e}")

    def _dir_sync_meta(self, unit: str, manifest: dict[str, str]) -> str:
        """上传前把本地目录现状对齐到条目表，序列化为包内元数据。

        时钟只按本地序号推进（不纳入远端）：本机未改动的文件不该获得比远端
        更大的 t，否则远端修改永远输给本地旧内容。
        """
        from .lww import LamportClock, dir_meta_payload, reconcile_dir_entries

        try:
            state = self._load_dir_meta(unit)
            entries = state.get("entries") or {}
            clock = LamportClock(int(state.get("clock") or 0))
            new_entries = reconcile_dir_entries(
                manifest,
                entries if isinstance(entries, dict) else {},
                clock,
            )
            return dir_meta_payload(new_entries, clock.value)
        except Exception as e:
            raise ValueError(f"{unit} 同步元数据生成失败") from e

    def _put_file(
        self,
        content: bytes,
        remote_path: str,
        known_sha: Optional[str],
        client: httpx.Client,
        label: str = "",
    ) -> Tuple[bool, Optional[str]]:
        """把字节写入远端，返回 (成功, 新 sha)。

        known_sha 必须是「远端当前 sha」。sha 不匹配时**不做**重试覆盖：
        那是别的设备刚写进去的内容，覆盖即丢失。冲突交由上层合并处理。
        """
        return self._drive.put(remote_path, content, known_sha)

    def _read_remote_bytes(self, remote_path: str, client=None):
        return self._drive.read(remote_path)

    def _resolve_unit_divergence(
        self,
        unit: str,
        remote_path: str,
        local_path: Path,
        client: httpx.Client,
        live_sha: str,
    ) -> Optional[str]:
        """远端与本地分叉时：拉远端内容与本地做三方合并，返回新的 base sha。"""
        content, sha = self._read_remote_bytes(remote_path, client)
        if content is None:
            return None
        sha = sha or live_sha
        try:
            if unit == "app.config":
                # 本机没有合并基准时云端权威（同 _download_config_merge）
                self._apply_config_merge(
                    content,
                    remote_authority=not self._has_merge_base(unit),
                )
            elif unit.startswith("ext:file:"):
                self._apply_file_merge(unit, local_path, content, sha, _file_adapter(unit))
            elif local_path.is_dir():
                prefix = unit.split(":", 1)[1] if unit.startswith("ext:") else ""
                if self._apply_dir_merge(unit, local_path, content, prefix) is None:
                    return None
            else:
                self._preserve_remote_copy(unit, local_path, content)
        except Exception as e:
            logger.error(f"[ConfigSync] {unit} 合并失败: {e}")
            return None
        logger.info(f"[ConfigSync] {unit} 合并完成（基准更新为远端 {sha[:8]}）")
        if unit == "app.config":
            try:
                self._save_base_config(json.loads(content.decode("utf-8")))
            except Exception:
                pass
            # 上传冲突链的合并与下载链不同：没有「下载尾部统一 emit」的收尾，
            # 置起的 save 保护（_apply_config_merge 内）只能依赖兜底解除，且
            # 内存（本机旧值）/磁盘（合并结果）不一致窗口无界。此处 emit 桥接
            # 主线程重载 → 内存对齐 + finally 复位；回传由 _pause_after_merge
            # 的 20s 抑制窗口兜住，不会即时回传远端。
            self._reloadSettings.emit()
        self._flush_conflict_archive(client)
        self._content_hashes.pop(unit, None)
        self._set_cached_remote_sha(unit, sha)
        self._save_sha_cache()
        return sha

    def _flush_conflict_archive(self, client: Optional[httpx.Client] = None) -> None:
        """把本次冲突的对方版本推到远端独立目录（尽力而为，失败不影响主同步）"""
        if not self._conflict_archive:
            return
        if client is None:
            client = self._get_http_client()
        pending, self._conflict_archive = self._conflict_archive, []
        for local_path, remote_path in pending:
            try:
                content = local_path.read_bytes()
            except Exception:
                continue
            try:
                ok, _ = self._put_file(content, remote_path, None, client, label=f"冲突归档 {remote_path}")
            except Exception:
                ok = False
            if not ok:
                logger.warning(f"[ConfigSync] 冲突归档上传失败（本地已留档）: {remote_path}")

    def _backup_local_unit(self, unit: str, local_path: Path) -> None:
        """合并前把本地内容整体快照到 backups/sync/<ts>/（保留最近 5 份）"""
        try:
            root = base_paths.get_app_data_dir() / "backups" / "sync"
            ts = time.strftime("%Y%m%d-%H%M%S")
            slug = unit.replace(":", "_").replace("/", "_")
            dest = root / ts / slug
            if local_path.is_dir():
                fp.snapshot_tree(local_path, dest)
            elif local_path.exists():
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(str(local_path), str(dest))
            fp.prune_snapshot_dirs(root, keep=5)
        except Exception as e:
            logger.debug(f"[ConfigSync] {unit} 本地快照失败: {e}")

    def _dir_meta_path(self, unit: str) -> Path:
        slug = unit.replace(":", "_").replace("/", "_")
        return self._sync_base_dir / f"{slug}.dir.json"

    def _load_dir_meta(self, unit: str) -> SyncState:
        from .meta_recorder import load_state

        path = self._dir_meta_path(unit)
        try:
            if path.exists():
                return load_state(path.read_text(encoding="utf-8"))
        except Exception:
            pass
        return load_state("")

    def _save_dir_meta(self, unit: str, entries: Dict[str, Entry], clock: int) -> None:
        from .lww import dir_meta_payload

        path = self._dir_meta_path(unit)
        payload = dir_meta_payload(entries, clock).encode("utf-8")
        _replace_bytes(path, payload)

    def _apply_dir_merge(self, unit: str, local_dir: Path, remote_zip: bytes, prefix: str) -> Optional[Dict[str, str]]:
        """目录单元按条目 LWW 合并（墓碑删文件，冲突保留本地并另存远端副本）。

        Returns:
            远端目录清单（{相对路径: sha256}，不含包内元数据条目），
            供调用方计算本轮内容指纹；解压失败返回 None。
        """
        from .lww import (
            DIR_META_NAME,
            is_tombstone,
            plan_dir_merge,
            seed_entries_from_manifest,
        )
        from .meta_recorder import load_state

        tmp = base_paths.get_app_data_dir() / "cache" / "preferences_base" / f"_merge_{unit.replace(':', '_')}"
        if tmp.exists():
            shutil.rmtree(str(tmp), ignore_errors=True)
        tmp.mkdir(parents=True, exist_ok=True)
        try:
            with zipfile.ZipFile(io.BytesIO(remote_zip)) as zf:
                zf.extractall(str(tmp))
        except Exception as e:
            shutil.rmtree(str(tmp), ignore_errors=True)
            raise RuntimeError(f"远端 zip 解压失败: {e}")

        remote_root = tmp / prefix if prefix and (tmp / prefix).exists() else tmp
        try:
            # 元数据条目只存在于包内，绝不能落到用户目录（会被插件扫描当成插件文件）
            remote_state = load_state("")
            for meta_candidate in (remote_root / DIR_META_NAME, tmp / DIR_META_NAME):
                if meta_candidate.exists():
                    try:
                        remote_state = load_state(meta_candidate.read_text(encoding="utf-8"))
                    finally:
                        meta_candidate.unlink()

            remote_manifest = fp.dir_manifest(remote_root)
            local_manifest = fp.dir_manifest(local_dir)

            local_state = self._load_dir_meta(unit)
            local_entries = local_state.get("entries") or {}
            remote_clock = int(remote_state.get("clock") or 0)
            raw_remote = remote_state.get("entries") or {}
            local_base = local_entries if isinstance(local_entries, dict) else {}
            remote_base = raw_remote if isinstance(raw_remote, dict) else {}
            to_copy, to_delete, conflicts = plan_dir_merge(local_manifest, remote_manifest, local_base, remote_base)
            if not local_base:
                # 首次绑定时服从显式删除，只处理本地清单中的文件。
                for rel in conflicts.copy():
                    if is_tombstone(remote_base.get(rel)):
                        conflicts.remove(rel)
                        to_delete.append(rel)
            # 保存已收到的远端版本。尚未上传的本地编辑由下一轮与此基准比较。
            remote_entries = seed_entries_from_manifest(remote_manifest, remote_base)
            for rel, digest in remote_manifest.items():
                remote_entries[rel]["h"] = digest

            ts = time.strftime("%Y%m%d-%H%M%S")
            if to_delete or to_copy or conflicts:
                self._backup_local_unit(unit, local_dir)

            for rel in to_delete:
                (local_dir / rel).unlink(missing_ok=True)
            for rel in to_copy:
                src = remote_root / rel
                if not src.exists():
                    continue
                dst = local_dir / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(str(src), str(dst))
            for rel in conflicts:
                src = remote_root / rel
                if not src.exists():
                    continue
                dst = self._conflict_path(unit, rel, ts)
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(str(src), str(dst))
                slug = unit.replace(":", "_").replace("/", "_")
                self._conflict_archive.append(
                    (dst, f"drifox/conflicts/{slug}/{ts}-{self._device_tag}/{rel}")
                )

            self._save_dir_meta(unit, remote_entries, remote_clock)
            if to_delete or to_copy or conflicts:
                logger.warning(
                    f"[ConfigSync] {unit} 目录合并完成（应用远端 {len(to_copy)}，"
                    f"跟随删除 {len(to_delete)}，冲突 {len(conflicts)}）"
                    + (
                        f"。对方版本已留档到 conflicts/{unit.replace(':', '_')}/{ts}-{self._device_tag}/"
                        if conflicts
                        else ""
                    )
                )
            else:
                logger.debug(f"[ConfigSync] {unit} 目录合并无本地写入动作")
            return remote_manifest
        finally:
            shutil.rmtree(str(tmp), ignore_errors=True)

    def _apply_config_merge(self, remote_bytes: bytes, remote_authority: bool = False) -> None:
        """app.config 按条目 LWW 合并（墓碑删条目，冲突本地优先 + 远端留档）。

        ``remote_authority=True``：本机没有合并基准（解绑重绑 / 新机首次绑定）
        时的首次合并，本地条目一律按 t=0 参与比较，云端任何版本都胜出。
        """
        with base_configuration.Settings.write_transaction(self._config_path):
            self._merge_locked(remote_bytes, remote_authority)

    def _merge_locked(self, remote_bytes: bytes, remote_authority: bool) -> None:
        from .lww import entry_ts, is_tombstone, merge_config_lww
        from .meta_recorder import SyncMetaRecorder, load_state

        remote_data = json.loads(remote_bytes)
        if not isinstance(remote_data, dict):
            raise ValueError("云端配置不是 JSON 对象")
        try:
            local_data = json.loads(self._config_path.read_bytes())
        except FileNotFoundError:
            local_data = {}
        if not isinstance(local_data, dict):
            raise ValueError("本地配置不是 JSON 对象")

        local_only = {k: local_data[k] for k in LOCAL_GROUPS if k in local_data}
        _clean_config(local_data)
        _clean_config(remote_data, outbound=True)
        local_meta = (local_data.get("System") or {}).get("SyncMeta") or "{}"
        remote_meta = (remote_data.get("System") or {}).get("SyncMeta") or "{}"
        remote_clock = int(load_state(remote_meta).get("clock") or 0)
        # 三方合并基准：上次与本端一致时的业务配置副本。带外编辑（网页改值不
        # bump t/h、clock 倒退）在纯 LWW 下必败，值三方让「只有远端动了值」
        # 的条目直接采纳远端。
        base_cfg = self._load_base_cfg()

        local_rec = SyncMetaRecorder(self._device_tag)
        local_rec.attach(local_data, local_meta)
        # 先纳入远端序号再补本地缺失条目：否则首次升级时本地补出来的 t 低于
        # 远端已有序号，远端全胜会把本地独有改动覆盖掉。
        local_rec.observe_clock(remote_clock)
        local_rec.seed_missing()
        local_entries = local_rec.entries()
        local_entries_raw = local_entries
        if not remote_authority:
            _lifted = self._apply_session_touched(local_entries, remote_clock)
            if _lifted:
                logger.info(
                    f"[ConfigSync] 本次会话有 {len(_lifted)} 个条目改动，已抬到远端版本之上: "
                    f"{', '.join(_lifted[:8])}"
                )
        if remote_authority:
            # 云端权威：本地条目一律压到 t=0，云端的任何版本都胜出。
            # 解绑重绑 / 新机首次绑定时本机没有合并基准，本地配置是绑定前
            # 快照（restore_local 回滚出来的），seed_missing 会给它打出高于
            # 远端的时间戳，不压住就会反向覆盖云端。
            local_entries = {k: {**v, "t": 0} for k, v in local_entries.items()}

        remote_rec = SyncMetaRecorder()
        remote_rec.attach(remote_data, remote_meta)

        merged_clock = max(remote_clock, int(local_rec.state.get("clock") or 0))
        merged_cfg, merged_entries, conflicts = merge_config_lww(
            local_data,
            local_entries,
            remote_data,
            remote_rec.entries(),
            remote_authority=remote_authority,
            base_cfg=base_cfg,
        )
        # 墓碑保底：合并只遍历值里的键，两端值都已删除的墓碑会被漏掉，
        # 丢掉后下一次同步就有人拿旧值把条目复活。墓碑一律取 t 更大的那份。
        for _src in (local_entries_raw, remote_rec.entries()):
            for _path, _entry in _src.items():
                if not is_tombstone(_entry):
                    continue
                _prev = merged_entries.get(_path)
                if _prev is None or entry_ts(_entry) > entry_ts(_prev):
                    merged_entries[_path] = dict(_entry)
        # 与偏好仓库同样处理 OAuth 换号。恢复业务值时同步更新版本，不能让旧墓碑反复删号。
        from .lww import live
        from .meta_recorder import value_hash
        from .repository import check_oauth_identity, is_oauth_provider, retained_oauth_logins

        previous = (local_data.get("LLM") or {}).get("SavedProviders") or {}
        providers = (merged_cfg.get("LLM") or {}).get("SavedProviders")
        if isinstance(previous, dict) and isinstance(providers, dict):
            keep = retained_oauth_logins(previous, providers)
            for uid, row in providers.items():
                old = previous.get(uid)
                if not isinstance(old, dict) or not isinstance(row, dict) or not old.get("API_KEY"):
                    continue
                if not is_oauth_provider(old):
                    continue
                # 不比较不同设备对同一密钥生成的随机密文。
                check_oauth_identity(old, {k: v for k, v in row.items() if k != "API_KEY"})
                if not row.get("API_KEY"):
                    keep[uid] = {**row, "API_KEY": old["API_KEY"]}
            for uid, record in keep.items():
                providers[uid] = record
                merged_clock = max(merged_clock, entry_ts(merged_entries.get(f"LLM.SavedProviders.{uid}"))) + 1
                merged_entries[f"LLM.SavedProviders.{uid}"] = live(value_hash(record), merged_clock, self._device_tag)
        if remote_authority:
            # 清零只用于本次比较。写回时若留下 t=0，两台设备各自的本地独有键
            # 会在下一次合并中平局（0 vs 0 → 冲突 → 本地优先），云端被两边
            # 轮流覆盖，永不收敛。落盘前把非正 t 重编到当前 clock 之上；
            # 其他设备合并时会 observe 这个 clock，后续写入仍能赢过它们。
            _next = max(
                merged_clock,
                max(map(entry_ts, merged_entries.values()), default=0),
            )
            for _entry in merged_entries.values():
                if entry_ts(_entry) <= 0:
                    _next += 1
                    _entry["t"] = _next
            merged_clock = max(merged_clock, _next)
        # 本机模型选择存缓存目录，云端旧值不得随合并结果落回 app.config
        _llm = merged_cfg.get("LLM")
        if isinstance(_llm, dict):
            _llm.pop("SelectedModel", None)
        merged_cfg.update(local_only)
        system = merged_cfg.setdefault("System", {})
        if not isinstance(system, dict):
            raise ValueError("System 配置格式无效")
        system["SyncMeta"] = json.dumps(
            {
                "version": 1,
                "clock": merged_clock,
                "entries": merged_entries,
            },
            ensure_ascii=False,
            sort_keys=True,
        )

        self._backup_local_unit("app.config", self._config_path)
        ts = time.strftime("%Y%m%d-%H%M%S")
        if conflicts:
            try:
                root = base_paths.get_app_data_dir() / "backups" / "sync"
                dest = root / ts / f"app.config.remote-{self._device_tag}"
                dest.parent.mkdir(parents=True, exist_ok=True)
                from .lww import element_key

                remote_flat = {
                    f"{g}.{n}": v
                    for g, items in remote_data.items()
                    if isinstance(items, dict)
                    for n, v in items.items()
                }
                snapshot: dict = {}
                for path in conflicts:
                    parts = path.split(".", 2)
                    if len(parts) == 2:
                        snapshot[path] = remote_flat.get(path)
                        continue
                    container = remote_data.get(parts[0]) or {}
                    item = container.get(parts[1]) if isinstance(container, dict) else None
                    if isinstance(item, dict):
                        snapshot[path] = item.get(parts[2])
                    elif isinstance(item, list):
                        want = parts[2]
                        for elem in item:
                            if element_key(elem) == want:
                                snapshot[path] = elem
                                break
                dest.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
            except Exception:
                pass
            logger.warning(
                f"[ConfigSync] app.config 合并存在 {len(conflicts)} 个条目冲突（本地优先）: "
                f"{', '.join(conflicts[:8])}"
            )

        try:
            _replace_bytes(self._config_path, json.dumps(merged_cfg, ensure_ascii=False, indent=2).encode())
        except Exception as e:
            logger.error(f"[ConfigSync] app.config 合并结果写盘失败: {e}")
            raise
        # 🛡️ 合并结果已落盘，但 Settings 内存还是合并前旧值（重载要等本次
        # 下载全部完成后在主线程执行）。这段窗口里任何 save() 都会用旧内存态
        # 整文件覆盖刚合并的云端配置 —— 真实事故：合并后 21 秒被插件迁移的
        # save() 覆盖，云端独有的服务商条目与 12 处配置值全丢。此处置起写盘
        # 保护，由 _reload_settings_on_main_thread 在内存同步完成后解除。
        try:
            from ..dependencies import base_settings

            _inst = base_settings()
            _inst._suppress_save_reason = "sync-merge-pending-reload"
            _inst._suppress_since = time.monotonic()
            # 兜底解除：重载信号依赖主线程事件循环，若窗口在此期间被销毁或
            # 重载抛异常未能走到 finally，保护会永久生效导致所有 save 失效。
            # SUPPRESSION_FAILSAFE_MS 后无条件清一次（正常路径早已在重载末尾
            # 清空，此处是幂等空操作）。⚠️ 不能直接 dispatch.call_later：本方法
            # 跑在 daemon 同步线程上，无事件循环线程上投递静默丢失（同
            # plugin_host_service 2026-10-29 市场更新事故机制），必须先投主线程。
            self._arm_suppression_failsafe()
        except Exception as e:
            logger.debug(f"[ConfigSync] 置起合并写盘保护失败: {e}")
        # 记账器与合并结果对齐：上传时 _flush_sync_meta 用它的条目表覆盖磁盘
        # SyncMeta，留旧表会把合并前的本地旧值重新标成最高 t 推回云端。
        rec = getattr(self, "_meta_recorder", None)
        if rec is not None:
            try:
                rec.attach(merged_cfg, system["SyncMeta"])
            except Exception as e:
                logger.warning(f"[ConfigSync] 合并后同步记账器回写失败: {e}")
        # 后台线程写盘后暂停 watch/防抖（_pause_after_merge）。Settings 重载
        # 不在这里发射：同一次下载的尾部还会再 emit 一次（downloaded_config
        # 分支），双重重载曾读到中间态文件触发主题回退，统一由尾部触发。
        self._pause_after_merge()
        # 三方基准更新为本次远端业务视图：随后 _refresh_and_upload_after_download
        # 会把合并结果推上去并由 _upload_unit 覆盖为合并结果；若上传失败，
        # 远端仍是这份原文，用它做 base 不会误判「远端未动」。
        self._save_base_config(remote_data)

    def _conflict_path(self, unit: str, rel: str, ts: str) -> Path:
        """冲突副本落地路径（业务目录之外，按单元+时间戳+设备分组）"""
        slug = unit.replace(":", "_").replace("/", "_")
        return base_paths.get_app_data_dir() / "conflicts" / slug / f"{ts}-{self._device_tag}" / rel

    def _preserve_remote_copy(self, unit: str, local_path: Path, remote_bytes: bytes) -> None:
        """无合并策略的单文件：本地优先，远端版本留档到备份目录"""
        try:
            root = base_paths.get_app_data_dir() / "backups" / "sync"
            ts = time.strftime("%Y%m%d-%H%M%S")
            slug = unit.replace(":", "_")
            dest = root / ts / f"{slug}.remote-{self._device_tag}-{ts}"
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(remote_bytes)
            fp.prune_snapshot_dirs(root, keep=5)
            logger.warning(f"[ConfigSync] {unit} 远端版本与本地不同，已留档: {dest}")
        except Exception as e:
            logger.debug(f"[ConfigSync] {unit} 远端留档失败: {e}")

    def _suppress_recorder(self):
        """同步应用链的记账抑制上下文（无记账器时退化为空操作）。

        把云端值写回内存后触发的衍生写入（深浅模式对齐、setTheme 更新
        ThemeMode、窗口按新配置刷新）不是用户操作，不能进
        _session_touched；否则下一次合并会把这些条目抬到云端之上，让两端
        各自保留自己的值、每轮合并都制造一次冲突。
        """
        rec = getattr(self, "_meta_recorder", None)
        return rec.suppress() if rec is not None else contextlib.nullcontext()

    def _pause_after_merge(self) -> None:
        """本地被合并改写后，抑制一次 watcher 触发的回传（合并结果已由上传侧接管）"""
        self._suppress_until = max(self._suppress_until, time.time() + 20.0)

    def _upload_file(
        self,
        local_path: Path,
        remote_path: str,
        label: str = "",
        client: Optional[httpx.Client] = None,
    ) -> bool:
        """通用单文件上传（兼容旧调用点）。

        仅做「读内容 → 写远端」，不做冲突重试：sha 不匹配意味着远端刚被别的
        设备写入，覆盖即丢失。需要合并语义的调用方走 ``_upload_unit``。
        """
        if client is None:
            client = self._get_http_client()

        tag = label or remote_path
        try:
            content = self._sync_config_bytes(local_path) if label == "app.config" else local_path.read_bytes()
            if content is None:
                return False
            existing_sha = self._get_cached_remote_sha(label) or self._get_remote_file_sha(remote_path, client)
            ok, new_sha = self._put_file(content, remote_path, existing_sha, client, label=tag)
            if ok and new_sha:
                self._set_cached_remote_sha(label, new_sha)
                self._save_sha_cache()
            return ok
        except Exception as e:
            logger.error(f"[ConfigSync] {tag} 上传异常: {e}")
            return False

    def _get_cached_remote_sha(self, label: str) -> Optional[str]:
        """获取本地缓存的远端 SHA（上传时避免每次全量查询远端）"""
        if label == "app.config":
            return self._config_remote_sha
        if label == "user-custom":
            return self._custom_remote_sha
        if label.startswith("ext:"):
            return self._ext_remote_sha.get(label.split(":", 1)[1])
        return None

    def _set_cached_remote_sha(self, label: str, sha: Optional[str]) -> None:
        if label == "app.config":
            self._config_remote_sha = sha
        elif label == "user-custom":
            self._custom_remote_sha = sha
        elif label.startswith("ext:"):
            pid = label.split(":", 1)[1]
            if sha:
                self._ext_remote_sha[pid] = sha
            else:
                self._ext_remote_sha.pop(pid, None)

    def _commit_uploaded_payload(
        self, unit: str, sha: Optional[str], content_hash: Optional[str], payload: bytes
    ) -> None:
        """仅在远端确认后，以实际发送的快照推进基准。"""
        if unit == "app.config":
            self._update_base_config_from_payload(payload)
        elif unit.startswith("ext:file:"):
            adapter = _file_adapter(unit)
            content_hash = adapter.digest(payload)
            _replace_bytes(self._sync_base_dir / adapter.base_name, payload)
        elif unit == "user-custom" or unit.startswith("ext:"):
            from .lww import DIR_META_NAME

            prefix = unit.removeprefix("ext:") + "/" if unit.startswith("ext:") else ""
            with zipfile.ZipFile(io.BytesIO(payload)) as archive:
                meta = json.loads(archive.read(prefix + DIR_META_NAME))
            entries = meta["entries"]
            self._save_dir_meta(unit, entries, meta["clock"])
            content_hash = fp.manifest_digest({rel: e["h"] for rel, e in entries.items() if not e.get("d")})
        self._commit_unit_state(unit, sha, content_hash)

    def _commit_unit_state(
        self,
        unit: str,
        remote_sha: Optional[str],
        content_hash: Optional[str],
    ) -> None:
        """一次成功同步后落盘该 unit 的远端 sha 与内容指纹。"""
        if remote_sha:
            self._set_cached_remote_sha(unit, remote_sha)
            # 成功同步过一次 = 本机有合并基准，后续合并按正常 LWW 走，
            # 不再把本地条目压到 t=0 交给云端裁决
            self._merge_bases.add(unit)
        if content_hash:
            self._content_hashes[unit] = content_hash
        if unit == "app.config":
            # 本会话的改动已随这次上传/合并进入云端，抬升记录到此为止：
            # 留着它会让下一轮合并把同一个条目再抬一次，制造平局冲突
            rec = getattr(self, "_meta_recorder", None)
            if rec is not None:
                try:
                    rec.clear_session_touched()
                except Exception as e:
                    logger.debug(f"[ConfigSync] 清理会话抬升记录失败: {e}")
        self._save_sha_cache()

    @staticmethod
    def _sync_config_bytes(local_path: Path) -> Optional[bytes]:
        """读取 app.config 并剔除 设备本地字段，返回规范化 JSON 字节（上传/比对共用）"""
        try:
            with open(local_path, encoding="utf-8") as _f:
                _data = json.load(_f)
            if not isinstance(_data, dict):
                raise ValueError("配置不是 JSON 对象")
            _clean_config(_data, outbound=True)
            from .repository import drop_local_keys

            drop_local_keys(_data)
            return json.dumps(_data, ensure_ascii=False, indent=2).encode("utf-8")
        except Exception as _e:
            logger.warning(f"[ConfigSync] 配置无法解析，跳过上传: {_e}")
            return None

    def _build_unit_payload(self, unit: str, local_path: Path) -> Optional[bytes]:
        """构建 unit 待上传字节（确定性：同内容 → 同字节 → 同 git blob sha）"""
        try:
            if unit == "app.config":
                return self._sync_config_bytes(local_path)
            if unit.startswith("ext:file:"):
                data = local_path.read_bytes()
                _file_adapter(unit).digest(data)
                return data
            if isinstance(local_path, Path) and local_path.is_dir():
                prefix = unit.split(":", 1)[1] if unit.startswith("ext:") else ""
                return fp.build_stable_zip(
                    local_path,
                    arc_prefix=prefix,
                    sync_meta=lambda manifest: self._dir_sync_meta(unit, manifest),
                )
            return local_path.read_bytes()
        except Exception as e:
            logger.error(f"[ConfigSync] 构建 {unit} 上传内容失败: {e}")
            return None

    def _unit_content_hash(self, unit: str, local_path: Path) -> Optional[str]:
        """unit 当前本地内容指纹（目录用清单摘要，文件用内容 sha256）。

        app.config 剔除 System.SyncMeta 后再哈希（见 _config_business_hash）：
        SyncMeta 每轮上传都在变，算进指纹会让无业务变更的写盘也触发真上传。
        """
        try:
            if unit.startswith("ext:file:"):
                return _file_adapter(unit).digest(local_path.read_bytes())
            if isinstance(local_path, Path) and local_path.is_dir():
                return fp.dir_fingerprint(local_path)
            if unit == "app.config":
                try:
                    with open(local_path, encoding="utf-8") as _f:
                        _data = json.load(_f)
                    biz = self._config_business_hash(_data)
                    if biz is not None:
                        return biz
                except Exception:
                    pass
                payload = self._sync_config_bytes(local_path)
                return fp.sha256_bytes(payload) if payload is not None else None
            return fp.file_fingerprint(local_path) or None
        except Exception:
            return None

    def _download_provider_merge(self, provider: SyncContentProvider) -> bool:
        """拉取插件的远端内容，按注册的文件或目录策略合并。"""
        unit = f"ext:{provider.provider_id}"
        content, sha = self._read_remote_bytes(provider.remote_path)
        if content is None:
            logger.error(f"[ConfigSync] {unit} 下载失败")
            return False
        local_dir = provider.path(self._config_path.parent)
        if provider.file_adapter is not None:
            try:
                digest = provider.file_adapter.digest(content)
                self._apply_file_merge(unit, local_dir, content, sha, provider.file_adapter)
                self._commit_unit_state(unit, sha, digest)
                return True
            except (OSError, ValueError, TypeError) as exc:
                logger.warning(f"[ConfigSync] {unit} 合并失败: {exc}")
                return False
        local_dir.mkdir(parents=True, exist_ok=True)
        remote_manifest = self._apply_dir_merge(unit, local_dir, content, provider.provider_id)
        if remote_manifest is None:
            return False
        self._flush_conflict_archive()
        if sha:
            self._set_cached_remote_sha(unit, sha)
        # base 内容指纹取「远端那份内容」，本地独有改动保持未上传态
        self._content_hashes[unit] = fp.manifest_digest(remote_manifest)
        self._save_sha_cache()
        logger.info(f"[ConfigSync] {unit} 已合并（{provider.label}）")
        return True

    def mark_provider_dirty(self, provider_id: str) -> None:
        """标记某个 provider 内容待上传（插件数据变更时调用）。"""
        if any(p.provider_id == provider_id and p.enabled for p in list_sync_content_providers()):
            self._ext_dirty[provider_id] = True

    def get_ext_remote_sha(self, provider_id: str) -> Optional[str]:
        return self._ext_remote_sha.get(provider_id)

    def set_ext_remote_sha(self, provider_id: str, sha: str) -> None:
        self._ext_remote_sha[provider_id] = sha

    def _get_remote_file_sha(self, remote_path: str, client: Optional[httpx.Client] = None) -> Optional[str]:
        return self._drive.stat(remote_path)

    # ── 运行期远端轮询 ────────────────────────────────────
    #
    # 旧实现只在启动时下载一次，两台机器交替使用时，后启动的一台永远看不到
    # 对方在它运行期间写入的内容，只能靠"下一次启动整包覆盖"收敛——那就是丢
    # 内容的场景。这里加轻量轮询：单次请求拿 drifox/ 目录列表（一次拿到所有
    # 单元 sha），有变化才走合并下载。
    #
    # 保守约束：本地存在未上传改动时不触发下载（避免"下载→合并→上传"自激），
    # 这类情况交由上传路径的冲突合并处理。

    def _start_polling(self) -> None:
        if self._poll_timer is not None:
            return
        self._poll_timer = dispatch.Timer(self._poll_remote_changes, POLL_INTERVAL_MS, repeat=True)
        self._poll_timer.start()
        logger.info(f"[ConfigSync] 云端变更轮询已启动（{POLL_INTERVAL_MS // 1000}s）")

    def _stop_polling(self) -> None:
        if self._poll_timer is not None:
            self._poll_timer.stop()
            self._poll_timer = None
            logger.info("[ConfigSync] 云端变更轮询已停止")

    def _unit_local_paths(self) -> List[Tuple[str, Path]]:
        """全部同步单元的 (unit, 本地路径)"""
        items: List[Tuple[str, Path]] = [
            ("app.config", self._config_path),
            ("user-custom", self._user_custom_path),
        ]
        for p in self._providers_for_transfer():
            if p.enabled:
                items.append((f"ext:{p.provider_id}", p.path(self._config_path.parent)))
        return items

    def _unit_remote_paths(self) -> Dict[str, str]:
        """全部同步单元的 {unit: 远端路径}"""
        items: Dict[str, str] = {
            "app.config": REMOTE_PATH,
            "user-custom": USER_CUSTOM_REMOTE_PATH,
        }
        for p in self._providers_for_transfer():
            if p.enabled:
                items[f"ext:{p.provider_id}"] = p.remote_path
        return items

    def _pending_units(self):
        for unit, path in self._unit_local_paths():
            if path.exists():
                digest = self._unit_content_hash(unit, path)
                if digest and digest != self._content_hashes.get(unit):
                    yield unit

    def _mark_pending_uploads(self) -> bool:
        pending = list(self._pending_units())
        for unit in pending:
            if unit == "app.config":
                self._config_dirty = True
            elif unit == "user-custom":
                self._custom_dirty = True
            else:
                self._ext_dirty[unit.removeprefix("ext:")] = True
        return bool(pending)

    def _has_dirty_units(self) -> bool:
        """Return whether a currently transferable unit needs an upload."""
        if self._config_dirty or self._custom_dirty:
            return True
        return any(self._ext_dirty.get(provider.provider_id, False) for provider in self._providers_for_transfer())

    def _poll_remote_changes(self) -> None:
        """主线程定时器回调：满足条件时起后台线程做一次远端比对"""
        if self._state == "disabled" or not self._initial_sync_completed:
            return
        if self._poll_busy or self._upload_lock.locked():
            return
        if time.time() < self._suppress_until:
            return
        self._poll_busy = True
        t = threading.Thread(target=self._poll_worker, daemon=True)
        t.start()

    def _remote_is_current(self, unit: str, sha: str) -> bool:
        if sha != self._get_cached_remote_sha(unit):
            return False
        if unit.startswith("ext:file:"):
            adapter = _file_adapter(unit)
            return (self._config_path.parent / adapter.local_file).is_file() and (
                self._sync_base_dir / adapter.base_name
            ).is_file()
        return True

    def _poll_worker(self) -> None:
        try:
            if self._mark_pending_uploads():
                self._schedule_upload_retry()
                logger.debug("[ConfigSync] 本地有未同步改动，本轮跳过远端拉取（交由上传冲突合并处理）")
                return
            shas = self._list_remote_dir_shas()
            if not shas:
                return
            changed = [
                unit
                for unit, path in self._unit_remote_paths().items()
                if shas.get(path) and not self._remote_is_current(unit, shas[path])
            ]
            if not changed:
                return
            logger.info(f"[ConfigSync] 检测到云端更新: {changed}，开始合并下载")
            if self._do_download():
                if self._state == "error":
                    self._set_state("idle")
                    self.syncDone.emit(True, "云同步已恢复")
            else:
                self._set_state("error")
                self.syncDone.emit(False, "云同步下载未完成，下次轮询将重试")
        except Exception as e:
            logger.debug(f"[ConfigSync] 远端轮询异常: {e}")
        finally:
            self._poll_busy = False

    def _get_http_client(self) -> httpx.Client:
        """同步链路共享的 HTTP 客户端（懒建，线程安全）。

        [PERF] 下载/轮询链路此前每个请求新建 client：一次下载流程至少 5 次
        （app.config 查 sha + 读内容、user-custom 查存在 + 查 sha + 读内容，
        每个 provider 再 3 次），每次都是一轮完整 TCP+TLS 握手（远端
        ~100-300ms）。上传路径早已共享单一 client，下载侧补齐。
        """
        client = self._http_client
        if client is not None:
            return client
        with self._http_client_lock:
            if self._http_client is None:
                self._http_client = httpx.Client(timeout=httpx.Timeout(30.0))
            return self._http_client

    def _close_http_client(self) -> None:
        """关闭共享 client（disable/解绑时调用；close 在锁外执行避免阻塞建连）。"""
        with self._http_client_lock:
            client, self._http_client = self._http_client, None
        if client is None:
            return
        try:
            client.close()
        except Exception as e:  # noqa: BLE001 — 关闭失败不影响收尾
            logger.debug(f"[ConfigSync] 关闭 HTTP 客户端失败: {e}")

    def _list_remote_dir_shas(self) -> Dict[str, str]:
        return {p: version for p in self._unit_remote_paths().values() if (version := self._drive.stat(p))}

    def _do_download(self) -> bool:
        if not self._upload_lock.acquire(blocking=False):
            return False
        try:
            return self._download_units()
        finally:
            self._upload_lock.release()

    def _download_units(self) -> bool:
        """从远端下载配置和 user-custom 插件，覆盖本地（SHA 未变则跳过）"""
        if not self._drive:
            return False

        results: list[bool] = []
        # 本次下载是否真的拉取了新 app.config（决定下载完成后是否需要触发主题注册 + 配置重载）。
        # 主题注册时序修复：app.config 里可能引用自定义主题（由 user-custom 插件提供），而
        # user-custom 是在 app.config 之后才下载解压的。若在 app.config 刚下载完就立即在主线程
        # 重载 Settings，ui_theme_style.value 写入时主题可能尚未注册，会被
        # OptionsValidator.correct() 静默重置为默认主题（options[0]），导致自定义主题丢失。
        # 因此把 Settings 重载延后到下面所有步骤（含 user-custom 解压落地）完成后统一触发。
        downloaded_config = False
        custom_downloaded = False
        try:
            # ★ 进入下载立即取消防抖计时，防止之前 watch 事件的残留防抖与下载流程并发
            if self._debounce_timer:
                self._debounce_timer.stop()
            # ★ 设 30s 抑制窗口，覆盖下载写盘 + Settings.load 级联效应的全过程
            self._suppress_until = time.time() + 30.0

            # 🚀 P5e：同步 ChatBackend watcher 抑制窗口（35s 覆盖 30s 下载+应用 + 余量）。
            # 下载解压 user-custom 会触发 backend 独立 watchfiles 线程 → 热重载链
            # （rescan + agents 重载 + reload_all_commands + LSP + plugin_changed 广播，
            # 2.5-4s）与本方法下方 Settings 应用链叠加阻塞主线程。抑制窗口内 watcher
            # 跳过 user-custom 变更并标记 pending，下载完成后由
            # _reload_settings_on_main_thread 末尾合并触发一次 reload_plugin_subsystems。
            try:
                from ..dependencies import extensions_host

                extensions_host.PluginHostService.suppress_watcher_for_sync(35.0)
            except Exception:
                pass

            # ── 1. app.config：必须成功，否则整个下载失败 ──
            # app.config 是核心配置，下载失败意味着本地配置未同步，后续不允许上传覆盖远端。
            # 其余同步项依赖 app.config 的上下文，单独成功无意义。
            try:
                remote_config_sha = self._get_remote_file_sha(REMOTE_PATH)
                if remote_config_sha and remote_config_sha == self._config_remote_sha:
                    logger.debug("[ConfigSync] 远端 app.config 未变化，跳过下载")
                    results.append(True)
                else:
                    if self._download_config_merge():
                        # [PERF] Settings 不在此处主线程重载，避免大量 valueChanged 信号
                        # 从非主线程发射到主线程收集队列引起 UI 卡顿；也不在 app.config
                        # 单一下载完成后立即触发，延后到本次下载全部完成（user-custom 解压
                        # 落地）后由下方统一 `_reloadSettings.emit()` 桥接到主线程执行。
                        # 见函数头 downloaded_config 注释：确保主题先注册再恢复，避免回退。
                        logger.info("[ConfigSync] app.config 已下载，延后到所有下载完成后重载 Settings")
                        downloaded_config = True
                        results.append(True)
                    else:
                        logger.error("[ConfigSync] app.config 下载失败，中止后续下载")
                        return False
            except Exception as e:
                logger.error(f"[ConfigSync] app.config 下载异常: {e}")
                return False

            # ── 2. user-custom：独立下载（可能很大，失败不影响 app.config） ──
            try:
                rc = self._check_remote_file(USER_CUSTOM_REMOTE_PATH)
                if rc is True:
                    remote_custom_sha = self._get_remote_file_sha(USER_CUSTOM_REMOTE_PATH)
                    if remote_custom_sha and remote_custom_sha == self._custom_remote_sha:
                        logger.debug("[ConfigSync] 远端 user-custom 未变化，跳过下载")
                        results.append(True)
                    else:
                        ok = self._download_user_custom_merge()
                        if ok:
                            logger.debug("[ConfigSync] user-custom 已恢复")
                            custom_downloaded = True
                        else:
                            logger.warning("[ConfigSync] user-custom 恢复失败")
                        results.append(ok)
                elif rc is None:
                    logger.warning("[ConfigSync] 无法确认远端 user-custom 状态，跳过")
                    results.append(False)
                else:
                    # rc is False: 远端没有 user-custom
                    results.append(True)
            except Exception as e:
                logger.error(f"[ConfigSync] user-custom 下载异常: {e}")
                results.append(False)

            # ── 3. 下载插件同步内容 ──
            # 插件注册的业务目录（如 assistant_hub 助手信息/记忆），远端有则
            # 下载解压恢复；失败只影响该 provider，不否定 app.config 恢复。
            for provider in self._providers_for_transfer():
                if not provider.enabled:
                    continue
                provider_id = provider.provider_id
                try:
                    rc = self._check_remote_file(provider.remote_path)
                    if rc is True:
                        remote_ext_sha = self._get_remote_file_sha(provider.remote_path)
                        if remote_ext_sha and self._remote_is_current(f"ext:{provider_id}", remote_ext_sha):
                            logger.debug(f"[ConfigSync] 远端 {provider_id} 未变化，跳过下载")
                            results.append(True)
                        else:
                            ok = self._download_provider_merge(provider)
                            if ok:
                                logger.debug(f"[ConfigSync] {provider_id} 已恢复")
                            else:
                                logger.warning(f"[ConfigSync] {provider_id} 恢复失败")
                            results.append(ok)
                    elif rc is None:
                        logger.warning(f"[ConfigSync] 无法确认远端 {provider_id} 状态，跳过")
                        results.append(False)
                    else:
                        # rc is False: 远端没有该 provider
                        results.append(True)
                except Exception as e:
                    logger.error(f"[ConfigSync] {provider_id} 下载异常: {e}")
                    results.append(False)

            complete = all(results)
            if complete and self._mark_pending_uploads():
                self._schedule_upload_retry()

            # 本次拉取了新 app.config → 在所有下载（含 user-custom 解压落地）完成后，
            # 才在主线程统一重载 Settings + 注册主题。确保自定义主题先注册再恢复，
            # 避免 _reload_settings_on_main_thread 写 ui_theme_style 时被 OptionsValidator
            # 因主题未注册而静默重置为默认主题。load 完成后自动发射 syncDone。
            if downloaded_config and complete:
                self._pending_sync_message = "配置与用户插件已从云端恢复"
            if custom_downloaded:
                # 只有解开 user-custom 才可能产生插件变更：给随后的 Settings 重载
                # 开一个消费 watcher pending 的时间窗（重载在主线程异步执行）。
                self._plugin_reload_window_until = time.time() + 10.0
            if downloaded_config or custom_downloaded:
                # 🚀 P5e：user-custom 有更新（无论 app.config 是否变化）都桥接主线程，
                # 以便消费 watcher 抑制期 pending（合并插件重载）。app.config 未变时
                # diff 短路（#4e）使 Settings 重载开销极小。
                self._reloadSettings.emit()

            return complete
        except Exception as e:
            logger.error(f"[ConfigSync] 下载异常: {e}")
            return False

    def _download_file(self, remote_path: str, local_path: Path, label: str = "") -> bool:
        """通用下载：从远端下载文件到本地"""
        tag = label or remote_path
        try:
            decoded, remote_sha = self._read_remote_bytes(remote_path)
            if decoded is None:
                return False
            if label == "app.config":
                self._apply_config_merge(decoded)
                return True
            local_path.parent.mkdir(parents=True, exist_ok=True)
            local_path.write_bytes(decoded)
            logger.info(f"[ConfigSync] {tag} 已下载到本地")

            # 缓存远端 SHA，避免下次重复下载
            if remote_sha:
                if label == "app.config":
                    self._config_remote_sha = remote_sha
                elif label == "user-custom":
                    self._custom_remote_sha = remote_sha
                elif label.startswith("ext:"):
                    # ext:<provider_id> → 按 provider_id 记录
                    pid = label.split(":", 1)[1]
                    self._ext_remote_sha[pid] = remote_sha
                self._save_sha_cache()

            return True
        except Exception as e:
            logger.error(f"[ConfigSync] {tag} 下载异常: {e}")
            return False

    def _arm_suppression_failsafe(self) -> None:
        """同步线程也可调度，回调始终在主循环执行，避免写盘保护无法解除。"""
        dispatch.call_later(self.SUPPRESSION_FAILSAFE_MS, self._release_save_suppression)

    def _release_save_suppression(self) -> None:
        """解除合并期间的写盘保护（幂等，正常路径与超时兜底都调用）。

        置位时长超兜底窗口（SUPPRESSION_FAILSAFE_MS）才解除说明重载链异常
        迟滞（或此前版本兜底失效残留），升级 WARNING 供观测；正常路径（重载链
        finally）应在数秒内复位，INFO 记录。
        """
        try:
            from ..dependencies import base_settings

            inst = base_settings()
        except Exception:
            return
        since = getattr(inst, "_suppress_since", None)
        elapsed = None
        if since is not None:
            try:
                elapsed = time.monotonic() - float(since)
            except (TypeError, ValueError):
                elapsed = None
            inst._suppress_since = None
        if getattr(inst, "_suppress_save_reason", "") == "sync-merge-pending-reload":
            inst._suppress_save_reason = ""
            if elapsed is None:
                logger.info("[ConfigSync] 合并写盘保护已解除")
            elif elapsed > self.SUPPRESSION_FAILSAFE_MS / 1000:
                logger.warning(
                    f"[ConfigSync] 合并写盘保护置位 {elapsed:.0f}s 才解除（超兜底窗口，"
                    "重载链可能未走 finally）"
                )
            else:
                logger.info(f"[ConfigSync] 合并写盘保护已解除（置位 {elapsed:.1f}s）")

    def _download_user_custom_merge(self) -> bool:
        """拉远端 user-custom zip → 三方合并到本地目录。

        与旧实现的本质区别：旧版先把本地目录整体移走，解压远端后直接删除回滚
        备份，任何「本地独有 / 本地更新」的文件都被永久丢弃。现在按 base 三方
        合并，本地改过或双方都改的文件都保留，远端版本另存冲突副本。
        """
        content, sha = self._read_remote_bytes(USER_CUSTOM_REMOTE_PATH)
        if content is None:
            logger.error("[ConfigSync] user-custom 下载失败")
            return False
        self._user_custom_path.mkdir(parents=True, exist_ok=True)
        remote_manifest = self._apply_dir_merge("user-custom", self._user_custom_path, content, "")
        if remote_manifest is None:
            return False
        # 下载路径也会产生冲突（本地改过 + 云端也改过），同样要把对方版本归档到远端
        self._flush_conflict_archive()
        if sha:
            self._set_cached_remote_sha("user-custom", sha)
        self._content_hashes["user-custom"] = fp.manifest_digest(remote_manifest)
        self._save_sha_cache()
        logger.info("[ConfigSync] user-custom 已合并")
        return True

    def _download_config_merge(self) -> bool:
        """拉远端 app.config → key 级三方合并写回本地（凭证/密钥保留本机值）。"""
        content, sha = self._read_remote_bytes(REMOTE_PATH)
        if content is None:
            logger.error("[ConfigSync] app.config 下载失败")
            return False
        # 本机没有合并基准（解绑重绑 / 新机首次绑定）→ 云端权威，
        # 本地 pre_bind 快照不得反向覆盖云端
        self._apply_config_merge(content, remote_authority=not self._has_merge_base("app.config"))
        if sha:
            self._set_cached_remote_sha("app.config", sha)
        # base 内容指纹取远端那份（业务口径，本地独有改动保持未上传态，下次上传收敛）
        try:
            _biz = self._config_business_hash(json.loads(content.decode("utf-8")))
        except Exception:
            _biz = None
        self._content_hashes["app.config"] = _biz or fp.sha256_bytes(content)
        self._save_sha_cache()
        logger.info("[ConfigSync] app.config 已合并")
        return True

    def _apply_file_merge(
        self, unit: str, local_path: Path, content: bytes, sha: Optional[str], adapter: SyncFileAdapter
    ) -> None:
        base_path = self._sync_base_dir / adapter.base_name
        if base_path.exists():
            base = base_path.read_bytes()
        elif sha and sha == self._get_cached_remote_sha(unit):
            base = content
        else:
            base = None
        adapter.apply_remote(local_path, content, base)
        _replace_bytes(base_path, content)

    # ── SHA 缓存持久化 ───────────────────────────────────

    def _providers_for_transfer(self) -> List[SyncContentProvider]:
        providers = list_sync_content_providers()
        for provider in providers:
            legacy_key = getattr(provider.file_adapter, "legacy_sha_key", None)
            if not legacy_key:
                continue
            pid = provider.provider_id
            old_unit = pid.removeprefix("file:")
            unit = f"ext:{pid}"
            if old_sha := self._legacy_file_shas.pop(legacy_key, None):
                self._ext_remote_sha.setdefault(pid, old_sha)
            if old_hash := self._content_hashes.pop(old_unit, None):
                self._content_hashes.setdefault(unit, old_hash)
            if old_unit in self._merge_bases:
                self._merge_bases.add(unit)
                self._merge_bases.discard(old_unit)
        return providers

    def _load_sha_cache(self):
        """从磁盘加载持久化的同步状态（兼容 v1 旧格式）"""
        try:
            if self._sha_cache_path.exists():
                data = json.loads(self._sha_cache_path.read_text(encoding="utf-8"))
                self._config_remote_sha = data.get("config_sha") or None
                self._custom_remote_sha = data.get("custom_sha") or None
                ext_data = data.get("ext_shas") or {}
                if isinstance(ext_data, dict):
                    self._ext_remote_sha = {str(k): str(v) for k, v in ext_data.items() if v}
                # v2：内容指纹（缺省空集 = 下次上传前不做短路，行为等同旧版）
                hashes = data.get("content_hashes") or {}
                if isinstance(hashes, dict):
                    self._content_hashes = {str(k): str(v) for k, v in hashes.items() if v}
                self._device_tag = str(data.get("device_tag") or "")
                bases = data.get("merge_bases") or []
                if isinstance(bases, list):
                    self._merge_bases = {str(b) for b in bases if b}
                # 插件可能晚于同步服务加载。保留未认领的旧缓存，直到插件参与传输。
                self._legacy_file_shas = {
                    k: v for k, v in data.items()
                    if k.endswith("_sha") and k not in {"config_sha", "custom_sha"} and isinstance(v, str)
                }
                self._providers_for_transfer()
                logger.debug(
                    f"[ConfigSync] 同步状态已加载: config={self._config_remote_sha[:12] if self._config_remote_sha else None}..."
                )
        except Exception as e:
            logger.warning(f"[ConfigSync] SHA 缓存加载失败: {e}")
        if not self._device_tag:
            self._device_tag = self._new_device_tag()

    @staticmethod
    def _new_device_tag() -> str:
        """生成设备标识（冲突副本命名用）：主机名前缀 + 随机后缀，避免同名机器碰撞"""
        try:
            import socket
            import re as _re

            host = _re.sub(r"[^a-z0-9]", "", socket.gethostname().lower())[:6] or "dev"
        except Exception:
            host = "dev"
        return f"{host}-{uuid.uuid4().hex[:4]}"

    def _save_sha_cache(self):
        """持久化当前远端 SHA + 内容指纹到磁盘"""
        try:
            data: dict = dict(self._legacy_file_shas)
            if self._config_remote_sha:
                data["config_sha"] = self._config_remote_sha
            if self._custom_remote_sha:
                data["custom_sha"] = self._custom_remote_sha
            if self._ext_remote_sha:
                data["ext_shas"] = dict(self._ext_remote_sha)
            if self._content_hashes:
                data["content_hashes"] = dict(self._content_hashes)
            if self._device_tag:
                data["device_tag"] = self._device_tag
            if self._merge_bases:
                data["merge_bases"] = sorted(self._merge_bases)
            data["state_version"] = 2
            # 原子写：半截 JSON 会让下次启动 _load_sha_cache 解析失败、状态归零，
            # _merge_bases 丢失后被判「新机首次同步」→ 云端权威覆盖本地配置。
            # 与 _replace_bytes 承载的合并基准同款风险，统一走原子替换。
            _replace_bytes(
                self._sha_cache_path,
                json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8"),
            )
        except Exception as e:
            logger.warning(f"[ConfigSync] SHA 缓存持久化失败: {e}")

    # ── 辅助 ──────────────────────────────────────────────


def auto_enable_if_bound(svc=None) -> bool:
    return bool((svc or ConfigSyncService.get_instance()).resume_if_bound())
