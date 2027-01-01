"""用实际系统插件验证从自然语言、按需定义到执行的链路。不会启用用户插件或远程服务。"""

import json
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from tests.runtime_probe import dispatch_calls, drive, model_probe

from plugins.context_pipeline.core.context.budget import resolve_context_budget
from plugins.session_backend.core.conversation.chat_session import ChatSession
from plugins.foundation.infra.token_estimator import count_tools_tokens
from plugins.tool_backend.execution.resources import ToolResources
from tests.runtime_probe import runtime_port
from drifox_zero import sdk
from plugins.tool_backend.loaders.plugin_tool_loader import load_plugin_tools
from plugins.tool_backend.toolkit import compact_tool_schemas
from plugins.tool_backend.toolkit.tool_loading import project_tools, fit_tool_budget
from plugins.assistant_hub.tools import schema_filter
from tests.core.tool_discovery_fixtures import lab as lab

# 每组预期的是本仓库可用的首选入口，多文件修改按路径逐个 edit。
TASKS = {
    "scan_repo": [
        "快速熟悉这个仓库的结构",
        "先给我项目架构概览",
        "map the repository layout",
        "这个代码库大致怎么组织的",
        "梳理下仓库目录结构",
    ],
    "list": [
        "列出当前文件夹下有哪些子目录",
        "看看根目录都有啥",
        "list directory contents",
        "项目根目录下有什么",
        "show files in the current folder",
    ],
    "glob": [
        "找出所有 .tsx 文件",
        "按文件名匹配 **/*.py",
        "find files named package.json",
        "有哪些单元测试文件",
        "把仓库里所有的 yaml 文件都找出来",
        "查一下哪个目录下有 pyproject.toml",
        "find all *.test.ts files",
    ],
    "read": [
        "打开 src/main.py 看第 30 到 60 行",
        "读一下 README.md",
        "查看配置文件内容",
        "read the last 20 lines of app.log",
        "看下 package.json",
        "显示这个文件最后50行",
        "打开 docs/guide.md",
        "view_image 本地图片 查看 png",
        "查看本地图片",
        "view local image",
    ],
    "grep": [
        "全仓搜一下调用 getSession 的地方",
        "在哪些文件里出现了这个报错字符串",
        "正则查找 TODO 注释",
        "search for text in source files",
        "搜一下仓库里的 logger.error",
        "用正则匹配 FIXME",
        "搜一下哪里有这段字符串",
    ],
    "lsp": [
        "跳到这个函数的定义",
        "查找符号引用",
        "这个方法都被谁调用了",
        "列出当前文件里的类和方法",
        "变量悬停类型信息",
        "检查 TypeScript 类型错误",
        "go to definition",
        "find references to this method",
        "show diagnostics for this file",
        "找下 UserService 的所有引用",
        "这个接口在哪声明的",
        "看看这个类暴露了哪些方法",
        "列一下文件的 symbols",
    ],
    "edit": [
        "把这个文件里的旧文案替换掉",
        "只修改函数里的一行代码",
        "replace this exact text in a file",
        "把函数名从 foo 改成 bar",
        "修改现有文件的一小段内容",
        "一次性编辑多个文件",
    ],
    "multi_edit": ["同一文件批量替换多处文本", "apply multiple edits to one file", "同个文件里改三处"],
    "write": [
        "新建配置文件",
        "把结果写入新文件",
        "create a new source file",
        "创建一个新脚本文件",
        "write a config file",
    ],
    "bash": [
        "跑一下单元测试",
        "把失败的单测再跑一遍",
        "只运行失败的测试用例",
        "执行 pytest tests/ -x",
        "run unit tests",
        "运行 ruff check",
        "对代码执行格式化",
        "运行 pyright",
        "检查当前 Git 工作区状态",
        "看看这次改动的 diff",
        "查看最近三条提交记录",
        "git blame this line",
        "切换到另一个 git 分支",
        "安装项目依赖",
        "用 pnpm 安装依赖",
        "npm run build",
        "编译并构建项目",
        "构建 Docker 镜像",
        "查看当前 Python 版本",
        "执行数据库迁移",
        "run a shell command",
        "看一下有哪些未提交修改",
        "找出上次是谁改的这一行",
        "用 uv 跑全部回归",
        "跑一遍 lint",
        "看下 git 最近提交",
        "运行 eslint",
        "build the docker image",
        "install project dependencies",
        "run the test suite",
        "列出仓库里有哪些分支",
    ],
    "background_task": [
        "在后台启动前端开发服务器",
        "启动本地 dev server 不要阻塞对话",
        "查看后台任务日志",
        "停止刚才的开发服务",
        "start a background process",
        "tail background task logs",
        "起一下前端服务",
        "把 npm run dev 挂到后台",
        "看看刚才启动的服务日志",
        "stop the dev server",
    ],
    "manage_worktree": [
        "创建独立的 Git 工作树",
        "列出当前 worktree",
        "把工作树合并回主分支",
        "create a git worktree",
        "单独开个 worktree 做这个功能",
    ],
    "webfetch": ["打开这个链接读取网页内容", "fetch a URL", "获取这个 URL 的网页内容"],
    "websearch": ["上网查一下官方文档", "search the web for documentation", "搜一下网上关于这个库的资料"],
    "programmatic": ["编排多个工具调用", "用脚本串联多个工具并汇总结果"],
    "subagent": ["委派给子代理并行检查", "delegate to a subagent"],
    "subagent_status": ["查看子代理运行状态"],
    "todowrite": ["创建待办清单"],
    "todoread": ["查看待办列表"],
    "update_handoff": ["生成新会话交接文档"],
    "show_artifacts": ["把生成的文件放入成果栏", "在汇报中展示生成的视频", "交付截图和图表", "show the exported video"],
    "memory_read": ["读取项目记忆"],
    "memory_write": ["将编码规范写入项目记忆"],
    "skill": ["加载一个已有技能"],
    "mcp_manage": ["列出按需的 MCP 服务"],
}


