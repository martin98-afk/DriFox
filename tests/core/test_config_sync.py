# -*- coding: utf-8 -*-
"""
ConfigSyncService 虚拟测试

覆盖所有绑定/解绑/同步/抑制窗口场景，无需真实 Gitee API。
所有 HTTP 调用、文件 I/O、定时器均被 mock。

Run: pytest tests/core/test_config_sync.py -v
"""

import json
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock, PropertyMock, call, patch

import httpx
import pytest
from PySide6.QtCore import QTimer
from qfluentwidgets import Theme
from qfluentwidgets.common.config import (
    BoolValidator,
    ConfigItem,
    EnumSerializer,
    OptionsConfigItem,
    OptionsValidator,
)


# =============================================================================
# Helpers
# =============================================================================


def make_httpx_response(status_code=200, json_data=None, text=""):
    """构造模拟的 httpx.Response"""
    mock = MagicMock(spec=httpx.Response)
    mock.status_code = status_code
    if json_data is not None:
        mock.json.return_value = json_data
    mock.text = text
    return mock


def make_gitee_file_response(content_str: str, sha: str = "abc123"):
    """构造 Gitee API 返回的文件内容响应（base64 编码）"""
    import base64

    return make_httpx_response(
        status_code=200,
        json_data={
            "content": base64.b64encode(content_str.encode("utf-8")).decode("utf-8"),
            "sha": sha,
        },
    )


@pytest.fixture(autouse=True)
def reset_sync_service(tmp_path):
    """每个测试前重置 ConfigSyncService 状态

    注意：_prepare_read_token / _sync_token 会从 Settings 单例读取 token，
    而 self._token 会被其无条件覆盖。因此这里必须把 Settings 内存值也设成
    测试凭证，否则所有依赖读权限的用例都会退化成「本地无 token」。
    """
    from app.core.sync.config_sync import ConfigSyncService
    from app.utils.config import Settings

    cfg = Settings.get_instance()
    cfg.gitee_bound.value = True
    cfg.gitee_user_token.value = "valid_token"
    cfg.gitee_user_owner.value = "test_user"
    # token 未过期：否则 _initial_sync 走「本地刷新并上传」分支，下载路径用例全部失效
    cfg.gitee_token_expires_at.value = time.time() + 3600

    svc = ConfigSyncService.get_instance()
    # 重置所有实例状态
    svc._state = "disabled"
    svc._token = ""
    svc._owner = ""
    svc._config_dirty = False
    svc._custom_dirty = False
    svc._ext_dirty = {}
    svc._config_remote_sha = None
    svc._custom_remote_sha = None
    svc._ext_remote_sha = {}
    svc._initial_sync_completed = False
    svc._suppress_until = 0.0
    svc._suppress_retry_scheduled = False
    svc._debounce_timer = None
    svc._merge_bases = set()
    # 共享 HTTP client 是实例级缓存：不清会在用例间残留上一个 mock
    svc._http_client = None
    # 双开互斥锁落测试临时目录，避免在真实 .drifox/ 留下锁文件；
    # 上一用例若抢过锁先释放，防止同一进程持有导致后续用例误判
    svc._owner_lock.release()
    from app.core.sync.config_sync import _SyncOwnerLock

    svc._owner_lock = _SyncOwnerLock(tmp_path / ".sync_owner.lock")
    svc._owner_blocked_logged = False
    if svc._enable_retry_timer is not None:
        svc._enable_retry_timer.stop()
        svc._enable_retry_timer = None
    # 同步状态与合并基准必须落在测试临时目录，否则会写脏真实 .drifox/
    # （_commit_unit_state / _backup_local_unit 都按这两个路径落盘）
    svc._sha_cache_path = tmp_path / ".sync_shas.json"
    svc._sync_base_dir = tmp_path / "cache" / "sync_base"
    # 停掉 watch 线程
    svc._stop_watching()
    yield svc


# =============================================================================
# 1. _check_remote_file — 远端存在性检查
# =============================================================================


class TestCheckRemoteFile:
    """_check_remote_file 远端文件存在性检查（核心安全守卫）"""

    @pytest.fixture
    def svc(self, reset_sync_service):
        reset_sync_service._token = "valid_token"
        reset_sync_service._owner = "test_user"
        return reset_sync_service

    def test_returns_true_when_200_with_content(self, svc):
        """HTTP 200 + 有 content → True（文件存在）"""
        with patch("httpx.Client") as mock_client_cls:
            mock_client = MagicMock()
            mock_client_cls.return_value = mock_client
            mock_client.get.return_value = make_httpx_response(200, {"content": "abc", "sha": "s1"})
            assert svc._check_remote_file("drifox/app.config") is True

    def test_returns_false_when_404(self, svc):
        """HTTP 404 → False（文件确定不存在）"""
        with patch("httpx.Client") as mock_client_cls:
            mock_client = MagicMock()
            mock_client_cls.return_value = mock_client
            mock_client.get.return_value = make_httpx_response(404)
            assert svc._check_remote_file("drifox/app.config") is False

    def test_401_raises_token_error(self, svc):
        """HTTP 401 → 抛 TokenAuthError（token 失效，区别于网络异常 None）。

        T8A 修复前：401 被当作网络异常返回 None → _initial_sync 发
        "网络异常，无法同步"（不含"已失效"）→ T2a/T2b 关键词过滤拦截 →
        UI 静默无提示。修复后 401 标记为 token 失效，走刷新重试/失效分支。
        """
        from app.core.sync.config_sync import TokenAuthError

        with patch("httpx.Client") as mock_client_cls:
            mock_client = MagicMock()
            mock_client_cls.return_value = mock_client
            mock_client.get.return_value = make_httpx_response(401, text="Unauthorized")
            with pytest.raises(TokenAuthError):
                svc._check_remote_file("drifox/app.config")

    def test_401_with_invalid_token_message_raises(self, svc):
        """非 401 状态码但响应体含 invalid_token 语义 → 同样抛 TokenAuthError"""
        from app.core.sync.config_sync import TokenAuthError

        with patch("httpx.Client") as mock_client_cls:
            mock_client = MagicMock()
            mock_client_cls.return_value = mock_client
            mock_client.get.return_value = make_httpx_response(403, json_data={"message": "invalid_token"})
            with pytest.raises(TokenAuthError):
                svc._check_remote_file("drifox/app.config")

    def test_401_with_expired_message_raises(self, svc):
        """响应体含 'Access token is expired' → 抛 TokenAuthError"""
        from app.core.sync.config_sync import TokenAuthError

        with patch("httpx.Client") as mock_client_cls:
            mock_client = MagicMock()
            mock_client_cls.return_value = mock_client
            mock_client.get.return_value = make_httpx_response(200, json_data={"message": "Access token is expired"})
            # 注意：200 带过期语义 → 走非 200 分支前的 200 处理？不——200 分支先返回
            # content 判断。这里 200 且无 content → False。真正带失效语义的响应
            # 是 401/403 等非 200。此用例验证 message 检测在非 200 分支生效：
            mock_client.get.return_value = make_httpx_response(401, json_data={"message": "Access token is expired"})
            with pytest.raises(TokenAuthError):
                svc._check_remote_file("drifox/app.config")

    def test_returns_none_when_403(self, svc):
        """HTTP 403 → None（权限不足，不确定远端状态；非 token 失效语义）"""
        with patch("httpx.Client") as mock_client_cls:
            mock_client = MagicMock()
            mock_client_cls.return_value = mock_client
            mock_client.get.return_value = make_httpx_response(403, text="Forbidden")
            assert svc._check_remote_file("drifox/app.config") is None

    def test_returns_none_when_500(self, svc):
        """HTTP 500 → None（服务端错误，不确定远端状态）"""
        with patch("httpx.Client") as mock_client_cls:
            mock_client = MagicMock()
            mock_client_cls.return_value = mock_client
            mock_client.get.return_value = make_httpx_response(500)
            assert svc._check_remote_file("drifox/app.config") is None

    def test_returns_none_when_token_empty(self, svc):
        """token 为空 → None"""
        svc._token = ""
        # 实现演进：_check_remote_file 改用 _prepare_read_token 载入 token（不刷新）
        with patch.object(svc, "_prepare_read_token", return_value=False):
            assert svc._check_remote_file("drifox/app.config") is None

    def test_returns_none_when_network_error(self, svc):
        """网络异常 → None"""
        with patch("httpx.Client") as mock_client_cls:
            mock_client = MagicMock()
            mock_client_cls.return_value = mock_client
            mock_client.get.side_effect = httpx.ConnectError("connection refused")
            assert svc._check_remote_file("drifox/app.config") is None

    def test_shared_client_reused_across_requests(self, svc):
        """下载链各请求复用同一 client（一次下载 5~10 次请求只建一个连接池）"""
        with patch("httpx.Client") as mock_client_cls:
            mock_client = MagicMock()
            mock_client_cls.return_value = mock_client
            mock_client.get.return_value = make_httpx_response(200, {"content": "abc", "sha": "s1"})
            svc._check_remote_file("drifox/app.config")
            svc._get_remote_file_sha("drifox/app.config")
            svc._read_remote_bytes("drifox/app.config")
            assert mock_client_cls.call_count == 1, "三次请求不得各建一个 client"
            assert mock_client.get.call_count == 3

    def test_close_http_client_resets_shared_instance(self, svc):
        """关闭共享 client 后下次请求重建（不拿已关闭的连接池）"""
        with patch("httpx.Client") as mock_client_cls:
            first, second = MagicMock(), MagicMock()
            mock_client_cls.side_effect = [first, second]
            first.get.return_value = make_httpx_response(200, {"content": "abc", "sha": "s1"})
            second.get.return_value = make_httpx_response(200, {"content": "abc", "sha": "s1"})
            svc._check_remote_file("drifox/app.config")
            svc._close_http_client()
            first.close.assert_called_once()
            svc._check_remote_file("drifox/app.config")
            assert mock_client_cls.call_count == 2
            assert second.get.call_count == 1


# =============================================================================
# 2. _sync_token — token 同步安全
# =============================================================================


class TestSyncToken:
    """_sync_token token 同步"""

    @pytest.fixture
    def svc(self, reset_sync_service):
        return reset_sync_service

    def test_returns_true_on_valid_token(self, svc):
        """有效 token → 更新 self._token 并返回 True"""
        with patch("app.core.auth.gitee.GiteeOAuthBackend") as mock_backend_cls:
            mock_backend = MagicMock()
            mock_backend_cls.return_value = mock_backend
            mock_backend.is_bound.return_value = True
            mock_backend._ensure_valid_token.return_value = ("new_token", "")

            result = svc._sync_token()
            assert result is True
            assert svc._token == "new_token"

    def test_clears_token_on_refresh_failure(self, svc):
        """刷新失败 → 清空 self._token 并返回 False"""
        svc._token = "old_expired_token"
        with patch("app.core.auth.gitee.GiteeOAuthBackend") as mock_backend_cls:
            mock_backend = MagicMock()
            mock_backend_cls.return_value = mock_backend
            mock_backend.is_bound.return_value = True
            mock_backend._ensure_valid_token.return_value = (None, "refresh failed")

            result = svc._sync_token()
            assert result is False
            assert svc._token == ""  # 不再回退到过期 token

    def test_returns_false_when_not_bound(self, svc):
        """未绑定 → 返回 False"""
        with patch("app.core.auth.gitee.GiteeOAuthBackend") as mock_backend_cls:
            mock_backend = MagicMock()
            mock_backend_cls.return_value = mock_backend
            mock_backend.is_bound.return_value = False

            result = svc._sync_token()
            assert result is False
            assert svc._token == ""

    def test_clears_token_on_exception(self, svc):
        """异常时清空 token（不保留过期 token）"""
        svc._token = "old_token"
        with patch("app.core.auth.gitee.GiteeOAuthBackend") as mock_backend_cls:
            mock_backend = MagicMock()
            mock_backend_cls.return_value = mock_backend
            mock_backend.is_bound.side_effect = RuntimeError("unexpected error")

            result = svc._sync_token()
            assert result is False
            assert svc._token == ""  # 异常时 token 被清空


