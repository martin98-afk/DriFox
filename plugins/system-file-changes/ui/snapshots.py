"""只持有卡片所属窗口的标识，不持有执行器或记录器。"""

from functools import partial

from drifox_zero.sdk import use

file_changes = use("service.tool_service:file_changes")
session_directory = use("service.session_service:session_directory")
compute_file_changes = partial(file_changes, "changes")
compute_review_task = partial(file_changes, "review")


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
        return file_changes("rollback", self.scope_id, selected)

    def directory(self, sid):
        return session_directory(self.scope_id, sid)
