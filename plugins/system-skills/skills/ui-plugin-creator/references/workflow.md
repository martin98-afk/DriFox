# 开发工作流（新建插件）

## Phase 0：明确入口与边界

按 SKILL.md §2 选择界面。确认数据来源、关键交互、运行线程和会话归属。需求已清楚就按现有视觉与交互开发，有关键歧义时再询问。复杂设计可先做草图。
迁移插件读 `native-controls.md`，同时检查代码、依赖声明和打包目录。只需要设置字段时先用 `config_schema`。

## Phase 1：澄清技术细节

> 这一步是本技能负责的，brainstorming **不**做技术决策。

| 问题 | 选项 | 影响 |
|------|------|------|
| 放在哪个**方位**？ | `container="bottom"` / `container="top"` / `container="left"` / `container="right"` / `container="full"` | bottom 隐藏输入区；left/right 停靠在 Tab 窗口左右侧（类似 IDE 侧边栏）；full 完整覆盖对话区 |
| 要**独立顶级窗口**吗？ | 是 → `register_window`（模板见 `templates-window.md`） | 窗口可脱离主窗独立摆放/多屏；自动入左侧插件栏（点击开/关、右键「弹出」） |
| 要给**消息卡片加按钮/信息**吗？ | 是 → `register_footer_action` / `register_footer_stat`（模板见 `templates-card-slots.md`） | 助手页脚 or 用户气泡操作行（role 分流） |
| 数据来源？ | 本地（SQLite / 文件）/ 远程（HTTP API） | 决定异步 worker 是否需要 |
| 需要**异步操作**吗？ | 是 → QThread + pyqtSignal | 列表加载、安装/卸载、网络请求都算 |
| 需要**上下文注入**吗？ | 是 → `set_context_provider` + 拉模型 | 主题色/字体跟随系统变化 |
| 需要复用现成 widgets 吗？ | 见 `widgets.md` 索引 | 节省开发时间 |
| 需要外部依赖吗？ | 见 `plugin-creator/references/manifest.md`（`dependencies.pip`） | 引入第三方包 |
| 有没有现成的相似插件可参考？ | 见 `plugins/` 目录 | 减少重复造轮子 |

### 1.1 容器选择详解

- **`container="left"`**：停靠在 Tab 窗口左侧停靠区（类似 VS Code 左侧栏）
  - 适合：文件浏览器、项目导航等需要常驻左侧的面板
- **`container="right"`**：停靠在 Tab 窗口右侧停靠区（类似 VS Code 右侧栏）
  - 适合：监控面板、参考手册、历史记录等不遮挡主对话区的辅助面板
- **`container="bottom"`**：与系统配置卡片一致，显示在 chat_layout 下方并隐藏输入区
  - 适合：设置卡片、统计面板、管理界面（占用屏幕中下部）
- **`container="top"`**：独立浮动，不影响输入区
  - 适合：快速信息卡（如通知、提醒）、辅助工具
- **`container="full"`**：完整覆盖整个对话区（与系统配置卡片一致，走覆盖层）
  - 适合：需要全屏沉浸式操作的界面（画布、编辑器、大面板）

> **载体形态三选**（先定形态再谈容器）：浮动卡（主窗口内面板，默认首选）/
> 工作台页（右侧常驻页）/ 独立弹窗（`register_window`，可脱离主窗）。
> 判定：内容要**离开主窗**独立摆放 → 独立弹窗；否则用浮动卡/工作台页。
> 三者可复用同一 widget_class，但注册 API 不同。

### 1.2 异步 vs 同步

| 场景 | 推荐 |
|------|------|
| 读 SQLite < 100ms | 可同步（不阻塞 UI 时） |
| 读 SQLite > 100ms / 大数据量 | 必须异步（QThread + pyqtSignal） |
| HTTP 请求 | 必须异步 |
| 文件扫描（> 1k 文件） | 必须异步 |
| 读小文件 / 静态数据 | 可同步 |

> ⚠️ **99% 的情况建议异步**——简单且保证 UI 不卡顿。

---

## Phase 2：创建插件目录结构

### 2.1 标准结构（系统插件 + 用户插件通用）

```
plugins/<plugin-name>/
├── .drifox-plugin/
│   └── plugin.json          # 插件清单，声明 "ui": true
└── ui/
    ├── __init__.py           # register_ui 入口
    ├── cards.py              # 浮动卡片 widget（可选）
    ├── renderers.py          # 内容块渲染器（可选）
    └── widgets.py            # 可选的插件自有控件
```

### 2.2 最小结构（最简卡片）

```
plugins/<your-plugin>/
├── .drifox-plugin/plugin.json
└── ui/
    ├── __init__.py       # register_ui
    └── cards.py          # 主卡片 widget
```