# =============================================================================
# 3. _do_upload — 上传安全守卫
# =============================================================================


class TestDoUpload:
    """_do_upload 上传逻辑"""

    @pytest.fixture
    def svc(self, reset_sync_service):
        svc = reset_sync_service
        svc._token = "valid_token"
        svc._owner = "test_user"
        svc._initial_sync_completed = True  # 默认已完成初始同步
        svc._config_dirty = True
        svc._config_path = MagicMock()
        svc._config_path.exists.return_value = True
        svc._config_path.read_bytes.return_value = b"config_data"
        svc._user_custom_path = MagicMock()
        svc._user_custom_path.exists.return_value = False  # 跳过 user-custom
        svc._upload_lock = threading.Lock()
        return svc

    def test_blocks_before_initial_sync_complete(self, svc):
        """初始同步未完成 → 禁止上传（不需要 initial_sync 参数时）"""
        svc._initial_sync_completed = False
        assert svc._do_upload() is False

    def test_allows_initial_sync_param(self, svc):
        """initial_sync=True 时绕过初始同步检查"""
        svc._initial_sync_completed = False
        with patch.object(svc, "_upload_unit", return_value=True):
            with patch.object(svc, "_sync_token", return_value=True):
                assert svc._do_upload(initial_sync=True) is True

    def test_allows_upload_after_initial_sync(self, svc):
        """初始同步完成后可正常上传"""
        with patch.object(svc, "_sync_token", return_value=True):
            with patch.object(svc, "_upload_unit", return_value=True):
                assert svc._do_upload() is True

    def test_skips_when_nothing_dirty(self, svc):
        """没有脏标记 → 跳过上传"""
        svc._config_dirty = False
        svc._custom_dirty = False
        svc._ext_dirty = {}
        with patch.object(svc, "_sync_token", return_value=True):
            assert svc._do_upload() is True  # 跳过但返回 True

    def test_returns_false_on_token_invalid(self, svc):
        """token 无效 → 返回 False"""
        with patch.object(svc, "_sync_token", return_value=False):
            assert svc._do_upload() is False

    def test_clears_dirty_flags_before_upload(self, svc):
        """上传前清空脏标记，避免重复触发"""
        with patch.object(svc, "_sync_token", return_value=True):
            with patch.object(svc, "_upload_unit", return_value=True):
                svc._do_upload()
                assert svc._config_dirty is False
                assert svc._custom_dirty is False
                assert not any(svc._ext_dirty.values())

    def test_acquires_lock(self, svc):
        """同时只有一个上传线程能获取锁"""
        svc._upload_lock.acquire()  # 锁已被占用
        with patch.object(svc, "_sync_token", return_value=True):
            assert svc._do_upload() is False  # 获取锁失败 → 跳过
        svc._upload_lock.release()

    def test_uploads_app_config_only(self, svc):
        """只上传有脏标记的项"""
        svc._custom_dirty = False
        svc._ext_dirty = {}
        with patch.object(svc, "_sync_token", return_value=True):
            with patch.object(svc, "_upload_unit", return_value=True) as mock_upload:
                svc._do_upload()
                # 只上传了 app.config
                assert mock_upload.call_count == 1
                assert mock_upload.call_args[0][0] == "app.config"


# =============================================================================
# 4. _do_download — 下载安全守卫
# =============================================================================


class TestDoDownload:
    """_do_download 下载逻辑"""

    @pytest.fixture
    def svc(self, reset_sync_service):
        svc = reset_sync_service
        svc._token = "valid_token"
        svc._owner = "test_user"
        svc._config_path = MagicMock()
        svc._user_custom_path = MagicMock()
        svc._user_custom_path.exists.return_value = False
        svc._sha_cache_path = MagicMock()
        # 默认 httpx mock
        svc._debounce_timer = MagicMock(spec=QTimer)
        return svc

    def test_downloads_app_config_successfully(self, svc):
        """正常下载 app.config"""
        with patch("httpx.Client") as mock_client_cls:
            mock_client = MagicMock()
            mock_client_cls.return_value = mock_client

            # 第一步：检查 SHA（返回 SHA）
            # 第二步：下载文件（返回 base64 编码的内容）
            mock_client.get.side_effect = [
                make_httpx_response(200, {"sha": "remote_sha_123"}),  # SHA 检查
                make_gitee_file_response("new_config_data", sha="remote_sha_123"),  # 下载
                make_httpx_response(404),  # 自定义插件
            ]

            with patch.object(svc, "_sync_token", return_value=True):
                # app.config 走 key 级三方合并写盘（不再是整文件覆盖）
                with patch.object(svc, "_apply_config_merge") as mock_merge:
                    result = svc._do_download()
                    assert result is True
                    mock_merge.assert_called_once()
                    assert b"new_config_data" in mock_merge.call_args[0][0]

    def test_aborts_when_app_config_fails(self, svc):
        """app.config 下载失败 → 整体失败（不继续下载其他项）"""
        with patch("httpx.Client") as mock_client_cls:
            mock_client = MagicMock()
            mock_client_cls.return_value = mock_client

            # SHA 检查成功，但下载失败
            mock_client.get.side_effect = [
                make_httpx_response(200, {"sha": "remote_sha"}),  # SHA 检查
                make_httpx_response(500),  # 下载失败
            ]

            with patch.object(svc, "_sync_token", return_value=True):
                # 调用后不应该执行到 user-custom/share_records 的 HTTP 调用
                result = svc._do_download()
                assert result is False
                # 只调用了 2 次 get（SHA 检查 + 下载），没有后续的 user-custom 检查
                assert mock_client.get.call_count == 2

    def test_aborts_on_sha_check_exception(self, svc):
        """SHA 检查异常 → 整体失败"""
        with patch("httpx.Client") as mock_client_cls:
            mock_client = MagicMock()
            mock_client_cls.return_value = mock_client
            mock_client.get.side_effect = httpx.TimeoutException("timeout")

            with patch.object(svc, "_sync_token", return_value=True):
                result = svc._do_download()
                assert result is False

    def test_skips_when_sha_matches(self, svc):
        """远端 SHA 与缓存一致 → 跳过下载"""
        svc._config_remote_sha = "cached_sha"
        with patch("httpx.Client") as mock_client_cls:
            mock_client = MagicMock()
            mock_client_cls.return_value = mock_client
            # SHA 检查返回与缓存相同的 SHA
            mock_client.get.return_value = make_httpx_response(200, {"sha": "cached_sha"})

            with patch.object(svc, "_sync_token", return_value=True):
                with patch("pathlib.Path.write_bytes") as mock_write:
                    result = svc._do_download()
                    assert result is True  # 跳过下载但仍算成功
                    mock_write.assert_not_called()  # 没有写入文件

    def test_returns_false_on_token_invalid(self, svc):
        """token 无效（本地无 token）→ 返回 False"""
        # 实现演进：_do_download 改用 _prepare_read_token 载入 token（不刷新）
        with patch.object(svc, "_prepare_read_token", return_value=False):
            assert svc._do_download() is False

    def test_sets_suppress_window_on_download(self, svc):
        """下载成功后设置 30s 抑制窗口"""
        with patch("httpx.Client") as mock_client_cls:
            mock_client = MagicMock()
            mock_client_cls.return_value = mock_client
            mock_client.get.side_effect = [
                make_httpx_response(200, {"sha": "s1"}),
                make_gitee_file_response("data", sha="s1"),
            ]

            before = time.time()
            with patch.object(svc, "_sync_token", return_value=True):
                with patch("pathlib.Path.write_bytes"):
                    svc._do_download()
                    assert svc._suppress_until >= before + 29.0  # 大约 30s


# =============================================================================
# 5. _initial_sync — 初始同步策略
# =============================================================================


