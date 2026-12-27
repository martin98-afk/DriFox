# WebGL 配方与实测性能

当前 widget 可按需申请 WebGL2 或 WebGL1。先检查 getContext() 的返回值和需要的扩展。下方基础示例采用 GLSL ES 1.00，WebGL2 的完整程序见 [地形与等高线](terrain.md)。降级时保留核心读数，切换不同版本的着色器语法，不能在已创建上下文的 canvas 上切换绘制类型。

## 早期设备上的参考测量（macOS，2026-12-14）

光线步进的真实瓶颈是「像素数 × 步数」这个乘积，不是分辨率或步数单独一项。

| 场景 | 像素 × 步数 | 帧率 |
|---|---|---|
| 480×320 / 64 步 | 9.8M | 102 FPS |
| 480×320 / 128 步 | 19.7M | 103 FPS |
| 480×320 / 256 步 | 39.3M | 102 FPS |
| 480×320 / 512 步 | 78.6M | 74 FPS |
| 720×480 / 256 步 | 88.5M | 72 FPS |
| 960×640 / 256 步 | 157M | 40 FPS |

每步含三层三维噪声。表中数据仅供该场景估算，不代表其他 GPU、窗口和宿主版本的上限。

其他通道（未受步长截断影响，数据可信）：

| 场景 | 复杂度 | 帧率 |
|---|---|---|
| 等离子 fragment | 12 次 sin，480×320 | 101 FPS |
| GPU 点云 | 500,000 点，480×320 | 101 FPS |
| FBO 双缓冲反馈 | 每帧 2 pass，framebuffer complete | 104 FPS |

### 压测三个陷阱

- **距离上限把步数吃掉**：`acc += 0.036` 配 `if (acc > 3.2) break` 时，无论把 `STEPS` 写成 88 还是 512，实际都只跑 89 步。加压必须同步把步长改成 `maxDist / STEPS`，否则测出来的「512 步」仍是 89 步。
- **测量显示变化**　动画回调频率与实际出图频率分开记录。使用固定视口、相同像素比和可比的数据规模。
- **`gl.finish()` + `Date.now()` 不可信**：实测同一管线 88 步报 3.05 ms、192 步报 0.93 ms，自相矛盾，说明提交是异步的且用例间有缓存。判断性能只用端到端帧率，不用单帧毫秒。

## 通用骨架

```js
var gl = cv.getContext("webgl") || cv.getContext("experimental-webgl");
if (!gl) { hud.textContent = "WEBGL UNAVAILABLE"; return; }
function sh(type, src) {
  var s = gl.createShader(type);
  gl.shaderSource(s, src); gl.compileShader(s);
  if (!gl.getShaderParameter(s, gl.COMPILE_STATUS))
    throw new Error(String(gl.getShaderInfoLog(s)).slice(0, 140));
  return s;
}
var pr = gl.createProgram();
try {
  gl.attachShader(pr, sh(gl.VERTEX_SHADER, VS));
  gl.attachShader(pr, sh(gl.FRAGMENT_SHADER, FS));
  gl.linkProgram(pr);
  if (!gl.getProgramParameter(pr, gl.LINK_STATUS))
    throw new Error(String(gl.getProgramInfoLog(pr)).slice(0, 140));
} catch (e) { hud.textContent = "ERR " + String(e.message).slice(0, 80); return; }
```

全屏三角带顶点数据固定为 `[-1,-1, 1,-1, -1,1, 1,1]`，`drawArrays(TRIANGLE_STRIP, 0, 4)`。

## 配方 1：体积光线步进（密度场 + 前向合成）

