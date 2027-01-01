"""个人 GitHub 登录的审查接口。只接受审查路径和固定的 GraphQL 操作，账号始终由宿主持有。"""

import json
import re
from urllib.parse import unquote

import httpx

from ..sync.repository import REPO, Repository, SyncError
from .github_login import ReviewLogin

# 路径和参数分开传递。API 域名、认证、重定向策略全部沿用个人账号的 Repository。
_ROUTES = {
    "GET": (
        r"pulls(?:/\d+(?:/(?:files|comments|reviews|commits|reviews/\d+/comments))?)?",
        r"issues/\d+/comments|(?:issues|pulls)/comments/\d+|labels",
        r"commits/[0-9a-f]{40}/(?:check-runs|status)",
        r"contents/[\w.%-]+(?:/[\w.%-]+)*",
    ),
    "POST": (
        r"pulls/\d+/(?:reviews|comments|comments/\d+/replies|requested_reviewers|reviews/\d+/events)",
        r"issues/\d+/(?:comments|labels|reactions)|(?:pulls|issues)/comments/\d+/reactions",
    ),
    "PATCH": (r"pulls/\d+|(?:pulls|issues)/comments/\d+",),
    "PUT": (r"pulls/\d+/merge",),
    "DELETE": (
        r"pulls/\d+/(?:requested_reviewers|reviews/\d+)|(?:pulls|issues)/comments/\d+",
        r"issues/\d+/labels/[\w.%-]+",
    ),
}
_THREADS = """
query($owner:String!,$repo:String!,$number:Int!,$cursor:String){
  repository(owner:$owner,name:$repo){pullRequest(number:$number){
    reviewThreads(first:100,after:$cursor){
      pageInfo{endCursor hasNextPage}
      nodes{id isResolved viewerCanResolve viewerCanUnresolve comments(first:1){nodes{databaseId}}}
    }
  }}
}"""
_FIELDS = {
    "resolveReviewThread": "thread{id isResolved}",
    "unresolveReviewThread": "thread{id isResolved}",
    "convertPullRequestToDraft": "pullRequest{isDraft}",
    "markPullRequestReadyForReview": "pullRequest{isDraft}",
    "disablePullRequestAutoMerge": "pullRequest{id}",
    "enablePullRequestAutoMerge": "pullRequest{id}",
    "createCommitOnBranch": "commit{oid}",
}
_LIMIT = 16 * 1024 * 1024


def _graph(body):
    """重新构建文档，变量只作为数据传递。"""
    variables = body.get("variables")
    if not isinstance(variables, dict):
        raise ValueError("缺少审查参数。")
    query = str(body.get("query", ""))
    if query.split() == _THREADS.split() and str(variables.get("repo")).casefold() != REPO.casefold():
        return {"query": _THREADS, "variables": variables}
    for action, fields in _FIELDS.items():
        name = action[0].upper() + action[1:] + "Input"
        document = "mutation($input:" + name + "!){" + action + "(input:$input){" + fields + "}}"
        if query != document:
            continue
        if action == "createCommitOnBranch":
            data = variables["input"]
            repo = data["branch"].get("repositoryNameWithOwner", "")
            if not _repo(repo) or not re.fullmatch(r"[a-f0-9]{40}", data.get("expectedHeadOid", "")):
                raise ValueError("请先确认源仓库和最新版本。")
        return {"query": document, "variables": variables}
    raise ValueError("不支持此 GitHub 审查操作。")


def _repo(name):
    return re.fullmatch(r"[\w-]+/[\w.-]+", name) and name.split("/")[1].casefold() not in (".", "..", REPO.casefold())


def _validate(method, path, params, body):
    if method == "POST" and path == "/graphql" and not params:
        return _graph(body)
    if method == "GET" and body is None:
        if path == "/user" and not params:
            return None
        if path == "/search/issues" and str(params.get("q", "")).startswith("is:pr "):
            return None
    match = re.fullmatch(r"/repos/([^/]+/[^/]+)/(.+)", path)
    if not match or not _repo(match[1]) or not any(re.fullmatch(r, match[2]) for r in _ROUTES.get(method, ())):
        raise ValueError("不支持此 GitHub 审查路径。")
    if any(unquote(part) in (".", "..") for part in path.split("/")):
        raise ValueError("无效的路径。")
    if method == "GET":
        if body is not None or params.keys() - {"sort", "direction", "state", "page", "per_page", "ref"}:
            raise ValueError("无效的审查查询。")
        if match[2].startswith("contents/") and not re.fullmatch(r"[a-f0-9]{40}", params.get("ref", "")):
            raise ValueError("请选择具体的文件版本。")
    elif params or (method == "PATCH" and match[2].split("/")[-2] == "pulls" and set(body) != {"state"}):
        raise ValueError("无效的审查参数。")
    return body


def _identity(drive, generation):
    if drive and not drive.closed and drive.account.provider == "GitHub":
        return {"login": drive.account.login, "generation": generation}
    return None


def bind(service, login=None):
    def request(path="", *, method="GET", params=None, body=None, identity=None, action="", cancel=None, progress=None):
        if action == "login":
            return login.sign_in(cancel, progress)
        if action == "logout":
            return login.sign_out(identity)
        if action == "saved":
            return login.saved()[0]
        if action:
            raise ValueError("未知的 GitHub 账号操作。")
        if not path:
            return _identity(service._drive, service._generation)
        local = isinstance(identity, dict) and "local" in identity
        if local:
            current, account = login.saved()
            drive = Repository(service._get_http_client(), account) if account else None
        else:
            drive = service._drive
            current = _identity(drive, service._generation)
        changed = "DriFox 的 GitHub 登录已变化，请刷新审查列表。"
        if not current or current != identity:
            raise RuntimeError(changed)
        params = params or {}
        payload = _validate(method, path, params, body)
        try:
            response = drive.call(method, path, statuses=range(200, 600), params=params, json=payload)
        except httpx.HTTPError, SyncError, RuntimeError:
            raise RuntimeError("DriFox 的 GitHub 请求失败，请核对登录、网络和仓库状态。") from None
        if local:
            if current != login.saved()[0]:
                raise RuntimeError(changed)
        elif drive is not service._drive or drive.closed:
            raise RuntimeError(changed)
        status = response.status_code
        if not 200 <= status < 300:
            return {"status": status}
        if len(response.content) > _LIMIT:
            return {"status": status, "truncated": True}
        text = response.text
        if path == "/user":
            user = response.json()
            if user["login"].casefold() != current["login"].casefold():
                raise RuntimeError(changed)
            text = json.dumps({k: user.get(k) for k in ("id", "login", "avatar_url")})
        return {"status": status, "text": text}

    return request


def github_review(host, ctx):
    from ..sync.config_sync import ConfigSyncService

    service = ConfigSyncService.get_instance()
    return bind(service, ReviewLogin(service, ctx.plugin, ctx.check_access))
