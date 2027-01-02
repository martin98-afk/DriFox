import glob
import os
import platform
import plistlib
import subprocess
import tempfile
import threading
import time
import weakref

from loguru import logger
from PyQt5.QtCore import pyqtSignal
from PyQt5.QtWidgets import QApplication, QWidget
from .qt.info_bar import InfoBar, InfoBarPosition

from .dependencies import update_proxy as _update_proxy_service
from .dependencies import base_settings
from .dependencies import base_resources


class UpdateChecker(QWidget):
    """更新检查器：发现新版本时广播给左下角下载按钮，点击后下载安装"""
    finished = pyqtSignal(object)  # 供外部监听检查结果
    error = pyqtSignal(str)  # 供外部监听错误
    # 「发现可用更新」广播：dict(version/release)，无更新时为 None。
    # 左下角（系统设置左侧）据此显示/隐藏下载按钮（不弹 InfoBar、不自动下载）。
    update_available_changed = pyqtSignal(object)
    # 下载进度（0~100，DownloadThread 透传）→ 左下角下载按钮画圆环进度
    download_progress = pyqtSignal(int)
    download_state_changed = pyqtSignal(object)
    # 下载/安装失败：左下角下载按钮复位回可点击态（错误条另行弹出）
    download_failed = pyqtSignal(str)
    # 安装线程 → 主线程信号（N2 后台安装链）：安装线程禁碰任何 Qt UI API
    _install_finished = pyqtSignal()  # 安装完成，请求主线程退出
    _install_failed = pyqtSignal(str)  # 安装失败，回主线程弹错误条
    # 退出兜底 join 安装线程的超时（秒），短超时兜底消除半成品安装风险
    _INSTALL_JOIN_TIMEOUT = 10
    _instance = None
    _initialized = False

    def __new__(cls, parent=None):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self, parent=None):
        super().__init__(parent)
        if self._initialized:
            # 使用 weakref 存储 parent，避免循环引用导致 C++ 对象被删除
            self._parent_ref = weakref.ref(parent) if parent else None
            return
        self._initialized = True
        self._parent_ref = weakref.ref(parent) if parent else None
        self.cfg = base_settings()

        # --- 修复报错：初始化 AsyncUpdateChecker 依赖的属性 ---
        self.platform = self.cfg.patch_platform.value
        self.repo = self.cfg.github_repo
        self.token = self.cfg.github_token.value
        self.current_version = self.cfg.current_version
        # -----------------------------------------------

        self.download_thread = None
        self.installer_path = None
        self._available_state = None  # {"version", "release"}：检查到的新版本
        self._last_download_progress = -1
        self._download_cancel_requested = False
        self._download_revision = 0
        self._download_version = ""
        # N2 后台安装链状态（macOS 安装线程句柄与「已启动」标志）
        self._install_thread = None
        self._installer_started = False
        # 信号是否已 connect（失败重试会再次进入 _start_macos_install，
        # connect 同一 bound method 不去重，须防单次 emit 触发多次槽）
        self._signals_connected = False

    @classmethod
    def get_instance(cls, parent=None):
        """获取单例实例"""
        # 检查旧实例是否仍然有效（C++ 对象未被删除）
        if cls._instance is not None:
            # 通过尝试获取 parent 来判断实例是否有效
            try:
                if cls._instance.parent() is not None or cls._instance._parent_ref is not None:
                    pass  # 实例有效，可以复用
            except Exception:
                # 实例已失效，重置为 None
                cls._instance = None

        if cls._instance is None:
            cls._instance = cls(parent)
        elif parent is not None:
            cls._instance._parent_ref = weakref.ref(parent)

        return cls._instance

    def parent_widget(self):
        """安全获取父窗口"""
        if self._parent_ref is not None:
            parent = self._parent_ref()
            if parent is not None:
                return parent
        return super().parent()

    def check_update(self, silent=False):
        """检查更新入口

        Args:
            silent: 启动时静默检查，失败只记日志。手动检查时显示检查结果。
        """
        # 安全检查：确保 parent 仍然有效（C++ 对象未删除）
        parent = self.parent_widget()
        if parent is None:
            return

        self.async_checker = base_resources.AsyncUpdateChecker(self)
        # 当前版本本身是预发布版时自动拉 beta 列表：
        # /releases/latest 恒不返回 prerelease，beta 用户不开开关就永远看不到
        # 同类更新（如 b3 → b4）。
        allow_beta = self.cfg.allow_beta_update.value or _is_prerelease(self.current_version)
        self.async_checker.allow_beta = allow_beta
        # 启动检查可能在手动检查之后才返回，提示策略跟随各自的请求。
        request = self._check_revision = getattr(self, "_check_revision", 0) + 1
        self.async_checker.check_finished.connect(lambda release: self._on_check_finished(release, silent, request))
        if silent:
            self.async_checker.error.connect(lambda msg: logger.warning("[更新] 自动检查失败：{}", msg))
        else:
            self.async_checker.error.connect(lambda msg: self.create_errorbar("检查更新失败", msg))
        self.async_checker.start()

    def _on_check_finished(self, latest_release, silent=False, request=None):
        """异步请求完成回调"""
        # 通知外部监听者
        self.finished.emit(latest_release)
        if latest_release:
            latest_version = (latest_release.get("tag_name") or "").lstrip("vV")
            if not latest_version:
                return
            newer = self._compare_versions(latest_version, self.current_version) > 0
            if request is not None:
                last = getattr(self, "_last_successful_check", 0)
                if request < last:
                    # 迟到的检查仍可发现更高版本，但不能清除或降级已经展示的版本。
                    current = (self._available_state or {}).get("version", self.current_version)
                    if self._compare_versions(latest_version, current) <= 0:
                        return
                self._last_successful_check = max(request, last)
            if newer:
                # 发现新版本：不弹底部 InfoBar，广播给左下角下载按钮（点击才下载安装）
                self._available_state = {
                    "version": latest_version,
                    "release": latest_release,
                }
                self.update_available_changed.emit(self.get_available_update())
                return
            if self._available_state is not None:
                self._available_state = None
                self.update_available_changed.emit(None)
            if not silent:
                # 手动触发且已是最新 → 弹 InfoBar 告知用户
                parent = self.parent_widget() or self
                InfoBar.success(
                    title="已是最新版本",
                    content=f"当前版本 {self.current_version} 已是最新",
                    position=InfoBarPosition.BOTTOM,
                    duration=3000,
                    parent=parent,
                ).show()

    # ── 下载入口（左下角系统设置左侧的下载按钮触发）────────────────
    def get_available_update(self):
        """当前检查到的新版本（None 表示没有）"""
        return dict(self._available_state) if self._available_state else None

    def get_download_state(self) -> dict:
        if self.download_thread is not None:
            status = "cancelling" if getattr(self, "_download_cancel_requested", False) else "downloading"
        elif self._installer_started:
            status = "installing"
        else:
            status = "idle"
        return {
            "status": status, "version": getattr(self, "_download_version", ""),
            "progress": max(0, self._last_download_progress),
        }

    def _emit_download_state(self):
        self.download_state_changed.emit(self.get_download_state())

    def cancel_download(self) -> bool:
        """只取消尚未进入安装的当前下载；请求停传后等唯一终态再允许重试。"""
        job = self.download_thread
        if job is None or getattr(self, "_download_cancel_requested", False) or self._installer_started:
            return False
        self._download_cancel_requested = True
        self._emit_download_state()
        job.requestInterruption()
        return True

    def _is_current_download(self, revision) -> bool:
        return revision is None or (self.download_thread is not None and revision == getattr(self, "_download_revision", 0))

    def download_available_update(self) -> bool:
        """下载并安装已发现的更新（左下角下载按钮入口）

        下载进度经 download_progress 广播给按钮画圆环，不弹进度对话框。

        Returns:
            True 表示已启动下载
        """
        state = self._available_state
        if not state or not state.get("release"):
            return False
        # 工作线程可能已经退出，排队中的完成信号仍要消费本次的安装路径。
        if self.download_thread is not None:
            return False
        if self._installer_started:
            return False
        try:
            return self._start_download(state["release"])
        except Exception as exc:
            self._handle_download_error(str(exc))
            return False

    # Release 资产命名约定（见 .github/workflows/release.yml 的 variant matrix）：
    #   PyQt5 版 → 无后缀 Drifox-Windows-Setup-v0.6.0.exe（历史文件名，存量旧版靠它更新）
    #   PySide6 版 → 带 -pyside6 后缀
    # 同一 Release 挂两套包，必须按 build_variant 过滤；跨绑定覆盖安装会让 _internal 里
    # Qt5 / Qt6 动态库混杂，启动即崩。
    _PYSIDE6_MARK = "pyside6"

    def _pick_asset(self, assets, system):
        """按当前平台与构建变体挑选安装包。

        变体无命中时退回本平台第一个包：历史 Release 只有无后缀的 PyQt5 包，
        PySide6 版在旧 Release 上找不到对应资产时不该让更新链彻底断掉。
        """
        if system not in ("darwin", "windows"):
            return None
        ext = ".dmg" if system == "darwin" else ".exe"
        want_pyside = getattr(self.cfg, "build_variant", "pyqt5") == self._PYSIDE6_MARK
        fallback = None
        for asset in assets:
            if not isinstance(asset, dict) or not isinstance(asset.get("name"), str):
                continue
            name = asset["name"].lower()
            if not name.endswith(ext):
                continue
            if fallback is None:
                fallback = asset
            if want_pyside == (self._PYSIDE6_MARK in name):
                return asset
        return fallback

    def _on_download_progress(self, value: int, revision=None):
        """旧下载迟到的回执不能更新重试后的进度，取消后不再推进进度。"""
        if not self._is_current_download(revision) or getattr(self, "_download_cancel_requested", False):
            return
        if value == self._last_download_progress:
            return
        self._last_download_progress = value
        self.download_progress.emit(value)

    def _start_download(self, latest_release):
        """下载并安装新版本。"""
        assets = latest_release.get("assets") or []
        system = platform.system().lower()
        asset = self._pick_asset(
            [item for item in assets if isinstance(item, dict) and item.get("browser_download_url")], system
        )
        if not asset:
            self._handle_download_error("未找到可用的安装程序，请前往 Release 手动下载")
            return False
        update_url = asset["browser_download_url"]
        exe_name = asset["name"]

        # 加速前缀只作用于下载链路（检查更新已直连完成，此处拿到的是原始资产 URL）
        # exe_name 保持原始名，不受前缀影响：改写过的是请求 URL，落盘名要干净
        download_url = _update_proxy_service.rewrite_url(update_url)

        # 下载到临时目录
        self.installer_path = os.path.join(tempfile.gettempdir(), exe_name)

        self._last_download_progress = -1
        self._download_cancel_requested = False
        self._download_version = str((self._available_state or {}).get("version") or "")
        self._download_revision = getattr(self, "_download_revision", 0) + 1
        revision = self._download_revision
        self.download_thread = base_resources.DownloadThread(download_url, self.installer_path, self.token)
        if isinstance(asset.get("size"), int) and asset["size"] > 0:
            self.download_thread.expected_size = asset["size"]
        self.download_thread.progress_signal.connect(lambda value: self._on_download_progress(value, revision))
        self.download_thread.finished_signal.connect(lambda *_: self._handle_download_finished(revision))
        self.download_thread.error_signal.connect(lambda error: self._handle_download_error(error, revision))
        self.download_thread.canceled_signal.connect(lambda: self._handle_download_canceled(revision))
        self._emit_download_state()
        self.download_thread.start()
        return True

    def _handle_download_canceled(self, revision=None):
        if not self._is_current_download(revision):
            return
        self.download_thread = None
        self._download_cancel_requested = False
        self._last_download_progress = -1
        self._emit_download_state()
        self.download_failed.emit("已取消下载")

    # ------------------------------------------------------------------
    # 全量更新
    # ------------------------------------------------------------------

    def _handle_download_finished(self, revision=None):
        """下载完成：只有未取消且属于当前尝试才进入安装。"""
        if not self._is_current_download(revision):
            return
        if getattr(self, "_download_cancel_requested", False):
            # 完整包已落盘但终态尚在 UI 队列时，用户仍有权阻止自动安装。
            self._handle_download_canceled(revision)
            return
        self.download_thread = None
        if platform.system().lower() == "darwin":
            # N2 性能优化：macOS 安装链含多个同步 subprocess（hdiutil/ditto 全量拷贝
            # .app 可达数十秒），移入后台线程，主线程零阻塞只管进度条文案。
            # Windows 保持同步路径（Popen + DETACHED_PROCESS 毫秒级返回，无线程必要）
            self._start_macos_install()
        else:
            self._installer_started = True
            self._emit_download_state()
            self._run_installer()

    def _start_macos_install(self):
        """启动 macOS 后台安装线程（主线程立即返回，UI 保持响应）

        双实例容忍依据（评审必改④）：单实例锁默认关闭（plugins/foundation/utils/config.py:844
        EnableSingleInstance 默认 False），装完 quit 与旧进程退出的共存窗口拉长
        无害；SQLite WAL + config 三方合并（commit c5df538cd）兜底数据一致。
        """
        if self._install_thread is not None:
            # 防重复启动：同一时刻只允许一个安装线程存在
            return
        # 信号只连一次：失败重试会再次进入本方法，重复 connect 会让单次 emit 触发多次槽
        if not self._signals_connected:
            self._install_finished.connect(self._on_install_finished)
            self._install_failed.connect(self._on_install_failed)
            QApplication.instance().aboutToQuit.connect(self._on_about_to_quit_guard)
            self._signals_connected = True
        self._installer_started = True
        self._emit_download_state()
        try:
            self._install_thread = threading.Thread(
                target=self._macos_install_worker, name="macos-installer", daemon=False
            )
            self._install_thread.start()
        except Exception as exc:
            self._on_install_failed(str(exc))

    def _macos_install_worker(self):
        """安装线程主体：只碰 subprocess/glob/plistlib/os/time，禁任何 Qt UI API"""
        try:
            self._run_macos_upgrade()
            self._install_finished.emit()
        except Exception as e:
            # 评审必改①：错误不在线程内碰 create_errorbar（Qt UI），信号回主线程弹
            self._install_failed.emit(str(e))

    def _on_install_finished(self):
        """安装完成（主线程槽）：请求退出事件循环"""
        QApplication.quit()

    def _on_install_failed(self, msg):
        """安装失败（主线程槽）：弹错误条并复位下载按钮，应用继续运行"""
        # 重置安装状态，允许失败后重新下载再装（原同步版本失败后可重试；
        # 不重置会让 _start_macos_install 的防重复守卫吞掉重试）
        self._install_thread = None
        self._installer_started = False
        self._emit_download_state()
        self.download_failed.emit(str(msg))
        self.create_errorbar("启动失败", msg)

    def _on_about_to_quit_guard(self):
        """事件循环退出兜底（评审必改②）：join 安装线程后仍 os._exit(0)

        不裸删 os._exit：维持「退出尽量快」旧语义，规避 QtWebEngine teardown
        挂起与双实例窗口拉长；join 短超时兜底消除「硬杀时安装线程还在 ditto
        拷贝半路留半成品 .app」的风险（超时后仍退出，快语义优先）。
        """
        if not self._installer_started:
            return
        thread = self._install_thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=self._INSTALL_JOIN_TIMEOUT)
        os._exit(0)

    def _run_installer(self):
        """启动安装（Windows 半静默、macOS 自动升级）"""
        system = platform.system().lower()
        try:
            # 注：darwin 入口已在 _handle_download_finished 分流到 _start_macos_install
            # （后台线程），此分支当前无调用方会走到，保留仅作防御兜底
            if system == "darwin":
                self._run_macos_upgrade()
            else:
                self._run_windows_installer()

            # 立即关闭主程序
            QApplication.quit()
            os._exit(0)
        except Exception as e:
            self._installer_started = False
            self._emit_download_state()
            self.download_failed.emit(str(e))
            self.create_errorbar("启动失败", str(e))

    def _run_windows_installer(self):
        """Windows：一条进度条装完，装完由安装器自动拉起新版本

        参数与 `dist/installer.iss` 配套：
        - `/SILENT`：只显示进度条窗口，跳过向导页与「完成」页，全程零点击、进度可见
          （`/VERYSILENT` 连窗口都没有，用户看不到安装进度，故不用）
        - `/CLOSEAPPLICATIONS`：旧进程若未退干净，由安装器直接结束，避免 [InstallDelete]
          清空 {app} 时因文件占用失败（需 iss 里 `CloseApplications=yes`，已配）
        - 不加 `/SUPPRESSMSGBOXES`：安装出错时保留错误提示，否则静默失败用户无从得知
        - 自动启动不在这里做：iss 的 [Run] 有一条 `skipifnotsilent` 条目，只在静默模式下
          执行，且带 `runasoriginaluser`，不会让新进程继承安装时的管理员权限
        """
        args = [
            self.installer_path,
            "/SILENT",
            "/NORESTART",
            "/SP-",
            "/CLOSEAPPLICATIONS",
            "/LOG=" + os.path.join(tempfile.gettempdir(), "Drifox-Setup.log"),
        ]
        # args 已经是列表，shell=True 多余，去除消除 CWE-78 风险
        subprocess.Popen(
            args,
            shell=False,
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP
            | subprocess.DETACHED_PROCESS,
        )

    def _run_macos_upgrade(self):
        """macOS 自动升级：挂载DMG → 拷贝 .app 到 /Applications → 启动新版本"""
        # 1. 挂载 DMG（输出 plist 格式以便解析挂载点）
        # 注意：不能加 -quiet，否则 stdout 会被关闭导致 -plist 输出为空
        result = subprocess.run(
            ["hdiutil", "attach", "-nobrowse", "-plist", self.installer_path],
            capture_output=True, text=True,
        )
        if result.returncode != 0:
            raise RuntimeError(f"DMG 挂载失败: {result.stderr}")
        if not result.stdout.strip():
            raise RuntimeError("hdiutil 未输出挂载信息（stdout 为空）")

        # 2. 解析 plist 获取挂载点
        plist_data = plistlib.loads(result.stdout.encode())
        mount_point = None
        for entity in plist_data.get("system-entities", []):
            mount_point = entity.get("mount-point")
            if mount_point:
                break

        if not mount_point:
            raise RuntimeError("无法找到 DMG 挂载点")

        # 3. 在挂载卷中找到 .app 并拷贝到 /Applications
        app_bundles = glob.glob(os.path.join(mount_point, "*.app"))
        if not app_bundles:
            raise RuntimeError(f"DMG 挂载卷中未找到 .app: {mount_point}")

        src_app = app_bundles[0]
        dst_app = os.path.join("/Applications", os.path.basename(src_app))

        # 删除旧版本（如果存在）
        if os.path.exists(dst_app):
            subprocess.run(["rm", "-rf", dst_app], check=True)

        # 使用 ditto 拷贝（保留代码签名、资源分支等 macOS 元数据）
        subprocess.run(["ditto", src_app, dst_app], check=True)

        # 去除 quarantine（隔离）属性，避免 Gatekeeper 阻止自动启动
        subprocess.run(
            ["xattr", "-dr", "com.apple.quarantine", dst_app],
            check=False,
            capture_output=True,
        )

        # 4. 卸载 DMG
        subprocess.run(["hdiutil", "detach", "-quiet", mount_point], capture_output=True)

        # 5. 清理临时 DMG 文件
        try:
            os.remove(self.installer_path)
        except OSError:
            pass

        # 6. 启动新版本：使用 open -a 确保可靠启动，无视 quarantine
        subprocess.Popen(["open", "-a", dst_app])
        # 给 LaunchServices 一点时间完成应用启动请求
        time.sleep(0.5)

    def _handle_download_error(self, error_msg, revision=None):
        if not self._is_current_download(revision):
            return
        if getattr(self, "_download_cancel_requested", False):
            self._handle_download_canceled(revision)
            return
        self.download_thread = None
        self._last_download_progress = -1
        self._emit_download_state()
        self.download_failed.emit(str(error_msg))
        self.create_errorbar("下载失败", error_msg)

    def create_errorbar(self, title, content):
        InfoBar.error(
            title,
            content,
            position=InfoBarPosition.BOTTOM,
            duration=2000,
            parent=self.parent_widget() or self,
        )

    def _compare_versions(self, v1, v2):
        """
        改进的版本比对：支持 v0.3.5 > v0.3.5-beta
        规则：如果数字部分相同，有后缀的（预发布版）小于无后缀的（正式版）
        """
        import re

        def key(version):
            match = re.fullmatch(r"v?(\d+(?:\.\d+)*)(.*)", version.strip().lower())
            if not match:
                return (), False, ()
            parts = [int(value) for value in match[1].split(".")]
            while len(parts) > 1 and not parts[-1]:
                parts.pop()
            suffix = match[2].split("+", 1)[0]
            labels = {"alpha": "a", "beta": "b"}
            tokens = tuple(
                (0, int(token)) if token.isdigit() else (1, labels.get(token, token))
                for token in re.findall(r"\d+|[a-z]+", suffix)
            )
            return tuple(parts), not tokens, tokens

        left, right = key(v1), key(v2)
        return (left > right) - (left < right)


def _is_prerelease(version: str) -> bool:
    """判断版本号是否为预发布版（如 0.8.0b3、0.3.5-beta、1.0rc1）。

    正则拆出数字段后剩余后缀非空即为预发布版。
    """
    import re

    match = re.match(r"^v?[\d.]+(.*)", version.strip().lower().split("+", 1)[0])
    return bool(match and match.group(1).strip())
