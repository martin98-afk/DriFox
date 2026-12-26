---
description: 插件测试、验证与除错指南
---

# 测试与验证

**安装版在这里结束**。通用制作只运行内置 plugin_workspace 的 check，灵感位通过 request.json 提交并核对 result.json。均不需要源码、Python 命令或其他工具。静态检查、启动确认和用户操作验证需分别说明。

下文是开发者明确要求离线测试或市场发布时的可选说明。普通制作不执行这些命令。

> 承接自 SKILL.md §6（已瘦身至路由面）。

---

## 脱离宿主

把技能的 `assets/offline_testkit` 放在测试环境的模块搜索路径，安装 `loguru>=0.7`。验证 Qt 内容控件时再安装 PyQt5，并在创建 QApplication 前设置 `QT_QPA_PLATFORM=offscreen`。在插件自己的目录中运行，例如 macOS/Linux 的 `PYTHONPATH="$KIT" QT_QPA_PLATFORM=offscreen python -m pytest tests/`，其中 `KIT` 指向该资源目录的绝对路径。

```python
from plugin_testkit import make_context

# plugin_dir 指向待测插件，实际 manifest 声明了 input.read。
ctx = make_context(plugin_dir, surface="ui", values={
    "input.read": lambda: {"text": "示例", "attachments": []},
})
# 将 ctx 传给插件的实际回调。
assert ctx["capabilities"]["input.read"]()["text"] == "示例"
```

测试只提供本用例需要的能力。真实目录与池实现负责通配声明、按界面裁剪和拒绝访问；替身负责调用参数和返回值。可调用能力应使用显式签名的函数，终值按文档给出对象或字典。对比允许和拒绝两种 manifest，并检查插件行为。使用 `caps_for` 的入口可把取得能力后的业务逻辑提为接受服务参数的函数，供独立测试调用。

验证回复底部面板时，从 `panel_registry` 导入 `PanelRegistry`，将其实例传给插件的 `register_ui`，用 `get_card_inline_panel(id)` 检查标题、图标与内容类。此替身支持内嵌面板登记。用真实 Qt 控件验证 `restore_items`、`panel_summary` 与 `summaryChanged`。窗口挂载、宿主折叠动画、真实服务副作用、SDK 导入和热卸载仍走下方宿主测试。测试工具放在开发环境，发布插件时排除。

维护者在仓库中运行 `scripts/sync_offline_testkit.py`（相对本技能目录）从当前源码刷新，传 `--check` 检测漂移。已安装的技能携带生成物，插件开发者可以直接使用。

## 1. 本地热更新测试

每次交付前对实际插件目录运行 `python scripts/check_plugin_imports.py <插件目录>`。移除禁用 UI 库的直接、动态和打包依赖。脚本检查相对导入与可见的禁用依赖，不覆盖任意动态代码或远端传递依赖。另用干净环境验证安装和实例化。
热重载不会改写当前会话冻结的直接工具列表。验证目标插件在宿主的发现、注册、权限裁剪、搜索、实际调用、结果展示和卸载。

DriFox 使用 **watchfiles** 实现插件热更新：

