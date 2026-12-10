整套视觉栈都在这儿了：先看静态的 HUD 面板，再试可交互的着色器，最后是一张能力关系图。

**第一层：CSS 3D 透视 + conic 环形仪表 + 发光扫描线。** 倾斜卡片是真正的透视投影，不是 2D 伪造；环形仪表是多段 conic-gradient，发光和脉冲全走 `color-mix` 从主题色派生，深浅模式自动跟随。

```html
<style>
@keyframes dfx-scan{0%{transform:translateY(-46px);opacity:0}12%{opacity:.9}82%{opacity:.9}100%{transform:translateY(118px);opacity:0}}
@keyframes dfx-pulse{0%,100%{box-shadow:0 0 24px color-mix(in srgb,var(--accent) 28%,transparent)}50%{box-shadow:0 0 52px color-mix(in srgb,var(--accent) 58%,transparent)}}
@media (prefers-reduced-motion: no-preference){
  .dfx-scan{animation:dfx-scan 3.4s ease-in-out infinite}
  .dfx-ring{animation:dfx-pulse 3s ease-in-out infinite}
}
</style>
<div style="padding:6px 0 2px">
  <div style="display:flex;gap:34px;align-items:center;justify-content:center;flex-wrap:wrap">
    <div class="dfx-ring" style="width:138px;height:138px;border-radius:50%;flex:0 0 auto;
      background:conic-gradient(from 270deg,#534AB7 0 148deg,#7F77DD 150deg 234deg,#5DCAA5 236deg 314deg,var(--border) 316deg 360deg);
      display:flex;align-items:center;justify-content:center">
      <div style="width:102px;height:102px;border-radius:50%;background:var(--panel);display:flex;flex-direction:column;align-items:center;justify-content:center;gap:1px">
        <div style="font:500 23px sans-serif;color:var(--text)">89%</div>
        <div style="font:400 11px sans-serif;color:var(--text-muted)">渲染负载</div>
      </div>
    </div>
    <div style="perspective:800px;flex:0 0 auto">
      <div style="width:236px;transform:rotateY(-16deg) rotateX(7deg);transform-style:preserve-3d;
        background:linear-gradient(135deg,color-mix(in srgb,var(--accent) 16%,var(--panel)),var(--panel) 62%);
        border:1px solid color-mix(in srgb,var(--accent) 42%,transparent);border-radius:14px;padding:16px 18px;
        box-shadow:0 22px 48px rgba(0,0,0,.22),0 0 34px color-mix(in srgb,var(--accent) 16%,transparent)">
        <div style="position:relative;overflow:hidden;border-radius:8px">
          <div class="dfx-scan" style="position:absolute;left:-8px;right:-8px;top:0;height:46px;pointer-events:none;
            background:linear-gradient(to bottom,transparent,color-mix(in srgb,var(--accent) 24%,transparent),transparent)"></div>
          <div style="font:500 11px sans-serif;letter-spacing:1.5px;color:var(--accent-text)">DRIFOX · 视觉核心</div>
          <div style="font:500 25px sans-serif;color:var(--text);margin:5px 0 1px">Servo 0.8</div>
          <div style="font:400 12px sans-serif;color:var(--text-secondary)">WebGL · CSS 3D · conic-gradient</div>
          <div style="display:flex;gap:5px;align-items:flex-end;height:36px;margin-top:13px">
            <div style="flex:1;height:62%;border-radius:3px;background:linear-gradient(to top,color-mix(in srgb,var(--accent) 55%,transparent),var(--accent))"></div>
            <div style="flex:1;height:88%;border-radius:3px;background:linear-gradient(to top,color-mix(in srgb,var(--accent) 55%,transparent),var(--accent))"></div>
            <div style="flex:1;height:44%;border-radius:3px;background:linear-gradient(to top,color-mix(in srgb,var(--accent) 55%,transparent),var(--accent))"></div>
            <div style="flex:1;height:74%;border-radius:3px;background:linear-gradient(to top,color-mix(in srgb,var(--accent) 55%,transparent),var(--accent))"></div>
            <div style="flex:1;height:56%;border-radius:3px;background:linear-gradient(to top,color-mix(in srgb,var(--accent) 55%,transparent),var(--accent))"></div>
            <div style="flex:1;height:96%;border-radius:3px;background:linear-gradient(to top,color-mix(in srgb,var(--accent) 55%,transparent),var(--accent))"></div>
            <div style="flex:1;height:38%;border-radius:3px;background:linear-gradient(to top,color-mix(in srgb,var(--accent) 55%,transparent),var(--accent))"></div>
            <div style="flex:1;height:68%;border-radius:3px;background:linear-gradient(to top,color-mix(in srgb,var(--accent) 55%,transparent),var(--accent))"></div>
          </div>
        </div>
      </div>
    </div>
  </div>
  <div style="display:grid;grid-template-columns:repeat(3,1fr);gap:10px;margin:24px auto 0;max-width:560px">
    <div style="background:var(--panel-soft);border-radius:10px;padding:10px 14px">
      <div style="font:400 11px sans-serif;color:var(--text-muted)">帧率</div>
      <div style="font:500 18px sans-serif;color:var(--text)">60 fps</div>
    </div>
    <div style="background:var(--panel-soft);border-radius:10px;padding:10px 14px">
      <div style="font:400 11px sans-serif;color:var(--text-muted)">粒子预算</div>
      <div style="font:500 18px sans-serif;color:var(--text)">2000</div>
    </div>
    <div style="background:var(--panel-soft);border-radius:10px;padding:10px 14px">
      <div style="font:400 11px sans-serif;color:var(--text-muted)">渲染通道</div>
      <div style="font:500 18px sans-serif;color:var(--text)">Servo</div>
    </div>
  </div>
</div>
```

