"""已安装扩展辅助包的共享依赖和批量失效。"""

from plugins.extension_host.loaders import legacy_sdk


def test_routes_cross_cycles_without_reaching_unrelated_entries(tmp_path, monkeypatch):
    helpers = legacy_sdk._Helpers()
    monkeypatch.setattr(legacy_sdk, "_tracked", {tmp_path})
    for source, consumer in (
        ("base", "a"),
        ("a", "b"),
        ("b", "a"),
        ("a", "ui"),
        ("b", "tools"),
        ("orphan", "unknown"),
        ("data.py", "tools"),
    ):
        helpers.observe(tmp_path, source, consumer)
    routes = helpers.routes(tmp_path)
    for name in ("base", "a", "b"):
        assert routes[name] == {"ui", "tools"}
    assert routes["orphan"] == set() and routes["data.py"] == {"tools"}
    routes["base"].clear()
    helpers.mark_all(tmp_path)
    assert helpers.dirty[tmp_path]["base"] == {"ui", "tools"}
    helpers.release(tmp_path.name)
    assert not helpers.routes(tmp_path)


def test_batch_operations_follow_shared_chain_only_once(tmp_path):
    class CountedEdges(dict):
        reads = 0

        def get(self, *args):
            self.reads += 1
            return super().get(*args)

    helpers = legacy_sdk._Helpers()
    edges = CountedEdges({f"h{i}": {f"h{i + 1}"} for i in range(128)})
    edges["h128"] = {"ui"}
    helpers.consumers[tmp_path] = edges
    assert helpers.routes(tmp_path) == dict.fromkeys(edges, {"ui"})
    assert edges.reads <= len(edges) + 1
    edges.reads = 0
    helpers.invalidate(tmp_path, edges)
    assert edges.reads <= len(edges) + 1