class TestInitialSync:
    """_initial_sync 初始同步逻辑"""

    @pytest.fixture
    def svc(self, reset_sync_service, tmp_path):
        svc = reset_sync_service
        svc._token = "valid_token"
        svc._owner = "test_user"
        svc._config_path = tmp_path / "app.config"
        svc._config_path.write_text("{}")
        svc._user_custom_path = MagicMock()
        svc._user_custom_path.exists.return_value = False
        svc._sha_cache_path = MagicMock()
        svc._debounce_timer = MagicMock(spec=QTimer)
        svc._upload_lock = threading.Lock()
        return svc

    def test_downloads_when_remote_exists(self, svc):
        """远端有配置 → 下载覆盖本地 → 标记初始同步完成"""
        with patch("httpx.Client") as mock_client_cls:
            mock_client = MagicMock()
            mock_client_cls.return_value = mock_client
            # _check_remote → 文件存在 → True
            # _do_download 内部 SHA 检查 + 下载
            mock_client.get.side_effect = [
                make_httpx_response(200, {"content": "abc", "sha": "s1"}),  # check_remote
                make_httpx_response(200, {"sha": "s1"}),  # SHA check
                make_gitee_file_response("{}", sha="s1"),  # download
                make_httpx_response(404),
                make_httpx_response(404),
            ]

            with patch("pathlib.Path.write_bytes"):
                svc._initial_sync()
                assert svc._initial_sync_completed is True

    def test_uploads_when_remote_empty(self, svc):
        """远端无配置(404) → 上传本地 → 标记初始同步完成"""
        with patch("httpx.Client") as mock_client_cls:
            mock_client = MagicMock()
            mock_client_cls.return_value = mock_client
            # _check_remote → 404
            mock_client.get.return_value = make_httpx_response(404)

            with patch.object(svc, "_sync_token", return_value=True):
                with patch.object(svc, "_upload_unit", return_value=True) as mock_upload:
                    svc._initial_sync()
                    assert svc._initial_sync_completed is True
                    assert mock_upload.called

    def test_skips_when_remote_unknown(self, svc):
        """远端状态不确定(服务端 500) → 跳过 → 初始同步未完成、不清绑"""
        with patch("httpx.Client") as mock_client_cls:
            mock_client = MagicMock()
            mock_client_cls.return_value = mock_client
            # _check_remote → 500（服务端错误，非 token 失效）→ None
            mock_client.get.return_value = make_httpx_response(500)

            svc._initial_sync()
            assert svc._initial_sync_completed is False

    def test_skips_when_token_invalid(self, svc):
        """token 无效（本地无 token）→ skip → 初始同步未完成"""
        svc._token = ""  # token 为空
        # 实现演进：_initial_sync 改用 _prepare_read_token 载入 token（不刷新）
        with patch.object(svc, "_prepare_read_token", return_value=False):
            svc._initial_sync()
        assert svc._initial_sync_completed is False

    def test_does_not_set_completed_on_download_failure(self, svc):
        """远端有配置但下载失败 → 降级本地刷新上传；刷新也失败 → 不标记完成"""
        with patch("httpx.Client") as mock_client_cls:
            mock_client = MagicMock()
            mock_client_cls.return_value = mock_client
            mock_client.get.side_effect = [
                make_httpx_response(200, {"content": "abc", "sha": "s1"}),  # check_remote
                make_httpx_response(200, {"sha": "s1"}),  # SHA check
                make_httpx_response(500),  # download fails
            ]

            # 下载失败 → 降级 _refresh_for_initial_sync（路径 B），本地刷新也失败 → 不标记完成
            with patch(
                "app.core.auth.gitee.GiteeOAuthBackend._ensure_valid_token",
                return_value=(None, "network timeout"),
            ):
                svc._initial_sync()
            assert svc._initial_sync_completed is False

    def test_does_not_set_completed_on_upload_failure(self, svc):
        """远端无配置但上传失败 → 不标记完成"""
        with patch("httpx.Client") as mock_client_cls:
            mock_client = MagicMock()
            mock_client_cls.return_value = mock_client
            mock_client.get.return_value = make_httpx_response(404)

            with patch.object(svc, "_sync_token", return_value=True):
                with patch.object(svc, "_upload_unit", return_value=False):
                    svc._initial_sync()
                    assert svc._initial_sync_completed is False

    def test_suppress_window_upload_path(self, svc):
        """上传路径 ⇒ 抑制窗口 5s（短抑制）"""
        with patch("httpx.Client") as mock_client_cls:
            mock_client = MagicMock()
            mock_client_cls.return_value = mock_client
            mock_client.get.return_value = make_httpx_response(404)

            before = time.time()
            with patch.object(svc, "_sync_token", return_value=True):
                with patch.object(svc, "_upload_unit", return_value=True):
                    svc._initial_sync()
                    remaining = svc._suppress_until - time.time()
                    assert 0 <= remaining <= 6.0  # 大约 5s 抑制

    def test_suppress_window_download_path(self, svc):
        """下载路径 ⇒ 抑制窗口 30s（长抑制，来自 _do_download）"""
        with patch("httpx.Client") as mock_client_cls:
            mock_client = MagicMock()
            mock_client_cls.return_value = mock_client
            mock_client.get.side_effect = [
                make_httpx_response(200, {"content": "abc", "sha": "s1"}),  # check_remote
                make_httpx_response(200, {"sha": "s1"}),  # SHA check
                make_gitee_file_response("data", sha="s1"),  # download
            ]

            before = time.time()
            with patch("pathlib.Path.write_bytes"):
                # 下载成功后闭环刷新（_refresh_and_upload_after_download）会把抑制窗口
                # 覆盖为上传路径的 5s 短抑制；此处 mock 掉闭环，隔离验证 _do_download
                # 本身设置的 30s 长抑制，且 finally 不缩短下载路径的抑制窗口
                with patch.object(svc, "_refresh_and_upload_after_download"):
                    svc._initial_sync()
                remaining = svc._suppress_until - time.time()
                assert remaining >= 20.0  # 保留 ~30s 抑制

    # ── T8A：401（token 失效）分类修复 ──────────────────────

    def test_401_refresh_fail_goes_invalid_branch(self, svc):
        """401 + 刷新失败（TOKEN_REVOKED）→ 清绑 + syncDone(False,"已失效")。

        修复前：401 被当网络异常 → syncDone(False,"网络异常，无法同步")
        不含"已失效" → T2a/T2b 关键词过滤拦截 → UI 静默无提示。
        修复后：走 _refresh_for_initial_sync 既有失效分支，
        TOKEN_REVOKED → 清绑 + "Gitee token 已失效，请重新绑定"。
        """
        from app.core.sync.config_sync import Settings

        msgs = []
        svc.syncDone.connect(lambda ok, msg: msgs.append((ok, msg)))
        # 完整配置 fake Settings：_initial_sync 各读取点（bound/token/expires_at）都需要，
        # 否则 MagicMock 的 expires_at 参与比较会抛 TypeError
        fake_cfg = MagicMock()
        fake_cfg.gitee_bound.value = True
        fake_cfg.gitee_user_token.value = "stale_token"
        fake_cfg.gitee_user_owner.value = "test_user"
        fake_cfg.gitee_user_refresh_token.value = "stale_rt"
        fake_cfg.gitee_token_expires_at.value = 0.0

        with patch("httpx.Client") as mock_client_cls:
            mock_client = MagicMock()
            mock_client_cls.return_value = mock_client
            # 首页 _check_remote → 401（token 失效）
            mock_client.get.return_value = make_httpx_response(401, text="Unauthorized")

            # 刷新失败：_sync_token 返回 False，_refresh_for_initial_sync 内部
            # _ensure_valid_token 返回 TOKEN_REVOKED → 先尝试云端恢复，恢复失败 → 清绑分支
            with (
                patch.object(svc, "_sync_token", return_value=False),
                patch(
                    "app.core.auth.gitee.GiteeOAuthBackend._ensure_valid_token",
                    return_value=(None, "TOKEN_REVOKED::invalid_grant"),
                ),
                patch.object(svc, "recover_token_from_cloud", return_value=False),
                patch("app.core.sync.config_sync.Settings.get_instance", return_value=fake_cfg),
            ):
                svc._initial_sync()

        # 必须发出"已失效"提示（T2a 红标 + T2b 弹窗链路的关键词）
        assert any(ok is False and "已失效" in msg for ok, msg in msgs), f"未发出失效提示: {msgs}"
        # 不得误发"网络异常"（T2 过滤会拦截导致 UI 静默）
        assert not any("网络异常" in msg for ok, msg in msgs)
        # 清绑：gitee_bound 置 False
        assert fake_cfg.gitee_bound.value is False
        assert svc._initial_sync_completed is False

    def test_401_refresh_success_retries_and_syncs(self, svc):
        """401 + 刷新成功 → 用新 token 重试检查远端 → 正常同步（不误报失效）。

        access_token 过期场景：刷新成功（_ensure_valid_token 更新 Settings 内存
        + 落盘）→ 重试 _check_remote 成功 → 继续路径 A 下载，不误清绑、不误报。
        """
        msgs = []
        svc.syncDone.connect(lambda ok, msg: msgs.append((ok, msg)))

        with patch("httpx.Client") as mock_client_cls:
            mock_client = MagicMock()
            mock_client_cls.return_value = mock_client
            # 第一次 _check_remote → 401；刷新后重试 → 200 远端有配置
            mock_client.get.side_effect = [
                make_httpx_response(401),  # 首页检查：token 失效
                make_httpx_response(200, {"content": "abc", "sha": "s1"}),  # 重试检查成功
                make_httpx_response(200, {"sha": "s1"}),  # SHA check
                make_gitee_file_response("{}", sha="s1"),  # download
                make_httpx_response(404),
                make_httpx_response(404),
            ]

            with (
                patch.object(svc, "_sync_token", return_value=True),
                patch.object(svc, "_is_access_token_valid", return_value=True),
                patch.object(svc, "_refresh_and_upload_after_download"),
                patch("pathlib.Path.write_bytes"),
            ):
                svc._initial_sync()

        # 刷新成功 → 正常同步完成，不得误报失效/清绑
        assert svc._initial_sync_completed is True
        assert not any("已失效" in msg for ok, msg in msgs), f"刷新成功不应误报失效: {msgs}"
        assert not any("网络异常" in msg for ok, msg in msgs)

    def test_network_error_still_network_branch_no_unbind(self, svc):
        """网络异常（ConnectError）→ 仍走"网络异常，无法同步"，不清绑、不误报失效。"""
        from app.core.sync.config_sync import Settings

        msgs = []
        svc.syncDone.connect(lambda ok, msg: msgs.append((ok, msg)))
        fake_cfg = MagicMock()
        fake_cfg.gitee_bound.value = True
        fake_cfg.gitee_user_token.value = "stale_token"
        fake_cfg.gitee_user_owner.value = "test_user"
        fake_cfg.gitee_user_refresh_token.value = "stale_rt"
        fake_cfg.gitee_token_expires_at.value = 0.0

        with patch("httpx.Client") as mock_client_cls:
            mock_client = MagicMock()
            mock_client_cls.return_value = mock_client
            mock_client.get.side_effect = httpx.ConnectError("connection refused")

            with patch("app.core.sync.config_sync.Settings.get_instance", return_value=fake_cfg):
                svc._initial_sync()

        assert svc._initial_sync_completed is False
        # 网络异常语义不变：发出"网络异常"，不得误报"已失效"、不得清绑
        assert any(ok is False and "网络异常" in msg for ok, msg in msgs), f"未发出网络异常提示: {msgs}"
        assert not any("已失效" in msg for ok, msg in msgs)
        assert fake_cfg.gitee_bound.value, "网络异常不得清绑"


# =============================================================================
# 6. 抑制窗口 — 不丢失变更
# =============================================================================


class TestPluginReloadWindow:
    """app.config 单下不触发插件重载链（避免陈旧 pending 触发全量 rescan）"""

    def test_no_window_means_skip(self):
        from app.core.sync.config_sync import _should_reload_plugins

        assert _should_reload_plugins(0.0) is False
        assert _should_reload_plugins(0.0, now=time.time()) is False

    def test_inside_window_schedules(self):
        from app.core.sync.config_sync import _should_reload_plugins

        now = time.time()
        assert _should_reload_plugins(now + 5, now=now) is True

    def test_expired_window_skips(self):
        from app.core.sync.config_sync import _should_reload_plugins

        now = time.time()
        assert _should_reload_plugins(now - 1, now=now) is False


class TestSuppressionWindow:
    """抑制窗口期间不丢失配置修改"""

    @pytest.fixture
    def svc(self, reset_sync_service):
        svc = reset_sync_service
        svc._state = "idle"
        svc._initial_sync_completed = True
        svc._debounce_timer = MagicMock(spec=QTimer)
        svc._config_dirty = True
        return svc

    def test_queues_retry_when_suppressed(self, svc):
        """抑制窗口内收到变更 → 调度延迟检查（不直接跳过）"""
        svc._suppress_until = time.time() + 10.0  # 10s 抑制

        with patch("PySide6.QtCore.QTimer.singleShot") as mock_singleshot:
            svc._on_config_changed_main()
            # 应该调度了延迟检查
            assert svc._suppress_retry_scheduled is True
            assert mock_singleshot.called

    def test_does_not_duplicate_retry(self, svc):
        """多次变更不重复调度延迟检查"""
        svc._suppress_until = time.time() + 10.0
        svc._suppress_retry_scheduled = True  # 已调度

        with patch("PySide6.QtCore.QTimer.singleShot") as mock_singleshot:
            svc._on_config_changed_main()
            # 不会重复调度
            assert mock_singleshot.called is False

    def test_starts_debounce_when_not_suppressed(self, svc):
        """抑制窗口外 → 正常启动防抖"""
        svc._suppress_until = time.time() - 1.0  # 已过期

        svc._on_config_changed_main()
        assert svc._debounce_timer.start.called

    def test_does_not_start_debounce_when_nothing_dirty(self, svc):
        """没有脏标记 → 不启动防抖（_start_debounce_timer 优化）"""
        svc._suppress_until = time.time() - 1.0
        svc._config_dirty = False
        svc._custom_dirty = False
        svc._ext_dirty = {}

        svc._on_config_changed_main()
        assert svc._debounce_timer.start.called is False

    def test_flush_after_suppress_ends(self, svc):
        """_flush_suppressed_changes → 有脏标记时启动防抖"""
        svc._suppress_until = time.time() - 1.0  # 已过期
        svc._initial_sync_completed = True
        svc._config_dirty = True

        svc._flush_suppressed_changes()
        assert svc._debounce_timer.start.called

    def test_flush_noop_when_still_suppressed(self, svc):
        """_flush_suppressed_changes → 窗口被刷新 → 不启动防抖"""
        svc._suppress_until = time.time() + 30.0  # 又被新窗口覆盖
        svc._config_dirty = True

        svc._flush_suppressed_changes()
        assert svc._debounce_timer.start.called is False

    def test_flush_noop_when_initial_sync_not_done(self, svc):
        """_flush_suppressed_changes → 初始同步未完成 → 不启动防抖"""
        svc._suppress_until = time.time() - 1.0
        svc._initial_sync_completed = False

        svc._flush_suppressed_changes()
        assert svc._debounce_timer.start.called is False