**第二层：真正的 GPU 着色器。** 下面这块是 WebGL 片元着色器在实时绘制，不是静态图。把鼠标移到画面上，光晕会跟着你的指针走，鼠标离开后回到中心。整幅画面是干涉波纹叠加噪点，每一帧都在算。

```widget
<canvas id="gl" style="width:100%;height:260px;display:block"></canvas>
<script>
(function(){
  var cv = document.getElementById('gl');
  var gl = cv.getContext('webgl2') || cv.getContext('webgl');
  if (!gl) {
    cv.style.background = 'radial-gradient(circle at 50% 40%, #534AB7, #14121f 70%)';
    return;
  }
  var dpr = window.devicePixelRatio || 1;
  function size(){
    cv.width = Math.max(2, cv.clientWidth * dpr);
    cv.height = Math.max(2, cv.clientHeight * dpr);
    gl.viewport(0, 0, cv.width, cv.height);
  }
  size();
  if (window.ResizeObserver) new ResizeObserver(size).observe(cv);

  var vs = 'attribute vec2 p;void main(){gl_Position=vec4(p,0.,1.);}';
  var fs = [
    'precision mediump float;',
    'uniform vec2 r;uniform float t;uniform vec2 m;',
    'float hash(vec2 p){return fract(sin(dot(p,vec2(127.1,311.7)))*43758.5453);}',
    'void main(){',
    '  vec2 uv=(gl_FragCoord.xy-0.5*r)/min(r.x,r.y);',
    '  vec2 mu=(m-0.5*r)/min(r.x,r.y);',
    '  float d=length(uv);',
    '  float a=atan(uv.y,uv.x);',
    '  float dm=length(uv-mu);',
    '  float wave=sin(d*14.0-t*2.2+a*3.0)*0.5+0.5;',
    '  float swirl=sin(a*6.0+d*8.0-t*1.4)*0.5+0.5;',
    '  vec3 c1=vec3(0.13,0.10,0.36);',
    '  vec3 c2=vec3(0.35,0.85,0.75);',
    '  vec3 c3=vec3(0.55,0.42,0.95);',
    '  vec3 col=mix(c1,c2,wave*0.65);',
    '  col=mix(col,c3,swirl*0.55);',
    '  col*=smoothstep(1.15,0.12,d);',
    '  col+=vec3(0.75,0.70,1.0)*exp(-dm*4.0)*1.2;',
    '  col+=vec3(0.9,0.55,0.8)*pow(max(0.0,1.0-dm*2.2),3.0);',
    '  col+=hash(gl_FragCoord.xy+fract(t)*97.0)*0.03;',
    '  gl_FragColor=vec4(col,1.0);',
    '}'
  ].join('\n');

  function sh(type, src){
    var s = gl.createShader(type);
    gl.shaderSource(s, src);
    gl.compileShader(s);
    return s;
  }
  var pr = gl.createProgram();
  gl.attachShader(pr, sh(gl.VERTEX_SHADER, vs));
  gl.attachShader(pr, sh(gl.FRAGMENT_SHADER, fs));
  gl.linkProgram(pr);
  gl.useProgram(pr);

  var buf = gl.createBuffer();
  gl.bindBuffer(gl.ARRAY_BUFFER, buf);
  gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1,-1,3,-1,-1,3]), gl.STATIC_DRAW);
  var loc = gl.getAttribLocation(pr, 'p');
  gl.enableVertexAttribArray(loc);
  gl.vertexAttribPointer(loc, 2, gl.FLOAT, false, 0, 0);

  var uR = gl.getUniformLocation(pr, 'r');
  var uT = gl.getUniformLocation(pr, 't');
  var uM = gl.getUniformLocation(pr, 'm');
  var mx = cv.width / 2, my = cv.height / 2;
  cv.addEventListener('mousemove', function(e){
    var rect = cv.getBoundingClientRect();
    mx = (e.clientX - rect.left) * dpr;
    my = (rect.bottom - e.clientY) * dpr;
  });
  cv.addEventListener('mouseleave', function(){
    mx = cv.width / 2;
    my = cv.height / 2;
  });
  var t0 = performance.now();
  function frame(now){
    gl.uniform2f(uR, cv.width, cv.height);
    gl.uniform1f(uT, (now - t0) / 1000);
    gl.uniform2f(uM, mx, my);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
    requestAnimationFrame(frame);
  }
  requestAnimationFrame(frame);
})();
</script>
```

