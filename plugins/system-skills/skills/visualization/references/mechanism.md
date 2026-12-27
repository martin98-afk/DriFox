# 机械剖面与联动

适合解释旋转如何变成往复运动。先找出约束，例如两个关节距离恒定，再由同一输入算出所有运动部件。下面是偏置为零的曲柄滑块。长度取示意单位，θ 从水平向右开始顺时针量，曲柄半径 r=46，连杆长度 L=145，滑块位置 x=r cosθ+√(L²−r²sin²θ)。拖到 0° 和 180° 时行程差为 92。改成实际数据时同步修改坐标、单位和说明。

```widget
<section id="crank">
<style>
#crank{background:#10232b;color:#eff8f5;padding:20px;border-radius:16px;font:15px/1.5 system-ui;--text:#eff8f5;--text-secondary:#bdd0d3}
#crank .line{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}
#crank .code{font:12px ui-monospace,monospace;letter-spacing:1px;color:#95cacb}
#crank .big{font-size:clamp(20px,4vw,27px);font-weight:650}
#crank output{font:600 19px ui-monospace,monospace;color:#ffd299}
#crank svg{display:block;width:100%;margin:12px 0}
#crank button{border:1px solid #71898c;border-radius:8px;color:#f0f9f8;background:#183740;padding:7px 15px;font:inherit}
#crank input{flex:1;min-width:100px}
#crank .note{color:#c1d9da;margin-top:12px}
</style>
<div class="line"><div class="code">KINEMATICS / 01</div><div class="code">示意 · 无偏置</div></div>
<div class="line"><div class="big">旋转如何变成往复运动</div><output id="travel">行程 0 / 92</output></div>
<svg viewBox="0 0 430 206" role="img">
<title>曲柄滑块机构</title><desc>橙色曲柄绕轴转动，银色连杆把滑块限制在水平导轨内。</desc>
<defs>
<pattern id="cr-grid" width="18" height="18" patternUnits="userSpaceOnUse"><path d="M18 0H0V18" fill="none" stroke="#28434c"/></pattern>
<linearGradient id="cr-metal" x2="0" y2="1"><stop stop-color="#f8fffb"/><stop offset="1" stop-color="#87a6ad"/></linearGradient>
</defs>
<rect width="430" height="206" fill="url(#cr-grid)"/>
<g fill="none" stroke="#5d8289"><circle cx="97" cy="104" r="77"/><circle cx="97" cy="104" r="71" stroke-dasharray="1 6.435" stroke-width="6"/><path d="M8 104H422M97 19V188" stroke-dasharray="5 5"/></g>
<circle cx="97" cy="104" r="56" fill="#163a43" stroke="#548893" stroke-width="3"/>
<circle cx="97" cy="104" r="46" fill="none" stroke="#aec9cd" stroke-dasharray="3 5"/>
<path d="M176 76H356V84H176ZM176 124H356V132H176Z" fill="#708e95"/>
<path d="M196 151V160M196 156H288M288 151V160" stroke="#79d8ca" fill="none"/>
<g id="cr-slide"><rect x="-21" y="-19" width="42" height="38" rx="4" fill="url(#cr-metal)"/><path d="M21 0H116" stroke="#c3d6d7" stroke-width="12"/><path d="M34 0H115" stroke="#667b7c" stroke-width="2"/></g>
<path id="cr-arm" stroke="#ffb562" fill="none" stroke-width="18" stroke-linecap="round"/>
<path id="cr-rod" stroke="#d6e8e7" fill="none" stroke-width="11" stroke-linecap="round"/>
<g fill="#10232b" stroke="#ffce89" stroke-width="3"><circle cx="97" cy="104" r="6"/><circle id="cr-pin" r="6"/><circle id="cr-end" r="6" cy="104" stroke="#7defdc"/></g>
</svg>
<div class="line"><button type="button" id="cr-play">播放</button><label for="cr-angle">曲柄角</label><input id="cr-angle" type="range" min="0" max="360" value="54"><output id="cr-deg">54°</output></div>
<div class="note">橙色曲柄匀速转动，滑块到达导轨两端时会减速换向。青色标尺是完整行程。</div>
<script>
(()=>{
 const root=document.querySelector('#crank'), find=s=>root.querySelector(s), slider=find('#cr-angle'), btn=find('#cr-play');
 let id=0,last=0,a=+slider.value;
 function draw(){
  const t=a*Math.PI/180,x=97+46*Math.cos(t),y=104+46*Math.sin(t),s=x+Math.sqrt(145*145-(y-104)**2);
  find('#cr-arm').setAttribute('d','M97 104L'+x+' '+y);
  find('#cr-rod').setAttribute('d','M'+x+' '+y+'L'+s+' 104');
  find('#cr-pin').setAttribute('cx',x);find('#cr-pin').setAttribute('cy',y);
  find('#cr-end').setAttribute('cx',s);
  find('#cr-slide').setAttribute('transform','translate('+s+' 104)');
  find('#travel').textContent='行程 '+(s-196).toFixed(1)+' / 92';
  find('#cr-deg').textContent=Math.round(a)+'°';
 }
 function pause(){cancelAnimationFrame(id);id=0;last=0;btn.textContent='播放'}
 function tick(t){a=(a+Math.min(64,t-(last||t))*.064)%360;last=t;slider.value=Math.round(a);draw();id=requestAnimationFrame(tick)}
 slider.oninput=()=>{pause();a=+slider.value;draw()};
 btn.onclick=()=>{if(id)return pause();btn.textContent='暂停';id=requestAnimationFrame(tick)};
 document.addEventListener('visibilitychange',()=>{if(document.hidden)pause()});
 draw();
})();
</script>
</section>
```

迁移到泵、发动机或四连杆时，先检查死点、行程、零位和运动方向。说明示意图省略了哪些部件。控制量、反馈量、工艺测点分开标注。没有现场数据时使用明确标记的示意参数。
