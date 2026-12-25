# welcome-tab-example — 欢迎页 tab UI 插件示例

## 这是什么

**欢迎卡片 tab**（welcome tab）的最小可运行结构：在主页欢迎卡片的标签栏加一个自己的 tab，`render_func` 返回一段 HTML 即完成渲染。参照自系统插件 `welcome_changelog`。

```
welcome-tab/
├── .drifox-plugin/plugin.json            # components: { "ui": true }
└── ui/
    ├── __init__.py        # register_ui(registry)：register_welcome_tab
    ├── _render.py         # render_example(ctx) -> 完整 HTML 片段（只读缓存）
    └── _fetcher.py        # 后台采集 + GUI 线程桥接 + 单次通知（异步回填）
```

## 何时参照

- 想在**欢迎卡片**上展示自己的内容（公告 / 统计 / 快捷入口）
- 忘记 `register_welcome_tab` 参数（plugin_name / mode_key / label / render_func / priority）
- 不确定 `render_func` 的签名与返回值约定：`(ctx: dict) -> str(HTML)`
- 内容需要后台拉数据 → 照 `_fetcher.py` 的分层：worker 线程只做 IO，
  结果经 GUI 线程 `_Bridge`（显式 `Qt.QueuedConnection`）单次通知，
  优先直投 `card.set_welcome_mode`，旧宿主回退 `EV_WELCOME_TAB_REFRESHED`
- 需要逐行解释的线程模型 → `references/templates-welcome-tab.md` §8.6

侧边停靠卡片 → [`floating-card/`](../floating-card/)。

## 对应 SKILL.md 章节

- §1 组件类型决策树 — welcome tab vs 浮动卡的选择
- §2 references/ 文件结构 — ctx 字段、HTML 渲染管线细节
- §3.1 第一次做 UI 插件 — 学习路径
- §5 实战经验总结 — Python 3.14 语法、字体注入等踩坑记录

## 如何使用

1. 复制本目录到 `~/.drifox/plugins/welcome-tab-example/`
2. 搜索 `[改名]` 标记：plugin_name / mode_key / label 三处对齐
3. 重启后在欢迎卡片看到「⭐ 示例」tab；在 `_render.py` 里替换成你的内容
4. tab 的显隐跟随插件的启用/禁用，无需额外代码

## 异步回填验收（改了 `_fetcher.py` 必跑）

把 `_SIMULATED_DELAY_S` 分别设成 `0` 和 `1.2`，各重启一次：

1. **快采集**：0ms 完成仍显示真实数据，不是永久「正在采集」
2. **慢采集**：先占位后替换，无闪动/重影，只刷新一次
3. **新建标签页**：新窗口 tab 直接读到缓存，或自行采集后回填
4. **隐藏后切回**：内容为最新，无旧占位残留

> Qt 绑定：本示例渲染层纯 HTML，无 Qt 导入。`_fetcher.py` 使用 **PyQt5**（2026-09 实测仓库现状）。worker 线程禁止直接 `UIEventBus.publish` 或操作 QWidget。
