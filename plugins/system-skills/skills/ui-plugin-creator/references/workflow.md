# 开发工作流（新建插件）

> 收到灵感位制作引用时只用 `ui-plugin-studio` 的文件流程和任务目录 API.md，不执行开发者命令，不搜索宿主源码、其他插件或安装目录。

## 安装版优先

有灵感位工作区时按任务引用使用文件协议。其他界面用 plugin_workspace 的 guide、list、create 和 check，全程只在返回的草稿目录制作。模板与组件说明均在随包技能中。不要寻找源码仓库、正式插件根目录或外部解释器。

只在用户的选择会影响成品时提问。界面位置未指定时根据内容与交互选择。

### 1.1 容器选择详解

- **`container="left"`**：停靠在 Tab 窗口左侧停靠区（类似 VS Code 左侧栏）
  - 适合：文件浏览器、项目导航等需要常驻左侧的面板
- **`container="right"`**：停靠在 Tab 窗口右侧停靠区（类似 VS Code 右侧栏）
  - 适合：监控面板、参考手册、历史记录等不遮挡主对话区的辅助面板
- **`container="bottom"`**：与系统配置卡片一致，显示在 chat_layout 下方并隐藏输入区
  - 适合：设置卡片、统计面板、管理界面（占用屏幕中下部）
- **`container="completion"`** 适合跟随输入草稿的操作面板，按会话隔离。
- **`container="full"`**：完整覆盖整个对话区（与系统配置卡片一致，走覆盖层）
  - 适合：需要全屏沉浸式操作的界面（画布、编辑器、大面板）

> **载体形态三选**（先定形态再谈容器）：浮动卡（主窗口内面板，默认首选）/
> 工作台页（右侧常驻页）/ 独立弹窗（`window`，可脱离主窗）。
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
<plugin-name>/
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
<your-plugin>/
├── .drifox-plugin/plugin.json
└── ui/
    ├── __init__.py       # register_ui
    └── cards.py          # 主卡片 widget
```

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
    "capabilities": ["ui.slots"],
    "components": {
        "ui": true
    }
}
```

> `type: "user"` 标记为用户插件；系统插件可省略此字段。
> UI 入口放在 `ui/__init__.py`，清单声明与实际目录保持一致。按实际需要填入能力 ID。

完整字段说明见 `architecture.md`。

---

## 实现交互

1. 保留宿主生成的清单和入口，在 ui/page.py 实现用户想要的动作。Web 作品保留 webui 桥，修改 ui/view.js 和 ui/view.css。
2. 原生界面用 PyQt5 和 drifox_zero.sdk。主题优先读取上下文的 colors，缺失时用 theme_manager.get_current_colors() 和 theme_manager.is_light_theme()。
3. 需要宿主数据就声明相应的公开能力。预览期没有正式能力，用明确标注的示例数据保证核心操作可用。
4. 实时试用时保存会自动刷新。必要时实现 export_studio_state 和 restore_studio_state 让用户接着玩。

## 验证

用 plugin_workspace 的 check 静态检查。灵感位提交 stage 后，核对当前版本 result.json，邀请用户试一个动作并据此改进。失败只修草稿。明确区分未运行、成功启动和用户确认安装。常规制作不需要外部开发工具。
