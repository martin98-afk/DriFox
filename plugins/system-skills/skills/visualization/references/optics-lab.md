# 可调参数实验 · 折射与临界角

用一幅图回答“改变输入，什么时候发生质变”。为临界值留一个直接可点的对照。画布中的曲线、标题读数和解释共用同一组计算。下面取玻璃与空气的示意折射率，几何光学近似，省略偏振和光强变化。

```widget
<section id="optic">
<style>
#optic{background:#0d1930;--text:#eef5ff;--text-secondary:#c7d7e8;color:#eef5ff;border-radius:16px;overflow:hidden;font:15px/1.5 system-ui}
#optic .pad{padding:17px 20px}
#optic .row{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:8px}
#optic .tag{font:12px ui-monospace,monospace;color:#9ebae0;letter-spacing:1px}
#optic .title{font-weight:600;font-size:clamp(20px,4vw,27px);margin-top:5px}
#optic canvas{display:block;width:100%;height:clamp(220px,46vw,310px)}
#optic button{background:#203654;border:1px solid #5980a6;color:#e3f2ff;padding:6px 12px;border-radius:6px;font:inherit}
#optic input{flex:1;min-width:100px}
#optic output{color:#ffdc95;font:600 19px ui-monospace,monospace}
#optic .tagline{margin:12px 0;color:#d4dfef}
</style>
<div class="pad"><div class="tag">OPTICS　/　临界角 41.81°</div><div class="row"><div class="title">光什么时候回到玻璃里？</div><output id="outangle">折射角 48.6°</output></div></div>
<canvas aria-label="光从下方玻璃进入空气，虚线是法线">入射角超过临界角后发生全反射。</canvas>
<div class="pad">
<div class="row"><label for="incidence">入射角</label><input id="incidence" type="range" min="0" max="80" step="0.5" value="30"><output id="inc">30°</output></div>
<div class="tagline" aria-live="polite">玻璃进入空气，示意折射率分别为 1.50 和 1.00。</div>
<div class="row"><button type="button" value="30">30° · 折射</button><button type="button" value="50">50° · 全反射</button></div>
</div>
<script>
(()=>{
 const root=document.querySelector('#optic'),c=root.querySelector('canvas'),s=root.querySelector('input'),g=c.getContext('2d');
 function draw(){
  const a=+s.value,t=a*Math.PI/180,u=1.5*Math.sin(t),tir=u>1,r=Math.asin(Math.min(1,u));
  root.querySelector('#inc').textContent=a+'°';
  root.querySelector('#outangle').textContent=tir?'全反射':'折射角 '+(r*180/Math.PI).toFixed(1)+'°';
  root.querySelector('.tagline').textContent=tir?'玻璃内的反射角等于入射角。此时空气侧没有传播的折射光。':'光从玻璃进入空气，折射角由 sin θ₂ = 1.50 sin θ₁ 决定。蓝线表示反射光。';
  if(!g){c.style.display='none';return}
  const w=c.clientWidth,h=c.clientHeight,d=Math.min(devicePixelRatio||1,2),x=w/2,y=h*.48;
  if(!w||!h)return;
  c.width=Math.round(w*d);c.height=Math.round(h*d);g.setTransform(d,0,0,d,0,0);
  const grad=g.createLinearGradient(0,y,0,h);grad.addColorStop(0,'#1c5073');grad.addColorStop(1,'#122840');
  g.fillStyle=grad;g.fillRect(0,y,w,h-y);
  function line(a,b,c,e,color,width){g.lineWidth=width;g.strokeStyle=color;g.beginPath();g.moveTo(a,b);g.lineTo(c,e);g.stroke()}
  line(0,y,w,y,'#85c5ef',1);g.setLineDash([4,5]);line(x,10,x,h-10,'#86a4bd',1);g.setLineDash([]);
  function ray(dx,dy,reverse,color){
   const L=Math.min((w/2-12)/Math.max(Math.abs(dx),.001),((dy<0?y:h-y)-36)/Math.max(Math.abs(dy),.001));
   for(const [size,alpha] of [[11,.08],[5,.2],[2,1]]){g.globalAlpha=alpha;line(x,y,x+L*dx,y+L*dy,color,size)}
   const px=x+.67*L*dx,py=y+.67*L*dy,k=reverse?-1:1;
   for(let j of [-1,1])line(px,py,px-9*dx*k+4*dy*j,py-9*dy*k-4*dx*j,color,2)
  }
  ray(-Math.sin(t),Math.cos(t),true,'#ffcd70');
  ray(Math.sin(t),Math.cos(t),false,tir?'#ffcd70':'#81c9fa');
  if(!tir)ray(Math.sin(r),-Math.cos(r),false,'#91ffdc');
  g.beginPath();g.arc(x,y,30,Math.PI/2,Math.PI/2+t);g.strokeStyle='#ffdc95';g.lineWidth=1.5;g.stroke();
  g.font='13px system-ui';g.fillStyle='#ddedff';g.fillText('空气  1.00',14,22);g.fillText('玻璃  1.50',14,h-14);if(a>12)g.fillText('法线',x+8,19);
 }
 s.oninput=draw;root.querySelectorAll('button').forEach(b=>b.onclick=()=>{s.value=b.value;draw()});
 new ResizeObserver(draw).observe(c);draw();
})();
</script>
</section>
```

迁移时保留“同一计算式驱动画面和读数”的结构。曲线有奇点时分段，值域以外显示原因。若要比较多条实验曲线，补单位和图例，并把不同工况固定在同一坐标范围。
