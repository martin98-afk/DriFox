# -*- coding: utf-8 -*-
"""Team Template 单元测试。

覆盖范围：
1. Template dataclass：序列化/反序列化、字段校验、agent_name 唯一性
2. TemplateManager：save / load / list / delete / exists / 错误处理
3. 非法模板名（含路径分隔符、特殊字符、空字符串）拒绝
4. YAML 格式错误友好报错
5. 示例默认模板（default-team.yaml）可正常加载
6. 回归：join_team 不销毁 mailbox（review 修复 1）
7. 回归：description 计数（review 修复 3）
8. 回归：--load ConfirmDialog 确认（review 修复 2）
9. 回归：300ms 类常量（review 修复 4）

设计说明：
- 使用 tmp_path + monkeypatch 隔离文件操作，不污染真实项目目录
- 每次测试临时替换 TemplateManager 单例，结束后恢复外层实例
- 直接调用窗口和会话逻辑，结构约束沿窗口继承链定位实际源码
"""

from __future__ import annotations

import ast
import importlib.util
import re
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plugins.tool_backend.team.template_manager import TemplateManager
from plugins.tool_backend.team.template_schema import (
    SUPPORTED_SCHEMA_VERSIONS,
    Template,
    TemplateAgent,
    TemplateError,
)
from tests.core._team_window import install_template, mock_confirmation, team_window, window_calls
from tests.main_window_source import method_module, method_node

# 工具插件化：TeamTools 类已删除，team_list_members 迁移为
# plugins/system-team/tools/team_tools.py 模块级函数（tool_ctx 签名）。
# 复用 _load_module 模式加载插件模块（plugins/ 非 Python 包）。
_PLUGIN_TOOLS = Path(__file__).resolve().parent.parent.parent / "plugins" / "system-team" / "tools"


