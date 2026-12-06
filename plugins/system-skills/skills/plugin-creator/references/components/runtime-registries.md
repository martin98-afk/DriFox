---
description: 运行时注册表开发指南——ContributionRegistry（命令/技能源/智能体）、SubAgentExecutorRegistry（子代理执行器）、window_services（窗口级服务槽）
---

# 运行时注册表（不含 manifest flag 的四张表）

这四张表挂在 `app/plugins/registries/`，但**没有 `components` flag**，也不能靠目录约定自动扫描。只能在 `ui/__init__.py` 的 `register_ui(registry)` 里、或工具/命令的运行时路径里直接调单例。写错位置不会有任何报错，这是最容易踩的坑。

---

## 1. ContributionRegistry（运行时注入命令 / 技能源 / 智能体）

**用途**：绕过磁盘约定，运行时往宿主的命令表、技能列表、智能体列表里塞条目。适合「条目内容由数据驱动」的场景：从数据库读出的命令、项目目录扫描出的技能、用户动态创建的子代理。

```python
from app.plugins.registries.contribution_registry import ContributionRegistry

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

## 2. SubAgentExecutorRegistry（子代理执行器）

**用途**：让插件接管子代理的实际执行。宿主默认用内置的 `SubAgentExecutor`（Qt 生命周期 + 权限应答 + 线程收件箱 + 历史检查点全套）。插件注册新 `kind` 后，智能体配置里选该 kind 就走插件实现。

```python
from app.plugins.registries.subagent_executor_registry import SubAgentExecutorRegistry

SubAgentExecutorRegistry.get_instance().register(
    kind="my-executor",            # 小写标识；"builtin" 保留，注册会被拒
    factory=MyExecutorFactory,     # 可调用对象
    plugin_name="my-plugin",       # 必填，空字符串抛 ValueError
)
```

**注册规则**：
- `kind` 自动小写去空格
- `"builtin"` 不允许覆盖，抛 `ValueError`
- `plugin_name` 不能为空，抛 `ValueError`
- `factory` 必须可调用，否则 `TypeError`
- 同 kind 后注册覆盖先注册；提供方变更打 info 日志

**工厂签名**：宿主经 `create_executor(fallback_cls, executor_spec, **kwargs)` 调用，命中时传 `factory(executor_spec=dict(spec), **kwargs)`。`kwargs` 含 `task_id` / `agent_name` / `task_description` / `llm_config` / `agent_manager` / `tool_executor` / `parent_context` / `is_subagent_call` / `max_iterations`。

`executor_spec` 来自智能体配置的 `executor` 字段，插件可自定义内部结构（如 `{"kind": "my-executor", "provider": "demo"}`）。

**未注册的 kind**：`create_executor` 抛 `ValueError: 子代理执行器 'x' 未注册`。UI 侧（`plugins/assistant_hub/ui/subagent_page.py:309`）会把未注册的 kind 显示成「x（插件未启用）」。

**注册入口**：`UIPluginRegistry.register_subagent_executor(plugin_name, kind, factory)` 是薄封装，会在插件卸载时自动摘除。**没有 `subagent_executors` 目录约定，也没有 manifest flag**——只能从 `ui/__init__.py` 里调。

**参考**：`plugins/system-subagent/manager.py`（消费侧，装机可见）、`app.plugins.registries.subagent_executor_registry`（可 import）。

---

## 3. window_services（窗口级服务槽）

**用途**：插件把「绑定某个窗口的对象」注册进来，宿主按 `window_id` 取用。与 `UIPluginRegistry.register_service` 的分工：那个是全局单实例（无窗口语义），这个是每窗口一份。

典型场景：每窗口一个子智能体管理器。

```python
from app.plugins.registries.window_services import get_window_services

svc = get_window_services()
svc.register(
    key="my-plugin:manager",
    instance=manager,
    plugin_name="my-plugin",      # 卸载时按此摘除
    window_id=window_id,          # 空字符串 = 全局（跨窗口共用一个实例）
)
obj = svc.get("my-plugin:manager", window_id)   # 窗口桶优先，回退全局；都没有返回 None
```

**键空间分两层**：`window_id` 非空进 `_by_window[window_id]`，为空进 `_global`。`get` 先查窗口桶，查不到回退全局。

**清理**：
- `unregister_plugin(plugin_name)` → 摘除该插件的全部服务（全局 + 所有窗口），返回被摘除的实例列表供调用方收尾（停线程/取消任务）。插件卸载/热重载时宿主自动调。
- `drop_window(window_id)` → 窗口关闭时摘掉该窗口的全部服务。

**未注册时 `get` 返回 `None`**，调用方按「插件未加载」降级，不抛错。

**参考**：`app.plugins.registries.window_services`（可 import）。

---

## 4. coding_plan_fetcher（已迁移的薄壳）

`app/plugins/registries/coding_plan_fetcher.py` 曾经是套餐用量获取器的注册表。服务商插件化之后，fetcher 逻辑已移进 `plugins/system-providers/providers/<provider>.py`，统一注册表是 `ProviderRegistry` 的 `ProviderDef.coding_plan_fetcher` 字段。

**新代码不要用这个文件**。写服务商插件时直接在 `ProviderDef` 上声明 `coding_plan_fetcher`，见 `components/providers.md`。这个薄壳只保留给存量调用方和性能脚本的 monkeypatch 目标（`perf_regression.py`）。

---

## 排障

| 症状 | 原因 |
|---|---|
| 运行时注册的命令/技能/智能体不出现 | 注册写在了模块顶层，插件加载时机晚于第一次查询。移到 `register_ui` 或延迟到首次使用 |
| 热重载后出现重复条目 | 用了自定义 `plugin` 名而非插件真名，宿主 `unregister_source` 清不到 |
| 子代理执行器注册后无效果 | manifest 里 `executor.kind` 没指向你的 kind，或智能体配置里还是 `builtin` |
| `create_executor` 抛「未注册」 | 插件未启用，或注册代码没执行（检查 `ui/__init__.py` 是否真的被调用） |
| `window_services.get` 恒返回 None | `window_id` 传的是主窗口 id 但插件注册在 tab 窗口 id 上 |
