# 默认模板库（直接套用，变量已适配 DriFox）

组件模板按需取用。通用规则先行，各模板代码可直接复制后替换文案与数值。

## 高级可运行模板

- [数据比较与性能取舍](benchmark-story.md) 使用共同标尺和可切换的解释。
- [并发时间图](flow-atlas.md) 让等待和汇合位置一目了然。
- [机械剖面](mechanism.md) 用几何约束同步转动、连杆和位移。
- [临界角实验](optics-lab.md) 让参数改变光路和解释。
- [双峰等高线](terrain.md) 用着色器显示水位阈值。

上述模板各自完整，不需要基础样式。根据任务修改数据来源、标注和计算，保留适当的控件及可读的初始状态。

## 通用规则

- 卡片 `background:var(--panel)`、`border:0.5px solid var(--border)`、圆角 12px
- 界面间距用 rem（1/1.5/2），组件内部用 px（8/12/16）
- 静态查值优先 Markdown 表。需要筛选、排序或与图联动时，表格可以放进 widget
- 默认界面色跟随主题，独立场景可定义专用配色。图表系列颜色与交互状态分开。
- 用下面的组件模板时，先在同一片段开头贴一份内联基座；只复制组件不贴基座，`data-df-*` 没有样式

## 内联基座（贴一次，组件只写 data 属性）

沙箱禁外部资源，基座随片段内联。同一片段里多组件共用一份，不要重复贴。基础样式用属性选择器、`currentColor` 和 Grid。可以按场景用容器查询切换布局，用 `:has()` 联动选择状态。窄屏测试内容是否会截断。

```html
<style>
[data-df-card]{background:var(--panel);border:.5px solid var(--border);border-radius:12px;padding:1rem 1.25rem}
[data-df-card="feature"]{border:2px solid var(--accent)}
[data-df-grid]{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:12px}
[data-df-metric]{background:var(--panel-soft);border-radius:8px;padding:1rem}
[data-df-label]{font:400 13px sans-serif;color:var(--text-muted)}
[data-df-value]{font:500 24px sans-serif;color:var(--text);margin-top:4px}
[data-df-title]{font:500 15px sans-serif;color:var(--text);margin:8px 0 4px}
[data-df-muted]{font:400 13px sans-serif;color:var(--text-secondary)}
[data-df-badge]{display:inline-block;background:var(--accent-soft);color:var(--accent-text);font:400 12px sans-serif;padding:2px 8px;border-radius:4px}
[data-df-chip]{display:inline-flex;align-items:center;gap:4px;font:400 12px sans-serif;padding:3px 10px;border-radius:999px;border:1px solid currentColor}
[data-df-row]{display:flex;flex-wrap:wrap;gap:8px}
[data-df-media]{display:block;max-width:100%;height:auto;border-radius:8px;border:3px solid var(--panel-soft);box-shadow:0 1px 3px rgba(0,0,0,.12)}
</style>
```

基座只管重复出现的版式件。发光、3D 倾斜、环形进度、时间线、步骤条等一次性效果留在各自模板内联，不往基座里堆。

## 页形原则（一屏一页）

- 超过一屏的内容切页，不做无限长条：≤4 组用页签，更多用「上一页 / 下一页 + 页码」，当前页记在 `bridge.storage`，键带数据集标识。
- 同组各页等高，翻页时卡片高度不跳；内容不足的页留白，不拉伸凑满。
- 圆角、边框、背景只加在内容块本身，不要再套一层带背景的外壳；外层容器透明，只负责布局。
- 宿主自动测高并限制 48–1600px。接近上限就分页，不靠长滚动。

## 媒体规则（图片与图组）

- 正文图片用 Markdown 语法；widget 内用 data URL，并写出宽高，避免首帧塌陷。
- 图片自带相框：`border:3px solid var(--panel-soft)` 加轻阴影（见 `[data-df-media]`）。间隙由 border 提供，不在外层再加 padding。
- 空白区域不拿模糊副本、拉伸或纯色块填充；宁可留白。
- 图组里每张图各自持有圆角，组容器不设 `overflow:hidden` 去裁角。

```html
<img data-df-media src="..." alt="一句话说明" width="320" height="200">
```

## 指标卡（指标展示/状态总览首选项）