def _load_subagent_tools():
    mod_name = "_team_template_subagent_tools"
    if mod_name in sys.modules:
        return sys.modules[mod_name]
    spec = importlib.util.spec_from_file_location(mod_name, _PLUGIN_TOOLS / "team_tools.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


# ══════════════════════════════════════════════════════════
# Fixtures
# ══════════════════════════════════════════════════════════


@pytest.fixture
def fresh_template_mgr(monkeypatch, tmp_path):
    """每次返回指向 tmp_path 的全新 TemplateManager 实例。"""
    monkeypatch.setattr(TemplateManager, "_instance", None)
    tm = TemplateManager.get_instance()
    # 重定向 user 目录到 tmp_path（save/load/delete 实际使用 _get_user_dir），
    # system 目录指向 tmp_path/system 子目录，避免真实系统模板干扰列表断言
    monkeypatch.setattr(tm, "_get_user_dir", lambda: tmp_path)
    monkeypatch.setattr(tm, "_system_dir", tmp_path / "system")
    (tmp_path / "system").mkdir(parents=True, exist_ok=True)
    return tm


@pytest.fixture
def basic_template() -> Template:
    """构造一个合法模板。"""
    return Template(
        template_name="basic",
        description="basic team",
        agents=[TemplateAgent("build"), TemplateAgent("review")],
    )


# ══════════════════════════════════════════════════════════
# 1. Template dataclass：基础序列化
# ══════════════════════════════════════════════════════════


class TestTemplateDataclass:
    def test_to_dict_roundtrip(self):
        """to_dict → from_dict 应保持语义一致。"""
        original = Template(
            template_name="t1",
            description="desc",
            agents=[TemplateAgent("build"), TemplateAgent("review")],
        )
        d = original.to_dict()
        assert d["schema_version"] == 1
        assert d["template_name"] == "t1"
        assert d["agents"] == [{"agent_name": "build"}, {"agent_name": "review"}]

        restored = Template.from_dict(d)
        assert restored.template_name == original.template_name
        assert restored.description == original.description
        assert len(restored.agents) == len(original.agents)
        assert [a.agent_name for a in restored.agents] == [a.agent_name for a in original.agents]

    def test_agent_description_roundtrip(self):
        """角色描述应随 to_dict/from_dict 保留；空描述不输出（兼容旧格式）。"""
        original = Template(
            template_name="t1",
            description="desc",
            agents=[TemplateAgent("leader", "统筹团队任务拆解/分发/汇总"), TemplateAgent("build")],
        )
        d = original.to_dict()
        # 有描述的条目输出 description，无描述的保持旧格式
        assert d["agents"][0] == {"agent_name": "leader", "description": "统筹团队任务拆解/分发/汇总"}
        assert d["agents"][1] == {"agent_name": "build"}

        restored = Template.from_dict(d)
        assert restored.agents[0].description == "统筹团队任务拆解/分发/汇总"
        assert restored.agents[1].description == ""

    def test_agent_description_from_dict_accepts_missing(self):
        """旧模板 agents 条目无 description 时默认为空字符串，不报错。"""
        t = Template.from_dict(
            {
                "template_name": "legacy",
                "agents": [{"agent_name": "build"}],
            }
        )
        assert t.agents[0].description == ""

    def test_agent_description_non_string_rejected(self):
        """description 非字符串必须抛 TemplateError。"""
        with pytest.raises(TemplateError, match="description 必须是字符串"):
            Template.from_dict(
                {
                    "template_name": "x",
                    "agents": [{"agent_name": "build", "description": 123}],
                }
            )

    def test_agent_description_whitespace_stripped(self):
        """description 首尾空白应被去除。"""
        t = Template.from_dict(
            {
                "template_name": "x",
                "agents": [{"agent_name": "build", "description": "  负责编码实现  "}],
            }
        )
        assert t.agents[0].description == "负责编码实现"

    def test_default_schema_version(self):
        """未指定 schema_version 时默认为 1。"""
        t = Template.from_dict(
            {
                "template_name": "x",
                "agents": [{"agent_name": "build"}],
            }
        )
        assert t.schema_version == 1

    def test_unsupported_schema_version_rejected(self):
        """不支持的 schema_version 必须抛 TemplateError。"""
        with pytest.raises(TemplateError, match="不支持的 schema_version"):
            Template.from_dict(
                {
                    "schema_version": 99,
                    "template_name": "x",
                    "agents": [{"agent_name": "build"}],
                }
            )

    def test_empty_agents_rejected(self):
        """agents 列表不能为空。"""
        with pytest.raises(TemplateError, match="agents 列表不能为空"):
            Template.from_dict(
                {
                    "template_name": "x",
                    "agents": [],
                }
            )

    def test_missing_agents_rejected(self):
        """agents 字段缺失时视为空列表，应抛错。"""
        with pytest.raises(TemplateError):
            Template.from_dict({"template_name": "x"})

    def test_duplicate_agent_names_rejected(self):
        """agent_name 重复必须抛错。"""
        with pytest.raises(TemplateError, match="agent_name 重复"):
            Template.from_dict(
                {
                    "template_name": "x",
                    "agents": [
                        {"agent_name": "build"},
                        {"agent_name": "build"},
                    ],
                }
            )

    def test_blank_agent_name_rejected(self):
        """agent_name 为空白字符串必须抛错。"""
        with pytest.raises(TemplateError, match="agent_name 必须是非空字符串"):
            Template.from_dict(
                {
                    "template_name": "x",
                    "agents": [{"agent_name": "  "}],
                }
            )

    def test_non_string_template_name_rejected(self):
        """template_name 必须是字符串。"""
        with pytest.raises(TemplateError, match="template_name 必须是字符串"):
            Template.from_dict(
                {
                    "template_name": 123,
                    "agents": [{"agent_name": "build"}],
                }
            )

    def test_top_level_must_be_dict(self):
        """顶层必须是 dict。"""
        with pytest.raises(TemplateError, match="顶层必须是对象"):
            Template.from_dict([1, 2, 3])  # type: ignore[arg-type]


# ══════════════════════════════════════════════════════════
# 2. Template.validate_agent_names
# ══════════════════════════════════════════════════════════


class TestValidateAgentNames:
    def test_returns_empty_when_all_known(self):
        t = Template(
            template_name="t",
            agents=[TemplateAgent("build"), TemplateAgent("review")],
        )
        missing = t.validate_agent_names(["build", "review", "plan"])
        assert missing == []

    def test_returns_unknown_names(self):
        t = Template(
            template_name="t",
            agents=[TemplateAgent("build"), TemplateAgent("ghost")],
        )
        missing = t.validate_agent_names(["build", "plan"])
        assert missing == ["ghost"]

    def test_none_means_skip(self):
        """available_agent_names 为 None 时跳过校验。"""
        t = Template(template_name="t", agents=[TemplateAgent("anything")])
        assert t.validate_agent_names(None) == []


# ══════════════════════════════════════════════════════════
# 3. TemplateManager.save / load
# ══════════════════════════════════════════════════════════


class TestSaveLoad:
    def test_save_writes_yaml(self, fresh_template_mgr, basic_template, tmp_path):
        path = fresh_template_mgr.save(basic_template)
        assert path.exists()
        assert path.parent == tmp_path
        assert path.name == "basic.yaml"

    def test_load_returns_template(self, fresh_template_mgr, basic_template):
        fresh_template_mgr.save(basic_template)
        loaded = fresh_template_mgr.load("basic")
        assert loaded.template_name == "basic"
        assert loaded.description == "basic team"
        assert [a.agent_name for a in loaded.agents] == ["build", "review"]

    def test_save_load_with_agent_descriptions(self, fresh_template_mgr):
        """带角色描述的模板保存/加载应完整保留 description。"""
        t = Template(
            template_name="desc-team",
            description="带角色描述的团队",
            agents=[
                TemplateAgent("leader", "统筹团队任务拆解/分发/汇总"),
                TemplateAgent("build", "负责编码实现与验证"),
            ],
        )
        fresh_template_mgr.save(t)
        loaded = fresh_template_mgr.load("desc-team")
        assert [a.agent_name for a in loaded.agents] == ["leader", "build"]
        assert [a.description for a in loaded.agents] == ["统筹团队任务拆解/分发/汇总", "负责编码实现与验证"]

    def test_save_with_description_omits_empty_in_yaml(self, fresh_template_mgr, tmp_path):
        """agent 描述为空时 YAML 的 agents 条目不应包含 description 键（保持旧模板简洁）。"""
        fresh_template_mgr.save(
            Template(
                template_name="no-desc",
                agents=[TemplateAgent("build")],
            )
        )
        text = (tmp_path / "no-desc.yaml").read_text(encoding="utf-8")
        # agents 条目不应携带空 description 键（顶层 Template.description 允许为空串）
        agents_block = text.split("agents:", 1)[1]
        assert "- agent_name: build\n" in agents_block
        assert "description" not in agents_block

    def test_load_missing_raises(self, fresh_template_mgr):
        with pytest.raises(TemplateError, match="模板不存在"):
            fresh_template_mgr.load("does_not_exist")

    def test_load_corrupt_yaml_raises(self, fresh_template_mgr, tmp_path):
        """YAML 语法错误应友好报错（不抛 yaml.YAMLError 原始异常）。"""
        (tmp_path / "broken.yaml").write_text(
            "schema_version: 1\ntemplate_name: broken\nagents: [\n",
            encoding="utf-8",
        )
        with pytest.raises(TemplateError, match="YAML 解析失败"):
            fresh_template_mgr.load("broken")

    def test_load_empty_file_raises(self, fresh_template_mgr, tmp_path):
        (tmp_path / "empty.yaml").write_text("", encoding="utf-8")
        with pytest.raises(TemplateError, match="模板文件为空"):
            fresh_template_mgr.load("empty")

    def test_load_non_dict_top_level_raises(self, fresh_template_mgr, tmp_path):
        (tmp_path / "list_top.yaml").write_text("- 1\n- 2\n", encoding="utf-8")
        with pytest.raises(TemplateError, match="顶层必须是对象"):
            fresh_template_mgr.load("list_top")

    def test_save_overwrites_existing(self, fresh_template_mgr):
        t1 = Template(
            template_name="t",
            description="v1",
            agents=[TemplateAgent("build")],
        )
        fresh_template_mgr.save(t1)
        t2 = Template(
            template_name="t",
            description="v2",
            agents=[TemplateAgent("review")],
        )
        fresh_template_mgr.save(t2)
        loaded = fresh_template_mgr.load("t")
        assert loaded.description == "v2"
        assert [a.agent_name for a in loaded.agents] == ["review"]


# ══════════════════════════════════════════════════════════
# 4. TemplateManager.list_templates
# ══════════════════════════════════════════════════════════


class TestListTemplates:
    def test_empty_directory(self, fresh_template_mgr):
        assert fresh_template_mgr.list_templates() == []

    def test_lists_multiple(self, fresh_template_mgr):
        fresh_template_mgr.save(
            Template(
                template_name="a",
                agents=[TemplateAgent("build")],
            )
        )
        fresh_template_mgr.save(
            Template(
                template_name="b",
                description="B team",
                agents=[TemplateAgent("build"), TemplateAgent("review")],
            )
        )
        results = fresh_template_mgr.list_templates()
        names = [r["name"] for r in results]
        assert names == ["a", "b"]  # sorted

        b = next(r for r in results if r["name"] == "b")
        assert b["description"] == "B team"
        assert b["agent_count"] == 2
        assert b["agent_names"] == ["build", "review"]

    def test_skips_corrupt_files(self, fresh_template_mgr, tmp_path):
        """损坏的 YAML 不应让整个列表失败，而是被跳过 + 警告。"""
        fresh_template_mgr.save(
            Template(
                template_name="good",
                agents=[TemplateAgent("build")],
            )
        )
        (tmp_path / "bad.yaml").write_text("this is: : invalid", encoding="utf-8")
        results = fresh_template_mgr.list_templates()
        names = [r["name"] for r in results]
        assert "good" in names
        assert "bad" not in names


class TestUserTemplatesWithoutPluginRegistration:
    """回归：user-custom 插件未注册时，用户模板列表仍应可见。

    修复前 _get_user_dir() 依赖 PluginManager.get_plugin("user-custom")：
    - user-custom 插件的 manifest（.drifox-plugin/plugin.json）是按需创建的
      （添加 MCP / 保存快捷键时才生成），用户仅保存过团队模板时插件未注册，
      get_plugin() 返回 None → 模板列表缺失；
    - 首次解析若发生在 PluginManager 未初始化时，还会缓存 None 导致
      后续永远解析失败（缓存毒化）。
    修复后直接基于应用数据目录解析，不再依赖插件注册状态。
    """

    def test_user_dir_ignores_plugin_registration(self, tmp_path, monkeypatch):
        """user-custom 插件未注册时，_get_user_dir 仍应解析出模板目录。

        修复前依赖 PluginManager.get_plugin("user-custom")，未注册时返回 None；
        修复后直接基于应用数据目录解析，与插件注册状态、初始化时机无关。
        """
        import plugins.foundation.utils.app_paths as utils_mod

        # 重定向应用数据目录到 tmp_path
        monkeypatch.setattr(utils_mod, "get_app_data_dir", lambda: tmp_path)

        monkeypatch.setattr(TemplateManager, "_instance", None)
        tm = TemplateManager.get_instance()
        user_dir = tm.user_dir
        assert user_dir is not None
        assert user_dir == tmp_path / "plugins" / "user-custom" / "team_templates"
        assert user_dir.exists()  # 目录被创建

    def test_list_includes_user_templates_without_registration(self, tmp_path, monkeypatch):
        """插件未注册时，list_templates 应包含 user-custom 目录中的模板。"""
        import plugins.foundation.utils.app_paths as utils_mod

        monkeypatch.setattr(utils_mod, "get_app_data_dir", lambda: tmp_path)

        # user-custom 模板目录（先于 PluginManager 扫描存在，如云端恢复场景）
        user_tpl_dir = tmp_path / "plugins" / "user-custom" / "team_templates"
        user_tpl_dir.mkdir(parents=True, exist_ok=True)
        (user_tpl_dir / "cloud-team.yaml").write_text(
            "schema_version: 1\n"
            "template_name: cloud-team\n"
            "description: 云端恢复的模板\n"
            "agents:\n"
            "  - agent_name: build\n"
            "  - agent_name: review\n",
            encoding="utf-8",
        )

        monkeypatch.setattr(TemplateManager, "_instance", None)
        tm = TemplateManager.get_instance()
        # 隔离系统/插件来源，只验证 user 来源
        monkeypatch.setattr(tm, "_get_plugin_template_dirs", lambda: [])
        monkeypatch.setattr(tm, "_system_dir", tmp_path / "system")

        results = tm.list_templates()
        names = [r["name"] for r in results]
        assert "cloud-team" in names
        cloud = next(r for r in results if r["name"] == "cloud-team")
        assert cloud["source"] == tm.SOURCE_USER
        assert cloud["agent_count"] == 2


# ══════════════════════════════════════════════════════════
# 5. TemplateManager.delete
# ══════════════════════════════════════════════════════════


class TestDelete:
    def test_delete_existing(self, fresh_template_mgr, basic_template, tmp_path):
        fresh_template_mgr.save(basic_template)
        assert fresh_template_mgr.delete("basic") is True
        assert not (tmp_path / "basic.yaml").exists()
        assert fresh_template_mgr.exists("basic") is False

    def test_delete_missing_returns_false(self, fresh_template_mgr):
        """删除不存在的模板应返回 False 而非抛错。"""
        assert fresh_template_mgr.delete("never_existed") is False


# ══════════════════════════════════════════════════════════
# 6. TemplateManager.exists
# ══════════════════════════════════════════════════════════


class TestExists:
    def test_exists_true(self, fresh_template_mgr, basic_template):
        fresh_template_mgr.save(basic_template)
        assert fresh_template_mgr.exists("basic") is True

    def test_exists_false(self, fresh_template_mgr):
        assert fresh_template_mgr.exists("nope") is False

    def test_exists_with_invalid_name_returns_false(self, fresh_template_mgr):
        """非法名称（如包含路径分隔符）应返回 False 而非抛错。"""
        assert fresh_template_mgr.exists("../etc/passwd") is False
        assert fresh_template_mgr.exists("") is False


# ══════════════════════════════════════════════════════════
# 7. 非法名称校验
# ══════════════════════════════════════════════════════════


class TestInvalidName:
    def test_empty_name_rejected(self, fresh_template_mgr):
        with pytest.raises(TemplateError, match="模板名不能为空"):
            fresh_template_mgr.save(Template(template_name="", agents=[TemplateAgent("build")]))

    def test_path_traversal_rejected(self, fresh_template_mgr):
        """'../bad' 必须被拒绝，避免写入到项目外。"""
        with pytest.raises(TemplateError, match="模板名非法"):
            fresh_template_mgr.save(
                Template(
                    template_name="../bad",
                    agents=[TemplateAgent("build")],
                )
            )

    def test_non_ascii_name_allowed(self, fresh_template_mgr):
        """中文名应被允许（放宽支持 Unicode 名称）。"""
        path = fresh_template_mgr.save(
            Template(
                template_name="中文模板",
                agents=[TemplateAgent("build")],
            )
        )
        assert path.exists()
        assert path.stem == "中文模板"
        # 往返：保存后能从文件名正确加载回来（本次 bug 的核心场景）
        reloaded = fresh_template_mgr.load("中文模板")
        assert reloaded.template_name == "中文模板"
        assert reloaded.agents[0].agent_name == "build"

    def test_name_with_dot_rejected(self, fresh_template_mgr):
        """包含 . 的名称应被拒绝（避免和扩展名冲突）。"""
        with pytest.raises(TemplateError, match="模板名非法"):
            fresh_template_mgr.save(
                Template(
                    template_name="my.template",
                    agents=[TemplateAgent("build")],
                )
            )

    def test_name_too_long_rejected(self, fresh_template_mgr):
        with pytest.raises(TemplateError, match="模板名非法"):
            fresh_template_mgr.save(
                Template(
                    template_name="a" * 65,
                    agents=[TemplateAgent("build")],
                )
            )

    def test_hyphen_and_underscore_allowed(self, fresh_template_mgr):
        """合法的 hyphen/underscore 应通过。"""
        path = fresh_template_mgr.save(
            Template(
                template_name="my-team_v2",
                agents=[TemplateAgent("build")],
            )
        )
        assert path.exists()


# ══════════════════════════════════════════════════════════
# 8. 示例默认模板（plugins/system-team-templates/team_templates/default-team.yaml）
# ══════════════════════════════════════════════════════════


class TestBundledDefaultTemplate:
    """验证项目内置的 default-team.yaml 模板能被正常加载。

    注意：本测试不写入 tmp_path，直接读取项目内的示例。
    """

    def test_default_team_template_loads(self, monkeypatch):
        """默认模板必须可加载，且 schema_version 在支持列表中。"""
        from plugins.tool_backend.team.template_manager import TemplateManager as RealTM

        # 用真实单例（指向项目内目录）
        monkeypatch.setattr(RealTM, "_instance", None)
        tm = RealTM.get_instance()
        if not tm.exists("default-team"):
            pytest.skip("默认模板未找到（可能未安装）")

        template = tm.load("default-team")
        assert template.schema_version in SUPPORTED_SCHEMA_VERSIONS
        assert len(template.agents) >= 1
        for a in template.agents:
            assert a.agent_name
            assert isinstance(a.agent_name, str)


# ══════════════════════════════════════════════════════════
# 9. 回归：join_team 不应删除 mailbox（修复 review 问题 1）
# ══════════════════════════════════════════════════════════


class TestJoinTeamPreservesMailbox:
    """修复说明：_handle_team_load 在 review 后改为只 join_team，不再 leave_team。

    验证前提：TeamManager.join_team 不会触发 rmtree(mailbox_dir)，
    反复 join 同一 window_id 也不应丢失已有邮件。
    """

    def test_join_team_keeps_existing_mail_files(self, tmp_path, monkeypatch):
        """多次 join 同一 window_id 不会清空 mailbox 目录。

        注意：join_team 内部会通过 _get_team_data → _cleanup_stale_members 触发清理逻辑，
        但仅清理「不在活跃窗口集合中的 stale 成员」。只要主窗口正常调用
        set_active_window_ids() 同步活跃集合，已 join 窗口不会被误判为 stale。
        """
        # 重定向 TeamManager 的数据目录到 tmp_path（不污染真实 ~/.drifox/）
        from plugins.tool_backend.team import team_manager as tm_mod

        monkeypatch.setattr(tm_mod.TeamManager, "_get_teams_dir", staticmethod(lambda: tmp_path))
        monkeypatch.setattr(tm_mod.TeamManager, "_instance", None)
        tm = tm_mod.TeamManager.get_instance()

        # 关键：设置 win_01 为活跃窗口（模拟主窗口的 set_active_window_ids）
        tm.set_active_window_ids({"win_01"})

        # 第一次 join
        tm.join_team(window_id="win_01", agent_name="build")
        # 模拟有邮件写入
        mailbox_dir = tm._mailbox_dir(tm.DEFAULT_TEAM, "win_01")
        mail_file = mailbox_dir / "mail_test_001.json"
        mail_file.write_text('{"id":"mail_test_001","body":"hello"}', encoding="utf-8")
        assert mail_file.exists()

        # 第二次 join 同 window（不 leave，模拟 load 时的覆盖语义）
        tm.join_team(window_id="win_01", agent_name="review")
        # 关键断言：mail 文件不能被销毁
        assert mail_file.exists(), "join_team 重复调用不应清空 mailbox"
        assert "hello" in mail_file.read_text(encoding="utf-8")


# ══════════════════════════════════════════════════════════
# 9b. 回归：活跃窗口集合未知/为空时，绝不允许清空成员与邮箱
# ══════════════════════════════════════════════════════════


class TestStaleCleanupSafety:
    """线上故障：所有成员邮箱目录被整体删除，QFileSystemWatcher 报
    `FindNextChangeNotification failed ... (拒绝访问)`，成员随后无法交互。

    根因：_get_active_windows() 在活跃集合未同步时返回空集，
    _cleanup_stale_members() 把「空集」当成「没有窗口活着」，
    于是把全部在册成员判为 stale 并 rmtree 掉它们的邮箱目录。
    """

    @staticmethod
    def _fresh_tm(tmp_path, monkeypatch):
        from plugins.tool_backend.team import team_manager as tm_mod

        monkeypatch.setattr(tm_mod.TeamManager, "_get_teams_dir", staticmethod(lambda: tmp_path))
        monkeypatch.setattr(tm_mod.TeamManager, "_instance", None)
        return tm_mod.TeamManager.get_instance()

    def test_never_wipes_when_active_set_unknown(self, tmp_path, monkeypatch):
        """从未同步过活跃窗口 → 清理必须整体跳过。"""
        tm = self._fresh_tm(tmp_path, monkeypatch)
        tm.set_active_window_ids({"win_01"})
        tm.join_team(window_id="win_01", agent_name="build")
        mail = tm._mailbox_dir(tm.DEFAULT_TEAM, "win_01") / "mail_x.json"
        mail.write_text("{}", encoding="utf-8")

        # 模拟单例被重建（进程内 reset / 首次在 worker 线程访问）
        tm2 = self._fresh_tm(tmp_path, monkeypatch)
        assert tm2._get_active_windows() is None, "活跃集合未知时必须返回 None 而非空集"
        assert mail.exists(), "活跃窗口未知时不得删除任何邮箱目录"
        assert tm2.is_team_member("win_01"), "活跃窗口未知时不得移除成员记录"

    def test_empty_sync_does_not_clear_known_active_set(self, tmp_path, monkeypatch):
        """空集合同步（窗口 __init__ 时序竞态）不得覆盖已知集合，也不得触发清理。"""
        tm = self._fresh_tm(tmp_path, monkeypatch)
        tm.set_active_window_ids({"win_01"})
        tm.join_team(window_id="win_01", agent_name="build")
        mail = tm._mailbox_dir(tm.DEFAULT_TEAM, "win_01") / "mail_x.json"
        mail.write_text("{}", encoding="utf-8")

        tm.set_active_window_ids(set())

        assert tm._get_active_windows() == {"win_01"}
        assert mail.exists(), "空集合同步不应删除在用邮箱目录"
        assert tm.is_team_member("win_01")

    def test_read_paths_do_not_trigger_cleanup(self, tmp_path, monkeypatch):
        """check_team_member 等读取路径（可能在 worker 线程）不得触发删除。"""
        tm = self._fresh_tm(tmp_path, monkeypatch)
        tm.set_active_window_ids({"win_01"})
        tm.join_team(window_id="win_01", agent_name="build")
        tm.join_team(window_id="win_02", agent_name="review")  # 尚未同步进活跃集
        mail2 = tm._mailbox_dir(tm.DEFAULT_TEAM, "win_02") / "mail_y.json"
        mail2.write_text("{}", encoding="utf-8")

        # 大量读取不应产生任何副作用
        for _ in range(5):
            tm.is_team_member("win_01")
            tm.get_members()
            tm.get_template()

        assert mail2.exists(), "读取路径不得清理成员邮箱"
        assert tm.is_team_member("win_02")

    def test_orphan_sweep_spares_active_windows(self, tmp_path, monkeypatch):
        """孤立目录清理必须同时满足『无 member 记录』且『窗口不活跃』。"""
        tm = self._fresh_tm(tmp_path, monkeypatch)
        tm.set_active_window_ids({"win_01"})
        tm.join_team(window_id="win_01", agent_name="build")

        # win_02 已建目录但 member 记录还没落库（join 中间态），且它是活跃窗口
        live_dir = tm._mailbox_dir(tm.DEFAULT_TEAM, "win_02")
        live_dir.mkdir(parents=True, exist_ok=True)
        # win_99 既无记录也不活跃 —— 真正的孤儿
        dead_dir = tm._mailbox_dir(tm.DEFAULT_TEAM, "win_99")
        dead_dir.mkdir(parents=True, exist_ok=True)

        tm.set_active_window_ids({"win_01", "win_02"})

        assert live_dir.exists(), "活跃窗口的邮箱目录不得被当作孤儿删除"
        assert not dead_dir.exists(), "既无记录又不活跃的目录应被清理"

    def test_stale_member_still_cleaned_when_active_known(self, tmp_path, monkeypatch):
        """正常场景不能被削弱：活跃集合明确时，失效成员仍要清理。"""
        tm = self._fresh_tm(tmp_path, monkeypatch)
        tm.set_active_window_ids({"win_01", "win_02"})
        tm.join_team(window_id="win_01", agent_name="build")
        tm.join_team(window_id="win_02", agent_name="review")

        tm.set_active_window_ids({"win_01"})

        assert tm.is_team_member("win_01")
        assert not tm.is_team_member("win_02")
        assert not tm._mailbox_dir(tm.DEFAULT_TEAM, "win_02").exists()


# ══════════════════════════════════════════════════════════
# 10. 回归：description 计数（修复 review 问题 3）
# ══════════════════════════════════════════════════════════


class TestDescriptionActiveCount:
    def test_handle_team_save_uses_active_count_not_len_instances(self, monkeypatch):
        """成员数排除无角色记录，同一角色的两个成员只合并模板条目。"""
        from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

        manager = Mock()
        manager.get_members.return_value = [
            {"agent_name": "build"},
            {"agent_name": " "},
            {"agent_name": "review"},
            {"agent_name": "build"},
        ]
        manager.get_template_for_run_id.return_value = {}
        templates = install_template(monkeypatch, "build", "review")
        win = team_window(monkeypatch, manager)
        win._team_run_id = "run-1"
        from plugins.session_backend.services import team_templates
        manager.is_team_member.return_value = True
        manager.get_member_run_id.return_value = "run-1"
        monkeypatch.setattr(team_templates, "teams", lambda: manager)
        monkeypatch.setattr(team_templates, "templates", lambda: templates)
        server = SimpleNamespace(get_current_session=lambda: SimpleNamespace(session_id="source"),
                                 _ui_session_id="source", owns_session=lambda _: True, _ui_agent="build")
        win.backend.team_template_action = lambda action, settled, **kw: settled(
            team_templates.template_action(server, action, **kw), None)
        monkeypatch.setattr(method_module("_handle_team_save"), "_bottom_notice", Mock())
        OpenAIChatToolWindow._handle_team_save(win, "saved")
        manager.get_members.assert_called_once_with(run_id="run-1")
        templates.save.assert_called_once()
        saved = templates.save.call_args.args[0]
        assert saved.description == "由 3 个活跃窗口保存（去重 2 个角色）"
        assert [a.agent_name for a in saved.agents] == ["build", "review"]


class TestLoadConfirmationDialog:
    def test_handle_team_load_uses_confirm_dialog(self, monkeypatch):
        """仅关闭弹窗、不触发确认信号时禁止启动团队或创建成员。"""
        manager = Mock()
        install_template(monkeypatch, "build", "review")
        dialog = mock_confirmation(monkeypatch, accept=False)
        win = team_window(monkeypatch, manager)
        win._handle_team_load("demo")
        dialog.assert_called_once()
        assert "build、review" in dialog.call_args.kwargs["content"]
        dialog.return_value.confirmed.connect.assert_called_once()
        dialog.return_value.exec_.assert_called_once()
        manager.start_team_run.assert_not_called()
        win.backend.create_team_member.assert_not_called()


class TestTemplateJoinDelayConstant:
    def test_template_join_delay_constant_defined(self):
        """保留正整数类型的兼容常量。"""
        from inspect import get_annotations

        from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

        assert get_annotations(OpenAIChatToolWindow)["_TEMPLATE_JOIN_DELAY_MS"] in (int, "int")
        delay = OpenAIChatToolWindow._TEMPLATE_JOIN_DELAY_MS
        assert type(delay) is int and delay > 0

    def test_handle_team_load_uses_constant_not_magic_number(self):
        """成员会话直接创建，不能重新引入旧窗口的 300ms 延迟。"""
        assert "team_template_action" in window_calls("_handle_team_load")
        from inspect import getsource
        from plugins.session_backend.services import api, team_round

        source = ast.unparse(method_node("_spawn_team_members"))
        assert "history_edits" in window_calls("_spawn_team_members")
        assert "team_spawn" in source and "self._create_team_member_session" in source
        assert '"team_spawn": team_round.spawn' in getsource(api._history_edits)
        worker = getsource(team_round.spawn)
        assert "create_member(" in worker
        assert not re.search(r"\b300\b", source + worker)


# ══════════════════════════════════════════════════════════
# 13. 角色描述注入：inject_team_context hook（按成员各自注入）
# ══════════════════════════════════════════════════════════


class TestInjectTeamContext:
    """SessionStart hook 按成员注入模板描述 + 该成员自己的角色描述。"""

    def _load_hook(self):
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            "inject_team_context_test",
            Path(__file__).resolve().parent.parent.parent
            / "plugins"
            / "system-hooks"
            / "hooks"
            / "inject_team_context.py",
        )
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod.hook

    def test_non_member_returns_empty(self, tmp_path):
        hook = self._load_hook()
        assert hook("SessionStart", {"is_team_member": False}) == ""

    def test_no_template_returns_empty(self, tmp_path, monkeypatch):
        from plugins.tool_backend.team import team_manager as tm_mod

        class _FakeTM:
            def get_template(self):
                return None

            def get_members(self):
                return []

        monkeypatch.setattr(tm_mod.TeamManager, "get_instance", staticmethod(lambda: _FakeTM()))
        hook = self._load_hook()
        assert hook("SessionStart", {"is_team_member": True}) == ""

    def test_meaningless_description_not_injected(self, tmp_path, monkeypatch):
        """用户自建模板的自动生成描述（由 N 个活跃窗口保存...）不注入。"""

        class _FakeTM:
            def get_template(self):
                return {"name": "t", "description": "由 3 个活跃窗口保存（去重 2 个角色）", "agents": []}

            def get_members(self):
                return []

        import plugins.tool_backend.team.team_manager as tm_module

        # 必须用 monkeypatch：直接赋值会永久污染 TeamManager，导致同一 pytest
        # 会话中后续用例（如 main_widget smoke）拿到 _FakeTM 而报 AttributeError。
        monkeypatch.setattr(tm_module.TeamManager, "get_instance", staticmethod(lambda: _FakeTM()))
        hook = self._load_hook()
        assert hook("SessionStart", {"is_team_member": True}) == ""

    def test_injects_template_desc_only_for_member_without_role_desc(self, tmp_path, monkeypatch):
        """成员无角色描述（旧模板）时只注入模板描述，不追加角色段落。"""

        class _FakeTM:
            def get_template(self):
                return {
                    "name": "t",
                    "description": "经典团队",
                    "agents": [{"agent_name": "build", "description": ""}],
                }

            def get_members(self):
                return [{"window_id": "win_01", "agent_name": "build"}]

        import plugins.tool_backend.team.team_manager as tm_module

        monkeypatch.setattr(tm_module.TeamManager, "get_instance", staticmethod(lambda: _FakeTM()))
        hook = self._load_hook()
        out = hook("SessionStart", {"is_team_member": True, "window_id": "win_01"})
        assert "团队「t」协作上下文" in out
        assert "经典团队" in out
        assert "你的角色" not in out

    def test_injects_template_desc_plus_own_role_desc(self, tmp_path, monkeypatch):
        """成员应收到模板描述 + 自己角色的描述（按成员各自注入）。"""

        class _FakeTM:
            def get_template(self):
                return {
                    "name": "t",
                    "description": "经典团队",
                    "agents": [
                        {"agent_name": "leader", "description": "统筹团队任务"},
                        {"agent_name": "build", "description": "负责编码实现"},
                    ],
                }

            def get_members(self):
                return [
                    {"window_id": "win_01", "agent_name": "leader"},
                    {"window_id": "win_02", "agent_name": "build"},
                ]

        import plugins.tool_backend.team.team_manager as tm_module

        monkeypatch.setattr(tm_module.TeamManager, "get_instance", staticmethod(lambda: _FakeTM()))
        hook = self._load_hook()

        # leader 窗口：只收到自己的角色描述
        out_leader = hook("SessionStart", {"is_team_member": True, "window_id": "win_01"})
        assert "团队「t」协作上下文" in out_leader
        assert "经典团队" in out_leader
        assert "你的角色「leader」：统筹团队任务" in out_leader
        assert "负责编码实现" not in out_leader, "不应注入其他成员的角色描述"

        # build 窗口：只收到 build 的角色描述
        out_build = hook("SessionStart", {"is_team_member": True, "window_id": "win_02"})
        assert "你的角色「build」：负责编码实现" in out_build
        assert "统筹团队任务" not in out_build, "不应注入其他成员的角色描述"

    def test_member_not_found_returns_empty(self, tmp_path, monkeypatch):
        """window_id 在成员列表中找不到时（不应发生）返回空，不崩溃。"""

        class _FakeTM:
            def get_template(self):
                return {"name": "t", "description": "经典团队", "agents": []}

            def get_members(self):
                return [{"window_id": "win_01", "agent_name": "build"}]

        import plugins.tool_backend.team.team_manager as tm_module

        monkeypatch.setattr(tm_module.TeamManager, "get_instance", staticmethod(lambda: _FakeTM()))
        hook = self._load_hook()
        # 描述有实际内容 → 注入模板描述；找不到角色 → 无角色段落
        out = hook("SessionStart", {"is_team_member": True, "window_id": "win_99"})
        assert "经典团队" in out
        assert "你的角色" not in out

    def test_legacy_string_agents_supported(self, monkeypatch):
        """旧模板 agents 为纯字符串列表时兼容：不崩溃、角色描述为空。"""
        from plugins.tool_backend.team import team_manager as tm_mod

        class _FakeTM:
            def get_template(self):
                return {
                    "name": "legacy",
                    "description": "旧格式团队",
                    "agents": ["leader", "build"],
                }

            def get_members(self):
                return [{"window_id": "win_01", "agent_name": "build"}]

        monkeypatch.setattr(tm_mod.TeamManager, "get_instance", staticmethod(lambda: _FakeTM()))
        hook = self._load_hook()
        out = hook("SessionStart", {"is_team_member": True, "window_id": "win_01"})
        assert "旧格式团队" in out
        assert "你的角色" not in out


