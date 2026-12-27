# 用同一标尺解释性能与代价

当用户问“优化到底快了多少、代价是什么”时，主动展示同一工作负载下的对照。标题直接交代方向，主图用零起点的公共标尺，保留退步的指标。切换指标时同时更换单位、优劣方向、标尺和结论。只有一个指标时可去掉按钮和脚本，直接给静态图。下面是说明结构的假设数据，必须换成任务里的实测数据或保留示例标识。

```widget
<article id="proof">
<style>
#proof{background:#f8f6ee;color:#192f34;--text:#192f34;--text-secondary:#4a5e5e;padding:clamp(16px,4vw,30px);border:1px solid #d5d9d2;font:15px/1.5 system-ui;border-radius:4px}
#proof .top,#proof .row{display:flex;justify-content:space-between;align-items:baseline;gap:8px;flex-wrap:wrap}
#proof .top{font:12px/1.6 ui-monospace,monospace;letter-spacing:1px;border-bottom:2px solid #192f34;padding-bottom:8px}
#proof .tabs{display:flex;flex-wrap:wrap;gap:6px;margin:18px 0}
#proof button{font:inherit;color:#294043;background:transparent;border:1px solid #9faeaa;border-radius:24px;padding:4px 14px}
#proof button[aria-pressed=true]{background:#183c40;color:#fff;border-color:#183c40}
#proof #delta{font:600 clamp(38px,9vw,66px)/1.15 Georgia,serif;letter-spacing:-.04em}
#proof #claim{font-size:clamp(17px,3vw,23px);font-weight:600}
#proof .plot{margin:19px 0 8px}
#proof .row{font-variant-numeric:tabular-nums;font-weight:600}
#proof .track{height:22px;background:#e6e8df;margin:5px 0 15px}
#proof .bar{height:100%;background:#738786}
#proof .scale{display:flex;justify-content:space-between;font:12px ui-monospace,monospace;color:#4d6260;border-top:1px solid #afbab5;padding-top:6px}
#proof .note{border-top:1px solid #afbab5;padding-top:10px;margin-top:18px;font-size:14px}
</style>
<div class="top"><span>FIELD NOTES　/　01</span><span>示例数据 · 同一批请求</span></div>
<div class="tabs"><button type="button" aria-pressed="true">尾延迟</button><button type="button" aria-pressed="false">吞吐量</button><button type="button" aria-pressed="false">峰值内存</button></div>
<div class="row" aria-live="polite"><span id="delta">−40%</span><span id="claim">P95 延迟降低</span></div>
<div class="plot"></div>
<div class="note">假设两次各执行 10,000 次请求，并发数相同。延迟与吞吐改善的同时，峰值内存增加了 80 MiB。</div>
<script>
(()=>{
 const root=document.querySelector('#proof'),buttons=[...root.querySelectorAll('button')];
 const rows=[['P95 延迟','ms',120,72,150,-1],['吞吐量','次/秒',450,630,750,1],['峰值内存','MiB',320,400,500,-1]];
 function select(i){
  const [name,unit,a,b,max,good]=rows[i],diff=b-a,color=diff===0?'#506565':diff*good>0?'#006a60':'#af4124';
  buttons.forEach((b,j)=>b.setAttribute('aria-pressed',String(i===j)));
  const delta=root.querySelector('#delta');
  delta.textContent=a===0?'基准为零':(diff>0?'+':diff<0?'−':'')+Math.abs(diff/a*100).toLocaleString('zh-CN',{maximumFractionDigits:1})+'%';
  delta.style.color=color;
  root.querySelector('#claim').textContent=name+(diff>0?'上升':diff<0?'降低':'持平');
  const plot=root.querySelector('.plot');plot.replaceChildren();
  function add(parent,cls,text=''){const e=document.createElement('div');e.className=cls;e.textContent=text;parent.appendChild(e);return e}
  [a,b].forEach((value,j)=>{
    const row=add(plot,'row');add(row,'',j?'新版本':'基准版');add(row,'',value+' '+unit);
    const bar=add(add(plot,'track'),'bar');bar.style.width=value/max*100+'%';if(j)bar.style.background=color;
  });
  const scale=add(plot,'scale');[0,max/2,max].forEach(v=>add(scale,'',v+''));
 }
 buttons.forEach((b,i)=>b.onclick=()=>select(i));select(0);
})();
</script>
</article>
```

数据缺失时显示“未测”，缺失项不绘柱、不参与百分比计算。负数适合以零为中心的发散图。不同口径或硬件产生的数值分面展示，避免用相对倍数概括。
