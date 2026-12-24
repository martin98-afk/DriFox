# Servo 0.9 视觉能力实测矩阵

下表记录 Servo 0.9（宿主 `drifox-servo-host v0.9.0-beta`）的绘制表现。消息卡片还提供 SVG 动画播放器、ECharts 交互及 widget 沙箱；选择写法时要区分浏览器原生支持和宿主补充的能力。

> 本表由多批探针在 `ServoView.setHtml` 通道实测补齐，与旧版描述冲突处以实测为准。0.9.0 复测重点：CSS `@keyframes`、`::backdrop`、SVG 滤镜、Canvas 阴影、彩色 emoji、devicePixelRatio。像素判定按 `devicePixelRatio=2` 换算逻辑坐标，直接拿 grab 图像坐标会偏移。2026-12-24 按宿主 v0.9.20 复核：`IntersectionObserver`、`field-sizing: content`、range 滑块交互已可用；容器查询长度单位引擎已支持但卡片本地视图未开 pref。

## 一、真渲染可用（放心用）

| 类别 | 特性 | 用法要点 |
|------|------|---------|
| 渐变 | `linear-gradient` / `radial-gradient` / `conic-gradient` / `repeating-conic-gradient` | 四象限采样验证；conic 做环形图/仪表盘/饼图 |
| 颜色 | `color-mix(in srgb, ...)` | 从 `var(--accent)` 派生深浅/透明变体，主题自适应 |
| 滤镜 | CSS `filter: blur()` / `drop-shadow()`；SVG `feGaussianBlur` / `feTurbulence` / `feDisplacementMap` | 0.9.0 起 SVG 滤镜全部真渲染（模糊、噪点、位移纹理）；drop-shadow 沿 alpha 轮廓，比 box-shadow 贴合异形 |
| 阴影 | `box-shadow`（多层、外圈） | 发光卡片、悬浮层 |
| 混合 | `mix-blend-mode` | 红×蓝=黑实测；做光效叠加、纹理混合 |
| 裁剪 | `clip-path: circle()` / `ellipse()` / `inset()` | `circle()` 实测按 8 边多边形离散，小图标可接受；做大圆头像优先 `border-radius:50%` |
| SVG 滤镜 | `feGaussianBlur` | `stdDeviation=5` 实测出模糊，SVG 内画发光/景深可用 |
| 3D | `perspective` + `rotateX/rotateY/rotate3d` + `transform-style: preserve-3d` | **真透视投影**：40px 块 rotateY 70° 实测渲染宽 13px（cos70°≈0.34 吻合） |
| 动画 | `transition` / CSS `@keyframes` / JS `requestAnimationFrame` | 0.9.0 实测 `@keyframes` 真推进：宽度 60→200px 动画 150ms 采到 81px、750ms 采到 164.6px；`transform`、`infinite`、`animation-delay`、`fill-mode: forwards` 均正常。SMIL `<animate>` 仍不推进 |
| 布局 | flex `gap` / grid（`grid-template-columns/areas`、`grid-area` 跨列、`auto-flow: dense`） / `position: sticky` / `fixed` / `clamp()` / `dvh` `svh` / `inset` / `object-fit` / `isolation` / **`field-sizing: content`** / **`aspect-ratio`（仅给 height 时生效，只给 width 高度为 0）** | grid 列宽实测 328px 328px 正确；sticky 内滚 60px 仍贴顶；`field-sizing: content` 让 `input` 宽度随内容增长（实测 23.8→167px）、`textarea` 高度随行数增长（22→54px） |
| 规则 | `@layer` / `@supports` / `CSS.registerProperty` / `@property` / `random()` | 注册属性在动画和过渡中连续插值（实测 `--p` 750ms 到 74.7px）；`width: random(50px,150px)` 实测 79.5px |
| 排版 | `text-underline-offset` / `dominant-baseline` / `align-content`（block 与 table cell） | 下划线偏移实测下移 12px；SVG 文字基线对齐、块容器内容垂直居中都生效 |
| 选择器 | `:is()` / `:where()` / `:not()` / `:focus-visible` / `:hover` | querySelector 与样式生效实测；`:focus-visible` 聚焦后 outline 正确应用 |
| 组件 | `<dialog>` + `showModal()` + `::backdrop` / `<details>` / `popover` | 0.9.0 起 top layer 与 `::backdrop` 真渲染，模态遮罩可用；`showPopover()` 调用成功 |
| 表单 | 原生 `input[type=range]`（点击轨道、拖动滑块） | 0.9.19 修复 UA shadow 伪元素事件转发；实测点击 75% 位置 value 变 76，参数滑块可直接绑定 `input` 事件 |
| 嵌入帧 | `<iframe src>` / `srcdoc` / `sandbox="allow-scripts"`（含动态创建、CSP、内联脚本、`postMessage`） | v0.9.5 复测：内容正常绘制、脚本执行、父子 `postMessage` 可达；沙箱/跨源 iframe 的 `contentDocument` 为 null 属正常同源策略 |
| 观察器 | `ResizeObserver` / `MutationObserver` / `IntersectionObserver` / `requestAnimationFrame` | 自适应动画、尺寸联动；`IntersectionObserver` 回调实测触发（isIntersecting/intersectionRatio 正常），可做进入视口触发动画，不必 rAF 轮询 |
| 媒体查询 | `(hover: hover)` | 悬停仅作辅助，重要信息放在静止视图或可聚焦控件中 |
| Canvas | Canvas 2D（渐变/路径/文字/getImageData/save-restore/clip/setLineDash/measureText/shadowColor） | 0.9.0 修复了 `shadowColor` 卡死：设阴影后仍正常绘制；`getImageData()` 颜色读回不再变暗。发光可用 ctx 阴影或 CSS `filter: drop-shadow` |
| WebGL | **WebGL 1 真绘制**（着色器/buffer/drawArrays 实测通过）；WebGL 2 仅远程网页视图开启 | 消息卡片的 widget 沙箱只有 WebGL1：宿主 `main.rs` 里 `dom_webgl2_enabled` 只对 remote 视图打开，`getContext("webgl2")` 返回 null。0.9.19 起远程视图修复了 mat4 顶点属性与阴影 sampler 校验，0.9.20 起也同步了 `clientWaitSync` 等修复 |