# ══════════════════════════════════════════════════════════
# 14. team_list_members 角色描述显示
# ══════════════════════════════════════════════════════════


class TestTeamListMembersRoleDesc:
    """team_list_members 工具应显示成员的角色描述（来自模板上下文，无描述时兼容省略）。"""

    def _make_builtin_tools(self, window_id="win_01", agent_name="build"):
        """构造插件 impl 的 tool_ctx（含团队窗口上下文）"""
        return {"team_window_id": window_id, "team_agent_name": agent_name}

    def _make_tm(self, monkeypatch, template=None, members=None):
        from plugins.tool_backend.team import team_manager as tm_mod

        class _FakeTM:
            def __init__(self, template, members):
                self._template = template
                self._members = members

            def get_template(self):
                return self._template

            def get_members(self):
                return self._members

            def get_member_task_summary(self, window_id):
                return {"status": "idle", "subject": ""}

        manager = _FakeTM(template, members)
        monkeypatch.setattr(tm_mod.TeamManager, "get_instance", staticmethod(lambda: manager))

    def test_members_with_role_desc_shown(self, monkeypatch):
        """模板上下文含角色描述时，成员行下方显示角色描述。"""
        subagent = _load_subagent_tools()

        self._make_tm(
            monkeypatch,
            template={
                "name": "t",
                "description": "经典团队",
                "agents": [
                    {"agent_name": "leader", "description": "统筹团队任务"},
                    {"agent_name": "build", "description": "负责编码实现"},
                ],
            },
            members=[
                {"window_id": "win_01", "agent_name": "leader"},
                {"window_id": "win_02", "agent_name": "build"},
            ],
        )
        result = subagent._team_list_members(self._make_builtin_tools(window_id="win_01", agent_name="leader"))
        assert result.success
        content = result.content
        assert "leader@win_01" in content
        assert "统筹团队任务" in content
        assert "build@win_02" in content
        assert "负责编码实现" in content

    def test_members_without_role_desc_omitted(self, monkeypatch):
        """无角色描述（手动加入成员/旧模板）时不显示角色行，兼容。"""
        subagent = _load_subagent_tools()

        self._make_tm(
            monkeypatch,
            template={
                "name": "t",
                "description": "旧团队",
                "agents": [{"agent_name": "build", "description": ""}],
            },
            members=[{"window_id": "win_01", "agent_name": "build"}],
        )
        result = subagent._team_list_members(self._make_builtin_tools())
        assert result.success
        content = result.content
        assert "build@win_01" in content
        assert "角色:" not in content

    def test_no_template_still_lists_members(self, monkeypatch):
        """未加载模板（手动加入团队）时仍能列出成员，不显示角色描述。"""
        subagent = _load_subagent_tools()

        self._make_tm(
            monkeypatch,
            template=None,
            members=[
                {"window_id": "win_01", "agent_name": "build"},
                {"window_id": "win_02", "agent_name": "plan"},
            ],
        )
        result = subagent._team_list_members(self._make_builtin_tools())
        assert result.success
        assert "build@win_01" in result.content
        assert "plan@win_02" in result.content
        assert "角色:" not in result.content


