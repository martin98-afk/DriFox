"""MCP 连接恢复。只使用宿主已有的配置，网页地址不经过模型。"""

import json
import re
import time
from dataclasses import dataclass
from urllib.parse import urlsplit


def managed(config):
    from app.utils.config import Settings

    cfg = Settings.get_instance()
    return bool(
        config
        and getattr(getattr(cfg, "ai_capability_management", None), "value", False) is True
        and cfg.mcp_enabled.value
        and (config.get("enabled", True) or config.get("onDemand") is True)
    )


def auth_failure(error):
    return bool(
        re.search(
            r"未配置凭据|未授权|授权已过期|授权失效|invalid[_ -](?:token|grant|api[_ -]?key)|"
            r"unauthorized|forbidden|(?:^|client error ['\"]?|\bhttp(?:/\d\.\d)?\s+|status(?: code)?[ :']+)(?:401|403)\b",
            str(error).strip(),
            re.I,
        )
    )


def remote(config):
    # 有的 http 服务需先运行本地命令才能取得 URL，不得自动重复启动。
    return config.get("type") in ("http", "sse") and not config.get("command")


def retryable(config, error):
    if any(term in str(error) for term in ("拒绝", "取消", "配置已变更", "未完成启动确认")):
        return False
    if not remote(config) or not managed(config) or auth_failure(error):
        return False
    return bool(
        re.search(
            r"超时|timed? ?out|connection (?:reset|refused|aborted)|temporarily unavailable|"
            r"all connection attempts failed|(?:^|server error ['\"]?|http\s+|status[ :']+)(?:502|503|504)\b",
            str(error),
            re.I,
        )
    )


def key_page(config):
    url = str((config.get("credential") or {}).get("getUrl") or "").strip()
    try:
        parts = urlsplit(url)
        if (
            parts.scheme == "https"
            and parts.hostname
            and not parts.username
            and not parts.password
            and not any(c in url for c in ("\\", "${", "\n", "\r", "\t"))
        ):
            return url
    except ValueError:
        pass
    return ""


def fingerprint(config):
    return hash(json.dumps(config, sort_keys=True, default=str))


@dataclass(frozen=True)
class Recovery:
    """点击和授权完成时都要重新核对目标，过期请求不得重连。"""

    action: str
    target: int
    expires: float

    @classmethod
    def for_server(cls, config):
        if not managed(config) or not remote(config) or not config.get("_source"):
            return None
        if (config.get("auth") or {}).get("type") == "oauth":
            action = "oauth"
        elif config.get("credential"):
            action = "key" if key_page(config) else "input"
        else:
            return None
        return cls(action, fingerprint(config), time.monotonic() + 600)

    def valid(self, config):
        return time.monotonic() < self.expires and managed(config) and self.target == fingerprint(config)
