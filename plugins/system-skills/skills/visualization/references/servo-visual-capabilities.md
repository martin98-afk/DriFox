# DriFox 消息可视化能力

以当前本地宿主（2026-12-28，macOS）的消息控件、放大查看器和沙箱 iframe 为依据。远程网页与本地消息分别设置能力。旧宿主保留静态初态、文字说明和特性检测。遇到差异先检查围栏类型、控制台、尺寸和实际像素变化，单看属性能否解析不足以判断最终画面。

## 一、可用能力与适用范围

| 类别 | 特性 | 用法要点 |
|------|------|---------|
| 渐变 | `linear-gradient` / `radial-gradient` / `conic-gradient` / `repeating-conic-gradient` | 四象限采样验证；conic 做环形图/仪表盘/饼图 |
| 颜色 | `color-mix(in srgb, ...)` | 从 `var(--accent)` 派生深浅/透明变体，主题自适应 |
| 滤镜 | CSS blur、drop-shadow 及 SVG feGaussianBlur、feTurbulence、feDisplacementMap | 给滤镜留出边界。复杂投影和噪声优先固定在背景层，避免每帧重算 |
| 阴影 | `box-shadow`（多层、外圈） | 发光卡片、悬浮层 |
| 混合 | `mix-blend-mode` | 红×蓝=黑实测；做光效叠加、纹理混合 |
| 裁剪 | HTML 盒子的 CSS `polygon()`、`path()`、`circle()`、`ellipse()`、`inset()` | 百分比多边形适合自适应。曲线用 path，镂空用 evenodd。独立 SVG 继续用图内 `<clipPath>` |
| SVG 滤镜 | `feGaussianBlur` | `stdDeviation=5` 实测出模糊，SVG 内画发光/景深可用 |
| 3D | `perspective` + `rotateX/rotateY/rotate3d` + `transform-style: preserve-3d` | **真透视投影**：40px 块 rotateY 70° 实测渲染宽 13px（cos70°≈0.34 吻合） |
| 动画 | CSS 过渡、关键帧、声明式 SVG、rAF | 位移、缩放可用，精确交互用 widget。暂停后读数与图形应保持同步 |
| 布局 | flex、grid、gap、sticky、clamp、dvh、aspect-ratio、容器查询 | 普通卡片按可用宽度切换布局。图形保留 viewBox 或明确尺寸，避免高度依赖尚未加载的内容 |
| 规则 | `@layer` / `@supports` / `CSS.registerProperty` / `@property` / `random()` | 注册属性在动画和过渡中连续插值（实测 `--p` 750ms 到 74.7px）；`width: random(50px,150px)` 实测 79.5px |
| 排版 | writing-mode、font-variation-settings、-webkit-text-fill-color、文字背景裁剪、描边 | 字体需要支持相应轴。文字裁剪保留可读前景，跨平台复查抗锯齿与字宽 |
| 选择器 | `:is()`、`:where()`、`:has()`、`:not()`、`:focus-visible`、`:hover` | `:has()` 适合由局部选中态联动父容器，避免在高频更新中对整页反复查找 |
| 组件 | dialog、details、popover | 交互保持在当前卡片内，表单有可见标签，焦点可返回 |
| 表单 | 原生 input、button、select | range 绑定 input，点击、拖动及键盘调整后同步数值与说明 |
| 嵌入帧 | widget 使用带 CSP 的沙箱 iframe | 通过宿主桥读取主题，不能依赖读取父页面 DOM |
| 观察器 | `ResizeObserver` / `MutationObserver` / `IntersectionObserver` / `requestAnimationFrame` | 自适应动画、尺寸联动；`IntersectionObserver` 回调实测触发（isIntersecting/intersectionRatio 正常），可做进入视口触发动画，不必 rAF 轮询 |
| 媒体查询 | `(hover: hover)` | 悬停仅作辅助，重要信息放在静止视图或可聚焦控件中 |
| Canvas | Canvas 2D 渐变、路径、文字、像素读回、阴影、裁剪 | 按 CSS 尺寸与像素比设置缓冲区。改变宽高会清空绘制状态，每次缩放后恢复变换 |
| WebGL | widget 能按需创建 WebGL1、WebGL2 | 先检测所需上下文、扩展和编译结果。没有可用上下文时保留简化画面或数值结论。见 [WebGL2 地形示例](terrain.md) |

## 二、兼容性限制与回退办法

| 特性 | 症状 | 替代方案 |
|------|------|---------|
| 脚本控制 | 消息 widget 的 `element.animate()` 仍缺可靠的可见插值，`beginElement()` 未覆盖 | CSS 关键帧、声明式 SMIL 或 rAF，只有脚本通道可执行自定义 JS |
| `getBBox()` | 几何元素支持局部填充边界，不包含自身变换、描边、文字排版和分组边界 | 先检查方法，文字单独测量并留出间距，SVG 路径 DOM 矩形可能为零 |
| 复杂样式 | subgrid、backdrop-filter、mask-image、offset-path、复杂同步时序等尚未在全部通道核实 | 关键内容保留普通布局和静态图，增强部分通过实际画面验证 |
| 主题与动效 | 嵌入式媒体查询可能与系统偏好不同 | 用宿主主题和播放器，持续运行的 widget 自带暂停 |
| SVG 内嵌 HTML | foreignObject 在各查看器的表现可能不同 | 标签用 text、tspan，交互控件放在 SVG 外 |