```html
<div data-df-grid>
  <div data-df-metric>
    <div data-df-label>CPU 占用</div>
    <div data-df-value>37%</div>
  </div>
</div>
```

要固定列宽时在容器上覆写 `style="grid-template-columns:repeat(auto-fit,minmax(180px,1fr))"`。带环比时在数值右侧加 `<span style="font:400 12px sans-serif;color:var(--success)">▲ 2.1%</span>`（恶化用 `var(--danger)` + ▼）。

### 发光变体（关键指标/告警聚焦）

```html
<div style="background:color-mix(in srgb, var(--accent) 10%, var(--panel));
  border:1px solid color-mix(in srgb, var(--accent) 35%, transparent);
  border-radius:12px;padding:1rem;
  box-shadow:0 0 24px color-mix(in srgb, var(--accent) 18%, transparent)">
  <div data-df-label>P95 延迟</div>
  <div data-df-value style="color:var(--accent-text)">128ms</div>
</div>
```

发光只给 1–2 张关键卡，全组都发光等于都不发光。

## 环形进度组（conic-gradient，完成度/仪表盘）

```html
<div style="display:flex;gap:24px;align-items:center">
  <div style="width:96px;height:96px;border-radius:50%;
    background:conic-gradient(var(--accent) 0 259deg, var(--border) 259deg 360deg);
    display:flex;align-items:center;justify-content:center">
    <div style="width:72px;height:72px;border-radius:50%;background:var(--panel);
      display:flex;align-items:center;justify-content:center;
      font:500 17px sans-serif;color:var(--text)">72%</div>
  </div>
  <div style="font:400 13px sans-serif;color:var(--text-secondary);line-height:1.7">
    <div style="font:500 14px sans-serif;color:var(--text)">构建通过率</div>
    <div>本周 132/183 次成功</div>
  </div>
</div>
```

角度 = 百分比 × 3.6deg。多段饼图用多个色标停点（数据系列用 9-ramp），段间留 1–2deg 间隙。半圆仪表盘用 `from 270deg` + 下方内圆遮罩。

## 方案对比卡（选型/方案对比首选项）

特色方案用 `[data-df-card="feature"]` 加 2px 边框与徽章，普通方案用 `[data-df-card]`：

```html
<div data-df-grid style="grid-template-columns:repeat(auto-fit,minmax(160px,1fr))">
  <div data-df-card="feature">
    <span data-df-badge>推荐</span>
    <p data-df-title>方案 A</p>
    <p data-df-muted style="margin:0">要点一句话</p>
  </div>
  <div data-df-card>
    <p data-df-title style="margin:0">方案 B</p>
    <p data-df-muted style="margin:0">要点一句话</p>
  </div>
</div>
```

两张卡要点数量不同时，行数多的一张决定高度，另一张不拉伸；超过一屏按页形原则切页。

### 3D 倾斜变体（推荐方案立体突出）

```html
<div style="perspective:800px;display:flex;gap:20px;justify-content:center;padding:20px 0">
  <div style="transform:rotateY(-14deg) rotateX(6deg);transform-style:preserve-3d;
    background:var(--panel);border:2px solid var(--accent);border-radius:12px;
    padding:1rem 1.25rem;box-shadow:0 16px 40px rgba(0,0,0,.16)">
    <span style="background:var(--accent-soft);color:var(--accent-text);font-size:12px;
      padding:2px 8px;border-radius:4px">推荐</span>
    <p style="font:500 15px sans-serif;color:var(--text);margin:8px 0 4px">方案 A</p>
  </div>
  <div style="background:var(--panel);border:0.5px solid var(--border);border-radius:12px;
    padding:1rem 1.25rem;align-self:center">
    <p style="font:500 15px sans-serif;color:var(--text);margin:0">方案 B</p>
  </div>
</div>
```

倾斜角以文字仍可读为准，多层深度使用 preserve-3d。

## 数据记录卡（实体/配置/联系人展示）

44px 头像圆（`var(--accent-soft)` 底 + `var(--accent-text)` 字）+ 姓名 + 副题，外壳用 `[data-df-card]`：

```html
<div data-df-card style="display:flex;align-items:center;gap:12px">
  <span style="width:44px;height:44px;border-radius:50%;background:var(--accent-soft);
    color:var(--accent-text);font:500 15px sans-serif;display:flex;align-items:center;justify-content:center">林</span>
  <div>
    <div data-df-title style="margin:0">林奕</div>
    <div data-df-muted>平台组 · 接口负责人</div>
  </div>
</div>
```