| 修改内容 | 更新方式 | 延迟 |
|---------|---------|------|
| commands/*.md | 自动生效 | 1-3 秒 |
| skills/*/SKILL.md | 自动生效 | 1-3 秒 |
| themes/*.yaml | 在「设置 → 外观 → 主题风格」重选该主题触发刷新（新增插件需先启用） | 即时 |
| ui/ 卡片内容 | 自动重新加载 | 1-3 秒 |
| tools/*.py / providers/*.py | 自动热生效（watcher 扫描） | 1-3 秒 |
| hooks/*.py | 需重启 DriFox | — |
| .mcp.json / .lsp.json | 需重启 DriFox | — |
| plugin.json | 需重启 DriFox | — |

### 测试流程

```
① 修改插件文件
② 等待 1-3 秒 watchfiles 检测
③ 用对应功能测试：
   - Commands → 输入 /<command-name>
   - Agents → 输入 @<agent-name>
   - Skills → 触发场景让 AI 匹配
   - Themes → 打开「设置 → 外观 → 主题风格」，点选对应主题缩略图
   - Tools → 验证注册、tool_search 搜索、tool_execute 中转和新会话调用，再卸载检查清理（详见 components/tools.md）
   - UI → 输入 /<card-id> 或查看消息流
④ 用 /plugin-marketplace 查看插件状态（已安装/启用/禁用）
```

### 验证分级（三级都过才算验证，缺级 = 未验证）

| 级 | 手段 | 它只证明 |
|----|------|---------|
| ① 语法级 | `python -m py_compile` + `scripts/check_plugin_imports.py`（见 §3） | 能编译；插件内相对 import 的符号真实存在 |
| ② 契约级 | `validate_plugins.py` + `check_sdk_imports.py` + `capability_report.py`（见 §2/§3） | 结构与 import 在契约面内，能力声明与实际使用一致 |
| ③ 行为级 | 真实触发一次（上面 ③ 的对应方式） | 组件按真实触发路径工作 |

每次编辑后从 ① 重跑；②③ 只在 ① 过了之后才有意义。验证器跑不了（无 clone、环境缺失）→ 如实报告「未验证」并列出补救步骤；把静态检查通过当完整验证是造假。

### 伪成功信号（这些 ≠ 验证通过）

| 你看到的 | 它证明了 | 它不证明 |
|----------|---------|---------|
| 文件写入成功 | 磁盘上有内容 | 插件能被加载 |
| 热更新日志出现 | watcher 扫到了文件 | 注册成功、工具可调用 |
| `py_compile` 通过 | 语法合法 | `register(registry)` 契约正确、SDK 符号真实存在、**函数体内延迟 import 指向的符号还在** |
| JSON Schema 校验过 | manifest 字段合法 | 行为正确、能力池够用 |
| UI 卡片渲染出来 | 加载链通 | 交互事件、卸载清理正常 |
| 调用没报错 | 调用链没抛异常 | 结果正确（ToolResult 必须 `to_dict()`，`str()` 只给前端对象地址） |

### 测试隔离

别拿用户真实 `~/.drifox/plugins/` 当测试夹具：会污染能力缓存、会话存储与日志。先在临时副本（临时目录或 drifox-plugins clone，见 §2）验证，通过后再装回真实目录。

---

## 2. 完整验证（发布前必做）

clone 官方市场仓库，把你的插件放进去跑验证（四步）：

```bash
# 第一步：clone 官方市场仓库
git clone https://github.com/martin98-afk/drifox-plugins.git /tmp/dfp

# 第二步：把你的插件复制到仓库中
cp -r ~/.drifox/plugins/<name> /tmp/dfp/plugins/<name>
cd /tmp/dfp

# 第三步：在仓库中跑验证
python tools/validate_plugins.py
python tools/generate_marketplace.py

# 能力差集审计（在 DriFox 主仓库根目录跑，读本机日志，与 clone 无关）：
# 兼容期升级的插件加 --since 排除全量放行时期的历史使用污染
python tools/capability_report.py --since <开发起始日>

# 第四步：确认全部 OK 后，清掉暂存
rm -rf /tmp/dfp
```

### validate_plugins.py 检查项（十项）

- [x] plugin.json 存在且 JSON 合法
- [x] JSON Schema 校验通过（schemas/plugin.schema.json）
- [x] name 与目录名一致
- [x] version 符合 SemVer
- [x] description 不超过 200 字
- [x] 每个启用的 component 有对应文件
- [x] commands/*.md 有完整 frontmatter
- [x] skills/*/SKILL.md 有 frontmatter
- [x] providers/*.py 暴露 register(registry) 且 ProviderDef.name 唯一
- [x] team_templates/*.yaml 含 schema_version/template_name/非空 agents，且 agent_name 引用已存在的 @角色
- [x] hooks Python 文件可编译
- [x] marketplace.json 一致性

> ⚠️ `validate_plugins.py` 未通过 → 禁止提 PR（SKILL.md 硬停止第 6 条）。

---

## 3. Python 语法检查

```bash
# 检查本地开发中的插件（在 ~/.drifox/plugins/ 下）
python -m py_compile ~/.drifox/plugins/<name>/hooks/<name>_hook.py
python -m py_compile ~/.drifox/plugins/<name>/ui/__init__.py
python -m py_compile ~/.drifox/plugins/<name>/tools/*.py

# 或在 drifox-plugins 仓库 clone 中检查
python -m py_compile plugins/<name>/hooks/<name>_hook.py
```

> 注意：py_compile 会在同目录生成 `__pycache__/`，提交插件前删掉它。

### 跨模块 import 符号自检（py_compile 的盲区）

插件大量用延迟 import（`register_ui` 里 `from .store import x`）。重构把 `store.py` 的函数删了、import 行还在时，`py_compile` 与 `validate_plugins.py` 全绿，宿主加载那一刻才报 `ImportError: cannot import name 'x' from 'ui_plugin_<plugin>.store'`，表现为整个 UI 组件注册失败（2026-11 context-insight v1.0.0 实际踩过，已发布坏包）。

```bash
python plugins/system-skills/skills/plugin-creator/scripts/check_plugin_imports.py ~/.drifox/plugins/<name>
# [OK] <name>: 相对 import 符号全部可解析
# [FAIL] <name>: 1 处 import 指向不存在的符号
#   - ui/__init__.py:51 from .store import get_plugin_data_dir → store.py 顶层没有该名字
```

它只查插件内部相对 import（宿主 SDK / 第三方不管），不依赖宿主启动。改动涉及删函数、改模块名、拆文件时必跑。

### SDK 越界 import 自检（在 DriFox 主仓库内）

插件只准依赖 `app.plugins.sdk` 与 `ctx["capabilities"]`，直连 `app.core.*` / `app.widgets.*` 属越界（主程序一重构插件就炸）：

```bash
# DriFox 主仓库根目录执行，静态核对改动文件 import 的符号是否都在 sdk 契约面
python tools/check_sdk_imports.py
# [sdk-import-check] OK（80 个 sdk 符号，改动文件全部命中）
```

用户级插件（`~/.drifox/plugins/`）不在主仓库 git 改动范围内，可临时复制进仓库再查。

---

## 3.5 UI 插件的最小验证集（三个无头冒烟 + 一次出图）

UI 插件光靠 `py_compile` 与 `validate_plugins.py` 证明不了「卡片能活」：导入错误、控件不存在、布局崩溃、主题切换异常都藏在运行时。交付前至少跑这三类冒烟，全部放在插件 `tests/` 下、不依赖宿主：

| 冒烟 | 验什么 | 关键断言 |
|------|--------|---------|
| `smoke_ui_card.py` | 注册参数 + 卡片实例化 + 渲染 | `register_floating_card` 的 `container/title/metadata` 对；`show_card()` 后能重建出转写/列表行；深浅色 ctx 各切一次不崩 |
| `smoke_config_card.py` | 自绘设置卡能构造 | 下拉项数、回填值、提示词预填长度 |
| `smoke_dialogs.py` | 确认弹窗构造与尺寸 | 按钮文案是中文、卡片宽度 420、高度 > 80 |

三个都要做的隔离：

```python
pkg = type(sys)("xxx_ui"); pkg.__path__ = [UI_DIR]      # 插件目录名含连字符，不能直接 import
sys.modules["xxx_ui"] = pkg
store = importlib.import_module("xxx_ui.store")
store.data_root = lambda: tmp        # 数据目录指到临时目录，别污染真实 plugin_data
```

### 出图自检：自己看，别让用户当眼睛

布局/字号/层次这类问题，断言查不出来。写一个 `render_preview.py`：造一份假数据 → 渲染卡片 → `card.grab().save("preview.png")`，然后**自己读这张图**判断。

- 自动化测试进程及子进程保持 `QT_QPA_PLATFORM=offscreen`。在离屏环境中 `card.show()`、`processEvents()` 后再抓取。禁止激活桌面窗口或控制系统键鼠。
- 若缺少字体或原生合成，说明无法验证的效果，不把离屏结果当成桌面验收。
- 深浅色各出一张；出图文件看完删掉，别提交进仓库。

> 这套办法在本轮开发里抓到了「标题字号被 Qt 内置 heading 格式盖掉」「纪要首行被裁」「输入框与标签重叠」三个纯视觉问题。

---

## 4. 技能包自检脚本

技能包自检覆盖 frontmatter、行数上限、引用、触发用例结构、示例清单和禁用 UI 依赖：

```bash
# 在本技能包目录（plugin-creator/）下执行
python scripts/check_skill_package.py .

# 对其他技能包（如 ui-plugin-creator）同样适用
python scripts/check_skill_package.py ../ui-plugin-creator

# 常用参数
#   --max-lines 200      覆盖 SKILL.md 行数上限（默认按技能包名取 200/230）
#   --check-only         只读校验，不写任何文件
```

退出码：`0`=通过 / `1`=结构错误 / `2`=警告（有警告但结构可过）。

---

## 5. 除错技巧

### 插件未加载

1. 检查 `plugin.json` 位置：`<plugin-name>/.drifox-plugin/plugin.json`
2. 检查 `name` 字段是否与目录名一致
3. 检查 JSON 语法是否合法
4. 重启 DriFox 后用 `/plugin-marketplace` 查看

### 命令不生效

1. 检查 `commands/*.md` 的 frontmatter
2. 检查 `description` 字段是否存在
3. 检查文件名是否 `^[a-z][a-z0-9-]*\.md$`
4. 检查 `plugin.json` 中 `components.commands: true`

### Hook 不触发

1. 检查 `hooks/hooks.json` 语法
2. 检查事件名是否拼写正确（区分大小写）
3. 检查函数引用路径是否正确
4. 用 `python -m py_compile` 检查语法
5. 重启 DriFox

### UI 卡片不显示

1. 检查 `ui/__init__.py` 是否存在
2. 检查是否定义了 `register_ui(registry)` 函数
3. 检查 `plugin.json` 中 `components.ui: true`
4. → 调用 `ui-plugin-creator` 技能

### 验证报错

- 仔细阅读 `validate_plugins.py` 的错误信息
- 对照 `schemas/plugin.schema.json` 检查 manifest
- 确认所有引用的目录和文件都存在

更多症状 → references/troubleshooting.md（症状→原因→修法速查）。