## 二、不可用（写了也不渲染，必须避开）

| 特性 | 症状 | 替代方案 |
|------|------|---------|
| `clip-path: polygon()` / `path()` | 计算值保留但**不裁剪**（实测三角形外仍是实色） | 用 SVG `<clipPath>` 或 circle/ellipse/inset |
| 原生 SMIL DOM API | `SVGAnimateElement` / `beginElement()` 不可依赖；声明式 `<animate>` 实测也不推进 | 用 JS `requestAnimationFrame` 改属性（实测生效） |
| `getBBox()` | 方法不存在；SVG 元素的 `getBoundingClientRect()` 也返回全 0 | 用 CJK 字宽公式手算（svg-guide.md），尺寸写显式属性 |
| `:has()` | querySelector 抛 `invalid selector`，样式不生效 | 显式类名或 JS 加类；`:is()`/`:where()`/`:focus-visible` 是支持的，别误伤 |
| `subgrid` | 不支持 | 固定断点 + 显式 grid 列 |
| container queries（`container-type` / `@container` / `cqw` 等） | 引擎 0.9.20 已支持容器查询长度单位与尺寸解析，但卡片本地视图未开启 `layout_css_container_queries_enabled`（仅远程网页视图开启），写了 `container-type` 会被忽略、`cqw` 退化为 1% 视口宽度 | 卡片仍用固定断点 + 显式 grid 列；需要 `cqw` 等特性的页面放到远程网页视图 |
| `mask-image` / `backdrop-filter` | 不支持 | 半透明渐变叠加模拟毛玻璃 |
| `offset-path` / `scroll-snap` / `scroll-behavior: smooth` | 不支持 | rAF + transform 手动动画 |
| `text-wrap: balance` / `shape-outside` / `writing-mode` | 不支持（`writing-mode` 在实验 pref `layout_css_writing_mode_enabled` 后面） | 手动换行；竖排用逐字换行或旋转文字 |
| `scrollbar-width` / `accent-color` / `paint-order` / `vector-effect` | 不支持 | 自绘 |
| `contain` / `content-visibility` | 不支持 | 无替代，性能靠控制节点数 |
| `overflow-wrap: anywhere` | 长串不折行、直接溢出 | `word-break: break-all` 可用；或用 `<wbr>` 手动断点 |
| SVG `foreignObject` | 整块空白，内嵌 HTML 不渲染 | HTML 与 SVG 并列排布，不要互相嵌套 |
| 文档级 `<style>` 给 SVG 子元素设 `fill`/`stroke`/`font-size` | 无效，fill 退回黑色 | 写在元素属性上；或用 **SVG 内部** `<style>`（见下节）。`font-family` 是例外：计算值生效，但字体不存在时整段不渲染 |
| `font-variation-settings` | 不支持 | 用字重 400/500 两档 |
| `prefers-color-scheme` / `prefers-reduced-motion` | 恒为 light / no-preference：Servo 0.9 不暴露 color_scheme 设置入口，reduced-motion 值不跟随系统 | 主题靠宿主 CSS 变量注入，不依赖媒体查询；动效降级需宿主侧控制 |
| `position-anchor` / `view-transition` | 不支持 | 绝对定位 / dialog |
| Web Animations API `element.animate()` | API 不存在：`typeof w.animate === "undefined"`，`KeyframeEffect` / `getAnimations` 同样缺失 | CSS `@keyframes`（0.9.0 可用）、`transition` 或 rAF |
| `transform-box: fill-box` | 不识别 | SVG 内写显式 `transform-origin` 坐标（svg-guide.md 已有） |