```glsl
precision highp float;
uniform vec2 res; uniform float t; uniform vec2 m;
float hash(vec3 p){ return fract(sin(dot(p, vec3(127.1,311.7,74.7)))*43758.5453); }
float n3(vec3 p){
  vec3 i=floor(p), f=fract(p); f=f*f*(3.0-2.0*f);
  return mix(mix(mix(hash(i),hash(i+vec3(1,0,0)),f.x),
                 mix(hash(i+vec3(0,1,0)),hash(i+vec3(1,1,0)),f.x),f.y),
             mix(mix(hash(i+vec3(0,0,1)),hash(i+vec3(1,0,1)),f.x),
                 mix(hash(i+vec3(0,1,1)),hash(i+vec3(1,1,1)),f.x),f.y),f.z);
}
float fbm(vec3 p){ float v=0.0,a=0.55; for(int i=0;i<3;i++){ v+=a*n3(p); p*=2.03; a*=0.5; } return v; }
mat3 rotY(float a){ float c=cos(a),s=sin(a); return mat3(c,0.0,-s,0.0,1.0,0.0,s,0.0,c); }
mat3 rotX(float a){ float c=cos(a),s=sin(a); return mat3(1.0,0.0,0.0,0.0,c,s,0.0,-s,c); }
float dens(vec3 p){
  vec3 q = p*1.75 + vec3(0.0, t*0.05, 0.0);
  float core = 1.0 - length(q)*0.72;
  return clamp(core + fbm(q*2.0)*0.62 - 0.30, 0.0, 1.0);
}
void main(){
  vec2 uv = (gl_FragCoord.xy - 0.5*res)/res.y;
  vec3 rd = rotY(m.x*1.1) * rotX(m.y*0.55) * normalize(vec3(uv, -1.5));
  vec3 ro = vec3(0.0, 0.0, 2.15);
  vec3 col = vec3(0.008, 0.012, 0.028);
  float acc = 0.0;
  for (int i=0; i<88; i++) {
    vec3 p = ro + rd*acc;
    float d = dens(p);
    if (d > 0.012) {
      float r = length(p);
      vec3 c = mix(vec3(1.0,0.62,0.28), vec3(0.22,0.42,1.0), smoothstep(0.15,1.15,r));
      c += vec3(0.75,0.85,1.0)*pow(d,3.0)*1.2;
      col += c * (d*0.20) * (1.0-col);
    }
    acc += 0.036;
    if (acc > 3.2) break;
  }
  gl_FragColor = vec4(pow(max(col,0.0), vec3(0.85)), 1.0);
}
```

固定步长比 `d*0.85` 更适合噪声场：距离场不连续，球面追踪会穿模。

## 配方 2：GPU 点云（五十万点）

顶点着色器做旋转与透视，fragment 用 `gl_PointCoord` 画软圆，配合 `blendFunc(SRC_ALPHA, ONE)` 得到加法发光。

```glsl
attribute vec3 pos; attribute float br;
uniform float t; varying float vb;
void main(){
  float a = t*0.18;
  mat2 R = mat2(cos(a),-sin(a),sin(a),cos(a));
  vec3 p = pos; p.xz = R*p.xz;
  p.yz = mat2(0.94,-0.34,0.34,0.94)*p.yz;
  float f = 1.0/(1.0 + p.z*0.9);
  gl_Position = vec4(p.x*f, p.y*f, 0.0, 1.0);
  gl_PointSize = max(1.0, 2.6*f);
  vb = br;
}
```

```glsl
precision mediump float; varying float vb;
void main(){
  vec2 d = gl_PointCoord - 0.5;
  float a = smoothstep(0.5, 0.0, length(d));
  gl_FragColor = vec4(vec3(0.72,0.82,1.0)*vb, a*vb*0.9);
}
```

数据一次性 `bufferData`，每帧只更新 uniform，不要重建 buffer。

## 配方 3：FBO 双缓冲反馈（拖尾 / 流体）

两张 RGBA/UNSIGNED_BYTE 纹理各挂一个 framebuffer，实测 `checkFramebufferStatus == FRAMEBUFFER_COMPLETE`。每帧：把上一张按系数衰减后写进另一张，再叠加新的激励源，最后把结果画到屏幕。

```glsl
precision mediump float;
varying vec2 v; uniform sampler2D prev; uniform float t;
void main(){
  vec4 o = texture2D(prev, v) * 0.962;       // 衰减决定拖尾长度
  vec2 q = v*2.0 - 1.0;
  for (int i=0; i<5; i++) {
    float fi = float(i);
    vec2 c = vec2(sin(t*(0.7+fi*0.23)+fi*2.1), cos(t*(0.53+fi*0.19)+fi*1.3))*0.55;
    float d = length(q-c);
    o.rgb += vec3(0.35+0.3*fi, 0.55, 1.0-0.25*fi) * 0.0012/(d*d+0.0015);
  }
  gl_FragColor = vec4(min(o.rgb, vec3(1.2)), 1.0);
}
```

衰减系数 0.96–0.98 之间调拖尾长度；低于 0.94 会在几帧内消失。

## 约束

- GLSL ES 1.00：`for` 上下界必须是常量；没有 `textureLod`、`inverse`、`texture()`。
- WebGL2 使用 GLSL ES 3.00 时以 `#version 300 es` 开头，显式声明片元输出。浮点渲染目标检测 EXT_color_buffer_float，反馈缓冲可从 RGBA8 起步。
- `gl_PointSize` 上限常见为 64，别依赖更大值。
- 体积与噪声用 `highp`，纯色块用 `mediump` 省带宽。
- 尺寸变化后必须 `gl.viewport(0, 0, w, h)`，否则画面留在左下角。
- 编译失败把 `getShaderInfoLog` 截断写进可见元素，不要静默黑屏。
- 每帧只改 uniform；`createBuffer` / `createTexture` 放进初始化。
- 给 canvas 一个深色底 `background:#03040a`，首帧编译期间不至于白闪。
