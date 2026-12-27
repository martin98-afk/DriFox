# HTML widget 通道技术规范（交互/主题/色板）

带样式的信息组件、UI 效果稿、交互解释器画之前必读。外层容器透明，背景由宿主提供；禁 `position: fixed`。

## UI 设计专项（效果图即回答）

在对话里预览界面时，直接展示用户需要判断的部分。要比较两个方案时保持相同的数据与视角，窄列上下排列。需要试点控件、观察状态转换时升级为 `widget`。用户要实现项目页面时，在项目内完成实现。

## 正文 HTML / SVG 的宿主动作

消息卡片通过 document 级**事件委托**识别以下标记。Servo 宿主把骨架发出的动作交给 Python，替换正文后事件委托仍然有效。

| 写法 | 效果 |
|------|------|
| `<span class="context-tag" data-type="ask" data-action="ask" data-content="问题文本">问题文本</span>` | 点击即以该文本发送提问（`send_preset_question`） |
| `<button data-action="copy" data-copy="Base64文本">复制</button>` | 复制 Base64 解码后的文本 |
| `<a href="https://...">链接</a>` | 系统浏览器打开 |
| `<a href="file:///...">打开</a>` | 用户点击后由宿主调用系统关联程序打开 |

- `data-copy` 必须 Base64（JS 侧 `atob` 解码）。
- 在正文中用 `context-tag[data-type="ask"]` 标记用户主动点击的追问入口。
- `context-tag` 不只作用于文字：**SVG 图形节点（`<g>` / `<rect>` / `<circle>`）同样可挂**，见 `svg-guide.md` 的节点示例。
- 纯 CSS 交互可用：`<input type="checkbox"> + <label>` 可做无 JS 的步进器/折叠。
- 原生 `input[type=range]` 的轨道点击与滑块拖拽可用（0.9.19 修复），参数滑块直接监听 `input` 事件即可。
- `<script>` 永不执行（innerHTML 注入后是死代码），任何逻辑走上述通道。
- 需要脚本时，把片段放入 `widget` 围栏。

## widget 沙箱与交互桥

用原生 `label`、`input`、`select` 或 `button`，把监听器绑在片段自身的节点上。首屏先呈现默认状态。输入改变时就地更新图和数值，只有清楚标为「追问…」的操作才把所选对象、数值及具体问题一起发给模型。

| `window.__drifoxBridge` 方法 | 使用时机 |
|---|---|
| `await bridge.getTheme()`（`bridge = window.__drifoxBridge`） | CSS 直接引用宿主变量；Canvas 绘图需要具体颜色时读取返回的 `textColor`、`chartBg`、`vars` 等字段。桥超时可能返回 `null` |
| `await bridge.storage.get(key)` / `bridge.storage.set(key, value)` | 确需恢复选择时用。键带上组件和数据集标识，值用小型 JSON；读回时检查类型、范围，缺失时保留默认值。只在用户更改后写入 |
| `bridge.sendPrompt(text)` | 点击追问后发送；普通筛选和拖动只更新本地图形 |

存储落在宿主页的 `sessionStorage`，跨会话持久化和向模型传递上下文都需另行实现。iframe 里没有正文的点击委托；示例见 [参数解释器](templates.md)。脚本和样式内联，需要计算的数据随片段提供。宿主自动测量高度并限制在 48–1600px，长列表可分页或按选择显示明细。

## 宿主 CSS 变量（明暗自适应）

用变量的组件深浅模式零成本适配：

| 类别 | 变量 |
|------|------|
| 表面 | `--bg`(透明) `--panel` `--panel-soft` |
| 文本 | `--text` `--text-secondary` `--text-muted` |
| 边框 | `--border` `--border-strong` |
| 强调 | `--accent` `--accent-warm` `--accent-text` `--accent-soft` `--accent-soft-strong` `--accent-border-weak` `--accent-glow` |
| 语义 | `--success` `--danger` |
| 行底 | `--row-alt` `--row-hover` |

规则：
- HTML widget 界面色一律用上述变量，禁硬编码 hex 界面色。
- 9-ramp 调色板是 **SVG 数据编码专用**（区分数据系列），不承担界面色。

### Servo 布局与本地资源

