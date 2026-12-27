---
description: 运行时注册表开发指南——ContributionRegistry（命令/技能源/智能体）、SubAgentExecutorRegistry（子代理执行器）、window_services（窗口级服务槽）
---

# 运行时注册表（不含 manifest flag 的四张表）

命令、技能和智能体可以通过 SDK 发布动态贡献。其他组件采用各自的声明入口或作用域服务，避免导入其他插件的注册表。

---

## 1. ContributionRegistry（运行时注入命令 / 技能源 / 智能体）

**用途**：绕过磁盘约定，运行时往宿主的命令表、技能列表、智能体列表里塞条目。适合「条目内容由数据驱动」的场景：从数据库读出的命令、项目目录扫描出的技能、用户动态创建的子代理。

```python
from drifox_zero.sdk import contribution_registry as ContributionRegistry

reg = ContributionRegistry.get_instance()
```

### 三种贡献

**a) 动态技能源**

```python
reg.register_skill_source(
    plugin="my-plugin",
    name="my-source",
    provider=lambda workdir: [               # workdir: Path
        {
            "name": "my-skill",              # 必填，用于 load_skill 查找
            "qualified_name": "my-plugin:my-skill",
            "description": "一句话说明",
            "path": "/abs/path/to/skill",    # 可选
            "source": "project",             # 可选，来源标记
            "auto_enable": True,             # 可选，自动进「偏好技能」段
        }
    ],
    watched_dirs=lambda workdir: [workdir / "skills"],   # 可选，参与缓存 key
    description="项目本地技能",
)
```

`provider(workdir)` 只在 `project_dir` 非空时求值。`watched_dirs(workdir)` 的返回值参与技能列表缓存 key，目录内容变化自动失效；不提供则只能靠 mtime 兜底。

**b) 斜杠命令**

```python
reg.register_command("my-plugin", {
    "name": "my-cmd",              # 必填，缺了抛 ValueError
    "description": "命令说明",
    "display_type": "...",         # 可选
    "prompt_text": "...",          # 命令展开后的提示词
})
```

宿主在 `command_manager.py:555` 经 `get_command(name)` 查表。

**c) 智能体**

```python
reg.register_agent("my-plugin", {
    "name": "my-agent",            # 必填，缺了抛 ValueError
    # 其余字段与 Agent.from_dict 兼容
})
reg.unregister_agent("my-plugin", "my-agent")   # 单独摘除
```

宿主在 `agent.py:919` 经 `get_agent_def(name)` 查表，`get_agents()` 列全部。

### 清理

```python
reg.unregister_source("my-plugin")    # 按插件名整组注销（三种贡献一起清）
```

插件卸载/热重载时宿主会自动调这个。手动注册的条目如果不走插件生命周期（比如运行时临时注入），要自己记得注销。

### 键与覆盖

键是 `(plugin, kind, name)`。同名重复注册直接覆盖，幂等。查询侧按插件名字母序稳定排序。

**做法参考**（装机环境可见）：系统插件 `plugins/assistant_hub/` 的 `core/subagents.py`（动态智能体注册）与 `core/project_skills.py`（技能源），可直接读源码。

---

## 2. 子代理执行器

在支持的插件接口里使用 `drifox_zero.sdk.ExternalSubAgentExecutor` 契约。`SubAgentExecutorRegistry` 属于对话引擎插件的内部实现，普通插件不能自行获取它。自定义执行器需要已有的注册入口或由发布方开放对应的服务。

## 3. 窗口操作

用 `register_ui(registry)` 提供的注册入口完成当前插件的窗口装配。需要其他插件调用时，在各自清单中同时声明完整的服务 ID。提供方只发布明确的操作，消费方在服务就绪时取用。

```python
from drifox_zero.sdk import pool_for


def register_ui(registry):
    panel = PanelActions()  # 当前插件实现，提供 refresh 方法
    registry.publish_service(
        "service.my-plugin:panel", pool_for(surface="ui"), panel, methods=("refresh",)
    )
```

消费方声明 `service.my-plugin:panel` 后，在 UI 回调里调用 `ctx["capabilities"]["service.my-plugin:panel"]("refresh")`。当窗口组件卸载时，已取得的操作会失效。跨重载的订阅使用 `pool.inject`，见 [服务组件](services.md)。

## 4. coding_plan_fetcher（已迁移的薄壳）

套餐用量获取器通过 `ProviderDef.coding_plan_fetcher` 提供，服务商在 `register(registry)` 中注册自己的 `ProviderDef`。

**新代码不要用这个文件**。写服务商插件时直接在 `ProviderDef` 上声明 `coding_plan_fetcher`，见 `components/providers.md`。这个薄壳只保留给存量调用方和性能脚本的 monkeypatch 目标（`perf_regression.py`）。

---

## 排障

| 症状 | 原因 |
|---|---|
| 运行时注册的命令/技能/智能体不出现 | 注册写在了模块顶层，插件加载时机晚于第一次查询。移到 `register_ui` 或延迟到首次使用 |
| 热重载后出现重复条目 | 用了自定义 `plugin` 名而非插件真名，宿主 `unregister_source` 清不到 |
| 子代理执行器注册后无效果 | manifest 里 `executor.kind` 没指向你的 kind，或智能体配置里还是 `builtin` |
| `create_executor` 抛「未注册」 | 插件未启用，或注册代码没执行（检查 `ui/__init__.py` 是否真的被调用） |
| 窗口服务不可用 | 检查双方声明的精确 ID、UI 组件是否已加载和服务是否已经重新取得 |
