"""随包服务的静态索引不应固化当前授权、吞掉同名服务或混用两种声明。"""

from drifox_zero import distribution


def test_index_preserves_declaration_order_and_uses_live_grants(monkeypatch):
    declarations = {
        "reader": {"system_services": {"uses": ["preview"]}},
        "one": {"system_services": {"implements": {"preview": "first"}}},
        "two": {"system_services": {"implements": {"preview": "second"}, "extensions": {"preview": "other"}}},
    }
    scans = []

    def manifests():
        scans.append(1)
        return declarations

    monkeypatch.setattr(distribution, "bundled", manifests)
    distribution._role_index.cache_clear()
    try:
        for _ in range(5):
            assert list(distribution.implementations("preview")) == [
                ("one", "service.one:first"),
                ("two", "service.two:second"),
            ]
            assert distribution.extension_bindings("preview") == (("two", "service.two:other"),)
            assert not list(distribution.implementations("unknown"))
        assert len(scans) == 2

        current = {"system_services": {"uses": ["preview"]}}
        assert distribution.runtime_contracts("reader", current) == {"service.one:first", "service.two:second"}
        current["system_services"]["uses"].clear()
        assert not distribution.runtime_contracts("reader", current)
        current["system_services"]["uses"].append("preview")
        assert distribution.runtime_contracts("reader", current) == {"service.one:first", "service.two:second"}
    finally:
        distribution._role_index.cache_clear()