# ══════════════════════════════════════════════════════════
# 15. /team --load 缺失角色降级为 prompt_sections 注入
# ══════════════════════════════════════════════════════════


class TestLoadMissingDegradation:
    """修复说明：原 `_handle_team_load` 缺失分支弹 InfoBar.error 中止，改为降级到

    `prompt_sections` 注入补全流程（极简方案：统一走 `CommandNeedDegrade` 异常）：
    1. `_handle_team_load` 缺失分支抛 `CommandNeedDegrade("team", ...)`（不再弹 InfoBar）
    2. `_execute_command` 捕获异常 → select_prompt 按参数匹配 `<!-- section:xxx -->` 段，
       写 `session.metadata["_pending_command"]`，置 `_team_load_degraded=True`
    3. `_on_send_clicked` FUNCTION 分支统一走 handler（`_execute_command`），
       之后检查 `_team_load_degraded` 决定是否继续 send_message
    4. 已删除 `_prompt_matched` 整段计算（不再硬编码 --load=/--create=）
    5. `plugins/system-commands/commands/team.md` frontmatter 保持 `prompt_sections` 单字段
    """

    @staticmethod
    def _team_md_path() -> Path:
        return Path(__file__).resolve().parent.parent.parent / "plugins" / "system-commands" / "commands" / "team.md"

    def test_handle_team_load_missing_raises_command_need_degrade(self, monkeypatch):
        """缺失角色走命令降级，同时禁止报错、弹窗或创建半个团队。"""
        from plugins.session_backend.core.commands.command_manager import CommandNeedDegrade

        manager = Mock()
        install_template(monkeypatch, "build", "analyst", "tester")
        dialog = mock_confirmation(monkeypatch, accept=True)
        win = team_window(monkeypatch, manager)
        notice = Mock()
        monkeypatch.setattr(method_module("_handle_team_load"), "_bottom_notice", notice)
        with pytest.raises(CommandNeedDegrade) as exc:
            win._handle_team_load("demo")
        assert exc.value.command_name == "team"
        assert exc.value.remainder == "--load=demo 缺失角色: analyst, tester"
        assert "_degrade_team_load_to_prompt" not in window_calls("_handle_team_load")
        notice.assert_not_called()
        dialog.assert_not_called()
        manager.start_team_run.assert_not_called()
        win.backend.create_team_member.assert_not_called()

    def test_command_need_degrade_exception_exists(self):
        """`plugins/session_backend/core/commands/command_manager.py` 必须定义 `CommandNeedDegrade` 异常类。"""
        import ast as _ast

        src_path = (
            Path(__file__).resolve().parent.parent.parent
            / "plugins"
            / "session_backend"
            / "core"
            / "commands"
            / "command_manager.py"
        )
        _tree = _ast.parse(src_path.read_text(encoding="utf-8"))

        found = False
        for node in _ast.walk(_tree):
            if isinstance(node, ast.ClassDef) and node.name == "CommandNeedDegrade":
                # 必须是 Exception 子类
                bases = [_ast.unparse(b) for b in node.bases]
                assert any("Exception" in b for b in bases), (
                    f"CommandNeedDegrade 必须是 Exception 子类，实际 bases={bases}"
                )
                # 构造器必须接收 command_name / remainder / degrade_section
                init = next((n for n in node.body if isinstance(n, ast.FunctionDef) and n.name == "__init__"), None)
                assert init is not None, "CommandNeedDegrade 必须定义 __init__"
                init_src = _ast.unparse(init)
                assert "command_name" in init_src and "remainder" in init_src, (
                    "CommandNeedDegrade.__init__ 必须接收 command_name 和 remainder"
                )
                found = True
                break
        assert found, "command_manager.py 必须定义 CommandNeedDegrade 异常类"

    def test_handle_team_load_keeps_confirm_dialog_for_normal_path(self, monkeypatch):
        """确认信号发出之后，按模板顺序创建成员，命令入口允许激活新会话。"""
        manager = Mock()
        manager.start_team_run.return_value = "new-run"
        install_template(monkeypatch, "build", "review")
        dialog = mock_confirmation(monkeypatch, accept=True)
        win = team_window(monkeypatch, manager)
        win._handle_team_load("demo")
        dialog.assert_called_once()
        dialog.return_value.confirmed.connect.assert_called_once()
        dialog.return_value.exec_.assert_called_once()
        manager.start_team_run.assert_called_once_with(force=True)
        calls = win.backend.create_team_member.call_args_list
        assert [c.args[0] for c in calls] == ["build", "review"]
        assert all(c.kwargs["run_id"] == "new-run" and c.kwargs["team_label"] == "demo" for c in calls)

    def test_handle_team_load_resets_team_project_from_source_tab(self, monkeypatch):
        """先启动 run、再写源项目，创建成员时项目必须已经可读。"""
        manager = Mock()
        manager.start_team_run.return_value = "new-run"
        install_template(monkeypatch, "build")
        win = team_window(monkeypatch, manager)
        manager.set_project_for_run_id.side_effect = lambda *a: manager.start_team_run.assert_called_once()
        def create(*args, **kwargs):
            manager.set_project_for_run_id.assert_called_once_with(win._current_project, kwargs["run_id"])
            return Mock(session_id="created")

        win.backend.create_team_member.side_effect = create
        win._handle_team_load("demo", confirmed_roles=("build",))
        win.backend.create_team_member.assert_called_once()
        manager.set_project_for_run_id.assert_called_once_with("项目A", "new-run")

    def test_execute_command_catches_degrade_and_injects_prompt(self, monkeypatch):
        """真实加载缺失角色，命令分发器应选中降级段，并替换会话中的旧指令。"""
        from plugins.qt_frontend import dependencies
        from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

        manager = Mock()
        install_template(monkeypatch, "analyst")
        win = team_window(monkeypatch, manager)
        win._function_command_handlers = {"team": lambda args: win._handle_team_load(args.removeprefix("--load="))}
        session = SimpleNamespace(metadata={"_pending_skill": "old", "_pending_command": "old"})
        win.session_manager = Mock(get_current_session=Mock(return_value=session))
        commands = Mock()
        commands.select_prompt.return_value = "请补全缺失角色"
        from plugins.session_backend.core.commands.command_manager import CommandManager

        monkeypatch.setattr(CommandManager, "get_instance", staticmethod(lambda: commands))
        assert OpenAIChatToolWindow._execute_command(win, "team", "--load=demo") is False
        commands.select_prompt.assert_called_once_with("team", "--load=demo 缺失角色: analyst")
        assert session.metadata["_pending_command"] == {
            "prompt_text": "请补全缺失角色",
            "command_name": "team",
            "remainder": "--load=demo 缺失角色: analyst",
        }
        assert "_pending_skill" not in session.metadata
        assert win._team_load_degraded is True
        manager.start_team_run.assert_not_called()

    @pytest.mark.parametrize("degraded", [True, False])
    def test_on_send_clicked_recognizes_degraded_flag(self, monkeypatch, degraded):
        """流式中只有降级命令继续入队，降级标记仅消费一次。"""
        from plugins.qt_frontend.main_widget import OpenAIChatToolWindow
        from plugins.session_backend.core.commands.command_manager import CommandManager, CommandResult, CommandType

        commands = Mock()
        commands.execute.return_value = CommandResult(
            CommandType.FUNCTION, command_name="team", remainder="--load=demo"
        )
        monkeypatch.setattr(CommandManager, "get_instance", lambda: commands)
        win = SimpleNamespace(
            _current_session_id="team-degraded",
            _reset_bottom_follow=Mock(),
            _is_streaming=True,
            input_area=Mock(),
            _schedule_busy_send=Mock(),
            _get_session_model_config=Mock(return_value={"模型名称": "test-model"}),
            _valid_configs={"test-provider": {"模型名称": "test-model"}},
        )

        def execute(command, remainder):
            win._team_load_degraded = degraded
            return not degraded

        win._execute_command = Mock(side_effect=execute)
        OpenAIChatToolWindow._on_send_clicked(win, "/team --load=demo", preserve_input=True)
        win._execute_command.assert_called_once_with("team", "--load=demo")
        assert win._team_load_degraded is False
        if degraded:
            win._schedule_busy_send.assert_called_once()
            assert win._schedule_busy_send.call_args.args[0] == "/team --load=demo"
        else:
            win._schedule_busy_send.assert_not_called()
        win.input_area.toggle_send_button.assert_not_called()

    def test_prompt_matched_removed_from_on_send_clicked(self):
        """禁止重新硬编码参数匹配逻辑。"""
        source = ast.unparse(method_node("_on_send_clicked"))
        assert "_prompt_matched" not in source
        assert not re.search(r"""['"]--load=['"]\s+in\s+_active""", source)

    def test_execute_command_path_not_depend_on_prompt_matched(self):
        assert "_prompt_matched" not in ast.unparse(method_node("_execute_command"))

    def test_team_md_load_missing_section_and_frontmatter(self):
        """`plugins/system-commands/commands/team.md` 必须含 load_missing section + prompt_sections 映射 + 提示流程。

        极简方案：frontmatter 保持 `prompt_sections` 单字段（含 --create= 与 --load=），
        不拆分 prompt_degrade_sections。
        """
        team_md_path = self._team_md_path()
        team_md = team_md_path.read_text(encoding="utf-8")

        # frontmatter 必须含 --create=: "create" 与 --load=: "load_missing" 映射
        assert "--create=:" in team_md and '"create"' in team_md, (
            'frontmatter prompt_sections 必须含 `--create=: "create"` 映射'
        )
        assert "--load=:" in team_md and '"load_missing"' in team_md, (
            'frontmatter prompt_sections 必须含 `--load=: "load_missing"` 映射（不拆分字段）'
        )
        # 不应出现 prompt_degrade_sections 拆分字段
        assert "prompt_degrade_sections" not in team_md, "极简方案下 team.md 不应引入 prompt_degrade_sections 字段"

        # section 起始标记必须独占一行且唯一
        section_markers = re.findall(r"^<!-- section:load_missing -->$", team_md, re.MULTILINE)
        assert len(section_markers) == 1, (
            f"`<!-- section:load_missing -->` 起始标记必须独占一行且唯一，实际 {len(section_markers)} 次"
        )

        # section 自成一体：含 question 工具 + 骨架写入 + 重新 /team --load= 提示
        # 用整行作为 section_start，保证我们的索引对齐真正独立段的开始
        section_start = re.search(r"^<!-- section:load_missing -->$", team_md, re.MULTILINE).start()
        section_end = team_md.index("\n<!-- end -->", section_start)
        section_body = team_md[section_start:section_end]
        assert "question" in section_body, "load_missing section 应指导 AI 使用 question 工具逐项确认"
        assert "write" in section_body, "load_missing section 应包含 write 工具写入骨架指令"
        assert "/team --load=" in section_body, "load_missing section 应提示用户重新执行 `/team --load=<name>` 完成加载"
        assert "user-custom/agents/" in section_body, (
            "load_missing section 应说明写到 `~/.drifox/plugins/user-custom/agents/<role>.md`"
        )

        # 🆕 公共规范必须位于 section 之外（create 段之前），供两个 section 共享
        create_start = team_md.index("<!-- section:create -->")
        common_part = team_md[:create_start]
        for kw in ("权限推导规则", "骨架模板", "mkdir", "文件路径约定", "加载时机"):
            assert kw in common_part, f"团队公共创建规范区必须含 {kw}（位于 section 之外）"
        # 公共区不得包含 section 起始标记（避免 select_prompt 误解析）
        assert "<!-- section:" not in common_part.split("<!--")[0], "公共区不应出现 section 起始标记"

        # 公共规范不允许在 load_missing section 内重复内嵌（已提取到公共区）
        assert "### 1. 完整骨架模板" not in section_body, (
            "load_missing section 不应再内嵌完整骨架模板（已提取到公共区，重复会导致注入膨胀）"
        )
        assert "### 3. 权限推导规则" not in section_body, (
            "load_missing section 不应再内嵌权限推导规则（已提取到公共区，由公共区共享）"
        )

        # 🆕 select_prompt 过滤后公共规范始终保留（与命令报错回退兜底联动）
        from plugins.session_backend.core.commands.builtin_commands import _load_command_file
        from plugins.session_backend.core.commands.command_manager import CommandManager, CommandType

        _loaded = _load_command_file(team_md_path)
        _cm = CommandManager.get_instance()
        _cm.register(
            name="team",
            command_type=CommandType.FUNCTION,
            description="t",
            prompt_text=_loaded["prompt_text"],
            parameters=_loaded["parameters"],
            prompt_sections=_loaded["prompt_sections"],
        )
        for _marker, _sec in (
            ("--create=x", "任务：创建"),
            ("--load=x 缺失角色: a", "任务：补全"),
        ):
            _out = _cm.select_prompt("team", _marker) or ""
            assert _out.count("### 1. 完整骨架模板") == 1, (
                f"select_prompt({_marker!r}) 必须保留公共骨架模板且只出现一次"
            )
            assert "权限推导规则" in _out, f"select_prompt({_marker!r}) 必须保留权限推导规则公共规范"
            assert _sec in _out, f"select_prompt({_marker!r}) 必须包含对应 section"
        # 无匹配参数时（命令报错回退场景）至少返回公共规范，而非空字符串
        _fallback = _cm.select_prompt("team", "--unknown") or ""
        assert _fallback.strip(), "select_prompt 无匹配参数时必须返回公共规范（不能为空字符串）"
        assert "### 1. 完整骨架模板" in _fallback, "无匹配参数时回退内容必须含公共骨架模板"