# =============================================================================
# 7. 重新绑定安全
# =============================================================================


class TestReBinding:
    """重新绑定场景安全"""

    @pytest.fixture
    def svc(self, reset_sync_service, tmp_path):
        svc = reset_sync_service
        svc._config_path = tmp_path / "app.config"
        svc._config_path.write_text("{}")
        svc._user_custom_path = MagicMock()
        svc._user_custom_path.exists.return_value = False
        svc._sha_cache_path = MagicMock()
        svc._debounce_timer = MagicMock(spec=QTimer)
        svc._upload_lock = threading.Lock()
        return svc

    def test_enable_clears_initial_sync_flag(self, svc):
        """enable() 重置 _initial_sync_completed"""
        svc._initial_sync_completed = True  # 假设之前已完成
        svc.enable("new_token", "new_owner")
        assert svc._initial_sync_completed is False

    def test_disable_clears_sha_cache(self, svc):
        """disable() 清除 SHA 缓存"""
        svc._config_remote_sha = "cached_sha"
        svc._custom_remote_sha = "custom_sha"
        svc._ext_remote_sha["file:share_records"] = "records_sha"
        svc._sha_cache_path.exists.return_value = True

        svc.disable()
        assert svc._config_remote_sha is None
        assert svc._custom_remote_sha is None
        assert not svc._ext_remote_sha

    def test_disable_clears_initial_sync_flag(self, svc):
        """disable() 重置 _initial_sync_completed"""
        svc._initial_sync_completed = True
        svc.disable()
        assert svc._initial_sync_completed is False

    def test_rebind_downloads_remote(self, svc):
        """重新绑定后远端有配置 → 下载（不盲目上传）"""
        svc._state = "disabled"
        svc._token = "new_token"
        svc._owner = "new_owner"
        svc._initial_sync_completed = False

        with patch("httpx.Client") as mock_client_cls:
            mock_client = MagicMock()
            mock_client_cls.return_value = mock_client
            mock_client.get.side_effect = [
                make_httpx_response(200, {"content": "abc", "sha": "s1"}),  # check_remote
                make_httpx_response(200, {"sha": "s1"}),  # SHA check
                make_gitee_file_response("{}", sha="s1"),  # download
                make_httpx_response(404),
                make_httpx_response(404),
            ]

            with patch.object(svc, "_sync_token", return_value=True):
                with patch("pathlib.Path.write_bytes"):
                    svc._initial_sync()
                    assert svc._initial_sync_completed is True

    def test_rebind_uploads_when_remote_gone(self, svc):
        """重新绑定后远端无配置(404) → 上传本地"""
        svc._state = "disabled"
        svc._token = "new_token"
        svc._owner = "new_owner"
        svc._initial_sync_completed = False

        with patch("httpx.Client") as mock_client_cls:
            mock_client = MagicMock()
            mock_client_cls.return_value = mock_client
            mock_client.get.return_value = make_httpx_response(404)  # check_remote

            with patch.object(svc, "_sync_token", return_value=True):
                with patch.object(svc, "_upload_unit", return_value=True):
                    svc._initial_sync()
                    assert svc._initial_sync_completed is True

    def test_upload_method_redirects_when_not_synced(self, svc):
        """upload() 在初始同步未完成时触发 _initial_sync（非盲目上传）"""
        svc._initial_sync_completed = False
        svc._state = "idle"
        svc._token = "t"
        svc._owner = "o"

        with patch.object(svc, "_initial_sync") as mock_init_sync:
            result = svc.upload()
            assert result is True  # 返回 True（调度了同步）
            assert mock_init_sync.called


# =============================================================================
# 8. 全链路集成 — enable/disable 生命周期
# =============================================================================


class TestLifecycle:
    """enable / disable 生命周期"""

    @pytest.fixture
    def svc(self, reset_sync_service):
        return reset_sync_service

    def test_enable_sets_state_idle(self, svc):
        """enable() 设置状态为 idle（在 _initial_sync 线程启动前）"""
        with patch.object(svc, "_start_watching"):
            with patch.object(svc, "_initial_sync"):  # 阻止后台线程修改状态
                svc.enable("token", "owner")
                assert svc._state == "idle"

    def test_enable_ignores_duplicate(self, svc):
        """重复 enable() 被忽略"""
        svc._state = "idle"
        with patch.object(svc, "_start_watching") as mock_watch:
            svc.enable("token", "owner")
            # 已在运行中，不会再次启动 watch
            assert mock_watch.called is False

    def test_disable_sets_state_disabled(self, svc):
        """disable() 设置状态为 disabled"""
        svc._state = "idle"
        with patch.object(svc, "_stop_watching"):
            svc.disable()
            assert svc._state == "disabled"

    def test_disable_stops_debounce_timer(self, svc):
        """disable() 停止防抖计时器"""
        mock_timer = MagicMock(spec=QTimer)
        svc._debounce_timer = mock_timer
        svc.disable()
        assert mock_timer.stop.called

    def test_disable_disconnects_signals(self, svc):
        """disable() 断开信号连接（通过停止 watch 实现）"""
        with patch.object(svc, "_stop_watching") as mock_stop:
            svc.disable()
            assert mock_stop.called


# =============================================================================
# 9. 上传/下载文件 — _upload_file / _download_file
# =============================================================================


class TestFileTransfer:
    """文件传输基础操作"""

    @pytest.fixture
    def svc(self, reset_sync_service):
        svc = reset_sync_service
        svc._token = "valid_token"
        svc._owner = "test_user"
        return svc

    def test_upload_file_post_new(self, svc, tmp_path):
        """新文件（无 SHA）→ POST"""
        local_path = tmp_path / "app.config"
        local_path.write_text('{"UI": {}}')

        with patch("httpx.Client") as mock_client_cls:
            mock_client = MagicMock()
            mock_client_cls.return_value = mock_client
            # GET SHA → None (文件不存在)
            # POST → 201
            mock_client.get.return_value = make_httpx_response(404)
            mock_client.post.return_value = make_httpx_response(201, {"content": {"sha": "new_sha"}})

            result = svc._upload_file(local_path, "drifox/app.config", "app.config")
            assert result is True
            assert svc._config_remote_sha == "new_sha"

    def test_upload_file_put_existing(self, svc, tmp_path):
        """已有文件（有 SHA）→ PUT"""
        local_path = tmp_path / "app.config"
        local_path.write_text('{"UI": {}}')

        with patch("httpx.Client") as mock_client_cls:
            mock_client = MagicMock()
            mock_client_cls.return_value = mock_client
            # GET SHA → "existing_sha"
            # PUT → 200
            mock_client.get.return_value = make_httpx_response(200, {"sha": "existing_sha", "content": "abc"})
            mock_client.put.return_value = make_httpx_response(200, {"content": {"sha": "updated_sha"}})

            result = svc._upload_file(local_path, "drifox/app.config", "app.config")
            assert result is True
            assert svc._config_remote_sha == "updated_sha"

    def test_download_file_success(self, svc):
        """下载文件成功"""
        import base64

        with patch("httpx.Client") as mock_client_cls:
            mock_client = MagicMock()
            mock_client_cls.return_value = mock_client
            mock_client.get.return_value = make_httpx_response(
                200,
                {
                    "content": base64.b64encode(b"hello").decode("utf-8"),
                    "sha": "file_sha",
                },
            )

            local_path = MagicMock()
            result = svc._download_file("drifox/app.config", local_path, "app.config")
            assert result is True
            local_path.write_bytes.assert_called_once_with(b"hello")
            assert svc._config_remote_sha == "file_sha"

    def test_download_file_404(self, svc):
        """下载不存在的文件 → False"""
        with patch("httpx.Client") as mock_client_cls:
            mock_client = MagicMock()
            mock_client_cls.return_value = mock_client
            mock_client.get.return_value = make_httpx_response(404)

            result = svc._download_file("drifox/app.config", MagicMock(), "app.config")
            assert result is False


# =============================================================================
# 10. SHA 缓存持久化
# =============================================================================


