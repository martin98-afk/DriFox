# Servo 0.8 视觉能力实测矩阵

下表记录 Servo 0.8 的绘制表现。消息卡片还提供 SVG 动画播放器、ECharts 交互及 widget 沙箱；选择写法时要区分浏览器原生支持和宿主补充的能力。

## 一、真渲染可用（放心用）

| 类别 | 特性 | 用法要点 |
|------|------|---------|
| 渐变 | `linear-gradient` / `radial-gradient` / `conic-gradient` / `repeating-conic-gradient` | 四象限采样验证；conic 做环形图/仪表盘/饼图 |
| 颜色 | `color-mix(in srgb, ...)` | 从 `var(--accent)` 派生深浅/透明变体，主题自适应 |
| 滤镜 | `filter: blur()` / `drop-shadow()` | 发光、景深、霓虹；drop-shadow 沿 alpha 轮廓，比 box-shadow 贴合异形 |
| 阴影 | `box-shadow`（多层、外圈） | 发光卡片、悬浮层 |
| 混合 | `mix-blend-mode` | 红×蓝=黑实测；做光效叠加、纹理混合 |
| 裁剪 | `clip-path: circle()` / `ellipse()` / `inset()` | 圆形头像、椭圆遮罩、内缩裁切 |
| 3D | `perspective` + `rotateX/rotateY/rotate3d` + `transform-style: preserve-3d` | **真透视投影**：40px 块 rotateY 70° 实测渲染宽 13px（cos70°≈0.34 吻合） |
| 动画 | `@keyframes` + `animation` | 帧间位移实测生效；SVG 内同样可用 |
| 布局 | flex `gap` / grid（`grid-template-columns/areas`、`auto-flow: dense`） / `aspect-ratio` / `position: sticky` / `clamp()` / `dvh` `svh` / `inset` / `object-fit` / `isolation` | grid 列宽实测 328px 328px 正确 |
| 规则 | `@layer` / `@supports` / `CSS.registerProperty` | @property 注册可用，可做 CSS 变量过渡 |
| 选择器 | `:is()` / `:where()` / `:not()` / `:focus-visible` / `:hover` | querySelector 与样式生效实测；`:focus-visible` 聚焦后 outline 正确应用 |
| 组件 | `<dialog>` + `showModal()` / `<details>` | widget 内模态、折叠 |
| 观察器 | `ResizeObserver` / `MutationObserver` / `requestAnimationFrame` | 自适应动画、尺寸联动 |
| 媒体查询 | `(hover: hover)` | 悬停仅作辅助，重要信息放在静止视图或可聚焦控件中 |
| Canvas | Canvas 2D 全量（渐变/阴影/路径/文字/getImageData） | widget 通道内手绘图表、粒子 |
| WebGL | **WebGL 1 + WebGL 2 真绘制**（着色器/buffer/drawArrays 实测通过） | widget 沙箱内可用，CSP 不拦 WebGL |

## 二、不可用（写了也不渲染，必须避开）

| 特性 | 症状 | 替代方案 |
|------|------|---------|
| `clip-path: polygon()` / `path()` | 计算值保留但**不裁剪**（实测三角形外仍是实色） | 用 SVG `<clipPath>` 或 circle/ellipse/inset |
| SVG 滤镜 `feGaussianBlur` / `feTurbulence` / `feDisplacementMap` | computed `filter` 为 `none`，完全不渲染 | CSS `filter: blur()` 作用于 HTML 元素；SVG 内用多层半透明图形模拟 |
| 原生 SMIL DOM API | `SVGAnimateElement` / `beginElement()` 不可依赖 | 消息 SVG 和放大页可用宿主播放声明式 `<animate>` 或 CSS 关键帧，见 `svg-guide.md`；widget 里可用 JS 更新属性 |
| `getBBox()` | 抛异常 | 用 CJK 字宽公式手算（svg-guide.md） |
| `:has()` | querySelector 抛 `invalid selector`，样式不生效 | 显式类名或 JS 加类；`:is()`/`:where()`/`:focus-visible` 是支持的，别误伤 |
| container queries / `subgrid` | 不支持 | 固定断点 + 显式 grid 列 |
| `mask-image` / `backdrop-filter` | 不支持 | 半透明渐变叠加模拟毛玻璃 |
| `offset-path` / `scroll-snap` / `scroll-behavior: smooth` | 不支持 | rAF + transform 手动动画 |
| `text-wrap: balance` / `writing-mode` / `shape-outside` | 不支持 | 手动换行 |
| `scrollbar-width` / `accent-color` / `paint-order` / `vector-effect` | 不支持 | 自绘 |
| `contain` / `content-visibility` | 不支持 | 无替代，性能靠控制节点数 |
| `font-variation-settings` | 不支持 | 用字重 400/500 两档 |
| `prefers-color-scheme` / `prefers-reduced-motion` | 恒为 light / no-preference：Servo 0.8 未暴露 color_scheme 设置入口，reduced-motion 在 Servo 侧 stylo 未实现 | 主题靠宿主 CSS 变量注入，不依赖媒体查询；动效降级需宿主侧控制 |
| `position-anchor` / `view-transition` / `popover` 属性 | 不支持 | 绝对定位 / dialog |
| Web Animations API `element.animate()` | `undefined` | CSS `@keyframes` |
| `IntersectionObserver` | `undefined` | 滚动位置用 rAF 轮询 |
| `transform-box: fill-box` | 不识别 | SVG 内写显式 `transform-origin` 坐标（svg-guide.md 已有） |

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
- `devicePixelRatio` 实测为 1，但按 dpr 缩放仍写，兼容未来宿主。
- 动画用 `requestAnimationFrame`；页面不可见时宿主会暂停帧，不用自己处理。
- 数据图在 GPU 降级时保留相应数值或说明。
- 粒子/点云建议上限 2000 点，Servo 软件光栅下超过会掉帧。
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
| 环形进度/仪表盘/饼图（无交互） | conic-gradient HTML |
| 3D 立体结构/卡片倾斜/空间层级 | HTML + perspective |
| 粒子/着色器/点云/真 3D | widget + WebGL |
| 手绘曲线/动态纹理/自定义动画图表 | widget + Canvas2D |
| 发光/景深/混合光效 | CSS filter + mix-blend-mode |
