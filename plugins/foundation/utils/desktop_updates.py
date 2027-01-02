"""更新检查与下载。只允许对本轮检查选定的安装包执行下载或取消。"""

from copy import deepcopy
import os
import platform
import tempfile
import threading
from urllib.parse import urlsplit

from ..infra import dispatch
from . import update_proxy, utils
from .config import Settings


def preferences():
    cfg = Settings.get_instance()
    mode = cfg.update_proxy_mode.value
    return {
        "auto_check_update": bool(cfg.auto_check_update.value),
        "allow_beta_update": bool(cfg.allow_beta_update.value),
        "update_proxy_mode": mode if mode in ("direct", "system", "prefix", "http") else "direct",
        "update_proxy_prefix": str(cfg.update_proxy_prefix.value or ""),
        "update_proxy_url": str(cfg.update_proxy_url.value or ""),
    }


def auto_check_enabled():
    return bool(Settings.get_instance().auto_check_update.value)


def set_update_option(key: str, enabled: bool) -> bool:
    """只接收更新页的两个布尔选项，不对外提供通用配置写入。"""
    if key not in ("auto_check_update", "allow_beta_update") or type(enabled) is not bool:
        raise ValueError("无效的更新设置")
    cfg = Settings.get_instance()
    item = getattr(cfg, key)
    if bool(item.value) != enabled:
        cfg.set(item, enabled, save=True)
    return enabled


def set_mode(mode):
    cfg = Settings.get_instance()
    if mode not in ("direct", "system", "prefix", "http"):
        return False
    if cfg.update_proxy_mode.value != mode:
        cfg.set(cfg.update_proxy_mode, mode, save=True)
    return True


def _address(cfg, mode):
    if mode == "prefix":
        return cfg.update_proxy_prefix
    if mode == "http":
        return cfg.update_proxy_url
    raise ValueError("代理类型无效")


def save_address(mode, text):
    cfg = Settings.get_instance()
    item = _address(cfg, mode)
    address = str(text or "").strip()
    if address:
        ok, message = update_proxy.validate(mode, address)
        if not ok:
            return False, message
    cfg.set(item, address, save=True)
    return True, ""


def test_address(mode, done):
    address = str(_address(Settings.get_instance(), mode).value or "").strip()
    ok, message = update_proxy.validate(mode, address)
    if not ok:
        return False, message

    def run():
        try:
            result = update_proxy.test_connection(mode, address)
        except Exception:
            result = False, "连通性测试失败"
        dispatch.post(lambda: done(*result))

    try:
        threading.Thread(target=run, daemon=True, name="update-proxy-test").start()
    except RuntimeError:
        return False, "无法启动测试"
    return True, ""


def _prepare(asset, progress, finished, failed, cancelled):
    if not asset:
        raise ValueError("未找到可用的安装程序，请前往 Release 手动下载")
    name = asset["name"]
    if any(c in name for c in "/\\:\0") or name in (".", ".."):
        raise ValueError("无效的安装包名称")
    path = os.path.join(tempfile.gettempdir(), name)
    url = update_proxy.rewrite_url(asset["browser_download_url"])
    parsed = urlsplit(url)
    configured_prefix = url != asset["browser_download_url"]
    if not parsed.hostname or parsed.username is not None or (
        parsed.scheme != "https" and not (configured_prefix and parsed.scheme == "http")
    ):
        raise ValueError("无效的安装包地址")
    # 自定义代理前缀和第三方分发地址不接收账户令牌。
    token = ""
    if url == asset["browser_download_url"] and parsed.hostname in ("github.com", "gitcode.com"):
        token = Settings.get_instance().github_token.value
    job = utils.DownloadThread(url, path, token)
    if type(asset.get("size")) is int and asset["size"] > 0:
        job.expected_size = asset["size"]
    job.progress_signal.connect(progress)
    job.finished_signal.connect(finished)
    job.error_signal.connect(failed)
    job.canceled_signal.connect(cancelled)
    return path, job.start, lambda: job.requestInterruption()


class UpdateChecks:
    """每个桌面检查器独立排序。检查完成信号经 dispatch 在界面线程串行交付。"""

    def __init__(self):
        self._request = 0
        self._accepted = 0
        self._offered = ""

    def check(self, finished, available, current, failed):
        """每轮通知原始结果。有效结果另通知可下载版本或已是最新，迟到结果只允许升级。"""
        self._request += 1
        request = self._request
        cfg = Settings.get_instance()
        installed = cfg.current_version
        worker = utils.AsyncUpdateChecker()
        worker.platform = cfg.patch_platform.value
        worker.repo = cfg.github_repo
        worker.token = cfg.github_token.value
        worker.allow_beta = cfg.allow_beta_update.value or is_prerelease(installed)
        variant = getattr(cfg, "build_variant", "pyqt5")

        def received(release):
            # 外部监听者可能改写对象，甚至同步发起下一次检查。广播后再判定请求顺序。
            finished(deepcopy(release))
            tag = release.get("tag_name") if isinstance(release, dict) else None
            version = tag.lstrip("vV") if isinstance(tag, str) else ""
            if not version:
                return
            if request < self._accepted and compare_versions(version, self._offered or installed) <= 0:
                return
            self._accepted = max(request, self._accepted)
            if compare_versions(version, installed) <= 0:
                self._offered = ""
                current(installed)
                return
            self._offered = version
            assets = release.get("assets") or []
            selected = pick_asset(
                [item for item in assets if isinstance(item, dict) and item.get("browser_download_url")],
                platform.system().lower(),
                variant,
            )
            target = dict(selected) if selected else None

            def prepare(progress, done, error, cancelled):
                return _prepare(target, progress, done, error, cancelled)

            available({"version": version, "release": deepcopy(release)}, prepare)

        worker.check_finished.connect(received)
        worker.error.connect(failed)
        worker.start()


def pick_asset(assets, system, variant="pyqt5"):
    """按当前平台与构建变体挑选安装包。

    变体无命中时退回本平台第一个包：历史 Release 只有无后缀的 PyQt5 包，
    PySide6 版在旧 Release 上找不到对应资产时不该让更新链彻底断掉。
    """
    if system not in ("darwin", "windows"):
        return None
    ext = ".dmg" if system == "darwin" else ".exe"
    want_pyside = variant == "pyside6"
    fallback = None
    for asset in assets:
        if not isinstance(asset, dict) or not isinstance(asset.get("name"), str):
            continue
        name = asset["name"].lower()
        if not name.endswith(ext):
            continue
        if fallback is None:
            fallback = asset
        if want_pyside == ("pyside6" in name):
            return asset
    return fallback


def compare_versions(v1, v2):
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


def is_prerelease(version: str) -> bool:
    """判断版本号是否为预发布版（如 0.8.0b3、0.3.5-beta、1.0rc1）。

    正则拆出数字段后剩余后缀非空即为预发布版。
    """
    import re

    match = re.match(r"^v?[\d.]+(.*)", version.strip().lower().split("+", 1)[0])
    return bool(match and match.group(1).strip())
