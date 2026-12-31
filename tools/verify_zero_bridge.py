"""仅在离屏验收副本内观察后台连接的热重载版本和回合归属。"""

import sys
from pathlib import Path

from drifox_zero import live as managed
from drifox_zero.loaders.live_source import _sources, reload_status
from drifox_zero.process_pool import ProcessPool


def bridge_status():
    live = sys.modules["plugins.runtime_bridge.connection"]
    proof = vars(live).setdefault("VERSION_PROOF", set())
    return dict(version=reload_status("runtime_bridge").get("generation", 0), proof=list(proof))


class BridgePool(ProcessPool):
    def receive(self, op, **data):
        if op == "verify_bridge":
            return bridge_status()
        if op == "verify_stream_begin":
            # 真实会话及 LiveObject 都归后台进程，前端只持有显示用的镜像。
            runtime = sys.modules["plugins.session_backend.core.conversation.runtime"]
            assert runtime.__file__ is not None and Path(runtime.__file__).resolve() in _sources
            assert runtime.SessionStream.LIVE_SCHEMA == 1
            self._pinned = [
                (handle, handle.invoke("snapshot"))
                for handle in list(managed._handles)
                if type(handle._value) is runtime.SessionStream
            ]
            return any(fragment.get("text") for _, fragment in self._pinned)
        if op == "verify_stream_migrated":
            runtime = sys.modules["plugins.session_backend.core.conversation.runtime"]
            if runtime.SessionStream.LIVE_SCHEMA != 2:
                return False
            assert self._pinned
            for handle, fragment in self._pinned:
                assert type(handle._value) is runtime.SessionStream and hasattr(handle._value, "_segments")
                current = handle.invoke("snapshot")
                assert all(current[key].startswith(text) for key, text in fragment.items())
            self._pinned = []
            return True
        return super().receive(op, **data)