# ══════════════════════════════════════════════════════════
# 16. 历史会话恢复重新登记团队成员（leader 可见性修复）
# ══════════════════════════════════════════════════════════


class TestHistorySessionRestoreRegistersTeamMember:
    """会话化：恢复团队会话 → 按 session_id 重新登记团队成员（leader 可见）。

    沿用修复语义：打开历史团队会话只设 UI 标记不够，必须补 join_team +
    _start_team_watcher + _sync_active_windows_to_team_manager。
    会话化后成员身份 = session_id（记录里的 session_id，不再是窗口 id）。
    """

    def test_team_branch_calls_join_watcher_sync(self, monkeypatch):
        """从会话切换入口恢复经清理的团队信息，缺失会话 id 时禁止注册。"""
        from plugins.session_backend.services import team_identity as dependencies

        switch_src = ast.unparse(method_node("_switch_to_session_by_id"))
        assert "self._sync_team_markers_from_record(session_record)" in switch_src
        manager = Mock()
        manager.get_members.return_value = []
        monkeypatch.setattr(dependencies, "teams", lambda: manager)
        inst = self._make_window_stub()
        record = {"team_run_id": " run-1 ", "team_name": " demo ", "agent_name": " review "}
        inst._sync_team_markers_from_record(record)
        manager.join_team.assert_not_called()
        inst._start_team_watcher.assert_not_called()
        inst._sync_active_windows_to_team_manager.assert_not_called()

        inst.history_manager.peek_session_record.return_value = dict(
            session_id="member", team_run_id="run-1", agent_name="review", team_name="demo"
        )
        inst._sync_team_markers_from_record(dict(record, session_id=" member "))
        manager.join_team.assert_called_once_with(
            window_id="member", agent_name="review", run_id="run-1", team_label="demo"
        )
        inst._start_team_watcher.assert_not_called()
        inst._sync_active_windows_to_team_manager.assert_called_once_with()
        assert (inst._team_run_id, inst._team_name, inst._team_agent_name) == ("run-1", "demo", "review")

    @staticmethod
    def _make_window_stub():
        """构造轻量窗口实例（__new__ 绕过 __init__），仅提供 _sync_team_markers_from_record 依赖。"""
        from unittest.mock import MagicMock

        import plugins.qt_frontend.main_widget as mw

        inst = mw.OpenAIChatToolWindow.__new__(mw.OpenAIChatToolWindow)
        inst._is_streaming = False
        inst._window_id = "win_restore_host"
        inst._team_run_id = ""
        inst._team_name = ""
        inst._team_agent_name = ""
        inst._current_agent = "build"
        inst.backend = MagicMock()
        inst.backend.get_current_session.return_value = None
        inst.backend.get_agent.return_value = MagicMock()
        inst.history_manager = MagicMock()
        inst.session_manager = MagicMock()
        inst.session_manager.get_current_session.return_value = None
        inst._tool_permission_controller = None
        inst._refresh_team_ui = MagicMock()
        inst._start_team_watcher = MagicMock()
        inst._sync_active_windows_to_team_manager = MagicMock()
        inst._apply_agent_command_permissions = MagicMock()
        inst._on_agent_changed = MagicMock()
        return inst

    @staticmethod
    def _isolate_main_widget_deps(monkeypatch, tmp_path):
        """隔离 TeamManager 数据目录 + Settings 单例依赖。"""
        from types import SimpleNamespace

        from plugins.tool_backend.team import team_manager as tm_mod

        def _real_get_instance(cls):
            if cls._instance is None:
                with cls._lock:
                    if cls._instance is None:
                        cls._instance = cls()
            return cls._instance

        monkeypatch.setattr(tm_mod.TeamManager, "get_instance", classmethod(_real_get_instance))
        monkeypatch.setattr(tm_mod.TeamManager, "_get_teams_dir", staticmethod(lambda: tmp_path))
        monkeypatch.setattr(tm_mod.TeamManager, "_instance", None)

        import plugins.qt_frontend.main_widget as mw

        monkeypatch.setattr(mw, "_cleanup_global_lru_caches", lambda: None)
        monkeypatch.setattr(
            mw,
            "base_settings",
            lambda: SimpleNamespace(llm_primary_agent=SimpleNamespace(value="build")),
        )
        return mw, tm_mod

    def test_end_to_end_team_session_restore_registers_member(self, tmp_path, monkeypatch):
        """行为级：恢复团队会话 → 会话被登记为成员（成员 id = session_id）+ watcher/同步被调用。"""
        mw, tm_mod = self._isolate_main_widget_deps(monkeypatch, tmp_path)
        inst = self._make_window_stub()
        inst.history_manager.peek_session_record.return_value = dict(
            session_id="sess_restore_001", team_run_id="team-run-001", agent_name="build", team_name="default"
        )
        inst._sync_team_markers_from_record(
            {
                "session_id": "sess_restore_001",
                "title": "团队会话",
                "team_run_id": "team-run-001",
                "team_name": "default",
                "agent_name": "build",
                "project": "默认项目",
            }
        )

        tm = tm_mod.TeamManager.get_instance()
        assert tm.is_team_member("sess_restore_001"), "恢复团队会话后必须登记为团队成员（会话身份）"
        inst._start_team_watcher.assert_not_called()
        assert inst._sync_active_windows_to_team_manager.called, "必须同步活跃会话集合"
        assert inst._team_run_id == "team-run-001", "UI 投影标记必须保留"
        assert inst._team_agent_name == "build", "UI 投影标记必须保留"

    def test_end_to_end_plain_session_not_registered(self, tmp_path, monkeypatch):
        """行为级：普通会话（无 team_run_id）加载不触发 join_team，并清空团队投影标记。"""
        mw, tm_mod = self._isolate_main_widget_deps(monkeypatch, tmp_path)
        inst = self._make_window_stub()
        inst._team_run_id = "old-run"
        inst._team_name = "old"
        inst._team_agent_name = "build"
        inst._sync_team_markers_from_record(
            {"session_id": "sess_plain_001", "title": "普通会话", "project": "默认项目"}
        )

        tm = tm_mod.TeamManager.get_instance()
        assert not tm.is_team_member("sess_plain_001"), "普通会话不得登记为团队成员"
        assert not inst._start_team_watcher.called, "普通会话不得启动邮箱 watcher"
        assert inst._team_run_id == "" and inst._team_agent_name == "", "普通会话必须清空团队投影标记"
        assert inst._refresh_team_ui.called, "清空团队标记后应刷新 UI（恢复独立配色）"

    def test_record_run_id_with_empty_agent_name_skips_register(self, tmp_path, monkeypatch):
        """agent_name 为空（纯空白）→ 有 team_run_id 也不登记成员（守卫拦截）。"""
        mw, tm_mod = self._isolate_main_widget_deps(monkeypatch, tmp_path)
        inst = self._make_window_stub()
        inst._sync_team_markers_from_record(
            {
                "session_id": "sess_empty_agent_001",
                "title": "团队会话（无 agent）",
                "team_run_id": "team-run-002",
                "team_name": "default",
                "agent_name": "   ",
                "project": "默认项目",
            }
        )

        tm = tm_mod.TeamManager.get_instance()
        assert not tm.is_team_member("sess_empty_agent_001"), "agent_name 为空时不得登记团队成员"
        assert not inst._start_team_watcher.called, "agent_name 为空时不得启动 watcher"
        assert not inst._sync_active_windows_to_team_manager.called, "agent_name 为空时不得同步活跃集合"

    def test_registered_member_with_different_agent_name_triggers_rejoin(self, tmp_path, monkeypatch):
        """会话已登记为 build，恢复会话 agent_name 是 review → rejoin 覆盖（防漂移）。"""
        mw, tm_mod = self._isolate_main_widget_deps(monkeypatch, tmp_path)
        tm = tm_mod.TeamManager.get_instance()

        tm.join_team(window_id="sess_agent_001", agent_name="build")

        inst = self._make_window_stub()
        inst._sync_team_markers_from_record(
            {
                "session_id": "sess_agent_001",
                "title": "团队会话",
                "team_run_id": "team-run-003",
                "team_name": "default",
                "agent_name": "review",
                "project": "默认项目",
            }
        )

        members = {m["window_id"]: m for m in tm.get_members()}
        assert members["sess_agent_001"]["agent_name"] == "review", "agent_name 不一致时必须 rejoin 覆盖"
        inst._start_team_watcher.assert_not_called()
        assert inst._sync_active_windows_to_team_manager.called, "rejoin 后必须同步活跃集合"

    def test_existing_window_member_skips_redundant_watcher_sync(self, tmp_path, monkeypatch):
        """已是成员且这一轮监听已启动 → 跳过重复 join/watcher/同步。"""
        from types import SimpleNamespace

        mw, tm_mod = self._isolate_main_widget_deps(monkeypatch, tmp_path)
        tm = tm_mod.TeamManager.get_instance()

        tm.join_team(window_id="sess_agent_002", agent_name="review", run_id="team-run-004")

        inst = self._make_window_stub()
        inst._team_watch_guard_timer = SimpleNamespace(isActive=lambda: True)
        inst._team_watch_run_id = "team-run-004"
        inst._sync_team_markers_from_record(
            {
                "session_id": "sess_agent_002",
                "title": "团队会话",
                "team_run_id": "team-run-004",
                "team_name": "default",
                "agent_name": "review",
                "project": "默认项目",
            }
        )

        assert tm.is_team_member("sess_agent_002"), "成员身份必须保留"
        members = {m["window_id"]: m for m in tm.get_members()}
        assert members["sess_agent_002"]["agent_name"] == "review", "agent_name 不得被改写"
        assert not inst._start_team_watcher.called, "已注册且 agent 一致时不得重复启动 watcher"
        assert not inst._sync_active_windows_to_team_manager.called, "已注册且 agent 一致时不得重复同步"