# 第二批自由表述覆盖带路径的操作、口语化任务和 URL 歧义。
for _tool, _queries in {
    "bash": [
        "请确认当前分支有没有没提交的代码",
        "帮我 git diff --stat 看看",
        "为这个包执行一次完整回归",
        "run npm run lint",
        "验证这个项目能否成功编译",
        "同步开发依赖并跑测试",
    ],
    "lsp": ["找出谁调用了 parseConfig", "lookup the definition of loadUser", "这个函数是在哪实现的"],
    "read": ["读下 package.json 中的 scripts", "show lines 10-35 of app.py"],
    "glob": ["定位所有名为 Dockerfile 的文件", "列出 src/**/*.vue"],
    "grep": ["检查整个项目哪里用了 oldApi", "全局搜索关键字 FIXME"],
    "background_task": ["启动 Vite 并让它在后台一直跑", "run the dev server in the background"],
    "edit": ["把 main.py 的 timeout 从 5 改成 10"],
    "write": ["创建 src/index.ts 写个 hello world"],
    "scan_repo": ["帮我大致熟悉一下这个项目的目录结构"],
    "manage_worktree": ["单独弄个工作树修 bug"],
    "list": ["列一下 src/ 下面都有什么"],
    "webfetch": ["打开 https://example.com 看文档"],
    "websearch": ["联网搜索这个包的使用文档"],
}.items():
    TASKS[_tool].extend(_queries)


@pytest.fixture
def coding(lab, monkeypatch, tmp_path):
    from plugins.tool_backend.toolkit.tool_name_mapper import ToolNameMapper

    monkeypatch.setattr(ToolNameMapper, "_alias_snapshot", None)
    monkeypatch.setattr(sdk, "get_local_skills", lambda project_dir: [])
    lab.setting.value = False
    lab.ex._workdir = str(tmp_path)
    root = Path(__file__).resolve().parents[2] / "plugins"
    load_plugin_tools(lab.reg, [root])
    lab.schemas = compact_tool_schemas(lab.reg.schemas())
    lab.cfg = SimpleNamespace(tool_loading=SimpleNamespace(value="auto"), pinned_tools=SimpleNamespace(value=[]))
    return lab


