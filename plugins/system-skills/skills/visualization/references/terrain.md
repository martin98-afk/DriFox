# 等高线与淹没范围 · WebGL2

用可调水位解释二维标量场的阈值。低于水位的区域用蓝色，岸线加强，陆地用等高线说明坡度。示例用无量纲函数生成双峰和山脊，不代表真实地形或洪水预测。将函数换成真实网格时同时标出坐标、采样分辨率、垂直基准和缺失区域。

```widget
<section id="atlas">
<style>
#atlas{font:15px/1.5 system-ui;color:#172e31;background:#f4f3e8;border:1px solid #d6dacd;border-radius:12px;--text:#172e31;--text-secondary:#40554c;overflow:hidden}
#atlas .flex{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;padding:16px}
#atlas .head{font-weight:620;font-size:clamp(20px,4vw,27px)}
#atlas .meta{font:12px ui-monospace,monospace;letter-spacing:1px;color:#40554c}
#atlas .field{position:relative;background:#153e50}
#atlas canvas{display:block;width:100%;height:clamp(210px,54vw,360px)}
#atlas .key{background:#122d33;color:white;position:absolute;left:12px;bottom:12px;padding:5px 10px;font-size:13px;border-radius:5px}
#atlas input{min-width:110px;flex:1}
#atlas output{font:600 19px ui-monospace,monospace}
#atlas .foot{font-size:14px;padding:0 16px 16px;color:#425853}
</style>
<div class="flex"><div><div class="meta">FIG 04　/　假设地形</div><div class="head">水位多高会截断直线路径？</div></div><output id="level">0.36</output></div>
<div class="field"><canvas aria-label="蓝色为水域，米色为高地，浅色细线为等高线">调节下方的相对水位比较露出水面的部分。</canvas><div class="key">等高距 0.06　·　虚线为路径</div></div>
<div class="flex"><label for="water">相对水位</label><input id="water" type="range" min="0.05" max="0.80" step="0.01" value="0.36"></div>
<div class="foot">两处标记之间的直线路径上，最低点的高度约为 <span id="saddle"></span>。<span id="access"></span></div>
<script>
(()=>{
 const box=document.querySelector('#atlas'),c=box.querySelector('canvas'),s=box.querySelector('input');
 const height=(x,y)=>.04+.9*Math.exp(-3.2*((x+.56)**2+1.25*(y+.17)**2))+.82*Math.exp(-3.6*((x-.56)**2+1.6*(y-.18)**2))+.03*Math.sin(x*11+y*5)*Math.cos(6*y);
 let low=Infinity;
 for(let i=0;i<=200;i++)low=Math.min(low,height(-.56+1.12*i/200,-.17+.35*i/200));
 box.querySelector('#saddle').textContent=low.toFixed(3);
 const gl=c.getContext('webgl2',{alpha:false,antialias:false});let program=null,water;
 function compile(kind,source){
  const sh=gl.createShader(kind);gl.shaderSource(sh,source);gl.compileShader(sh);
  if(!gl.getShaderParameter(sh,gl.COMPILE_STATUS)){gl.deleteShader(sh);return false}
  gl.attachShader(program,sh);gl.deleteShader(sh);return true
 }
 if(gl){
  program=gl.createProgram();
  const vertex='#version 300 es\nout vec2 uv;void main(){vec2 a=vec2((gl_VertexID<<1)&2,gl_VertexID&2);uv=a;gl_Position=vec4(a*2.-1.,0.,1.);}';
  const fragment=`#version 300 es
precision highp float;
in vec2 uv;uniform float level;out vec4 col;
float h(vec2 p){
 vec2 a=p+vec2(.56,.17),b=p-vec2(.56,.18);
 return .04+.90*exp(-3.2*dot(a,a*vec2(1.,1.25)))+.82*exp(-3.6*dot(b,b*vec2(1.,1.6)))+.03*sin(p.x*11.+p.y*5.)*cos(6.*p.y);
}
void main(){
 vec2 p=(uv-.5)*vec2(3.1,2.1);
 float z=h(p),d=z-level,w=max(fwidth(z),.0001);
 vec3 sea=mix(vec3(.045,.19,.28),vec3(.18,.57,.61),exp(-max(0.,-d)*8.));
 vec3 land=mix(vec3(.17,.37,.31),vec3(1.,.91,.65),smoothstep(.1,1.,z));
 float line=abs(fract(z/.06+.5)-.5)*.06;
 land*=1.+clamp((h(p+vec2(-.008,.01))-z)*12.,-.24,.24);
 land=mix(land,vec3(.94,.97,.76),.6*(1.-smoothstep(.1*w,1.05*w,line)));
 vec3 rgb=mix(sea,land,smoothstep(-w,w,d));
 rgb=mix(rgb,vec3(.97,.98,.85),1.-smoothstep(.5*w,1.7*w,abs(d)));
 vec2 a=vec2(-.56,-.17),ab=vec2(1.12,.35);
 float t=clamp(dot(p-a,ab)/dot(ab,ab),0.,1.);
 float dst=length(p-a-ab*t),ends=min(length(p-a),length(p-a-ab));
 float dash=(1.-smoothstep(.002,.011,dst))*step(.35,fract(t*15.));
 float dotmark=1.-smoothstep(.026,.036,ends);
 col=vec4(mix(rgb,vec3(.86,.2,.08),max(dash,dotmark)),1.);
}`;
  if(compile(gl.VERTEX_SHADER,vertex)&&compile(gl.FRAGMENT_SHADER,fragment))gl.linkProgram(program);
  if(gl.getProgramParameter(program,gl.LINK_STATUS)){
   gl.useProgram(program);water=gl.getUniformLocation(program,'level')
  }else{gl.deleteProgram(program);program=null}
 }
 function draw(){
  const v=+s.value;box.querySelector('#level').textContent=v.toFixed(2);
  box.querySelector('#access').textContent=(v>low?'直线路径已有部分没入水下。':'整条直线路径仍露出水面。');
  if(!program||gl.isContextLost()){box.querySelector('.field').hidden=true;box.querySelector('#access').textContent+=' 图形上下文不可用，保留计算结果。';return}
  const d=Math.min(2,devicePixelRatio||1),w=Math.round(c.clientWidth*d),h=Math.round(c.clientHeight*d);
  if(!w||!h)return;
  if(c.width!==w||c.height!==h){c.width=w;c.height=h}
  gl.viewport(0,0,w,h);gl.uniform1f(water,v);gl.drawArrays(gl.TRIANGLES,0,3)
 }
 s.oninput=draw;new ResizeObserver(draw).observe(c);c.addEventListener('webglcontextlost',draw);draw();
})();
</script>
</section>
```

用静态着色器时只在参数或尺寸变化时重绘。需要连续演化时提供暂停。此例只判断中心连线，不能由它推断全图连通性。需要回答任意路径能否通过时，对阈值化网格执行连通性分析。