class TestShaCache:
    """SHA 缓存读写"""

    @pytest.fixture
    def svc(self, reset_sync_service):
        return reset_sync_service

    def test_save_and_load_sha_cache(self, svc, tmp_path):
        """保存 SHA 到磁盘后能正确加载"""
        svc._sha_cache_path = tmp_path / ".sync_shas.json"
        svc._config_remote_sha = "abc123"
        svc._custom_remote_sha = "def456"
        svc._ext_remote_sha["file:share_records"] = "ghi789"

        svc._save_sha_cache()
        assert svc._sha_cache_path.exists()

        # 新建实例加载（模拟重启）
        svc._config_remote_sha = None
        svc._custom_remote_sha = None
        svc._ext_remote_sha = {}
        svc._load_sha_cache()

        assert svc._config_remote_sha == "abc123"
        assert svc._custom_remote_sha == "def456"
        assert svc._ext_remote_sha["file:share_records"] == "ghi789"

    def test_save_sha_cache_uses_atomic_replace(self, svc, tmp_path, monkeypatch):
        """状态文件必须原子替换：半截 JSON 会让 _merge_bases 丢失→云端权威覆盖本地"""
        import app.core.sync.config_sync as cs

        calls = []
        orig = cs._replace_bytes

        def spy(path, payload):
            calls.append(path)
            orig(path, payload)

        monkeypatch.setattr(cs, "_replace_bytes", spy)
        svc._sha_cache_path = tmp_path / ".sync_shas.json"
        svc._config_remote_sha = "abc123"
        svc._save_sha_cache()
        assert calls == [svc._sha_cache_path], "必须走 _replace_bytes 原子替换"
        data = json.loads(svc._sha_cache_path.read_text(encoding="utf-8"))
        assert data["config_sha"] == "abc123"

    def test_sha_cache_skip_when_all_none(self, svc, tmp_path):
        """所有 SHA 为 None 时写入空对象"""
        svc._sha_cache_path = tmp_path / ".sync_shas.json"
        svc._config_remote_sha = None
        svc._custom_remote_sha = None
        svc._ext_remote_sha = {}

        svc._save_sha_cache()
        data = json.loads(svc._sha_cache_path.read_text(encoding="utf-8"))
        assert data.get("config_sha") is None
        assert data.get("custom_sha") is None
        assert not data.get("ext_shas")

    def test_exit_keeps_state_on_disk(self, svc, tmp_path):
        """进程退出走 disable(clear_state=False)：SHA 缓存与合并基准留在磁盘

        回归：退出路径曾用默认 disable()，把 .sync_shas.json 与 sync_base 当解绑
        清掉。下次启动因「无合并基准」被判成新机首次同步，本地条目一律压到 t=0
        交给云端裁决，本地刚改的配置被云端旧内容覆盖（主题被刷回旧值）。
        """
        svc._sha_cache_path = tmp_path / ".sync_shas.json"
        svc._sync_base_dir = tmp_path / "cache" / "sync_base"
        svc._config_remote_sha = "abc123"
        svc._merge_bases = {"app.config"}
        svc._save_sha_cache()
        svc._sync_base_dir.mkdir(parents=True, exist_ok=True)
        (svc._sync_base_dir / "user-custom.dir.json").write_text("{}", encoding="utf-8")

        svc.disable(clear_state=False)

        assert svc._sha_cache_path.exists()
        assert svc._sync_base_dir.exists()
        data = json.loads(svc._sha_cache_path.read_text(encoding="utf-8"))
        assert data["config_sha"] == "abc123"
        assert data["merge_bases"] == ["app.config"]

    def test_unbind_clears_state(self, svc, tmp_path):
        """解绑走默认 disable()：缓存与基准必须清干净（防止重绑误用旧基准）"""
        svc._sha_cache_path = tmp_path / ".sync_shas.json"
        svc._sync_base_dir = tmp_path / "cache" / "sync_base"
        svc._config_remote_sha = "abc123"
        svc._merge_bases = {"app.config"}
        svc._save_sha_cache()
        svc._sync_base_dir.mkdir(parents=True, exist_ok=True)

        svc.disable()

        assert not svc._sha_cache_path.exists()
        assert not svc._sync_base_dir.exists()
        assert svc._merge_bases == set()

    def test_merge_base_persisted_and_loaded(self, svc, tmp_path):
        """merge_bases 随状态文件持久化：重启后仍认得出「本机同步过」"""
        svc._sha_cache_path = tmp_path / ".sync_shas.json"
        svc._config_remote_sha = None
        svc._merge_bases = set()
        svc._commit_unit_state("app.config", "sha1", None)
        assert "app.config" in svc._merge_bases

        svc._merge_bases = set()
        svc._config_remote_sha = None
        svc._load_sha_cache()

        assert "app.config" in svc._merge_bases
        assert svc._has_merge_base("app.config") is True

    def test_no_merge_base_means_remote_authority(self, svc):
        """从没同步过（新机/解绑重绑）→ 无合并基准，合并按云端权威"""
        svc._merge_bases = set()
        svc._config_remote_sha = None
        assert svc._has_merge_base("app.config") is False

        svc._config_remote_sha = "sha1"
        assert svc._has_merge_base("app.config") is True


# =============================================================================
# 7. 主题同步时序 — 自定义主题不被静默回退为默认
# =============================================================================


class TestThemeSyncTiming:
    """修复回归：gitee 同步后自定义主题因未注册被 OptionsValidator.correct() 静默回退默认。

    背景：app.config 中 ui_theme_style 若引用由 user-custom 插件提供的自定义主题，
    而该插件是本次下载才解压落地（theme_manager 尚未重新扫描），那么直接执行
    配置项写入时，OptionsConfigItem.value setter 里的 OptionsValidator.correct()
    会因主题不在选项列表而把值静默改写为 options[0]（默认主题），自定义主题永久丢失。
    修复要求：_reload_settings_on_main_thread 必须先 reload 主题 + 刷新验证器，
    再写 ui_theme_style，确保自定义主题已注册后再按配置恢复。
    """

    class _FakeSettings:
        """最小化 Settings 替身：仅含 file 与 ui_theme_style 一个配置项"""

        file = Path("")

        # 构造一个真实 OptionsConfigItem：直接验证 OptionsValidator.correct() 行为
        ui_theme_style = OptionsConfigItem(
            "UI",
            "ThemeStyle",
            "lumia",
            OptionsValidator(["lumia"]),
        )

        @classmethod
        def get_instance(cls):
            return cls

    @pytest.fixture
    def svc(self, reset_sync_service):
        return reset_sync_service

    def _write_config(self, tmp_path: Path, theme: str) -> Path:
        cfg = tmp_path / "app.config"
        cfg.write_text(json.dumps({"UI": {"ThemeStyle": theme}}), encoding="utf-8")
        return cfg

    def test_options_validator_falls_back_to_default_when_unregistered(self):
        """复现旧 bug：自定义主题未注册时 value setter 静默回退默认主题"""
        cfg = self._FakeSettings
        cfg.ui_theme_style.value = "lumia"
        cfg.ui_theme_style.validator.__init__(["lumia"])

        cfg.ui_theme_style.value = "mytheme"  # 云端配置写自定义主题（theme 尚未注册）
        assert cfg.ui_theme_style.value == "lumia"  # 被 correct() 回退默认

        # 修复前置：主题注册后再写 → 保持自定义主题
        cfg.ui_theme_style.validator.__init__(["lumia", "mytheme"])
        cfg.ui_theme_style.value = "mytheme"
        assert cfg.ui_theme_style.value == "mytheme"

    def test_reload_settings_registers_themes_before_write(self, svc, tmp_path, monkeypatch):
        """_reload_settings_on_main_thread 先注册主题再写 ui_theme_style → 不回退"""
        from app.core.sync import config_sync as cs

        cfg_path = self._write_config(tmp_path, "mytheme")

        fake = self._FakeSettings
        fake.file = cfg_path
        fake.ui_theme_style.validator.__init__(["lumia"])  # 模拟：本次同步前主题未注册

        # 把主题注册委托到 update_theme_options：模拟 reload 后验证器有了新主题
        def _fake_update_theme_options():
            themes = list(fake.ui_theme_style.validator.options)
            if "mytheme" not in themes:
                themes.append("mytheme")
            fake.ui_theme_style.validator.__init__(themes)

        monkeypatch.setattr("app.utils.config.update_theme_options", _fake_update_theme_options)
        monkeypatch.setattr(
            "app.utils.theme_manager.ThemeManager.reload",
            lambda self: None,  # reload 不真正扫盘，仅由 update_theme_options 补主题
        )
        monkeypatch.setattr(cs, "Settings", fake)

        svc._reload_settings_on_main_thread()

        assert fake.ui_theme_style.value == "mytheme", "自定义主题应被保留，而非回退默认"

    def test_reload_settings_emits_settings_restored(self, svc, tmp_path, monkeypatch):
        """_reload_settings_on_main_thread 全量写回后发射 settingsRestored（驱动模型选择刷新）"""
        from app.core.sync import config_sync as cs

        cfg_path = self._write_config(tmp_path, "lumia")

        fake = self._FakeSettings
        fake.file = cfg_path
        fake.ui_theme_style.validator.__init__(["lumia"])

        monkeypatch.setattr("app.utils.config.update_theme_options", lambda: None)
        monkeypatch.setattr(
            "app.utils.theme_manager.ThemeManager.reload",
            lambda self: None,
        )
        monkeypatch.setattr(cs, "Settings", fake)

        fired = []
        svc.settingsRestored.connect(lambda: fired.append(1))
        try:
            svc._reload_settings_on_main_thread()
        finally:
            svc.settingsRestored.disconnect()

        assert fired, "settingsRestored 应在云端配置全部写回 ConfigItem 内存后发射"

    # ────────────────────────────────────────────────────────────
    # bug#6 回归：同步后 qfluentwidgets 主题只刷新一半（图标/资源未全量刷新）
    # ────────────────────────────────────────────────────────────

    class _FakeSettingsInstance:
        """实例化替身：get_instance 返回实例（真实 Settings 语义）。

        ui_theme_style 必须是类属性 —— _reload_settings_on_main_thread 遍历
        dir(cfg.__class__) 匹配 ConfigItem，类属性才能被找到（真实 Settings 中
        ui_theme_style 就是类属性）。get_instance 返回实例，使 cfg.__class__
        是本类而非 type，避免遍历内建属性抛异常。
        """

        # 类属性：被 _reload_settings_on_main_thread 的 dir(cfg.__class__) 匹配
        ui_theme_style = OptionsConfigItem(
            "UI",
            "ThemeStyle",
            "lumia",
            OptionsValidator(["lumia"]),
        )

        def __init__(self):
            self.file = Path("")
            # 重置共享类属性状态，避免测试间污染
            type(self).ui_theme_style.value = "lumia"
            type(self).ui_theme_style.validator.__init__(["lumia"])

        def get_instance(self):
            return self

    def _write_theme_config(self, tmp_path: Path, theme: str) -> Path:
        cfg = tmp_path / "app.config"
        cfg.write_text(json.dumps({"UI": {"ThemeStyle": theme}}), encoding="utf-8")
        return cfg

    def _call_reload_with_instance(self, svc, tmp_path, monkeypatch, current_theme: str, cloud_theme: str):
        """用返回实例的替身调用 _reload_settings_on_main_thread，返回 dispatch_refresh mock"""
        from app.core.sync import config_sync as cs

        cfg_path = self._write_theme_config(tmp_path, cloud_theme)

        fake = self._FakeSettingsInstance()
        fake.file = cfg_path
        fake.ui_theme_style.value = current_theme
        fake.ui_theme_style.validator.__init__([current_theme, cloud_theme])

        monkeypatch.setattr("app.utils.config.update_theme_options", lambda: None)
        monkeypatch.setattr(
            "app.utils.theme_manager.ThemeManager.reload",
            lambda self: None,
        )
        monkeypatch.setattr(cs, "Settings", fake)

        dispatch_mock = MagicMock()
        monkeypatch.setattr(
            "app.utils.theme_manager.ThemeManager.dispatch_refresh",
            dispatch_mock,
        )

        # P5d 把主题全量刷新拆到 150ms 后的事件循环分片。测试进程没有稳定事件
        # 循环，直接同步执行 150ms 分片，其余定时器（200ms 插件重载）保持原样。
        from app.core.sync import config_sync as cs

        monkeypatch.setattr(
            cs.QTimer,
            "singleShot",
            staticmethod(lambda ms, fn: fn() if ms == 150 else None),
        )
        svc._reload_settings_on_main_thread()
        return dispatch_mock, fake.ui_theme_style

    def test_dispatch_refresh_called_when_cloud_theme_differs(self, svc, tmp_path, monkeypatch):
        """云端主题与本地不同 → 写回后显式 dispatch_refresh 全量刷新

        回归 bug#6：主题完整刷新链路依赖 LLMSettingsCard 实例（懒构建），同步发生在
        该卡片构建前时，写回 ui_theme_style.value 无监听者，qfluentwidgets 图标/资源
        只刷新一半。dispatch_refresh 兜底遍历所有已注册窗口执行完整刷新。
        """
        dispatch_mock, theme_item = self._call_reload_with_instance(
            svc, tmp_path, monkeypatch, current_theme="lumia", cloud_theme="dark"
        )
        assert theme_item.value == "dark", "云端主题应已写回内存"
        dispatch_mock.assert_called_once(), "主题变化时必须显式触发完整刷新"

    def test_dispatch_refresh_skipped_when_cloud_theme_same(self, svc, tmp_path, monkeypatch):
        """云端主题与本地相同 → 不触发无谓的 dispatch_refresh（幂等保护）"""
        dispatch_mock, theme_item = self._call_reload_with_instance(
            svc, tmp_path, monkeypatch, current_theme="lumia", cloud_theme="lumia"
        )
        assert theme_item.value == "lumia"
        dispatch_mock.assert_not_called(), "主题未变化时不应触发全量刷新"