def test_bundled_tools_discoverable_by_task(coding, monkeypatch):
    from importlib import import_module

    from plugins.foundation.utils.utils import _directory_skills
    from plugins.tool_backend.loaders.plugin_tool_loader import _PluginRegistryProxy

    root = Path(__file__).resolve().parents[2] / "plugins/system-skills/skills"
    skills = list(_directory_skills(root, "system-skills", True))
    assert any(s["name"] == "drifox-help" for s in skills)
    monkeypatch.setattr(sdk, "get_local_skills", lambda project_dir: skills)
    assert "manage_capabilities" not in coding.call("tool_search", mode="list").content
    coding.setting.value = True
    module = import_module("plugins.capability-manager.tools.manage")
    monkeypatch.setattr(module, "caps_for", lambda *a, **k: lambda key, default: True)
    module.register(_PluginRegistryProxy(coding.reg, "capability-manager"))
    missed = []
    for query, name in (
        ("帮我改输入框", "plugin_workspace"),
        ("主程序聊天窗口的布局我想改成三栏", "plugin_workspace"),
        ("修改当前聊天气泡样式", "plugin_workspace"),
        ("把这个技能设为常用", "manage_capabilities"),
        ("临时连接 MCP", "mcp_manage"),
        ("查看已安装技能", "manage_skill"),
        ("查询插件运行状态", "plugin_inspect"),
        ("查看当前界面", "drifox_ui"),
        ("查询软件设置", "drifox_settings"),
        ("修改插件参数", "manage_settings"),
    ):
        result = coding.search(query, top_k=3)
        names = re.findall(r"\[工具\] ([\w-]+)", result)
        if not names or names[0] != name:
            missed.append((query, name, names))
    assert not missed, missed
    for query, skill in (
        ("DriFox 当前能做什么", "drifox-help"),
        ("把这套工作流程做成技能", "skill-creator"),
        ("有没有现成技能", "find-skills"),
    ):
        result = coding.search(query, top_k=3)
        assert f'skill(name="{skill}")' in result, (query, result)


def test_coding_intent_coverage_and_exact_definition(coding):
    missed = []
    for tool, queries in TASKS.items():
        entry = coding.reg.get(tool)
        assert entry, tool
        for query in queries:
            page = coding.search(query, top_k=3)
            names = re.findall(r"\[工具\] ([\w-]+)", page)
            if not names or names[0] != tool:
                missed.append((query, tool, names))
            assert len(page) <= 2400
        definition = coding.call("tool_search", tool_names=[tool])
        assert definition.success and f"## {tool}\n" in definition.content
        assert len(definition.content) <= 6000
        if "schema_path" in definition.content and "定义路径" in definition.content:
            details = coding.call("tool_search", tool_names=[tool], schema_path="/parameters")
            assert details.success and "/parameters" in details.content
        else:
            assert "Parameters:" in definition.content
            params = json.loads(definition.content.split("```json\n", 1)[1].split("\n```")[0])
            assert params == entry.schema["function"]["parameters"]
    assert not missed, missed


def test_strict_phrase_search_and_specialized_command(coding):
    for query, name in [
        ("git status", "bash"),
        ("查看 Git 状态", "bash"),
        ("git diff", "bash"),
        ("看一下 main.py", "read"),
        ("打开 https://docs.python.org/", "webfetch"),
    ]:
        page = coding.call("tool_search", queries=[query])
        assert f"## {name}\n" in page.content
    assert "## bash" not in coding.call("tool_search", queries=["git status NonExistentProduct"]).content
    coding.add("git_status", "Show working tree status")
    assert re.findall(r"\[工具\] ([\w-]+)", coding.search("git status"))[0] == "git_status"