## 二·五、SVG 三条硬规则（血泪实测，违反就是黑块或空白）

**规则 1：呈现属性一律内联，文档级 `<style>` 对 SVG 子元素完全无效。**

```html
<!-- ✗ 全黑：文档 style 里的 .k{fill:#4070ff} 进不了 SVG 绘制 -->
<svg><rect class="k" .../></svg>

<!-- ✓ 写在元素属性上 -->
<svg><rect fill="#4070ff" .../></svg>

<!-- ✓ 也可以把 <style> 放进 <svg> 内部，类选择器可用 -->
<svg><style>.k{fill:#4070ff;stroke:#fff;stroke-width:2}</style>
     <rect class="k" .../></svg>
```

SVG 内部 `<style>` 支持类选择器和 `:hover`，但不支持 `var()`：写了 `fill:var(--c)` 仍是黑块。颜色必须写死或用具体色值。

**规则 2：SVG 中文用跨平台字体栈；单写 `微软雅黑` 会让 macOS 整段文字消失。**

0.9.0 实测（macOS 宿主）：声明的字体不存在时整段文字完全不渲染（墨迹 0）。字体栈会正常回退，跨平台安全。

| 写法 | 实测结果 |
|------|------|
| `font-family="微软雅黑"` | **整段消失**（macOS 无此字体） |
| `font-family="Microsoft YaHei"`（英文名） | **整段消失** |
| `font-family="PingFang SC"` | 正常 |
| `font-family="PingFang SC, Microsoft YaHei, sans-serif"` | 正常，跨平台首选 |
| `font-family="微软雅黑, PingFang SC, sans-serif"` | 正常，字体栈会回退 |
| SVG 内部 `<style>` 里写字体栈 | 正常 |

字体可用时 12px 刻度、700 字重、tspan 多行、letter-spacing 全部可用。数字与拉丁文本可写 `font-family="Arial"` 或不写。

**规则 3：`textPath` 不要和 `font-family` 同时出现，也不要用中文。**

- `textPath` + 无 `font-family` + 拉丁 → 沿曲线正常。
- `textPath` + 任意 `font-family` → 整段空白。
- `textPath` + 中文 → 空白。

其余 SVG 结论：
- `fill="var(--c)"` 写在内联属性上无效（黑块），SVG 内 style 用 var 也无效。
- `foreignObject` 内嵌 HTML 完全不渲染。
- `mask` + `pattern` + `clipPath` + `marker` + `stroke-dasharray` + `filter: feGaussianBlur` 都可用，全部用属性引用。
- `transform` 用属性形式（`transform="rotate(25 100 55)"`），`transform-box: fill-box` 不识别，需要显式中心点。
- 内联 SVG 属性值含 `<` 不再导致整图不绘制（0.9.17 修复属性转义）；克隆/图标模板的 `<svg>` 保留 `viewBox` 比例，无 `viewBox` 时回退尺寸按 DPR 折算，不再放大（0.9.20 修复）。