class TestThemeModeSync:
    """bug#主题半切换回归：下载写回不得直写 qfluentwidgets ThemeMode

    场景：本地深色、云端浅色。写回循环若直接 .value= 会绕过 qconfig.set()，
    qconfig.theme 内部态（图标/QSS 生成依据）不更新；150ms 后 setTheme 又因
    themeMode.value 已被提前改写而幂等短路 → themeChanged 不发射、
    updateStyleSheet 用旧主题重刷 → 图标与组件字体颜色停留深色（半切换）。
    """

    class _FakeSettings:
        """替身：类属性含 ui_theme_style + themeMode（真实 ConfigItem 语义）"""

        ui_theme_style = OptionsConfigItem("UI", "ThemeStyle", "lumia", OptionsValidator(["lumia"]))
        themeMode = OptionsConfigItem(
            "QFluentWidgets", "ThemeMode", Theme.LIGHT, OptionsValidator(Theme), EnumSerializer(Theme)
        )

        def __init__(self):
            self.file = Path("")
            type(self).ui_theme_style.value = "lumia"
            type(self).themeMode.value = Theme.DARK  # 本地深色

        def get_instance(self):
            return self

    def _run_reload(self, svc, tmp_path, monkeypatch, cloud_mode: str):
        """构造云端配置并执行 _reload_settings_on_main_thread，返回 (dispatch_mock, fake)"""
        from app.core.sync import config_sync as cs

        cfg_path = tmp_path / "app.config"
        cfg_path.write_text(
            json.dumps({"UI": {"ThemeStyle": "lumia"}, "QFluentWidgets": {"ThemeMode": cloud_mode}}),
            encoding="utf-8",
        )

        fake = self._FakeSettings()
        fake.file = cfg_path

        monkeypatch.setattr("app.utils.config.update_theme_options", lambda: None)
        monkeypatch.setattr("app.utils.theme_manager.ThemeManager.reload", lambda self: None)
        monkeypatch.setattr(cs, "Settings", fake)
        dispatch_mock = MagicMock()
        monkeypatch.setattr("app.utils.theme_manager.ThemeManager.dispatch_refresh", dispatch_mock)

        # 捕获 150ms 延迟回调（真实链：lambda 闭包携带 tm_diff），手动执行模拟到期
        captured = []

        class _StubQTimer:
            """最小 QTimer 替身：只捕获 singleShot，避免替换 PyQt5 QTimer 类本体
            （影响进程内所有调用方）"""

            @staticmethod
            def singleShot(ms, cb):
                captured.append(cb)

        monkeypatch.setattr(cs, "QTimer", _StubQTimer)
        svc.settingsRestored.connect(lambda: None)  # 占位，避免空连接告警
        try:
            svc._reload_settings_on_main_thread()
        finally:
            try:
                svc.settingsRestored.disconnect()
            except TypeError:
                pass
        for cb in captured:
            cb()
        return dispatch_mock, fake

    def test_theme_mode_not_written_directly(self, reset_sync_service, tmp_path, monkeypatch):
        """深浅模式与云端不同 → themeMode 内存不直写 + dispatch_refresh 被触发"""
        dispatch_mock, fake = self._run_reload(reset_sync_service, tmp_path, monkeypatch, cloud_mode="Light")
        assert fake.themeMode.value == Theme.DARK, "themeMode 不应被直写内存（交给 setTheme 正规链）"
        dispatch_mock.assert_called_once(), "深浅模式云端不同 → 必须显式全量刷新（含 setTheme）"

    def test_theme_mode_same_no_refresh(self, reset_sync_service, tmp_path, monkeypatch):
        """深浅模式与云端相同 → 不直写、不刷新"""
        dispatch_mock, fake = self._run_reload(reset_sync_service, tmp_path, monkeypatch, cloud_mode="Dark")
        assert fake.themeMode.value == Theme.DARK
        dispatch_mock.assert_not_called(), "深浅模式未变化不应触发全量刷新"


class TestFontSyncFallback:
    """回归：Gitee 同步写回字体/字号后 UI 不刷新（2026-10-31）。

    根因：LLMSettingsCard 懒构建（窗口可见 3500ms 后），同步写回发生在其构建前
    时 llm_font_family/ui_font_size 的 valueChanged 无监听者，只更新配置值不刷 UI；
    主题有 _delayed_theme_refresh 兜底，字体/字号没有。修复：写回前记录旧值，
    150ms 延迟分片按变更项驱动窗口 _apply_runtime_ui_settings。
    """

    class _FakeSettings:
        """替身：主题 + 字体族 + 字号三项真实 ConfigItem"""

        ui_theme_style = OptionsConfigItem("UI", "ThemeStyle", "lumia", OptionsValidator(["lumia"]))
        ui_font_size = OptionsConfigItem("UI", "FontSize", "2", OptionsValidator([str(d) for d in range(-5, 11)]))
        llm_font_family = ConfigItem("LLM", "FontFamily", "楷体")
        # 写回循环读 secret_mode（密钥回填判定）；缺失会走 except 打 warning 噪声
        secret_mode = ConfigItem("Secret", "Mode", "")

        def __init__(self):
            self.file = Path("")
            # ConfigItem 挂在类上跨测试共享，逐实例重置回默认防前序用例污染
            type(self).ui_theme_style.value = "lumia"
            type(self).ui_font_size.value = "2"
            type(self).llm_font_family.value = "楷体"

        def get_instance(self):
            return self

    def _run(self, svc, tmp_path, monkeypatch, cloud: dict):
        """执行 _reload_settings_on_main_thread 并手动触发 150ms 延迟回调。

        返回 (dispatch_mock, wins, fake)：wins 为假窗口 MagicMock 列表。
        """
        from app.core.sync import config_sync as cs

        cfg_path = tmp_path / "app.config"
        cfg_path.write_text(json.dumps(cloud), encoding="utf-8")

        fake = self._FakeSettings()
        fake.file = cfg_path

        monkeypatch.setattr("app.utils.config.update_theme_options", lambda: None)
        monkeypatch.setattr("app.utils.theme_manager.ThemeManager.reload", lambda self: None)
        monkeypatch.setattr(cs, "Settings", fake)
        dispatch_mock = MagicMock()
        monkeypatch.setattr("app.utils.theme_manager.ThemeManager.dispatch_refresh", dispatch_mock)

        win = MagicMock()
        win._is_destroyed = False
        monkeypatch.setattr("app.core.infra.window_registry.alive_window_instances", lambda: [win])

        captured = []
        monkeypatch.setattr(cs.QTimer, "singleShot", staticmethod(lambda ms, cb: captured.append(cb)))
        svc._reload_settings_on_main_thread()
        for cb in captured:
            cb()
        return dispatch_mock, [win], fake

    def test_font_and_size_changed_triggers_full_refresh(self, reset_sync_service, tmp_path, monkeypatch):
        """字体族+字号都变（主题不变）→ 全量刷新窗口、不触发主题 dispatch"""
        dispatch_mock, wins, fake = self._run(
            reset_sync_service,
            tmp_path,
            monkeypatch,
            cloud={"UI": {"ThemeStyle": "lumia", "FontSize": "5"}, "LLM": {"FontFamily": "微软雅黑"}},
        )
        assert fake.llm_font_family.value == "微软雅黑"
        assert fake.ui_font_size.value == "5"
        dispatch_mock.assert_not_called(), "主题未变不应触发 dispatch_refresh"
        wins[0]._apply_runtime_ui_settings.assert_called_once_with(scope=None), "字体字号同变 → scope=None 全量"

    def test_font_size_only_changed_uses_precise_scope(self, reset_sync_service, tmp_path, monkeypatch):
        """仅字号变 → scope="font_size" 精确刷新"""
        dispatch_mock, wins, fake = self._run(
            reset_sync_service, tmp_path, monkeypatch, cloud={"UI": {"ThemeStyle": "lumia", "FontSize": "7"}}
        )
        assert fake.ui_font_size.value == "7"
        assert fake.llm_font_family.value == "楷体"
        dispatch_mock.assert_not_called()
        wins[0]._apply_runtime_ui_settings.assert_called_once_with(scope="font_size")

    def test_no_appearance_change_skips_refresh(self, reset_sync_service, tmp_path, monkeypatch):
        """外观三项全未变 → 不 dispatch、不驱动窗口刷新"""
        dispatch_mock, wins, _ = self._run(
            reset_sync_service,
            tmp_path,
            monkeypatch,
            cloud={"UI": {"ThemeStyle": "lumia", "FontSize": "2"}, "LLM": {"FontFamily": "楷体"}},
        )
        dispatch_mock.assert_not_called()
        wins[0]._apply_runtime_ui_settings.assert_not_called()


class TestSetThemeAfterSkip:
    """跳过直写后，setTheme 正规链可正常切换 qconfig.theme（qfluentwidgets 语义锁定）

    若 qfluentwidgets 升级改变 set/qconfig.set 幂等行为，此处先于线上暴露。
    使用真实 Settings 单例（qconfig._cfg 已被替换为 Settings），不落盘。
    """

    def test_set_theme_effective_when_value_not_pre_written(self, qapp):
        from qfluentwidgets import qconfig, setTheme

        from app.utils.config import Settings

        cfg = Settings.get_instance()
        original = cfg.themeMode.value
        try:
            # 本地深色（正常启动态：setTheme 正规链设定）
            setTheme(Theme.DARK)
            assert qconfig.theme == Theme.DARK

            # 场景 1（修复后路径）：不直写，setTheme 正规链 → 生效
            setTheme(Theme.LIGHT)
            assert qconfig.theme == Theme.LIGHT, "themeMode 未被提前直写时 setTheme 必须生效"
            assert cfg.themeMode.value == Theme.LIGHT

            # 场景 2（bug 现场锁定）：直写 .value 后 setTheme 被幂等短路
            setTheme(Theme.DARK)  # 回到本地深色
            cfg.themeMode.value = Theme.LIGHT  # 模拟旧 config_sync 直写云端浅色
            setTheme(Theme.LIGHT)  # 模拟 150ms 后 dispatch_refresh 兑底
            assert qconfig.theme == Theme.DARK, "直写后 setTheme 被短路，qconfig.theme 停留旧值（bug 现场）"
            assert cfg.themeMode.value == Theme.LIGHT
        finally:
            cfg.themeMode.value = original
            setTheme(original)


class TestAutoStartExcludedFromSync:
    """开机自启是设备本地属性，云端值不参与写回覆盖。

    背景：AutoStart 曾随云端同步写回内存，值变化联动
    SwitchSettingCard → LLMSettingsCard._on_toggled → request_auto_start_update，
    运行中突然弹 UAC 提权框（用户感知：同步后莫名其妙要确认开机自启）。
    修复要求：写回循环跳过 General.AutoStart。
    """

    class _FakeSettings:
        """替身：类属性含 auto_start（真实 ConfigItem + BoolValidator 语义）"""

        auto_start = ConfigItem("General", "AutoStart", False, BoolValidator())

        def __init__(self):
            self.file = Path("")
            type(self).auto_start.value = True  # 本机已开启自启

        def get_instance(self):
            return self

    def test_auto_start_not_overwritten_by_cloud(self, reset_sync_service, tmp_path, monkeypatch):
        """云端 AutoStart=False 覆盖本机 True → 写回循环跳过，内存保持 True"""
        from app.core.sync import config_sync as cs

        cfg_path = tmp_path / "app.config"
        cfg_path.write_text(
            json.dumps({"General": {"AutoStart": False}}),
            encoding="utf-8",
        )

        fake = self._FakeSettings()
        fake.file = cfg_path

        monkeypatch.setattr("app.utils.config.update_theme_options", lambda: None)
        monkeypatch.setattr("app.utils.theme_manager.ThemeManager.reload", lambda self: None)
        monkeypatch.setattr(cs, "Settings", fake)
        monkeypatch.setattr(cs.QTimer, "singleShot", staticmethod(lambda ms, cb: None))

        reset_sync_service._reload_settings_on_main_thread()

        assert fake.auto_start.value is True, "开机自启为设备本地属性，云端 False 不得覆盖本机 True"


