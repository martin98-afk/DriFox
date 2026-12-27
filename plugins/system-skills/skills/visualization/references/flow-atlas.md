# 路径叙事 · 并行任务与关键路径

适合“哪一步决定总时长”“两条线路在哪里汇合”。这份示意把横轴映射到时间，沿线标耗时，虚线表示等待。术语和时间均是示例，替换数据时一起调整节点位置。若需要点击查看每段记录，迁移到 widget，用 getTotalLength() 和 getPointAtLength() 定位标记。

```svg
<svg xmlns="http://www.w3.org/2000/svg" width="100%" viewBox="0 0 480 306" role="img">
<title>两条并行分支的耗时示意</title>
<desc>预处理一秒后，特征计算用四秒，校验只用两秒，等待两秒后合流。汇总耗时一秒，总计六秒。</desc>
<rect width="480" height="306" rx="14" fill="#fcf8f0"/>
<g font-family="PingFang SC, Microsoft YaHei, sans-serif" fill="#192d3c">
<text x="22" y="34" font-size="21" font-weight="600">校验先完成，为什么还要等？</text>
<text x="22" y="60" font-size="15" fill="#556477">并行执行示意　/　横轴为时间</text>
<g stroke="#d7d4ca" stroke-dasharray="3 4">
<path d="M36 82V233M104 82V233M172 82V233M240 82V233M308 82V233M376 82V233M444 82V233"/>
</g>
<g fill="none" stroke-width="8" stroke-linecap="round" stroke-linejoin="round">
<path d="M36 152H104L138 113H342L376 152H444" stroke="#075b60"/>
<path d="M104 152L138 191H240" stroke="#c05938"/>
<path d="M240 191H342L376 152" stroke="#a39888" stroke-width="4" stroke-dasharray="5 9"/>
</g>
<g stroke="#075b60" stroke-width="4" fill="#fcf8f0">
<circle cx="36" cy="152" r="7"/><circle cx="104" cy="152" r="8"/>
<circle cx="240" cy="191" r="7" stroke="#c05938"/><circle cx="376" cy="152" r="8"/><circle cx="444" cy="152" r="7"/>
</g>
<g font-size="16"><text x="26" y="133">预处理</text><text x="188" y="99" fill="#075b60">特征计算 4 s</text>
<text x="147" y="178" fill="#a74427">校验 2 s</text><text x="266" y="178" fill="#796650">等待 2 s</text><text x="381" y="133">汇总</text></g>
<g font-size="15" fill="#556477"><text x="31" y="228">0</text><text x="99" y="228">1</text><text x="167" y="228">2</text><text x="235" y="228">3</text><text x="303" y="228">4</text><text x="371" y="228">5</text><text x="430" y="228">6 s</text></g>
<path d="M22 248H458" stroke="#d8d1c5"/>
<text x="22" y="282" font-size="18" font-weight="600" fill="#075b60">总时长 = 1 + max(4, 2) + 1 = 6 秒</text>
</g>
<circle cx="36" cy="152" r="5" fill="#ffcd55" stroke="#243536" stroke-width="1">
 <animate attributeName="cx" values="36;104;138;342;376;444" keyTimes="0;0.16667;0.25;0.75;0.83333;1" dur="6s" repeatCount="indefinite"/>
 <animate attributeName="cy" values="152;152;113;113;152;152" keyTimes="0;0.16667;0.25;0.75;0.83333;1" dur="6s" repeatCount="indefinite"/>
</circle>
</svg>
```

若等待和执行存在重叠，按真实时间戳定位，不能把并行分支耗时直接相加。静止帧用颜色、实虚线和文字三种线索表达等待。