- 布局实测：flex `gap` ✅、grid（`grid-template-columns/areas`、`auto-flow: dense`）✅、`aspect-ratio` 只在给 height 时生效（只给 width 高度为 0）、`position: sticky` ✅、`clamp()`/`dvh`/`inset` ✅、`align-content` 在 block 与 table cell 可用、`field-sizing: content` ✅（`input`/`textarea` 随内容自适应宽高）。`:has()`、`subgrid` 不支持（`:is()`/`:where()`/`:focus-visible` 实测支持）；`:has()` 要改用显式类名。容器查询 `cqw` 等引擎 0.9.20 已支持，但消息卡片本地视图未开 `layout_css_container_queries_enabled`，写了 `container-type` 会被忽略、`cqw` 按视口 1% 计算，卡片仍用固定断点 + 显式 grid 列。
- 对需要精确尺寸的组件，给出高度或 SVG `viewBox`。`aspect-ratio` 在普通块上可解析，但 flex 子项高度仍建议显式给。
- 消息里展示本地图片可用 Markdown 图片语法。独立插件页面可用 `WebView.load(QUrl.fromLocalFile(...))` 打开 HTML，或用 `setHtml(html, baseUrl)` 指定素材目录（目录 URL 保留结尾斜杠）。这两种入口都支持相对路径的 CSS、普通脚本和图片，包括带中文和空格的目录。
- 消息中的 `widget` 围栏仍由宿主生成带 CSP 的沙箱 iframe。将数据和脚本内联，图片可用 data URL。普通消息的 HTML / SVG 继续走正文净化和事件委托。

### 视觉增强（Servo 实测可用）

| 效果 | 写法 | 备注 |
|------|------|------|
| 3D 透视/倾斜卡片 | `perspective` + `rotateX/Y` + `preserve-3d` | 真透视投影；角度 ≤25°；文字加 `backface-visibility:hidden` |
| 环形进度/仪表盘/饼图 | `conic-gradient` | 角度 = 百分比×3.6deg；数据系列用 9-ramp |
| 主题色派生 | `color-mix(in srgb, var(--accent) 12%, transparent)` | 底 8-12%、边 30-40%、悬停 60-70% |
| 发光/景深 | `filter: drop-shadow()` / `blur()`、多层 `text-shadow` | 发光层 ≤3 层；亮色主题减半透明度 |
| 光效叠加 | `mix-blend-mode: multiply/screen` | 容器加 `isolation:isolate` 防串色 |
| 圆形/椭圆裁剪 | `clip-path: circle()/ellipse()/inset()` | **polygon/path 不渲染**，异形用 SVG `<clipPath>` |
| 动效 | HTML 元素用 CSS。组件内 SVG 用 `<animate>`，或把图元选择器和 `@keyframes` 放到 SVG 外的组件样式表中。动态数据用 rAF | 首帧能独立传达含义，持续运动的 widget 提供暂停。消息 SVG 播放器单独读取减少动效偏好 |

完整能力矩阵（含 WebGL/Canvas2D 与禁止清单）见 `servo-visual-capabilities.md`。

## 9-ramp 色板（数据编码专用）

| Class | 50 | 100 | 200 | 400 | 600 | 800 | 900 |
|-------|----|-----|-----|-----|-----|-----|-----|
| c-purple | #EEEDFE | #CECBF6 | #AFA9EC | #7F77DD | #534AB7 | #3C3489 | #26215C |
| c-teal | #E1F5EE | #9FE1CB | #5DCAA5 | #1D9E75 | #0F6E56 | #085041 | #04342C |
| c-coral | #FAECE7 | #F5C4B3 | #F0997B | #D85A30 | #993C1D | #712B13 | #4A1B0C |
| c-pink | #FBEAF0 | #F4C0D1 | #ED93B1 | #D4537E | #993556 | #72243E | #4B1528 |
| c-gray | #F1EFE8 | #D3D1C7 | #B4B2A9 | #888780 | #5F5E5A | #444441 | #2C2C2A |
| c-blue | #E6F1FB | #B5D4F4 | #85B7EB | #378ADD | #185FA5 | #0C447C | #042C53 |
| c-green | #EAF3DE | #C0DD97 | #97C459 | #639922 | #3B6D11 | #27500A | #173404 |
| c-amber | #FAEEDA | #FAC775 | #EF9F27 | #BA7517 | #854F0B | #633806 | #412402 |
| c-red | #FCEBEB | #F7C1C1 | #F09595 | #E24B4A | #A32D2D | #791F1F | #501313 |

亮底：50 填充 + 600 描边 + 800 标题；暗底：800 填充 + 200 描边 + 100 标题。单图 ≤2 个色系。

## 无障碍

- HTML widget 开头放视觉隐藏摘要（宿主无 `.sr-only`，内联实现）：

```html
<h2 style="position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0)">一句话摘要</h2>
```

- SVG 用 `role="img"`，首子元素 `<title>` + `<desc>`。

## 纯 Qt 通道降级（灰度渲染器）

`MarkdownBlockViewer`（QTextEdit 富文本）通道下：echarts/mermaid 不渲染、CSS 变量/flex/grid 不可用、仅 HTML4 子集。该通道只输出纯 markdown + 代码块，不产可视化。