def test_multi_step_routing_uses_different_tools(coding):
    for query, expected in [
        ("先快速熟悉项目结构，然后搜索项目代码，然后打开 src/main.py", ["scan_repo", "grep", "read"]),
        ("查找符号引用，批量替换多处文本，然后运行单元测试", ["lsp", "multi_edit", "bash"]),
        ("创建 Git 工作树，然后启动本地开发服务器", ["manage_worktree", "background_task"]),
    ]:
        page = coding.search(query, top_k=len(expected))
        assert re.findall(r"\[工具\] ([\w-]+)", page) == expected, page


def test_snapshots_and_deferred_recovery(coding, monkeypatch):
    cfg = coding.cfg
    for mode in ("full", "coding", "search"):
        monkeypatch.setattr(schema_filter, "_get_manager", lambda: SimpleNamespace(tool_access_for=lambda sid: mode))
        initial = schema_filter.filter_tools_schema(coding.schemas, {"session_id": "session-A"})
        projected = project_tools(initial, cfg)
        frozen = json.dumps(projected)
        for limit in (4096, 8192, 16384, 32000, 128000):
            config = {"context_limit": limit, "模型名称": "gpt-4"}
            available = fit_tool_budget(projected, config, set())
            names = {s["function"]["name"] for s in available}
            assert {"tool_execute", "tool_search"} <= names
            assert count_tools_tokens(available) <= resolve_context_budget(config) // 4, (limit, mode)
            if mode == "search":
                assert names == {"tool_execute", "tool_search"}
            else:
                assert "read" in names
                read = next(s["function"] for s in available if s["function"]["name"] == "read")
                assert "本地图片" in read["description"] and "path" in read["parameters"]["required"]
            if limit == 8192 and mode != "search":
                assert {"read", "grep", "bash"} <= names
            for tool in TASKS.keys() - names:
                assert f"## {tool}\n" in coding.call("tool_search", tool_names=[tool]).content
            assert json.dumps(projected) == frozen
        for missing in ("tool_search", "tool_execute"):
            rest = [s for s in coding.schemas if s["function"]["name"] != missing]
            assert schema_filter.filter_tools_schema(rest, {}) == rest


def test_explicit_query_checks_current_permissions(coding):
    query = "列出当前文件夹下有哪些子目录"
    assert "[工具] list " in coding.search(query)
    coding.denied.add("list")
    assert "[工具] list " not in coding.search(query)
    assert "## list\n" not in coding.call("tool_search", tool_names=["list"]).content


def test_readonly_search_and_execution_agree(coding, tmp_path, monkeypatch):
    mode = SimpleNamespace(tool_access_for=lambda sid: "readonly")
    monkeypatch.setattr(schema_filter, "_get_manager", lambda: mode)
    coding.reg.register_schema_filter("assistant_hub", schema_filter.filter_tools_schema)
    assert "## read" in coding.call("tool_search", tool_names=["read"]).content
    assert "## write" not in coding.call("tool_search", tool_names=["write"]).content
    assert "[工具] write " not in coding.search("创建文件")
    assert "[工具] background_task " not in coding.search("启动本地开发服务器")
    assert "[工具] lsp " in coding.search("查找符号引用")
    small = [coding.reg.get(n).schema for n in ("tool_search", "tool_execute")]
    worker = runtime_port(
        [],
        [],
        {},
        tools=small,
        session_id="session-A",
        tool_resources=coding.ex,
        permission_check_callback=lambda *_: "allow",
    )
    result = _dispatch(worker, "write", {"path": "blocked.txt", "description": "测试", "content": "x"})
    assert result["success"] is False and not (tmp_path / "blocked.txt").exists()
    assert "角色" in result["content"]
    mode.tool_access_for = lambda sid: "coding"
    assert "## write" in coding.call("tool_search", tool_names=["write"]).content
    coding.denied.add("write")
    assert not _dispatch(worker, "write", {"path": "blocked.txt", "description": "测试", "content": "x"})["success"]
    assert not (tmp_path / "blocked.txt").exists()