## 三、3D 场景配方（新增能力，优先用于「炫酷」诉求）

Servo 的 3D 是真透视投影，不是 2D 仿射伪造。适用：3D 柱状图、等距立体结构图、卡片翻转、空间层级图。

```html
<div style="perspective:800px;display:flex;gap:24px;justify-content:center;padding:24px 0">
  <div style="transform:rotateY(-18deg) rotateX(8deg);transform-style:preserve-3d;
              background:var(--panel);border:0.5px solid var(--border);border-radius:12px;
              padding:1rem 1.25rem;box-shadow:0 12px 32px rgba(0,0,0,.18)">
    内容
  </div>
</div>
```

规则：
- 透视距离 600–1000px；`rotateX/Y` 角度 ≤ 25°，超过 35° 文字可读性崩。
- 立体柱状图用「顶面 + 侧面」两个平行四边形拼（`transform: skewY(-30deg)` 或直接 SVG 手绘），不要依赖 3D 柱体。
- 多层卡片做 `translateZ` 分层时，父级必须 `preserve-3d`，否则被压平。
- 3D 元素上文字加 `backface-visibility:hidden` 防翻转镜像。
- 动效：`rotateY` 从 0 到 ±8° 的 hover 微倾（`transition: transform .3s ease`），比大幅旋转耐看。

## 四、conic-gradient 纯 CSS 图表（替代轻量 echarts）

环形进度 / 仪表盘 / 饼图不需要 echarts，CSS 即可，主题色直接吃变量：

```html
<!-- 环形进度 72% -->
<div style="width:120px;height:120px;border-radius:50%;
  background:conic-gradient(var(--accent) 0 259deg, var(--border) 259deg 360deg);
  display:flex;align-items:center;justify-content:center">
  <div style="width:88px;height:88px;border-radius:50%;background:var(--panel);
    display:flex;align-items:center;justify-content:center;
    font:500 20px sans-serif;color:var(--text)">72%</div>
</div>
```

- 角度 = 百分比 × 3.6deg；多段饼图用多个色标停点，段间留 1–2deg 间隙。
- 仪表盘 = 半圆 conic（`from 270deg`）+ 内圆遮罩，指针用绝对定位的细长 div 旋转。
- 数据编码色用 9-ramp（html-widget.md），不要用 `--accent` 当数据系列色。

## 五、color-mix 主题派生

```html
<div style="background:color-mix(in srgb, var(--accent) 12%, transparent);
            border:1px solid color-mix(in srgb, var(--accent) 40%, transparent);
            border-radius:8px;padding:8px 12px">派生底色</div>
```

常用比例：8–12% 底、30–40% 边、60–70% 悬停加深。深浅主题自动跟随，不用写两套。

## 六、发光与景深

```html
<!-- 霓虹发光 -->
<div style="color:var(--accent-text);text-shadow:0 0 8px color-mix(in srgb, var(--accent) 60%, transparent)">
  发光文字
</div>
<!-- 景深分层 -->
<div style="filter:blur(3px);opacity:.5">背景层</div>
<div style="filter:blur(0);position:relative;z-index:1">前景层</div>
```

- 发光强度靠 blur 半径 + 透明度两档，别叠超过 3 层 shadow。
- 暗色主题下发光更明显，亮色下减半透明度。

## 七、widget 通道的 WebGL / Canvas2D

widget 沙箱可使用本机支持的 WebGL 或 Canvas 2D。下面的 WebGL 1 示例把图中横纵坐标映射为颜色；缺少绘图上下文时显示 CSS 渐变，调整消息宽度时重新绘制。