## 交互解释器（参数调节/行为演示）

示例使用假设值：缓存命中耗时 20 ms，未命中耗时 100 ms。拖动命中率即可看见加权平均延迟，条长以 100 ms 为满刻度。把整个片段放在 `widget` 围栏内。

```widget
<section id="cache-latency" aria-label="缓存命中率与平均延迟" style="padding:0 10px">
  <label for="cache-hit-rate">命中率 <span class="rate">80%</span></label>
  <input id="cache-hit-rate" type="range" min="0" max="100" value="80"
         style="display:block;width:100%;margin:8px 0">
  <div>平均延迟 <output for="cache-hit-rate" aria-live="polite">36 ms</output></div>
  <div aria-hidden="true" style="background:var(--panel-soft);margin:6px 0;height:10px">
    <div class="bar" style="width:36%;height:100%;background:var(--accent)"></div>
  </div>
  <small>示例假设：命中 20 ms，未命中 100 ms。条形满刻度为 100 ms。</small>
</section>
<script>
  const root = document.getElementById("cache-latency");
  const rate = root.querySelector("input");
  const label = root.querySelector(".rate");
  const result = root.querySelector("output");
  const bar = root.querySelector(".bar");
  function render() {
    const hit = Number(rate.value) / 100;
    const mean = 20 * hit + 100 * (1 - hit);
    label.textContent = rate.value + "%";
    result.textContent = Number(mean.toFixed(1)) + " ms";
    bar.style.width = mean + "%";
  }
  rate.addEventListener("input", render);
  render();
</script>
```

把命中率调到 0% 和 100%，延迟应分别是 100 ms 和 20 ms。用自己的数据替换示例时一起更新图的刻度、默认读数和单位。

## 2×2 决策矩阵（SVG，选型定位/需求排期）

横轴成本/复杂度，纵轴价值/收益。数据点 `cx/cy` 按坐标填，标签放点右侧 12px。viewBox 680，绘图区 [80,600]×[40,360]，中线 340/200。

```html
<style>
.t{font:400 12px sans-serif;fill:var(--text-muted)}
.th{font:500 14px sans-serif;fill:var(--text)}
</style>
<svg viewBox="0 0 680 420" width="100%" role="img">
  <title>决策矩阵</title>
  <rect x="80" y="40" width="260" height="160" fill="#EAF3DE" opacity="0.5" rx="8"/>
  <rect x="340" y="40" width="260" height="160" fill="#E6F1FB" opacity="0.5" rx="8"/>
  <rect x="80" y="200" width="260" height="160" fill="#F1EFE8" opacity="0.5" rx="8"/>
  <rect x="340" y="200" width="260" height="160" fill="#FCEBEB" opacity="0.5" rx="8"/>
  <line x1="80" y1="200" x2="600" y2="200" style="stroke:var(--border-strong)" stroke-width="1"/>
  <line x1="340" y1="40" x2="340" y2="360" style="stroke:var(--border-strong)" stroke-width="1"/>
  <text x="96" y="62" class="th">速赢（低成本·高价值）</text>
  <text x="356" y="62" class="th">战略投入</text>
  <text x="96" y="342" class="th">顺手做</text>
  <text x="356" y="342" class="th">暂缓</text>
  <text x="340" y="396" class="t" text-anchor="middle">成本 / 复杂度 →</text>
  <text x="40" y="200" class="t" text-anchor="middle" transform="rotate(-90 40 200)">价值 / 收益 →</text>
  <circle cx="180" cy="120" r="8" fill="#3B6D11"/>
  <text x="194" y="124" class="th">方案 A</text>
</svg>
```

禁旋转文字的例外：仅 y 轴名一处的 `rotate(-90)` 允许（svg-guide 基本规范禁的是内容文字旋转）。

## 垂直时间线（HTML，版本演进/事件序列/里程碑）