# =============================================================================
# N. _reload_settings_on_main_thread 密钥回填 — 同步后 API Key 无效回归
# =============================================================================


class TestSecretReloadOnSync:
    """修复回归：Gitee 同步回填把内存可用密钥覆盖成空值。

    历史 bug：_reload_settings_on_main_thread 密码模式回填中，
    _has_locked_cipher() 在写回循环【之前】基于同步前的内存旧值判定，
    内存有明文 key 时永远误判「已解锁」→ 误清 _cipher_backup、不置 locked；
    unwrap_secrets 解密失败/无密码被置空的 _file_data 随后整体覆盖内存 →
    发消息 401「API Key无效」，且无「重新输入密码」提示；重启后磁盘密文
    重新解锁才恢复。修复语义：
    1. 解密失败条目若内存已有明文 → 本机权威，恢复内存值不被覆盖；
    2. locked 判定挪到写回循环之后（基于新内存值）；
    3. 无密码但内存有 key：保留备份（落盘时 seal 原样回写，防明文落盘）。
    """

    class _FakeSettings:
        """Settings 替身：ConfigItem 须为类属性（写回循环按 dir(cfg.__class__) 匹配）"""

        ui_theme_style = ConfigItem("UI", "ThemeStyle", "lumia")
        secret_mode = ConfigItem("General", "SecretMode", "password")
        llm_saved_providers = ConfigItem("LLM", "SavedProviders", {})

        def __init__(self, memory_key: str = ""):
            self.file = Path("")
            type(self).secret_mode.value = "password"
            type(self).llm_saved_providers.value = {"prov_a": {"API_KEY": memory_key}} if memory_key else {}
            self._cipher_backup: dict = {}
            self._secrets_locked = False
            self._secret_password = ""

        def get_instance(self):
            return self

        def _has_locked_cipher(self) -> bool:
            """与 Settings._has_locked_cipher 同语义：备份中有条目但内存为空"""
            if not self._cipher_backup:
                return False
            saved = self.llm_saved_providers.value
            if not isinstance(saved, dict):
                return False
            for cid in self._cipher_backup:
                info = saved.get(cid)
                if isinstance(info, dict) and not str(info.get("API_KEY") or ""):
                    return True
            return False

    @staticmethod
    def _setup(
        monkeypatch,
        svc,
        fake,
        tmp_path: Path,
        cloud_ciphertext: str,
        master_pwd: str,
    ) -> str:
        """写云端密文配置 + mock 凭据读取/主题链，返回 cfg_id"""
        from app.core.sync import config_sync as cs

        cfg_id = "prov_a"
        cfg_path = tmp_path / "app.config"
        cfg_path.write_text(
            json.dumps({"LLM": {"SavedProviders": {cfg_id: {"API_KEY": cloud_ciphertext}}}}),
            encoding="utf-8",
        )
        fake.file = cfg_path

        monkeypatch.setattr("app.utils.secret_store.SecretStore.get", lambda self, account: master_pwd)
        monkeypatch.setattr("app.utils.config.update_theme_options", lambda: None)
        monkeypatch.setattr("app.utils.theme_manager.ThemeManager.reload", lambda self: None)
        monkeypatch.setattr(cs, "Settings", fake)
        monkeypatch.setattr(cs.QTimer, "singleShot", staticmethod(lambda ms, cb: None))
        return cfg_id

    def test_keyring_read_failure_keeps_memory_key(self, reset_sync_service, tmp_path, monkeypatch):
        """凭据偶发读取失败（master_pwd=""）+ 内存有明文 → key 不得被置空覆盖"""
        from app.utils.secret_store import encrypt_secret

        fake = self._FakeSettings(memory_key="sk-memory")
        cfg_id = self._setup(monkeypatch, reset_sync_service, fake, tmp_path, encrypt_secret("sk-cloud", "P"), "")
        reset_sync_service._reload_settings_on_main_thread()

        saved = fake.llm_saved_providers.value
        assert saved[cfg_id]["API_KEY"] == "sk-memory", "凭据读取失败时内存明文 key 不得被云端密文（置空）覆盖"
        assert fake._secrets_locked is False, "内存 key 可用，不应提示解锁"
        assert fake._cipher_backup, "无密码落盘风险：应保留备份密文供 seal 原样回写"

    def test_decrypt_success_uses_cloud_key_and_clears_backup(self, reset_sync_service, tmp_path, monkeypatch):
        """正常路径不回归：密码可解 → 内存用云端明文，备份清空，不置 locked"""
        from app.utils.secret_store import encrypt_secret

        fake = self._FakeSettings(memory_key="sk-memory")
        cfg_id = self._setup(monkeypatch, reset_sync_service, fake, tmp_path, encrypt_secret("sk-cloud", "P"), "P")
        reset_sync_service._reload_settings_on_main_thread()

        saved = fake.llm_saved_providers.value
        assert saved[cfg_id]["API_KEY"] == "sk-cloud", "解密成功应回填云端明文 key"
        assert fake._cipher_backup == {}, "解锁成功应清备份（防设置卡误读「等待解锁」）"
        assert fake._secrets_locked is False

    def test_unlocked_memory_keeps_locked_state_for_prompt(self, reset_sync_service, tmp_path, monkeypatch):
        """locked 正常态不回归：内存无 key + 无密码 → 保持空、置 locked、留备份"""
        from app.utils.secret_store import encrypt_secret

        fake = self._FakeSettings(memory_key="")
        cfg_id = self._setup(monkeypatch, reset_sync_service, fake, tmp_path, encrypt_secret("sk-cloud", "P"), "")
        reset_sync_service._reload_settings_on_main_thread()

        saved = fake.llm_saved_providers.value
        assert saved[cfg_id]["API_KEY"] == "", "无密码且内存无 key：保持空等待解锁"
        assert fake._secrets_locked is True, "应提示用户输入密码"
        assert fake._cipher_backup, "locked 期间备份密文必须保留（落盘原样回写）"

    def test_password_mismatch_keeps_memory_key(self, reset_sync_service, tmp_path, monkeypatch):
        """云端密文为旧密码加密，本机密码解不开 + 内存有明文 → 本机权威不被清"""
        from app.utils.secret_store import encrypt_secret

        fake = self._FakeSettings(memory_key="sk-memory")
        cfg_id = self._setup(
            monkeypatch, reset_sync_service, fake, tmp_path, encrypt_secret("sk-cloud-old", "P-old"), "P"
        )
        reset_sync_service._reload_settings_on_main_thread()

        saved = fake.llm_saved_providers.value
        assert saved[cfg_id]["API_KEY"] == "sk-memory", "旧密码密文解不开时不得清掉内存可用 key"
        assert fake._secrets_locked is False
        assert fake._cipher_backup == {}, "密码在手上且无锁定条目：备份应清"

    def test_new_cipher_entry_locked_judged_after_writeback(self, reset_sync_service, tmp_path, monkeypatch):
        """新增密文条目（内存原本没有）+ 无密码 → 写回后判定 locked（修复前漏判）"""
        from app.utils.secret_store import encrypt_secret
        from app.core.sync import config_sync as cs

        new_token = encrypt_secret("sk-new", "P")
        cfg_path = tmp_path / "app.config"
        cfg_path.write_text(
            json.dumps(
                {
                    "LLM": {
                        "SavedProviders": {
                            "prov_old": {"API_KEY": "sk-old"},
                            "prov_new": {"API_KEY": new_token},
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        fake = self._FakeSettings(memory_key="")
        type(fake).llm_saved_providers.value = {"prov_old": {"API_KEY": "sk-old"}}
        fake.file = cfg_path
        monkeypatch.setattr("app.utils.secret_store.SecretStore.get", lambda self, account: "")
        monkeypatch.setattr("app.utils.config.update_theme_options", lambda: None)
        monkeypatch.setattr("app.utils.theme_manager.ThemeManager.reload", lambda self: None)
        monkeypatch.setattr(cs, "Settings", fake)
        monkeypatch.setattr(cs.QTimer, "singleShot", staticmethod(lambda ms, cb: None))

        reset_sync_service._reload_settings_on_main_thread()

        saved = fake.llm_saved_providers.value
        assert saved["prov_old"]["API_KEY"] == "sk-old", "明文条目不受影响"
        assert saved["prov_new"]["API_KEY"] == "", "新增密文条目无密码：保持空"
        assert fake._secrets_locked is True, "写回后判定：新增密文解不开应置 locked 提示解锁"
        assert fake._cipher_backup, "locked 期间备份必须保留"


# =============================================================================
# N. dirty 悬空兜底重试 — 墓碑上传丢失修复（2026-11-06）
# =============================================================================

class TestDirtyRetryScheduling:
    """上传 dirty 悬空兜底：被抑制/初始同步未完成/网络失败后必须安排重试。

    背景：用户启用插件组件写下的墓碑（LWW 删除标记）在防抖上传被拦截或
    上传失败后滞留本地，云端旧 live 条目在多设备 LWW 合并时胜出，插件
    组件「启动后被自动禁用」反复复发。修复要求三类悬空都有重试出口。
    """

    @pytest.fixture
    def svc(self, reset_sync_service):
        svc = reset_sync_service
        svc._token = "valid_token"
        svc._owner = "test_user"
        svc._upload_retry_failures = 0
        svc._initial_sync_retry_count = 0
        for attr in ("_upload_retry_timer", "_initial_sync_retry_timer"):
            t = getattr(svc, attr, None)
            if t is not None:
                t.stop()
            setattr(svc, attr, None)
        return svc

    def test_suppressed_debounce_schedules_upload_retry(self, svc):
        """抑制窗口内防抖到期 → 调度上传重试（修复前直接丢弃 dirty）"""
        svc._state = "idle"
        svc._suppress_until = time.time() + 60
        svc._config_dirty = True
        svc._on_debounce_timeout()
        assert svc._upload_retry_timer is not None and svc._upload_retry_timer.isActive()

    def test_initial_incomplete_schedules_initial_sync_retry(self, svc):
        """初始同步未完成时防抖到期 → 调度初始同步重试（修复前丢弃 dirty）"""
        svc._state = "idle"
        svc._initial_sync_completed = False
        svc._suppress_until = 0.0
        svc._config_dirty = True
        svc._on_debounce_timeout()
        assert svc._initial_sync_retry_timer is not None and svc._initial_sync_retry_timer.isActive()

    def test_upload_failure_reschedules_retry(self, svc):
        """_do_upload 部分失败 → dirty 回滚 + 失败计数递增 + 安排重试"""
        svc._state = "idle"
        svc._initial_sync_completed = True
        svc._config_dirty = True
        with patch.object(svc, "_sync_token", return_value=True), patch(
            "app.core.sync.config_sync.httpx.Client"
        ) as mock_client_cls, patch.object(svc, "_upload_unit", return_value=False):
            mock_client = MagicMock()
            mock_client_cls.return_value = mock_client
            assert svc._do_upload() is False
        assert svc._config_dirty is True
        assert svc._upload_retry_failures == 1
        assert svc._upload_retry_timer is not None and svc._upload_retry_timer.isActive()

    def test_upload_exception_restores_dirty(self, svc):
        """上传抛超时异常 → dirty 恢复（修复前异常路径 dirty 直接丢失）"""
        svc._state = "idle"
        svc._initial_sync_completed = True
        svc._config_dirty = True
        svc._custom_dirty = True
        with patch.object(svc, "_sync_token", return_value=True), patch(
            "app.core.sync.config_sync.httpx.Client"
        ) as mock_client_cls, patch.object(svc, "_upload_unit", side_effect=httpx.TimeoutException("t")):
            mock_client = MagicMock()
            mock_client_cls.return_value = mock_client
            assert svc._do_upload() is False
        assert svc._config_dirty is True
        assert svc._custom_dirty is True
        assert svc._upload_retry_failures == 1
        assert svc._upload_retry_timer is not None and svc._upload_retry_timer.isActive()

    def test_upload_success_resets_failures(self, svc):
        """上传全部成功 → 失败计数归零（退避复位）"""
        svc._state = "idle"
        svc._initial_sync_completed = True
        svc._config_dirty = True
        svc._upload_retry_failures = 2
        with patch.object(svc, "_sync_token", return_value=True), patch(
            "app.core.sync.config_sync.httpx.Client"
        ) as mock_client_cls, patch.object(svc, "_upload_unit", return_value=True):
            mock_client = MagicMock()
            mock_client_cls.return_value = mock_client
            assert svc._do_upload() is True
        assert svc._upload_retry_failures == 0

    def test_fire_upload_retry_without_dirty_resets_failures(self, svc):
        """重试触发时已无脏标记 → 清零失败计数且不再上传"""
        svc._state = "idle"
        svc._config_dirty = False
        svc._custom_dirty = False
        svc._ext_dirty = {}
        svc._upload_retry_failures = 3
        svc._fire_upload_retry()
        assert svc._upload_retry_failures == 0

    def test_fire_upload_retry_disabled_noop(self, svc):
        """disabled 状态下重试触发 → 空操作不启动上传"""
        svc._state = "disabled"
        svc._config_dirty = True
        svc._fire_upload_retry()
        assert svc._state == "disabled"

    def test_initial_sync_retry_bounded(self, svc):
        """初始同步重试计数达上限后不再调度新计时"""
        from app.core.sync.config_sync import _INITIAL_SYNC_RETRY_MAX

        svc._state = "idle"
        svc._initial_sync_completed = False
        svc._initial_sync_retry_count = _INITIAL_SYNC_RETRY_MAX
        svc._schedule_initial_sync_retry()
        assert svc._initial_sync_retry_timer is None or not svc._initial_sync_retry_timer.isActive()

    def test_initial_sync_retry_tick_dedup_while_active(self, svc):
        """重试等待期间重复调度 → 不重启计时器、不重复消耗计数"""
        svc._state = "idle"
        svc._initial_sync_completed = False
        svc._schedule_initial_sync_retry()
        assert svc._initial_sync_retry_count == 1
        svc._schedule_initial_sync_retry()
        assert svc._initial_sync_retry_count == 1  # 等待中不递增


# =============================================================================
# 孤儿种子 vs 墓碑：_apply_config_merge 端到端重放（2026-11-06 污染场景）
# =============================================================================

class TestOrphanSeedTombstoneDefense:
    """完整合并链路重放：本地孤儿元素（数组有、条目表无）+ 抬钟 seed，
    不得压过远端显式墓碑。

    重放 2026-11-02 污染：mading 墓碑 t=1917 已在云端，另一实例以
    SyncMeta 为空的状态合并，seed_missing 在 observe_clock 之后打
    t=1949 的种子 live → 修复前种子胜 → system-tools:tools 复活并被
    上传，全网工具组件被禁。
    """

    def test_orphan_seed_loses_to_tombstone(self, reset_sync_service, tmp_path):
        svc = reset_sync_service
        svc._state = "idle"
        svc._config_path = tmp_path / "app.config"
        svc._backup_path = tmp_path / "app.config.pre_bind"
        # 合并尾部回写记账器：置空避免污染全局 recorder 单例状态
        svc._meta_recorder = None
        svc._backup_local_unit = lambda *_a, **_k: None
        # 合并尾部会 emit 主线程重载：断开防真实 Settings 被测试数据覆盖
        svc._reloadSettings.disconnect()
        try:
            local = {
                "Plugin": {"DisabledComponents": ["system-tools:tools"]},
                "System": {"SyncMeta": json.dumps({"version": 1, "clock": 700, "entries": {}})},
            }
            svc._config_path.write_text(json.dumps(local), encoding="utf-8")
            remote_entry_key = 'Plugin.DisabledComponents."system-tools:tools"'
            remote = {
                "Plugin": {"DisabledComponents": []},
                "System": {"SyncMeta": json.dumps({
                    "version": 1,
                    "clock": 1948,
                    "entries": {remote_entry_key: {"h": "elem", "t": 1917, "d": True}},
                })},
            }
            svc._apply_config_merge(json.dumps(remote).encode("utf-8"))
            merged = json.loads(svc._config_path.read_text(encoding="utf-8"))
            assert "system-tools:tools" not in merged["Plugin"]["DisabledComponents"], (
                "孤儿元素不得在合并后复活"
            )
            meta = json.loads(merged["System"]["SyncMeta"])
            entry = meta["entries"].get(remote_entry_key)
            assert entry is not None and entry.get("d") is True, "墓碑必须保留在条目表"
        finally:
            svc._reloadSettings.connect(svc._reload_settings_on_main_thread)


# =============================================================================
# 13. 双开互斥 + 记账抑制 — 多实例共用同一数据目录的防护
# =============================================================================

class TestSyncOwnerLock:
    """同一数据目录只允许一个进程启用云同步（OS 级文件锁）"""

    def test_second_owner_cannot_acquire(self, tmp_path):
        from app.core.sync.config_sync import _SyncOwnerLock

        first = _SyncOwnerLock(tmp_path / "owner.lock")
        second = _SyncOwnerLock(tmp_path / "owner.lock")
        try:
            assert first.acquire() is True
            assert second.acquire() is False, "另一持有者存在时不得重复抢锁"
        finally:
            first.release()
            second.release()

    def test_release_allows_takeover(self, tmp_path):
        from app.core.sync.config_sync import _SyncOwnerLock

        first = _SyncOwnerLock(tmp_path / "owner.lock")
        second = _SyncOwnerLock(tmp_path / "owner.lock")
        try:
            assert first.acquire() is True
            assert second.acquire() is False
            first.release()
            assert second.acquire() is True, "主实例退场后必须能接棒"
        finally:
            first.release()
            second.release()

    def test_acquire_is_idempotent(self, tmp_path):
        from app.core.sync.config_sync import _SyncOwnerLock

        lock = _SyncOwnerLock(tmp_path / "owner.lock")
        try:
            assert lock.acquire() is True
            assert lock.acquire() is True, "本进程重复 enable 不应被判成他人占用"
        finally:
            lock.release()


class TestEnableOwnerGuard:
    """enable() 被其他实例占着时不启动任何同步链路"""

    @pytest.fixture
    def svc(self, reset_sync_service):
        return reset_sync_service

    def test_enable_refused_when_other_instance_owns(self, svc, tmp_path):
        from app.core.sync.config_sync import _SyncOwnerLock

        other = _SyncOwnerLock(tmp_path / "oauth-owner.lock")
        assert other.acquire() is True
        svc._owner_lock = _SyncOwnerLock(tmp_path / "oauth-owner.lock")
        try:
            with patch.object(svc, "_start_watching") as mock_watch, patch.object(
                svc, "_start_polling"
            ) as mock_poll, patch.object(svc, "_schedule_enable_retry") as mock_retry:
                svc.enable("token", "owner")
            assert svc._state == "disabled"
            assert mock_watch.called is False
            assert mock_poll.called is False
            assert mock_retry.called is True, "被占用时必须安排接管重试"
        finally:
            other.release()

    def test_enable_acquires_and_disable_releases(self, svc):
        with patch.object(svc, "_start_watching"), patch.object(
            svc, "_start_polling"
        ), patch.object(svc, "_initial_sync"):
            svc.enable("token", "owner")
            assert svc._owner_lock._fd is not None, "enable 成功后必须持有同步锁"
            svc.disable()
            assert svc._owner_lock._fd is None, "disable 必须释放同步锁"

    def test_retry_waits_while_owned(self, svc, tmp_path):
        from app.core.sync.config_sync import _SyncOwnerLock

        other = _SyncOwnerLock(tmp_path / "oauth-owner.lock")
        assert other.acquire() is True
        svc._owner_lock = _SyncOwnerLock(tmp_path / "oauth-owner.lock")
        try:
            with patch.object(svc, "_schedule_enable_retry") as mock_retry, patch.object(
                svc, "resume_if_bound"
            ) as mock_resume:
                svc._retry_enable()
            assert mock_retry.called is True, "主实例仍持锁时必须继续排队"
            assert mock_resume.called is False, "持锁期间不得去刷 token"
        finally:
            other.release()

    def test_retry_hands_over_when_free(self, svc):
        with patch.object(svc, "resume_if_bound") as mock_resume:
            svc._retry_enable()
        assert mock_resume.called is True, "锁空出来后必须重新取 token 接管"


class TestRecorderSuppression:
    """同步应用链的写入不能被记账成本机用户改动"""

    @pytest.fixture
    def svc(self, reset_sync_service):
        return reset_sync_service

    def test_suppress_recorder_blocks_touch(self, svc):
        from app.core.sync.meta_recorder import SyncMetaRecorder

        rec = SyncMetaRecorder("dev")
        svc._meta_recorder = rec
        with svc._suppress_recorder():
            rec.on_item_changed("UI.ThemeStyle", "lumia", "cyberpunk")
        assert rec.session_touched() == set()
        assert rec.entries().get("UI.ThemeStyle") is None

    def test_suppress_recorder_noop_without_recorder(self, svc):
        svc._meta_recorder = None
        with svc._suppress_recorder():
            pass  # 不抛异常即可

    def test_upload_commit_clears_session_touched(self, svc):
        from app.core.sync.meta_recorder import SyncMetaRecorder

        rec = SyncMetaRecorder("dev")
        rec.on_item_changed("UI.ThemeStyle", "lumia", "cyberpunk")
        assert rec.session_touched() == {"UI.ThemeStyle"}
        svc._meta_recorder = rec
        svc._commit_unit_state("app.config", "sha1", "hash1")
        assert rec.session_touched() == set(), "上传成功后不得继续抬高同一批条目"

    def test_other_unit_commit_keeps_session_touched(self, svc):
        from app.core.sync.meta_recorder import SyncMetaRecorder

        rec = SyncMetaRecorder("dev")
        rec.on_item_changed("UI.ThemeStyle", "lumia", "cyberpunk")
        svc._meta_recorder = rec
        svc._commit_unit_state("user-custom", "sha1", "hash1")
        assert rec.session_touched() == {"UI.ThemeStyle"}
