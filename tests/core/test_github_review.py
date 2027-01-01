"""以独立 HTTP 传输验证个人登录复用，全程不访问真实凭据或仓库。"""

import json
from types import SimpleNamespace

import httpx
import pytest

from plugins.integrations.capabilities.github_review import bind
from plugins.integrations.sync.repository import Account, Repository


@pytest.fixture
def connected():
    requests = []

    def handle(req):
        requests.append(req)
        assert req.url.host == "api.github.com"
        if req.url.path == "/user":
            return httpx.Response(200, json={"login": "tester", "id": 7, "private_gists": 42})
        if req.url.path.endswith("/files"):
            return httpx.Response(302, headers={"Location": "https://example.org/"})
        if req.url.path.endswith("/labels"):
            return httpx.Response(403, json={"message": "irrelevant detail"})
        return httpx.Response(200, json={})

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        drive = Repository(client, Account("GitHub", "tester", "fixture"))
        service = SimpleNamespace(_drive=drive, _generation=1)
        yield bind(service), service, requests


def test_reuse_login_and_submit(connected):
    call, _, requests = connected
    identity = call()
    assert identity == {"login": "tester", "generation": 1}
    user = json.loads(call("/user", identity=identity)["text"])
    assert user == {"login": "tester", "id": 7, "avatar_url": None}
    call("/search/issues", params={"q": "is:pr author:tester"}, identity=identity)
    body = {"event": "COMMENT", "body": "意见"}
    call("/repos/org/code/pulls/4/reviews", method="POST", body=body, identity=identity)
    assert requests[1].url.params["q"] == "is:pr author:tester"
    assert requests[2].method == "POST" and json.loads(requests[2].content) == body
    assert all(r.headers["Authorization"] == "Bearer fixture" for r in requests)


def test_user_change_unbind_and_other_provider(connected):
    call, service, requests = connected
    identity = call()
    service._generation += 1
    with pytest.raises(RuntimeError, match="登录已变化"):
        call("/repos/org/code/pulls/1/reviews", method="POST", identity=identity, body={})
    service._drive.account.provider = "Gitee"
    assert call() is None
    service._drive = None
    assert call() is None
    with pytest.raises(RuntimeError, match="登录已变化"):
        call("/user", identity=identity)
    assert not requests


def test_review_only(connected):
    call, _, requests = connected
    for path in ["/user/repos", "/repos/me/DriFox_settings/contents/app.config", "/repos/org/code/hooks"]:
        with pytest.raises(ValueError):
            call(path, identity=call())
    with pytest.raises(ValueError):
        call("/graphql", method="POST", body={"query": "query{viewer{login}}", "variables": {}}, identity=call())
    assert not requests
    query = "mutation($input:ResolveReviewThreadInput!){resolveReviewThread(input:$input){thread{id isResolved}}}"
    body = {"query": query, "variables": {"input": {"threadId": "thread"}}}
    call("/graphql", method="POST", body=body, identity=call())
    assert json.loads(requests[0].content) == body


def test_no_redirects_or_provider_messages(connected):
    call, _, requests = connected
    assert call("/repos/org/code/pulls/4/files", identity=call()) == {"status": 302}
    assert call("/repos/org/code/labels", identity=call()) == {"status": 403}
    assert len(requests) == 2