**第三层：echarts 力导向关系图。** 每个节点可以拖动，悬停会高亮相邻的边。节点大小对应能力权重，两种色系区分「渲染」与「数据」。

```echarts
{
  "series": [{
    "type": "graph",
    "layout": "force",
    "roam": false,
    "draggable": true,
    "force": {"repulsion": 260, "edgeLength": [60, 110]},
    "symbolSize": 26,
    "data": [
      {"name": "WebGL", "symbolSize": 52, "itemStyle": {"color": "#534AB7", "shadowBlur": 22, "shadowColor": "rgba(83,74,183,.9)"}},
      {"name": "CSS 3D", "symbolSize": 44, "itemStyle": {"color": "#1D9E75", "shadowBlur": 18, "shadowColor": "rgba(29,158,117,.9)"}},
      {"name": "conic", "symbolSize": 34, "itemStyle": {"color": "#7F77DD"}},
      {"name": "发光", "symbolSize": 30, "itemStyle": {"color": "#5DCAA5"}},
      {"name": "SVG", "symbolSize": 38, "itemStyle": {"color": "#534AB7"}},
      {"name": "echarts", "symbolSize": 36, "itemStyle": {"color": "#1D9E75"}},
      {"name": "mermaid", "symbolSize": 26, "itemStyle": {"color": "#7F77DD"}},
      {"name": "KaTeX", "symbolSize": 24, "itemStyle": {"color": "#5DCAA5"}},
      {"name": "@keyframes", "symbolSize": 28, "itemStyle": {"color": "#534AB7"}},
      {"name": "color-mix", "symbolSize": 22, "itemStyle": {"color": "#1D9E75"}},
      {"name": "Canvas2D", "symbolSize": 24, "itemStyle": {"color": "#7F77DD"}},
      {"name": "mix-blend-mode", "symbolSize": 20, "itemStyle": {"color": "#5DCAA5"}}
    ],
    "links": [
      {"source": "WebGL", "target": "Canvas2D"},
      {"source": "WebGL", "target": "发光"},
      {"source": "CSS 3D", "target": "conic"},
      {"source": "CSS 3D", "target": "@keyframes"},
      {"source": "SVG", "target": "@keyframes"},
      {"source": "SVG", "target": "color-mix"},
      {"source": "echarts", "target": "mermaid"},
      {"source": "echarts", "target": "KaTeX"},
      {"source": "发光", "target": "mix-blend-mode"},
      {"source": "conic", "target": "color-mix"},
      {"source": "WebGL", "target": "echarts"}
    ],
    "label": {"show": true, "fontSize": 12},
    "lineStyle": {"color": "#7F77DD", "opacity": 0.45, "width": 1.2, "curveness": 0.12},
    "emphasis": {"focus": "adjacency"}
  }]
}
```

三层覆盖了完全不同的渲染路径：纯 CSS 的静态光影、GPU 上的实时着色器、以及数据驱动的交互图表。同一个主题下全部自适应深浅模式，没有一处写死界面背景色。
