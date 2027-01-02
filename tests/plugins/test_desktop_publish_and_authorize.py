"""合成 MCP 与分享回执，禁止发起真实授权和发布。"""

import threading
from unittest.mock import Mock

import pytest


def test_authorization_rejects_ambiguous_owner_and_redacts_errors(monkeypatch):
    from plugins.integrations.mcp_oauth import desktop

    manager = Mock()
    manager.authorize.side_effect = RuntimeError("sensitive")
    monkeypatch.setattr(desktop, "_manager", lambda: manager)
    server = {"name": "fixture", "_source": "../untrusted/.mcp.json", "auth": {"type": "oauth"},
              "url": "http://127.0.0.1"}
    ready = threading.Event()
    replies = []

    def done(*args):
        replies.append(args)
        ready.set()

    assert not desktop.authorize(server, done)
    assert not desktop.revoke_confirmed(server, done)
    manager.authorize.assert_not_called()
    manager.revoke.assert_not_called()
    server["_source"] = "/plugins/fixture/.mcp.json"
    assert desktop.authorize(server, done)
    assert ready.wait(2)
    assert not replies[0][1] and "sensitive" not in repr(replies)


@pytest.mark.parametrize("link", ["file:///tmp/example", "https://user@example.invalid", "javascript:void(0)"])
def test_unusable_share_link_is_not_returned(link, monkeypatch):
    from plugins.integrations.net import edgeone_deployer as service

    monkeypatch.setattr(service, "deploy_html_to_edgeone", lambda *_: (link, None))
    url, error = service.publish_page("synthetic", "test")
    assert not url and error and link not in error