> 系统插件放在 `plugins/<plugin-name>/`（仓库内）。
> 用户插件放在 `~/.drifox/plugins/<plugin-name>/`（用户目录，运行时下载）。

### 2.3 plugin.json 模板

最小可用版本：

```json
{
    "name": "<plugin-name>",
    "description": "<一句话功能>",
    "version": "0.1.0",
    "author": {
        "name": "DriFox Contributors"
    },
    "type": "user",
    "api_version": 2,
    "capabilities": [],
    "components": {
        "ui": true
    }
}
```

> `type: "user"` 标记为用户插件；系统插件可省略此字段。
> UI 入口放在 `ui/__init__.py`，清单声明与实际目录保持一致。按实际需要填入能力 ID。

完整字段说明见 `architecture.md`。

---

## Phase 3：按模板生成代码

### 3.1 推荐顺序

1. **先骨架** → 复制 `templates-cards.md` 浮动卡片骨架到 `cards.py`
2. **再控件** → 从 `native-controls.md` 选 SDK 原生控件，按需查 `widgets-*.md`
3. **再数据** → 宿主状态走声明能力，自有 SQLite 数据参考 `widgets-sqlite.md`
4. **再入口** → 复制 `templates-plugins.md` register_ui 入口到 `__init__.py`
5. **再主题** → 用 `widgets-theme.md` 的 `_make_chart_colors_from_context`

### 3.2 设计约束（插件闭包）

- ❌ **不导入** `app.core` 或 `app.widgets` 内部的任何模块
- ✅ 用 `pathlib` + `shutil` + `sqlite3` 等 stdlib 操作
- ✅ 用 `app.plugins.sdk.isDarkTheme()` 做主题检测（但**优先用上下文注入的 colors**，见 `widgets-theme.md §八`）
- ✅ 用 `loguru` 做日志

### 3.3 不需要从零写的部分

| 你需要 | 复制自 |
|--------|--------|
| 完整浮动卡片骨架 | `templates-cards.md.1` |
| register_ui 入口（基础） | `templates-plugins.md.2` |
| register_ui 入口 | `templates-plugins.md` §4.2 |
| 统计卡片 widget | `widgets-statcard.md` |
| 柱状/折线/水平柱状图 | `widgets-charts.md` |
| 数字格式化 / token 估算 / 日期工具 | `widgets-utils.md` |
| SQLite 读取模式 | `widgets-sqlite.md` |
| 主题色映射 | `widgets-theme.md` |
| 异步 worker 模板 | `templates-cards.md.1` |

---

## Phase 4：验证

### 4.1 代码质量

```bash
# ruff 检查（项目用 ruff，行宽 120，双引号）
ruff check plugins/<your-plugin>/ui/
ruff format --check plugins/<your-plugin>/ui/
```

### 4.2 实际加载测试

```bash
# dev 环境：直接运行
python main.py

# 触发插件热重载：修改 plugin.json 或 ui/ 下任一文件
# 主程序会自动检测变更并重新执行 register_ui

# 打包后测试：见 testing-vendor.md
```

### 4.3 调试技巧

```python
# 在 register_ui 末尾加诊断日志
def register_ui(registry):
    # ... 原有逻辑 ...
    logger.info(f"[<plugin>] UI registered, context_provider={registry.has_context_provider()}")

# 在 show_card 中加断点
def show_card(self):
    import pdb; pdb.set_trace()  # ← dev 环境调试
    self._apply_latest_theme()
    self._async_load_data()
```

### 4.4 完整验证清单

见 `references/checklist.md`。

---

## Phase 5：提交与发布

### 5.1 提交规范

```
feat(<plugin-name>): <功能描述>
fix(<plugin-name>): <修复描述>
docs(<plugin-name>): <文档更新>
chore(<plugin-name>): <杂项>)
```

### 5.2 用户插件发布

用户插件不在仓库内，运行时从市场下载：
- 打成 zip 包（含整个 `plugins/<plugin-name>/` 目录）
- 上传到插件市场
- 用户点击安装后解压到 `~/.drifox/plugins/<plugin-name>/`

打包脚本示例：

```bash
# 在项目根目录
python build.py plugin <plugin-name>
# 或手动：
cd plugins/<plugin-name>
zip -r ../../dist/<plugin-name>.zip . -x "*.pyc" -x "__pycache__/*"
```

> 市场插件依赖写入 `dependencies.pip`。旧插件含 `_vendor/` 时同样检查禁用依赖。

### 5.3 提交时附带的文档

按项目规范，**任何变化必须同步更新文档**。新建插件时建议附带：

- [ ] `.drifox-plugin/plugin.json`（必须）
- [ ] `ui/__init__.py`（必须）
- [ ] `ui/cards.py` 或 `ui/renderers.py`（必须）
- [ ] README.md（推荐，说明插件用途和用法）
- [ ] 截图 / GIF（推荐，便于用户理解）