```html
<div style="border-left:2px solid var(--border);margin-left:8px;padding-left:20px">
  <div style="position:relative;margin-bottom:1.25rem">
    <span style="position:absolute;left:-25px;top:5px;width:8px;height:8px;border-radius:50%;background:var(--accent)"></span>
    <div style="font:500 14px sans-serif;color:var(--text)">v2.0 发布</div>
    <div style="font:400 13px sans-serif;color:var(--text-secondary);margin-top:2px">2026-09-01 · 一句话要点</div>
  </div>
  <div style="position:relative;margin-bottom:1.25rem">
    <span style="position:absolute;left:-25px;top:5px;width:8px;height:8px;border-radius:50%;background:var(--border-strong)"></span>
    <div style="font:500 14px sans-serif;color:var(--text)">v1.5 发布</div>
    <div style="font:400 13px sans-serif;color:var(--text-secondary);margin-top:2px">2026-08-10 · 一句话要点</div>
  </div>
</div>
```

当前/最新节点用 `var(--accent)`，历史节点用 `var(--border-strong)`。节点 ≤6，超出砍旧留新。

## 进度步骤条（HTML，实施路线/任务状态）

横向，≤5 步。圆点 24px，连线与圆心同高（`margin-bottom` 抵消下方文字高度）。

```html
<div style="display:flex;align-items:flex-start">
  <div style="display:flex;flex-direction:column;align-items:center;min-width:56px">
    <span style="width:24px;height:24px;border-radius:50%;background:var(--accent);color:var(--accent-text);font:500 12px sans-serif;display:flex;align-items:center;justify-content:center">✓</span>
    <span style="font:400 12px sans-serif;color:var(--text);margin-top:6px">已完成</span>
  </div>
  <div style="flex:1;height:2px;background:var(--accent);margin:11px 8px 0"></div>
  <div style="display:flex;flex-direction:column;align-items:center;min-width:56px">
    <span style="width:24px;height:24px;border-radius:50%;background:var(--panel);border:2px solid var(--accent);color:var(--accent-text);font:500 12px sans-serif;display:flex;align-items:center;justify-content:center">2</span>
    <span style="font:400 12px sans-serif;color:var(--text);margin-top:6px">进行中</span>
  </div>
  <div style="flex:1;height:2px;background:var(--border);margin:11px 8px 0"></div>
  <div style="display:flex;flex-direction:column;align-items:center;min-width:56px">
    <span style="width:24px;height:24px;border-radius:50%;background:var(--panel);border:1px solid var(--border);color:var(--text-muted);font:500 12px sans-serif;display:flex;align-items:center;justify-content:center">3</span>
    <span style="font:400 12px sans-serif;color:var(--text-muted);margin-top:6px">未开始</span>
  </div>
</div>
```

纵向 checklist 变体（修复建议/待办清单）：

```html
<div style="font:400 14px sans-serif;color:var(--text);line-height:1.9">
  <div><span style="color:var(--success)">✓</span> 已完成项</div>
  <div><span style="color:var(--accent)">●</span> 进行中项</div>
  <div><span style="color:var(--text-muted)">○</span> 未开始项</div>
</div>
```

## sparkline（指标卡迷你趋势）

无轴无刻度，尾点高亮，嵌在指标卡数值下方：

```html
<svg viewBox="0 0 120 36" width="120" height="36" style="display:block;margin-top:6px" aria-hidden="true">
  <polyline points="0,28 15,25 30,27 45,20 60,22 75,14 90,16 105,9 118,6"
    fill="none" style="stroke:var(--accent)" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/>
  <circle cx="118" cy="6" r="2.5" style="fill:var(--accent)"/>
</svg>
```

y 值范围 4~32（viewBox 高 36 上下留 4px）。8~12 个点足够表达走势，不必还原全部采样。

## 状态徽章组（服务/任务状态总览）

透明底 + 1px 语义色边 + 语义色字，不硬编码底色。`[data-df-chip]` 用 `currentColor` 取边色，只在 `color` 上写语义变量：

```html
<div data-df-row>
  <span data-df-chip style="color:var(--success)">● API 网关</span>
  <span data-df-chip style="color:var(--accent-text)">● 任务队列</span>
  <span data-df-chip style="color:var(--danger)">● 定时任务</span>
  <span data-df-chip style="color:var(--text-muted)">● 旧版服务</span>
</div>
```

语义约定：`--success` 正常 / `--accent-text` 进行或关注 / `--danger` 异常 / `--text-muted` 停用或不相关。