# ══════════════════════════════════════════════════════════
# 15. 回归：团队邮件发件人角色（build 固化 bug）
# ══════════════════════════════════════════════════════════


class TestTeamMailSenderRoleGuard:
    """修复：团队窗口邮件发件人恒为 build（ChatEngine 400ms 延迟创建竞态）。

    线上症状：任务邮件第一行「📨 来自 [build@win_206]」不显示实际成员角色。
    根因链：
    1. _join_new_window_for_template（300ms 回调）→ _on_agent_changed 有
       `not self.backend.chat_engine` 守卫，而 ChatEngine 是 400ms 延迟创建，
       回调时必然未就绪 → 提前 return → switch_agent/set_team_context 未写入正确角色；
    2. _deferred_create_tool_resources 默认 agent = list_agents()[0]（恰为 build）；
    3. _load_agent_list 无按钮组分支用默认 _current_agent（"build"）二次覆盖。
    会话化后，成员会话引擎沿用会话角色，窗口加载列表时团队角色优先。
    """

    def test_join_poll_waits_chat_engine(self):
        """会话化：成员会话引擎按会话角色/团队策略组装（不再需要延迟轮询窗口就绪）。"""
        import ast

        backend_src = (
            Path(__file__).resolve().parent.parent.parent
            / "plugins"
            / "session_backend"
            / "core"
            / "conversation"
            / "backend.py"
        ).read_text(encoding="utf-8")
        tree = ast.parse(backend_src)
        target = None
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name == "_default_session_engine_factory":
                target = node
                break
        assert target is not None, "缺少 _default_session_engine_factory"
        src = ast.unparse(target)
        # 引擎钩子策略按会话 id 判定（团队会话 → team_member 策略）
        assert "self._resolve_hook_policy_id(sid)" in src
        # 会话自带角色（metadata.agent）→ 引擎角色（团队角色随会话走，不依赖窗口切换时序）
        assert "session_agent" in src

    @pytest.mark.parametrize(
        ("team", "current", "expected"), [("review", "build", "review"), ("", "plan", "plan"), ("", None, "build")]
    )
    def test_load_agent_list_prefers_team_agent(self, team, current, expected):
        """团队角色优先，其次沿用当前角色，未指定时才回退 build。"""
        from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

        win = SimpleNamespace(backend=Mock(engine_state=None), _team_agent_name=team)
        if current is not None:
            win._current_agent = current
        OpenAIChatToolWindow._load_agent_list(win)
        assert win._current_agent == expected
        win.backend.set_current_agent.assert_called_once_with(expected)

    @pytest.mark.parametrize("defer", [True, False])
    def test_on_agent_changed_guard_kept(self, defer):
        """引擎未就绪不写当前角色。就绪后切换一次并清空待处理状态。"""
        from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

        win = SimpleNamespace(
            backend=Mock(engine_state=None),
            _current_agent="build",
            _pending_agent_switch=None,
            _update_agent_status=Mock(),
            _invalidate_welcome_card=Mock(),
            _displayed_session_id="session",
        )
        OpenAIChatToolWindow._on_agent_changed(win, "review", defer=defer)
        assert win._current_agent == "build"
        assert win._pending_agent_switch == ("review" if defer else None)
        win.backend.switch_agent.assert_not_called()

        win.backend.engine_state = object()
        OpenAIChatToolWindow._on_agent_changed(win, "review", defer=defer)
        assert win._current_agent == "review"
        assert win._pending_agent_switch is None
        win.backend.switch_agent.assert_called_once_with("review")
