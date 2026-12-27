"""终端使用与桌面相同的本地会话端口，独立管理订阅及清理。"""

from functools import partialmethod

from .dependencies import active_storage, session_command, session_state, session_subscribe, tool_workspace


class SessionClient:
    def __init__(self, workdir, model):
        self._key = session_command("", "attach")
        try:
            session_subscribe(self._key, "model", model)
            self._send("initialize", workdir=workdir)
            self._send("ensure_deferred_components")
            tool_workspace(self._key, "set_workdir", workdir)
        except BaseException:
            self.cleanup()
            raise

    def _send(self, name, *args, **kwargs):
        return session_command(self._key, name, *args, **kwargs)

    def get_current_session(self):
        return session_state(self._key, "get_current_session")

    def session_removal_busy(self, session_id):
        return session_state(self._key, "session_removal_busy", session_id)

    def owns_session(self, session_id):
        return session_state(self._key, "owns_session", session_id)

    def get_session_storage(self):
        return active_storage()

    def set_all_callbacks(self, callbacks):
        session_subscribe(self._key, "turn", callbacks)

    def cleanup(self):
        session_command(self._key, "detach")

    provide_question_answer = partialmethod(_send, "provide_question_answer")
    stop_streaming = partialmethod(_send, "stop_streaming")
    send_message_to_engine = partialmethod(_send, "send_message_to_engine")
    create_session = partialmethod(_send, "create_session")
    forget_session = partialmethod(_send, "forget_session")
    set_current_session = partialmethod(_send, "set_current_session")
    deny_tool_permission = partialmethod(_send, "deny_tool_permission")
