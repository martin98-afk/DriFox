# -*- coding: utf-8 -*-
"""ContributionRegistry：键幂等覆盖、按插件注销、查询稳定排序"""

from plugins.extension_host.registries.contribution_registry import ContributionRegistry


def _fresh():
    return ContributionRegistry()


def test_register_and_query_skill_source():
    reg = _fresh()
    reg.register_skill_source("p1", "src", provider=lambda wd: [], description="d")
    sources = reg.iter_skill_sources()
    assert len(sources) == 1
    plugin, name, entry = sources[0]
    assert (plugin, name) == ("p1", "src")
    assert entry["description"] == "d"


def test_register_idempotent_override():
    reg = _fresh()
    reg.register_skill_source("p1", "src", provider=lambda wd: ["a"])
    reg.register_skill_source("p1", "src", provider=lambda wd: ["b"])
    assert len(reg.iter_skill_sources()) == 1
    assert reg.iter_skill_sources()[0][2]["provider"]("x") == ["b"]


def test_unregister_source_removes_all_kinds():
    reg = _fresh()
    reg.register_skill_source("p1", "src", provider=lambda wd: [])
    reg.register_command("p1", {"name": "cmd-a", "description": "x"})
    reg.register_agent("p1", {"name": "agent-a", "description": "x"})
    reg.register_command("p2", {"name": "cmd-b", "description": "y"})
    reg.unregister_source("p1")
    assert reg.iter_skill_sources() == []
    assert [c["name"] for c in reg.get_commands()] == ["cmd-b"]
    assert reg.get_agent_def("agent-a") is None


def test_command_agent_lookup_and_sort():
    reg = _fresh()
    reg.register_command("p2", {"name": "cmd-b"})
    reg.register_command("p1", {"name": "cmd-a"})
    reg.register_agent("p1", {"name": "agent-a", "prompt": "P"})
    assert [c["name"] for c in reg.get_commands()] == ["cmd-a", "cmd-b"]
    d = reg.get_command("cmd-b")
    assert d["_plugin"] == "p2"
    d = reg.get_agent_def("agent-a")
    assert d["_plugin"] == "p1" and d["prompt"] == "P"
    assert reg.get_command("missing") is None


def test_register_command_requires_name():
    import pytest

    reg = _fresh()
    with pytest.raises(ValueError):
        reg.register_command("p1", {"description": "no name"})


def test_warm_lookup_observes_collisions_updates_and_unload():
    reg = _fresh()
    for owner in ("z", "a"):
        reg.register_command(owner, {"name": " shared ", "label": owner})
        reg.register_agent(owner, {"name": "shared", "prompt": owner})
        reg.register_skill_source(owner, "local", lambda wd: [], description=owner)
    assert [cmd["_plugin"] for cmd in reg.get_commands()] == ["a", "z"]
    assert [entry["_plugin"] for entry in reg.get_agents()] == ["a", "z"]
    reg.get_command("shared")["label"] = "外部修改"
    reg.get_agents()[0]["prompt"] = "外部修改"
    reg.iter_skill_sources().clear()
    assert reg.get_command("shared")["label"] == reg.get_agent_def("shared")["prompt"] == "a"
    assert [src[0] for src in reg.iter_skill_sources()] == ["a", "z"]
    reg.register_command("a", {"name": "shared", "label": "替换"})
    reg.register_agent("a", {"name": "shared", "prompt": "替换"})
    reg.register_skill_source("a", "local", lambda wd: [], description="替换")
    assert reg.get_command("shared")["label"] == reg.get_agent_def("shared")["prompt"] == "替换"
    assert reg.iter_skill_sources()[0][2]["description"] == "替换"
    reg.unregister_agent("a", "shared")
    assert reg.get_agent_def("shared")["_plugin"] == "z"
    assert reg.get_command("shared")["_plugin"] == "a"
    reg.unregister_source("a")
    assert reg.get_command("shared")["_plugin"] == "z"
    assert [src[0] for src in reg.iter_skill_sources()] == ["z"]
    reg.unregister_source("z")
    assert reg.get_command("shared") is None and reg.get_agent_def("shared") is None
    assert reg.iter_skill_sources() == []
