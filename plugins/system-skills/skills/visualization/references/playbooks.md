# 复合场景如何选图

从用户要做的判断出发。趋势、构成、因果和查值各回答一个问题；同一组数只需选择最能支持这个判断的表达。组件先从 [模板](templates.md) 取内联基座，再按场景拼装。

| 场景 | 主图 | 什么时候补充 |
|---|---|---|
| 监控总览 | 有采样序列时，画主指标随时间的变化，在有依据的阈值处加 `markLine` | 查当前状态时直接列关键读数，标出采样时间。告警写明触发条件和越界值 |
| 选型报告 | 定性差异用表格或紧凑对比卡。用户需要看空间定位且给出了坐标依据时画象限 | 雷达图适用于已有量表、分数和同向刻度的比较。没有评分依据时保留原始事实 |
| 性能排查 | 有起止时间时用瀑布图。ECharts 堆叠横条的第一段透明，值是相对同一起点的偏移，第二段是持续时间 | 保留并发跨度的重叠关系。只有各环节总耗时时画条形比较；结合调用关系或追踪数据标注瓶颈 |
| 数据周报 | 按实际周期画趋势，标明分母、时间窗和单位 | 要回答增量来自哪里时加构成图；要逐项核对时给 Markdown 明细表 |

没有基线时展示当前值。缺少时间序列时只报告已有观测；一次采样无法推出趋势。图间的文字用于说明它们共同支持的判断。

## 组合骨架

顶部一行状态胶囊给结论，下面一排读数给依据，再按上表补主图。胶囊用 `color` 定语义，读数只放已测到的值：

```html
<!-- 先贴 templates.md 的内联基座，再从这里开始 -->
<div data-df-row style="margin-bottom:12px">
  <span data-df-chip style="color:var(--success)">● 正常</span>
  <span data-df-chip style="color:var(--text-muted)">● 采样 12:40</span>
</div>
<div data-df-grid>
  <div data-df-metric>
    <div data-df-label>P95</div>
    <div data-df-value>128 ms</div>
  </div>
  <div data-df-metric>
    <div data-df-label>错误率</div>
    <div data-df-value>0.4%</div>
  </div>
</div>
<!-- 场景特有部分接在读数之后 -->
```

场景特有部分接在读数之后：监控总览放主指标序列，选型报告放对比卡或表格，性能排查放单一跨度的条形，数据周报放周期趋势。

## 长内容切页

超过一屏时按页切分。所有页叠在同一个 grid 单元格里，容器高度恒等于最高页，翻页不跳：

```widget
<section id="report" aria-label="周报">
  <style>
  #report .pages{display:grid}
  #report .page{grid-area:1/1;visibility:hidden}
  #report .page[data-active]{visibility:visible}
  #report .pager{display:flex;align-items:center;gap:12px;margin-top:12px;font:400 13px sans-serif;color:var(--text-muted)}
  #report .pager button{font:400 13px sans-serif;padding:4px 12px;border-radius:6px;border:1px solid var(--border);background:var(--panel);color:var(--text)}
  #report .pager button[disabled]{opacity:.4;cursor:default}
  </style>
  <div class="pages">
    <div class="page" data-active>第 1 页：本周概览与三项读数</div>
    <div class="page">第 2 页：增量来源拆分，行数更多也不影响页高</div>
    <div class="page">第 3 页：异常明细</div>
  </div>
  <div class="pager">
    <button type="button" data-step="-1">上一页</button>
    <span data-count>1 / 3</span>
    <button type="button" data-step="1">下一页</button>
  </div>
</section>
<script>
  const root = document.getElementById("report");
  const pages = Array.from(root.querySelectorAll(".page"));
  const count = root.querySelector("[data-count]");
  const steps = Array.from(root.querySelectorAll("[data-step]"));
  const prev = steps[0];
  const next = steps[steps.length - 1];
  let index = 0;
  function show(target) {
    index = Math.max(0, Math.min(pages.length - 1, target));
    pages.forEach(function (page, i) {
      if (i === index) page.setAttribute("data-active", "");
      else page.removeAttribute("data-active");
    });
    count.textContent = (index + 1) + " / " + pages.length;
    prev.disabled = index === 0;
    next.disabled = index === pages.length - 1;
  }
  steps.forEach(function (btn) {
    btn.addEventListener("click", function () { show(index + Number(btn.dataset.step)); });
  });
  show(0);
</script>
```

首尾页的上/下一页按钮置灰，不要隐藏：按钮位置固定，连点不会因为布局收缩而点空。页数超过 5 时改用选择框跳转，不排一排按钮。
