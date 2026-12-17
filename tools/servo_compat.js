// 同一组检查供 DriFox、Chrome、Firefox 和 WebKit 使用，不向外部服务发送数据。
(async () => {
  const results = {};
  const check = async (name, test) => {
    try { results[name] = Boolean(await test()); }
    catch { results[name] = false; }
  };
  const canvas = () => document.createElement('canvas');
  const ctx = canvas().getContext('2d');
  const gl = canvas().getContext('webgl2');
  for (const api of [
    'PointerEvent', 'ResizeObserver', 'IntersectionObserver', 'MutationObserver', 'OffscreenCanvas',
    'ImageBitmap', 'createImageBitmap', 'Path2D', 'DOMMatrix', 'SVGGeometryElement', 'FontFace',
    'AudioContext', 'AudioWorklet', 'MediaSource', 'MediaRecorder', 'VideoDecoder', 'RTCPeerConnection',
    'Worker', 'SharedWorker', 'WebAssembly', 'ReadableStream', 'WritableStream', 'TransformStream',
    'TextDecoderStream', 'CompressionStream', 'EventSource', 'WebSocket', 'AbortSignal.timeout',
    'AbortSignal.any', 'structuredClone', 'URLPattern', 'BroadcastChannel', 'indexedDB', 'caches',
    'navigator.clipboard.readText', 'navigator.clipboard.writeText', 'navigator.serviceWorker',
    'navigator.gpu', 'navigator.getGamepads', 'navigator.mediaDevices', 'navigator.credentials',
    'document.startViewTransition', 'document.fonts', 'document.exitPointerLock',
    'Element.prototype.requestPointerLock', 'Element.prototype.requestFullscreen',
    'Element.prototype.setPointerCapture', 'Element.prototype.animate', 'Element.prototype.scrollIntoView',
    'HTMLDialogElement.prototype.showModal', 'HTMLElement.prototype.showPopover', 'HTMLSelectElement.prototype.showPicker',
    'visualViewport', 'requestIdleCallback', 'scheduler.postTask', 'crypto.subtle'
  ]) await check(api, () => api.split('.').reduce((v, key) => v[key], window) != null);
  for (const rule of [
    'display:grid','display:contents','position:sticky','container-type:inline-size','backdrop-filter:blur(1px)',
    'mask-image:linear-gradient(red,blue)','color:oklch(60% 0.1 50)','text-wrap:balance','height:100dvh',
    'selector(:has(> p))','selector(:focus-visible)','scroll-snap-type:x mandatory','touch-action:none',
    'overscroll-behavior:contain','transform-style:preserve-3d','clip-path:circle(40%)'
  ]) await check(rule, () => CSS.supports(rule));
  for (const key of ['roundRect','filter','getTransform','createConicGradient','reset','isPointInStroke'])
    await check('Canvas.' + key, () => key in ctx);
  for (const ext of ['EXT_color_buffer_float','OES_texture_float_linear','EXT_texture_filter_anisotropic',
    'WEBGL_lose_context','EXT_float_blend','EXT_disjoint_timer_query_webgl2'])
    await check(ext, () => gl.getExtension(ext));
  await check('WebGL2 pixels', () => {
    gl.clearColor(0, 1, 0, 1); gl.clear(gl.COLOR_BUFFER_BIT);
    const p = new Uint8Array(4);
    gl.readPixels(0, 0, 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, p);
    return p[1] === 255 && gl.getError() === gl.NO_ERROR;
  });
  await check('GLSL 300 es', () => {
    const shader = gl.createShader(gl.VERTEX_SHADER);
    gl.shaderSource(shader, '#version 300 es\nvoid main(){gl_Position=vec4(1.0);}');
    gl.compileShader(shader);
    return gl.getShaderParameter(shader, gl.COMPILE_STATUS);
  });
  await check('Canvas pixels', () => {
    ctx.fillStyle = 'red'; ctx.fillRect(0,0,1,1);
    return ctx.getImageData(0,0,1,1).data[0] === 255;
  });
  await check('SVG path length', () => {
    const path = document.createElementNS('http://www.w3.org/2000/svg','path');
    path.setAttribute('d','M0 0 L3 4'); return path.getTotalLength() === 5;
  });
  await check('Pointer movement', () => new PointerEvent('pointermove', {movementX:42}).movementX === 42);
  await check('Overlay hit testing', () => {
    const el = document.createElement('div');
    el.style = 'position:fixed;inset:0;pointer-events:none';
    el.innerHTML = '<button style="pointer-events:auto;width:60px;height:60px">OK</button>';
    document.body.append(el);
    const hit = document.elementFromPoint(20,20) === el.firstChild;
    el.remove(); return hit;
  });
  await check('Modal open/close', () => {
    const el = document.body.appendChild(document.createElement('dialog'));
    el.showModal(); const ok = el.open; el.close(); el.remove(); return ok && !el.open;
  });
  await check('UTF8 stream', async () => {
    const bytes = new TextEncoder().encode('汉字');
    const stream = new ReadableStream({start(c){ c.enqueue(bytes.slice(0,2)); c.enqueue(bytes.slice(2)); c.close(); }});
    const reader = stream.pipeThrough(new TextDecoderStream()).getReader();
    let text = '';
    for (;;) { const chunk = await reader.read(); if(chunk.done) break; text += chunk.value; }
    return text === '汉字';
  });
  await check('ES module', async () => (await import('data:text/javascript,export default 42')).default === 42);
  await check('Offscreen pixels', () => {
    const c = new OffscreenCanvas(4,4).getContext('2d');
    c.fillStyle='red'; c.fillRect(0,0,2,2);
    return c.getImageData(0,0,1,1).data[0] === 255;
  });
  await check('FontFace construction', () => new FontFace('probe', 'local(Arial)').family === 'probe');
  await check('Visual viewport dimensions', () => visualViewport.width > 0 && visualViewport.height > 0);
  await check('Container layout', () => {
    const div = document.body.appendChild(document.createElement('div'));
    div.innerHTML = '<style>@container (min-width:100px){#box{width:42px}}</style><div id="box"></div>';
    div.style = 'container-type:inline-size;width:160px';
    const ok = div.lastChild.offsetWidth === 42; div.remove(); return ok;
  });
  const bounded = p => Promise.race([p,new Promise(r=>setTimeout(()=>r(false),1500))]);
  await check('Intersection callback', () => bounded(new Promise(resolve => {
    const el = document.body.appendChild(document.createElement('div'));
    el.style = 'width:5px;height:5px';
    const io = new IntersectionObserver(([entry]) => {
      io.disconnect(); el.remove(); resolve(entry.isIntersecting);
    });
    io.observe(el);
  })));
  await check('Animation completion', () => bounded((async () => {
    const el = document.body.appendChild(document.createElement('div'));
    const animation = el.animate([{opacity:0},{opacity:1}],{duration:30});
    await animation.finished;
    el.remove(); return animation.playState === 'finished';
  })()));
  await check('IndexedDB roundtrip', () => bounded(new Promise(resolve => {
    const req = indexedDB.open('probe', 1);
    req.onupgradeneeded = () => req.result.createObjectStore('data');
    req.onerror = () => resolve(false);
    req.onsuccess = () => {
      const db = req.result;
      const store = db.transaction('data', 'readwrite').objectStore('data');
      store.put('ok', 1);
      const read = store.get(1);
      read.onsuccess = () => {db.close(); resolve(read.result === 'ok');};
    };
  })));
  window.probeResults = results;
})();
