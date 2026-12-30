"""项目技能重扫只复用相同的短 YAML 头。"""

import os

import yaml

from plugins.assistant_hub.core import project_skills
from tools.eol_guard import write_text_keep_eol


def test_rescan_keeps_file_and_disabled_checks(tmp_path, monkeypatch):
    monkeypatch.setattr(project_skills, "enabled_for_active_assistant", lambda: True)
    project_skills._parse_header.cache_clear()
    root = project_skills.skills_root(tmp_path)
    folder = root / "example"
    folder.mkdir(parents=True)
    skill = folder / "skill.md"
    calls = []
    original = yaml.safe_load
    monkeypatch.setattr(yaml, "safe_load", lambda text: calls.append(text) or original(text))
    write_text_keep_eol(skill, "---\nname: example\ndescription: 首次\n---\n正文")
    stat = skill.stat()
    rows = project_skills.provider(tmp_path)
    assert rows[0]["description"] == "首次"
    rows[0]["description"] = "外部修改"
    assert project_skills.provider(tmp_path)[0]["description"] == "首次"
    assert len(calls) == 1
    write_text_keep_eol(skill, "---\nname: example\ndescription: 改写\n---\n正文")
    os.utime(skill, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    assert project_skills.provider(tmp_path)[0]["description"] == "改写"
    assert len(calls) == 2
    write_text_keep_eol(root / ".disabled.json", '{"disabled":["example"]}')
    assert project_skills.provider(tmp_path) == []
    assert len(calls) == 2


def test_unclosed_and_oversized_headers_are_not_retained(tmp_path):
    project_skills._parse_header.cache_clear()
    path = tmp_path / "SKILL.md"
    for text in ("---\nname: demo", "---\nname: demo\ndescription: " + "x" * 4100 + "\n---\n正文"):
        write_text_keep_eol(path, text)
        assert project_skills._parse_frontmatter(path)["name"] == "demo"
    assert project_skills._parse_header.cache_info().currsize == 0


def test_linked_project_skill_uses_resolved_target(tmp_path, monkeypatch):
    import pytest

    monkeypatch.setattr(project_skills, "enabled_for_active_assistant", lambda: True)
    root = project_skills.skills_root(tmp_path)
    root.mkdir(parents=True)
    target = tmp_path / "source"
    target.mkdir()
    write_text_keep_eol(target / "SKILL.md", "---\ndescription: 共享技能\n---\n正文")
    link = root / "linked"
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"系统不允许创建目录链接 {exc}")
    row, = project_skills.provider(tmp_path)
    assert row["name"] == "linked"
    assert row["path"] == str(link.resolve()) == str(target.resolve())


def test_missing_skill_folder_does_not_initialize_assistants(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(project_skills, "enabled_for_active_assistant", lambda: calls.append(True) or False)
    assert project_skills.provider(tmp_path) == []
    assert not calls
    root = project_skills.skills_root(tmp_path)
    assert project_skills.watched_dirs(tmp_path) == [root]
    folder = root / "example"
    folder.mkdir(parents=True)
    write_text_keep_eol(folder / "SKILL.md", "example")
    assert project_skills.provider(tmp_path) == []
    assert calls == [True]