def _dispatch(worker, tool, args):
    payload = {"tool_name": tool, "arguments": args}
    worker._current_tool_calls = {
        "id": {
            "id": "call-" + tool,
            "type": "function",
            "function": {"name": "tool_execute", "arguments": json.dumps(payload)},
        }
    }
    rows = dispatch_calls(worker)
    assert len(rows) == 1 and rows[0]["tool_call_id"] == "call-" + tool
    return rows[0]


@pytest.mark.skipif(sys.platform == "win32", reason="使用 POSIX shell")
def test_only_search_and_forward_exposed_real_red_green(coding, tmp_path, monkeypatch):
    import shlex

    from plugins.extension_host.managers.plugin_manager import PluginManager

    # 独立 worker 也要读到 system-core 清单声明的文件版本库能力。
    manager = PluginManager()
    monkeypatch.setattr(PluginManager, "get_instance", classmethod(lambda cls: manager))
    assert manager._discover_and_register("system-core") is not None

    tools = [coding.reg.get(n).schema for n in ("tool_search", "tool_execute")]
    approvals = []
    worker = runtime_port(
        [],
        [],
        {},
        tools=tools,
        session_id="session-A",
        tool_resources=ToolResources(workdir=str(tmp_path)),
        permission_check_callback=lambda name, args: approvals.append(name) or "allow",
    )
    source = "def add(a,b):\n    return a-b\nassert add(1,2)==3\n"
    command = shlex.quote(sys.executable) + " verify.py"
    assert _dispatch(worker, "write", {"path": "verify.py", "content": source, "description": "创建待验证示例"})[
        "success"
    ]
    assert not _dispatch(worker, "bash", {"command": command, "description": "验证错误示例"})["success"]
    assert _dispatch(worker, "read", {"path": "verify.py"})["success"]
    assert _dispatch(
        worker,
        "edit",
        {"path": "verify.py", "oldString": "return a-b", "newString": "return a+b", "description": "修正加法"},
    )["success"]
    assert _dispatch(worker, "bash", {"command": command, "description": "重新核验"})["success"]
    assert (tmp_path / "verify.py").read_text() == source.replace("a-b", "a+b")
    assert {"read", "write", "edit", "bash"} <= set(approvals)


@pytest.mark.parametrize("checks", [[], [""], ["  ", ""], None, "", "[]", '[""]'])
def test_optional_placeholders_do_not_block_image_search(coding, checks):
    args = dict(
        group="",
        schema_path="",
        page=1,
        top_k=3,
        checks=checks,
        tool_names=[],
        queries=["view_image 本地图片 查看 png"],
    )
    page = coding.call("tool_search", mode="search", **args)
    assert page.success and re.findall(r"## ([\w-]+)", page.content)[0] == "read"
    assert "本地图片" in page.content
    args.update(tool_names=[""], schema_path=" ")
    found = coding.call("tool_search", mode="discover", **args)
    assert found.success and "[工具] read " in found.content
    assert coding.call("tool_search", mode="list", **args).success
    args.update(tool_names=["view_image"], queries=[""])
    exact = coding.call("tool_search", mode="search", **args)
    assert exact.success and "## read\n" in exact.content


@pytest.mark.parametrize("checks", [["exit_zero"], ["", "written"], [False], [None], "[invalid]"])
def test_real_or_invalid_checks_are_not_discarded(coding, checks):
    for mode in ("list", "search", "discover"):
        result = coding.call("tool_search", mode=mode, queries=["read"], checks=checks)
        assert not result.success and "checks" in result.error


