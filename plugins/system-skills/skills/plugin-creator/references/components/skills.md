---
description: Skills（AI 技能）开发指南——SKILL.md frontmatter 字段、目录发现规则、命名空间、动态技能源、渐进加载写法与排障
---

# Skills（AI 技能）组件开发

在 `skills/` 目录放技能，AI 按 `description` 自动匹配加载。技能正文会注入对话上下文，是「教 AI 怎么做某类事」的标准载体。

### 文件位置

```
your-plugin/
├── .drifox-plugin/plugin.json   ← components.skills: true
└── skills/
    └── my-skill/
        ├── SKILL.md             ← 必需（或小写 skill.md）
        ├── references/          ← 可选，按需加载的细节文档
        ├── assets/              ← 可选，模板/示例文件
        └── scripts/             ← 可选，可执行脚本
```

**目录名即技能名**。`skills/my-skill/SKILL.md` → 技能名 `my-skill`（除非 frontmatter 覆盖）。

`_` 或 `.` 开头的目录被跳过，不会注册。

### frontmatter 字段

| 字段 | 必需 | 说明 |
|---|---|---|
| `name` | 否 | 技能标识。缺省用目录名。**用户插件会自动加 `plugin:name` 命名空间前缀** |
| `description` | **推荐** | AI 匹配的唯一依据。空则技能几乎永远不会被自动选中 |
| `license` | 否 | SPDX 标识符 |
| `compatibility` | 否 | 运行环境要求（如 Python 版本） |
| `allowed-tools` | 否 | 声明该技能允许使用的工具（部分宿主据此裁剪） |

> 宿主只**读取** `name` 和 `description` 两个字段（`_parse_skill_dir` 里就这两行 `meta.get`）。其余字段是给人和第三方工具看的元数据，填了不报错但也不影响加载。

### 命名空间规则

```python
if plugin_name and not is_system:
    qualified_name = f"{plugin_name}:{name}"
else:
    qualified_name = name
```

- 系统插件（`type: "system"`）的技能 → 直接用 `name`
- 用户插件（`type: "user"`）的技能 → 变成 `plugin_name:name`

所以用户插件里写 `name: my-skill` 的技能，对外显示为 `my-plugin:my-skill`。用户手动 `/skill my-plugin:my-skill` 加载，AI 也能按 qualified name 找到。

**这条规则的后果**：用户插件别用系统技能名，命名空间虽然能防冲突，但 AI 匹配时两个同 `description` 的技能会互相干扰。

### 最小模板

```markdown
---
name: sql-optimizer
description: 分析 SQL 查询的执行计划，指出全表扫描、缺失索引、隐式类型转换，给出改写建议与索引 DDL。用户提供慢查询或 ORM 代码时使用。
---

# SQL 优化

## 何时用我

用户给出慢查询、ORM 查询代码、或问「为什么这条 SQL 慢」时。

## 怎么做

1. 先读涉及的表结构与索引定义
2. 对照执行计划定位瓶颈
3. 按严重程度排序，每条给：问题、证据、修复方案

## 输出格式

- 问题描述
- 证据（文件:行号 / EXPLAIN 输出）
- 修复建议（可直接执行的 SQL 或 ORM 改写）
```

### `description` 怎么写才能被匹配到

这是技能成败的关键。宿主把 `description` 给 LLM 做匹配判断，写得空泛就永远选不中。

| 差 | 好 |
|---|---|
| `SQL 优化技能` | `分析 SQL 执行计划，指出全表扫描与隐式类型转换。用户提供慢查询、ORM 代码、或问「为什么慢」时使用。` |
| `帮助写代码` | `审查 Python 代码的类型标注完整性与异常处理边界。用户提交 PR 或要求 code review 时使用。` |

三条规则：
1. **说能力**：能做什么具体判断
2. **说触发**：什么输入该用它
3. **说边界**（可选）：什么情况不该用它

### 渐进加载：正文要小，细节拆文件

技能正文会被直接注入上下文。写 2000 行的 SKILL.md 会挤占上下文预算，而且大部分内容一次用不到。

标准结构：

