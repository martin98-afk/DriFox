---
name: visualization
description: 在 DriFox 对话里画图、预览界面或制作可调参数的解释器。当图能帮助用户读出趋势、追踪流程、看清空间关系或探索「如果改变 X，Y 会怎样」时主动使用。按用户指定的交付形式处理表格、源码、项目修改和导出文件。
metadata:
  short-description: "对话内画图、界面预览和交互式解释。"
---

# DriFox 对话可视化

先确定读者要从图中看出什么。比如「缓存为什么能降低延迟」可以画命中和回源两条路径；「把命中率从 80% 调到 95% 会怎样」适合让读者调一个参数，直接看平均延迟变化。一张图能回答时就用一张，正文补充结论、假设或读图所需的背景。

## 选择输出形式

| 用户要做什么 | 消息中的交付形式 | 按需读取 |
|---|---|---|
| 精确查值、要一份对比表 | Markdown 表格。简短事实、命令和明确要求纯文字时直接回答 | |
| 比较趋势、占比、分布、K 线、流向或多维指标 | `echarts` 围栏，内容为纯 JSON；可用图例和 tooltip 探查数据 | [图表选型](references/echarts-mermaid.md) |
| 需要动效 | CSS `@keyframes` / `transition` 可用（0.9.0 实测推进）；SMIL `<animate>` 与 `element.animate()` 不可用；SVG 内部动效用 JS rAF | [Servo 能力与配方](references/servo-visual-capabilities.md) |
| 追踪步骤、时序、状态转换、ER 或里程碑 | `mermaid` 围栏；方向、节点和边足以解释时用静态图 | [Mermaid 语法](references/echarts-mermaid.md) |
| 看部件位置、剖面、运动轨迹或形变 | 内联 SVG 或 `svg` 围栏。**呈现属性必须内联（文档级 CSS 对 SVG 无效）；中文用跨平台字体栈 `PingFang SC, Microsoft YaHei, sans-serif`，单写微软雅黑在 macOS 会整段消失；不用 `foreignObject`** | [SVG 布局与动画](references/svg-guide.md)、[SVG 三条硬规则](references/servo-visual-capabilities.md) |
| 预览界面、指标或 CSS 立体布局 | `html` 围栏，写静态片段。按实际内容选择 grid、flex、透视或渐变 | [HTML 与主题](references/html-widget.md) |
| 调参数、逐步演示、筛选、联动计算 | `widget` 围栏，使用有标签的原生控件与内联 JS。首屏就显示默认输入和结果 | [交互桥](references/html-widget.md)、[可运行示例](references/templates.md) |
| 探索粒子、着色器或连续仿真 | `widget` 内用 Canvas 2D 或 WebGL1，准备缺少绘图上下文时的可读结果 | [Servo 能力与配方](references/servo-visual-capabilities.md)、[WebGL 配方与实测](references/webgl-recipes.md) |
| 表达公式、展示已有图片 | 正文行内 `$...$`、块级 `$$...$$`，或 `\(...\)`、`\[...\]`。公式需要展示形状时再配曲线。图片用 `![说明](路径或URL)`，确认本地文件存在 | |
| 把结论做成可截图转发的卡片 | `html` 围栏（静态）或 `widget`（带读数动效）；按方言库选色值与字体 | [方言库](references/visual-dialects.md)、[构图与分享性](references/compositions.md) |
| 做一张海报、封面或投放图 | `html` 720–900px，或 `widget` 叠 WebGL 底；主标题 36–72px，正文不小于 16px | [方言库](references/visual-dialects.md)、[构图与分享性](references/compositions.md) |

用户要可复制的配置或代码时，用对应源码围栏（例如 `json` 展示 ECharts 配置）。用户要改项目页面、生成独立文件或导出科研图时，按指定的项目、文件格式和尺寸交付。在明确使用纯 Qt 的 `MarkdownBlockViewer` 时，用 Markdown 提供同样的数值、步骤或结论。

## 消息卡片约定

- **围栏标记只有一种写法：三个反引号紧跟语言名**（widget / echarts / mermaid / html / svg）。写成 `<widget>`、`<echarts>` 这类尖括号标签不会被识别为围栏，整段会沉进正文按 HTML 渲染：样式照常生效，`<script>` 被正文净化剥离，症状是组件外壳完整但数值停在初始值（帧率 0、计数器不动、HUD 不刷新）。组件「看着渲染了却不更新」时先核对这一条。
- 图放在读者需要对照的位置。完整闭合一个围栏或 `</svg>` 后再继续正文；流式追加后文时，已挂载的图表和控件可以继续工作。
- `html` 适合样式和静态内容。0.9.0 起 HTML 元素的 CSS `@keyframes` 真推进，可直接做旋转、呼吸、进度和关键帧编排；SVG 内部的 CSS 动画仍不推进，动效用 rAF 改属性或把动画施加在包裹的 HTML 容器上。`var(--x)` 在 SVG 内不生效（黑块），SVG 颜色必须写死。SMIL `<animate>` 与 `element.animate()` 仍不可用。自定义脚本放入 `widget`，以 `<div>`、`<section>` 或 `<canvas>` 等可识别元素开头，脚本写在内容之后。每个 `html` / `widget` 片段上限为 200,000 个字符；大数据先按问题聚合并注明口径。
- widget 的数据、脚本、样式就地提供。用 `window.__drifoxBridge` 获取主题、保存选择或响应用户点击追问；脚本资源和数据请求受到沙箱限制。只有用户主动点了含义明确的追问按钮才发消息，筛选和拖动在当前图里完成。
- 深色海报不要依赖 `h1`、`strong`、`em` 的默认色：宿主对这三者带 `!important` 强制取 `var(--text)`、`var(--text-secondary)`，亮色主题下会把标题压成深色、在近黑背景上不可读。在容器上重定义 `--text` / `--text-secondary` / `--text-muted` 三个变量，或改用 `div` / `span` 加 class。正文不小于 16px。
- 外层透明，界面用 `--text`、`--panel`、`--accent` 等宿主变量；**SVG 子元素例外，颜色必须写死**。多图共存时给正文 HTML / SVG 的样式、ID 和动画名加各图专用前缀。
- 多个组件拼成一张卡时，先贴 [模板库](references/templates.md) 的内联基座，结构只写 `data-df-*` 属性；内容超过一屏按页形原则切页，不拉成长条。

## 设计与核对
- **可分享**　卡片和海报按「一句话主张 + 三个证据 + 出处 + 一个视觉锚点」组织。交付前当成一张被转发的图片检查：遮住正文能看懂、裁掉左右各 10% 仍成立、画面里有可引用的数字和出处。只要数值或表格时不做卡片。

- **数据**　标明单位、时间范围和比较基准。保留缺失值与零的区别；演示数据注明假设。数据不足以回答时说明缺少什么。图例与实际标记使用相同编码，再用文字、形状或线型辅助辨认。
- **交互**　一个控件改变图中的一个可解释量。调整后同步更新图形、当前值和单位；对照默认值与至少一个边界值。重复使用时才保存有意义的选择。
- **可读性**　窄消息列里让控件换行、图例堆叠；优先减少刻度和改为纵向布局。给 SVG 写 `<title>` / `<desc>`，给 canvas 提供文字结果。键盘能操作主要控件；关键信息在静止帧、无悬停时仍可读。
- **复合请求**　监控总览、选型和排查可按 [场景配方](references/playbooks.md) 选取所需部分。只有每张图回答不同问题时才组合；解释器、指标卡和时间线可从 [模板](references/templates.md) 起步。