```widget
<canvas id="gl" role="img" aria-label="横坐标控制红色分量，纵坐标控制绿色分量"
  style="width:100%;height:180px;display:block;background:linear-gradient(45deg,var(--panel),var(--accent))"></canvas>
<script>
function drawGradient(canvas) {
  const gl = canvas.getContext("webgl");
  if (!gl) return;
  function shader(type, source) {
    const compiled = gl.createShader(type);
    gl.shaderSource(compiled, source);
    gl.compileShader(compiled);
    return compiled;
  }
  const program = gl.createProgram();
  gl.attachShader(program, shader(gl.VERTEX_SHADER,
    "attribute vec2 p; void main() { gl_Position = vec4(p, 0., 1.); }"));
  gl.attachShader(program, shader(gl.FRAGMENT_SHADER,
    "precision mediump float; uniform vec2 size; void main() { gl_FragColor = vec4(gl_FragCoord.xy / size, .6, 1.); }"));
  gl.linkProgram(program);
  if (!gl.getProgramParameter(program, gl.LINK_STATUS)) return;
  gl.useProgram(program);

  const buffer = gl.createBuffer();
  gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
  gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);
  const position = gl.getAttribLocation(program, "p");
  gl.enableVertexAttribArray(position);
  gl.vertexAttribPointer(position, 2, gl.FLOAT, false, 0, 0);
  const size = gl.getUniformLocation(program, "size");
  function paint() {
    const dpr = window.devicePixelRatio || 1;
    canvas.width = Math.max(1, Math.round(canvas.clientWidth * dpr));
    canvas.height = Math.max(1, Math.round(canvas.clientHeight * dpr));
    gl.viewport(0, 0, canvas.width, canvas.height);
    gl.uniform2f(size, canvas.width, canvas.height);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
  }
  paint();
  new ResizeObserver(paint).observe(canvas);
}
drawGradient(document.getElementById("gl"));
</script>
```

约束：
- 脚本必须内联；`fetch`/`XHR`/外链 script 全禁，数据写死。
- `devicePixelRatio` 实测为 2（Retina 宿主），必须按 dpr 缩放 canvas 位图，不要假设为 1。
- Canvas 动画用 `requestAnimationFrame`；页面不可见时宿主会暂停帧，不用自己处理。HTML 元素的 CSS `@keyframes` 在 0.9.0 可用，但 Canvas 内绘制仍需 rAF。
- 数据图在 GPU 降级时保留相应数值或说明。
- Canvas 2D 手绘粒子建议上限 2000 点（软件光栅下超过会掉帧）；WebGL1 走 GPU，实测 50 万点仍满帧，见 [WebGL 配方](webgl-recipes.md)。
- Canvas2D 文字用 `font: '500 13px sans-serif'`，与宿主正文一致；主题色从 `getComputedStyle(document.body)` 读 `--text` 等变量。

Canvas2D 鼠标交互（粒子牵引）：
- 在 canvas 上监听 `mousemove`，坐标用 `e.clientX - rect.left` 换算（canvas 内部坐标系）。
- 牵引力：`vx += (mx - x) * 0.0008`，配 0.98 阻尼防失控；鼠标离开（`mouseleave`）把目标置空，粒子回到自由漂浮。
- 鼠标与附近粒子加连线（距离 < 120px 时透明度随距离衰减），牵引感更强。
- 触摸设备用 `touchmove` 兜底；`pointer-events` 保持默认，别在 canvas 上设 `none`。
- 交互状态写进粒子对象（`p.tx/p.ty`），rAF 帧内统一积分，避免 mousemove 里直接改位置导致抖动。

## 八、选型决策

| 诉求 | 通道 |
|------|------|
| 静态结构/流程/示意图 | 节点与边用 Mermaid，空间布局或剖面用 SVG |
| 数据图表（轴/图例/交互 tooltip） | echarts |
| HTML 动效（旋转/呼吸/进度/关键帧编排） | CSS `@keyframes`（0.9.0 可用） |
| SVG 内部动效（改属性/路径） | JS rAF；CSS 动画作用在包裹的 HTML 容器上 |
| 环形进度/仪表盘/饼图（无交互） | conic-gradient HTML |
| 3D 立体结构/卡片倾斜/空间层级 | HTML + perspective |
| 粒子/着色器/点云/真 3D | widget + WebGL |
| 手绘曲线/动态纹理/自定义动画图表 | widget + Canvas2D |
| 发光/景深/混合光效 | CSS filter + mix-blend-mode |
