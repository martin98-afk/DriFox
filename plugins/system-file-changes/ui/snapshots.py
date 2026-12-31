"""只持有卡片所属窗口的标识，不持有执行器或记录器。"""

from functools import partial
from types import SimpleNamespace

from drifox_zero.sdk import use

file_changes = use("service.tool_service:file_changes")
session_directory = use("service.session_service:session_directory")
compute_file_changes = partial(file_changes, "changes")
compute_review_task = partial(file_changes, "review")


def append_message_diffs(rows, operations, diffs):
    """旧回合只有工具差异时按文件汇总，禁止用工作区现状补造可撤销快照。"""
    # 即使本轮净变化为零，也不能用中间编辑的差异把它重新加回来。
    recorded = {op.get("call_id") for op in operations}
    paths = {op.get("file_path") for op in operations}
    patches = {}
    for key, diff in diffs.items():
        if key in recorded:
            continue
        headers = diff.split("\n", 2)
        if len(headers) != 3 or not headers[1].startswith("+++ ") or not headers[2].startswith("@@ "):
            continue
        path = headers[1][4:].split("\t", 1)[0].rstrip("\r")
        if path == "/dev/null":
            path = headers[0][4:].split("\t", 1)[0].rstrip("\r")
        if path and path not in paths:
            patches.setdefault(path, []).append(diff)
    for path, parts in patches.items():
        rows.append(
            {
                "path": path,
                "additions": sum(part.count("\n+") - 1 for part in parts),
                "deletions": sum(part.count("\n-") for part in parts),
                "operations": [],
                "inline_diff": "\n".join(parts),
            }
        )


class Changes:
    def __init__(self, host):
        self.scope_id = getattr(host, "_window_id", "")

    def available(self):
        return file_changes("available", self.scope_id)

    def for_calls(self, sid, calls):
        return file_changes("calls", self.scope_id, sid, calls)

    def get_all_operations_for_session(self, sid):
        return file_changes("session", self.scope_id, sid)

    def rollback(self, selected):
        result = file_changes("rollback", self.scope_id, selected)
        return SimpleNamespace(**result) if isinstance(result, dict) else result

    def directory(self, sid):
        return session_directory(self.scope_id, sid)