def test_forwarded_local_png_reaches_visual_context(coding, tmp_path, monkeypatch):
    import base64
    from plugins.storage_backend.store.session_repository import revive_vision_image_refs

    monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: tmp_path)
    source = Path(__file__).resolve().parents[2] / "images" / "drifoxlogo.png"
    (tmp_path / "demo.png").write_bytes(source.read_bytes())
    worker = runtime_port(
        [],
        [],
        {"模型名称": "gpt-4o", "声明_支持图像": True},
        tools=[coding.reg.get(n).schema for n in ("tool_search", "tool_execute")],
        session_id="session-A",
        tool_resources=ToolResources(workdir=str(tmp_path)),
        permission_check_callback=lambda *_: "allow",
    )
    result = _dispatch(worker, "read", {"path": "demo.png"})
    assert result["success"] and result["image_data"]["mime"] == "image/png"
    messages = [{"role": "user", "content": "查看本地图片"}, result]
    from plugins.model_backend.inference.session import SessionModel

    assert SessionModel(worker)._try_inject_vision_content([result], messages)
    assert messages[-1]["_hook_event"] == "vision_inject"
    assert messages[-1]["content"][-1]["type"] == "image_ref"
    revived = revive_vision_image_refs(messages, root_dir=tmp_path)
    url = revived[-1]["content"][-1]["image_url"]["url"]
    assert url.startswith("data:image/png;base64,")
    assert base64.b64decode(url.split(",", 1)[1]) == source.read_bytes()


def test_small_ui_snapshot_reads_png_without_search(coding, tmp_path, monkeypatch, qapp):
    from plugins.session_backend.core.engines.ui.engine import UIEngine
    from plugins.foundation.utils.config import Settings

    config = {"模型名称": "gpt-4o", "声明_支持图像": True, "context_limit": 4096}
    coding.cfg.mcp_enabled = SimpleNamespace(value=False)
    coding.cfg.ai_capability_management = coding.setting
    monkeypatch.setattr(Settings, "get_instance", lambda: coding.cfg)
    monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: tmp_path)
    source = Path(__file__).resolve().parents[2] / "images" / "drifoxlogo.png"
    (tmp_path / "demo.png").write_bytes(source.read_bytes())
    session = ChatSession()
    session.add_user_message("帮我查看本地图片 demo.png")
    engine = UIEngine.__new__(UIEngine)
    monkeypatch.setattr(engine, "_tools_snapshot_key", lambda sid: (sid,))
    engine._current_agent = "build"
    monkeypatch.setattr(engine, "_aggregate_tools", lambda sid: coding.schemas)
    seen = []
    errors = []
    approvals = []
    worker = model_probe(
        messages=session.get_context_messages(),
        session_messages=session.get_context_messages(),
        session_id=session.session_id,
        tools=engine.get_session_tools_schema(session.session_id, config),
        tool_resources=ToolResources(workdir=str(tmp_path)),
        llm_config=config,
        permission_check_callback=lambda name, args: approvals.append(name) or "allow",
    )

    def model(messages, **kwargs):
        seen.append(list(messages))
        if len(seen) == 1:
            worker._current_tool_calls["0"] = {
                "id": "direct",
                "type": "function",
                "function": {"name": "read", "arguments": json.dumps({"path": "demo.png"})},
            }
            return True, False
        worker._response_chunks.append("已读取图片")
        worker._response_content_blocks.append({"type": "text", "text": "已读取图片"})
        return False, False

    monkeypatch.setattr(worker, "_make_api_call", model)
    monkeypatch.setattr(worker, "_serialize_for_api", lambda msgs: SimpleNamespace(messages=list(msgs)))
    worker._owner.error_occurred.connect(errors.append, mode="direct")
    drive(worker)
    assert not errors
    assert "read" in [s["function"]["name"] for s in worker.tools]
    assert len(seen) == 2 and "capability-discovery" not in str(seen[0])
    assert approvals == ["read"]
    assert any(m.get("_hook_event") == "vision_inject" for m in seen[1])


def test_missing_short_definition_requires_explicit_lookup(coding):
    page = coding.call("tool_search", tool_names=["scan_repo"])
    assert page.success and "## scan_repo" in page.content
    schema = json.loads(page.content.split("```json\n", 1)[1].split("\n```", 1)[0])
    assert schema == coding.reg.get("scan_repo").schema["function"]["parameters"]
    coding.denied.add("scan_repo")
    assert "## scan_repo" not in coding.call("tool_search", tool_names=["scan_repo"]).content