```
skills/my-skill/
├── SKILL.md              ← 路由面：何时用、第一动作、按需读什么（控制在 200 行内）
├── references/
│   ├── detail-a.md       ← 具体场景一
│   └── detail-b.md       ← 具体场景二
└── assets/
    └── template.md       ← 可复制的工作模板
```

SKILL.md 里写给 AI 的指引：

```markdown
## 渐进加载

| 当前阶段 | 读取 | 何时使用 |
|---|---|---|
| 判断是否适用 | 本文件 | 任务进入时 |
| 实现细节 | `references/detail-a.md` | 确认需要做 A 类操作时 |
| 数据格式 | `references/detail-b.md` | 需要读特定数据结构时 |
| 产出模板 | `assets/template.md` | 要写最终交付物时 |
```

宿主看到这类指引会让 AI 按需 `skill(name, reference="references/detail-a.md")` 读取，不占首轮上下文。

**参考实现**：本技能自己（`plugin-creator`）就是按这个结构写的。`SKILL.md` 199 行 + 22 篇 `references/`。

### 动态技能源（不走磁盘）

插件可以在运行时注入技能，适合「技能内容由数据驱动」的场景（从数据库读、按项目目录扫描）：

```python
from app.plugins.registries.contribution_registry import ContributionRegistry


def register_dynamic_skills():
    def provider(workdir):
        # workdir 是 Path，只在项目目录非空时求值
        skills_dir = workdir / "skills"
        if not skills_dir.is_dir():
            return []
        return [
            {
                "name": d.name,
                "qualified_name": f"project:{d.name}",
                "description": "项目本地技能",
                "path": str(d),
                "source": "project",
                "auto_enable": True,   # 自动进「偏好技能」段
            }
            for d in skills_dir.iterdir()
            if (d / "SKILL.md").exists()
        ]

    def watched_dirs(workdir):
        # 返回值参与技能列表缓存 key，目录变化自动失效
        return [workdir / "skills"]

    ContributionRegistry.get_instance().register_skill_source(
        plugin="my-plugin",
        name="project-skills",
        provider=provider,
        watched_dirs=watched_dirs,
        description="项目本地技能",
    )
```

`provider(workdir)` 返回的条目必须包含 `name`，其余字段与静态扫描结果同构。`auto_enable: True` 让技能自动进「偏好技能」段（每轮都注入），否则只在 AI 主动匹配时加载。

**缓存**：`watched_dirs` 返回的目录的 `(存在数, 文件数, max_mtime)` 参与缓存 key，30s TTL 窗口内靠 `invalidate_skills_cache()` 即时生效。

详见 `components/runtime-registries.md` §1。

### 排障

| 症状 | 原因 |
|---|---|
| 技能列表里看不到 | `SKILL.md` 文件名大小写错误（只认 `SKILL.md` / `skill.md`），或目录以 `_`/`.` 开头 |
| 能看到但 AI 从不选中 | `description` 太空泛，或缺 frontmatter description |
| 用户插件技能名对不上 | 实际名是 `plugin:name`，用 qualified name |
| 加载技能报找不到 | 用了目录名但 frontmatter `name` 不同；两轮匹配先按 name 再按目录名 |
| 动态技能源不生效 | `provider` 返回条目缺 `name`，或 `project_dir` 为空（provider 不求值） |
| 改了技能文件不生效 | 缓存 30s TTL；调 `invalidate_skills_cache()` 或等 TTL |
| 上下文被技能挤爆 | SKILL.md 太长，拆到 `references/` 做渐进加载 |

### 参考

**以下路径仅源码仓库可见**，装机环境里没有 `.py` 文件。

- 解析与发现（`get_local_skills` / `load_skill` / `get_skill_by_name`）：这三个是 **SDK 稳定面**，可直接 import：
  ```python
  from app.plugins.sdk import get_local_skills, load_skill, get_skill_by_name
  ```
- 动态源注册表：`app/plugins/registries/contribution_registry.py`（可 import）
- 结构范例：本技能包（`plugin-creator`）、`ui-plugin-creator`、`meta-skill-creator`（用户目录）
- 系统案例：`plugins/system-skills/skills/`（25 个技能，**装机环境可见**，最直接的参考）
