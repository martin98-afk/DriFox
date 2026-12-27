"""普通读取函数与操作表必须服从插件实例、授权和实现的生命周期。"""

import pytest

from drifox_zero.capabilities.pool import CapabilityDenied
from drifox_zero.capabilities.registry import CapabilityRegistry


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("table", [False, True])
def test_cached_reads_follow_original_instance(legacy, table, monkeypatch):
    reg = CapabilityRegistry()
    cid = "session.read"
    permissions = {cid}
    monkeypatch.setattr(reg, "resolve_declared", lambda _: permissions)
    calls = []

    def install(version):
        def read():
            calls.append(version)
            return version

        reg.register(
            cid, lambda _: {"read": read} if table else read, surface="tool", legacy_key="read" if legacy else ""
        )

    def get():
        pool = reg.build_pool(plugin="probe", host=None, surface="tool")
        result = pool.legacy("read", cid) if legacy else pool[cid]
        return result["read"] if table else result

    try:
        if legacy:
            reg.register(cid, lambda _: None, surface="tool")
        install(1)
        old = get()
        assert old() == 1
        install(2)
        with pytest.raises(CapabilityDenied, match="提供者已更换"):
            old()
        current = get()
        assert current() == 2
        permissions.clear()
        reg.invalidate_declared("probe")
        permissions.add(cid)
        reg.invalidate_declared("probe")
        with pytest.raises(CapabilityDenied):
            current()
        latest = get()
        reg.release_plugin("probe")
        with pytest.raises(CapabilityDenied, match="已卸载"):
            latest()
        assert calls == [1, 2]
    finally:
        reg.clear()