def test_discovery_keeps_public_search_metadata_and_invalidates_on_reload(coding):
    """插件可改名并复用意图，领域词只参与发现，不能成为执行别名。"""
    coding.reg.unregister("bash")
    name = "project_runner"
    schema = {"type": "function", "function": {"name": name, "parameters": {"type": "object"}}}

    def register(term):
        assert coding.reg.register(
            name,
            schema,
            source="plugin:test",
            danger="safe",
            metadata={"discovery_intent": "command", "discovery_terms": [term], "private": "unlistedTag"},
        )

    register("zirconphase")
    assert f"## {name}\n" in coding.call("tool_search", queries=["git branch"]).content
    assert f"[工具] {name}" in coding.search("zirconphase")
    assert f"## {name}\n" not in coding.call("tool_search", tool_names=["zirconphase"]).content
    assert name not in coding.search("unlistedTag")
    coding.denied.add(name)
    assert name not in coding.search("zirconphase")
    coding.denied.clear()
    register("quartzmode")
    assert name not in coding.search("zirconphase")
    assert f"[工具] {name}" in coding.search("quartzmode")


def test_discovery_reuses_index_and_skips_unrelated_schemas(coding, monkeypatch):
    from plugins.tool_backend.capabilities import tool_read

    copied = []
    original = tool_read.deepcopy

    def track(value):
        copied.append(value["function"]["name"])
        return original(value)

    monkeypatch.setattr(tool_read, "deepcopy", track)
    cache = sdk.CapabilityIndex.local
    cache.cache_clear()
    assert "[工具] scan_repo" in coding.search("快速熟悉这个仓库的结构", top_k=1)
    assert "[工具] list" in coding.search("列出当前文件夹下有哪些子目录", top_k=1)
    assert cache.cache_info().misses == 1
    assert cache.cache_info().hits == 1
    assert "## read" in coding.call("tool_search", tool_names=["view_image"]).content
    assert coding.call("tool_search", mode="list").success
    assert copied == ["scan_repo", "list", "read"]
    for i in range(3):
        coding.add(f"probe_{i}", "crystaltype")
    copied.clear()
    assert "[工具] probe_1" in coding.search("crystaltype", page=2, top_k=1)
    assert copied == ["probe_1"]
    assert cache.cache_info().misses == 2


def test_discovery_reader_is_scoped_to_registry_and_only_projects_data(monkeypatch, request):
    from plugins.tool_backend.capabilities.tool_read import tool_read
    from plugins.tool_backend.toolkit.registry import ToolRegistry

    request.addfinalizer(sdk.CapabilityIndex.local.cache_clear)
    get_api = tool_read(None)
    for name in ("primary", "replacement"):
        registry = ToolRegistry()
        monkeypatch.setattr(ToolRegistry, "_instance", registry)
        params = {"type": "object", "properties": {"payload": {"type": "string"}}}
        schema = {"function": {"name": name, "description": "执行构建", "parameters": params}}
        assert registry.register(
            name,
            schema,
            impl=print,
            source="plugin:test",
            danger="safe",
            metadata={"discovery_intent": "command", "discovery_terms": ["build", print], "resolve_call": print},
        )
        api = get_api()
        reader = api["discovery"]
        entry = reader(name)
        assert not hasattr(entry, "impl")
        assert entry.source == "plugin:test"
        assert entry.metadata == {"discovery_intent": "command", "discovery_terms": ("build",)}
        assert entry.schema == {"function": {"description": "执行构建"}}
        assert reader() == [entry]
        entry.metadata.clear()
        entry.schema.clear()
        assert registry.get(name).metadata["discovery_intent"] == "command"
        assert registry.get(name).schema == schema
        # 两份独立注册表的版本号相同，不能命中上一份目录。
        assert sdk.CapabilityIndex.local(reader, api["version"]()).routes["command"] == [("tool", name)]