## 消息 SVG 和 widget 的写法

| 场景 | 建议 | 本机结果 |
|---|---|---|
| 消息正文、`svg` 围栏 | 用 `<animate>` 或 SVG 内部的 `<style>`。附上静止时可读的初始值 | 消息和放大查看器中，位移、声明式属性和匹配路径的关键帧均有像素变化。围栏中同时测试了圆点和矩形 |
| `widget` 中的内联 SVG | 位移关键帧优先写在组件外层样式表中。图内关键帧也支持单轴位移和缩放 | `translateX`、`translateY`、`scaleX`、`scaleY` 在栅格化前转为等价 SVG 变换。不要据此推断任意 3D 变换可用 |
| 主题与绘制属性 | 优先使用带回退值的 `var()`。独立图让样式随图保存 | 围栏能显示局部变量及未定义变量的回退色。widget 能应用外层样式、继承变量、图内变量和脚本修改的 `fill` |
| 图元描边 | 需要先描边、再绘制填充时用 `paint-order="stroke fill"` | widget 同形矩形内侧像素能区分默认顺序和指定顺序 |
| 沿路径移动 | 在 widget 中读取 `getTotalLength()` 与 `getPointAtLength(s)` | 长度 120 的水平线读到 120，距起点 50 的点横坐标为 50。不能据此推断文字包围盒可用 |
| 中文 | 推荐 `PingFang SC, Microsoft YaHei, sans-serif` | macOS 上只写 Microsoft YaHei 的中文标签也能显示。字宽因平台而异，窄卡片需确认末尾没有截字 |

例如在 `widget` 中横移一个标记。组件样式表和图形都在同一个沙箱文档中，关键帧写在 SVG 外。这里仅移动一次，停下后仍能看清终点。

```widget
<div class="df-transfer">
  <style>
    .df-transfer .df-dot { fill:var(--accent,#28796d); animation:df-slide 1.2s linear forwards }
    @keyframes df-slide { from { transform:translateX(0px) } to { transform:translateX(164px) } }
  </style>
  <svg width="100%" viewBox="0 0 220 40" role="img">
    <title>从左向右传递</title>
    <desc>标记沿线从左端移动到箭头前停下。</desc>
    <path d="M18 20H202M194 12L202 20L194 28" stroke="var(--text-muted,#64748b)" fill="none"/>
    <circle class="df-dot" cx="18" cy="20" r="6"/>
  </svg>
</div>
```

旧版中的中文沿路径排字、复杂同步时序等场景没有完整复核。重要标签使用常规 `<text>`，需要逐步控制时由 widget 脚本设置进度。检查窄屏、静止帧和主要图元的实际位置。

- `mask` + `pattern` + `clipPath` + `marker` + `stroke-dasharray` + `filter: feGaussianBlur` 都可用，全部用属性引用。
- 比较不同渲染通道时优先指定旋转中心，如 `transform="rotate(25 100 55)"`。
- SVG 写 viewBox，序列化时正确转义标签与属性内容。避免把未经处理的用户文本插入 innerHTML。

## 三、CSS 透视与空间层次

适合卡片翻转、等距分层和空间结构。复杂网格与真实摄像机视角使用 WebGL。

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
- 透视距离可从 600–1000px 起试。把需要精确读数的文字放在平面上。
- 比较数值时用共同基线，展示空间关系时可用分层 CSS、SVG 等距剖面或真实 WebGL 场景。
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
- 脚本和数据就地提供，不依赖外部脚本、网络请求或其他卡片的全局变量。
- `devicePixelRatio` 实测为 2（Retina 宿主），必须按 dpr 缩放 canvas 位图，不要假设为 1。
- 连续动画用 requestAnimationFrame，离开可见区域暂停。静态图在数据或布局变化时刷新即可。
- 数据图在 GPU 降级时保留相应数值或说明。
- 粒子数按设备、清晰度和绘制成本调整，避免把一次跑分当成通用预算。见 [WebGL 配方](webgl-recipes.md)。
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
| HTML 动效（旋转、进度、关键帧编排） | CSS 过渡或关键帧 |
| SVG 内部动效（改属性/路径） | 独立图用 `<animate>` 或图内关键帧。widget 用 `<animate>`、组件样式表中的关键帧或按输入计算的 rAF |
| 环形进度/仪表盘/饼图（无交互） | conic-gradient HTML |
| 3D 立体结构/卡片倾斜/空间层级 | HTML + perspective |
| 粒子、着色器、点云、三维场景 | widget + WebGL1 或 WebGL2，给出缺少上下文时的结果 |
| 手绘曲线/动态纹理/自定义动画图表 | widget + Canvas2D |
| 发光/景深/混合光效 | CSS filter + mix-blend-mode |
