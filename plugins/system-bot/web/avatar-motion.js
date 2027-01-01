// 各形象共用呼吸和视线。眼部数据只覆盖随包素材，用户照片保持裁剪，不推测五官位置。
window.attachBotBlinks = function (app) {
  const reduced = window.matchMedia("(prefers-reduced-motion: reduce)");
  const blocked = () => !window.driVisible || document.hidden || app.dataset.btMotion === "quiet" || reduced.matches;
  let timer, frame, last = [], cursor = 0;
  function paint(mark, open) {
    const img = mark.querySelector("img.bt-raster");
    if (!img?.naturalWidth) return;
    const file = img.getAttribute("src").split("/").pop();
    const rect = window.driAvatars.eyes[file];
    if (!rect) return;
    const [left, right, y, w, h, rightY = y] = rect;
    const canvas = mark._eyelids || document.createElement("canvas");
    if (!mark._eyelids) {
      canvas.width = canvas.height = 160;
      canvas.className = "dri-lids";
      canvas.setAttribute("aria-hidden", "true");
      mark.append(canvas);
      mark._eyelids = canvas;
    }
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    canvas.hidden = false;
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    const k = img.naturalWidth / 100, d = canvas.width / 100, pad = h * (1 - open) / 2;
    for (const [cx, cy] of [[left,y],[right,rightY]]) {
      if (window.driAvatars.shine.includes(file)) {
        const x = (cx + (.5-open)*w*.55)*d, y = (cy-h*.1)*d, radius = Math.min(w,h)*.64*d;
        const light = ctx.createRadialGradient(x, y, 0, x, y, radius);
        light.addColorStop(0, "rgba(255,255,255," + .61*(1-open) + ")");
        light.addColorStop(1, "rgba(255,255,255,0)");
        ctx.fillStyle = light;
        ctx.fillRect(x-radius, y-radius, radius*2, radius*2);
        continue;
      }
      const x = cx - w/2, top = cy - h/2;
      const screen = window.driAvatars.screen[file];
      if (screen) {
        ctx.save();
        ctx.translate(cx*d,cy*d);
        ctx.scale(w*d,h*d);
        const mask = ctx.createRadialGradient(0,0,0,0,0,.86);
        mask.addColorStop(.61,"rgba(" + screen.join(",") + "," + Math.min(1,1.31*(1-open)) + ")");
        mask.addColorStop(1,"rgba(" + screen.join(",") + ",0)");
        ctx.fillStyle = mask;
        ctx.fillRect(-.86,-.86,1.72,1.72);
        ctx.restore();
        const height = Math.max(2.6,h*open);
        ctx.drawImage(img,x*k,top*k,w*k,h*k,x*d,(cy-height/2)*d,w*d,height*d);
        continue;
      }
      // 上下眼睑取自该眼睛的邻近像素，保留原头像的金属、绒面和屏幕颜色。
      for (const [src, sh, dest, dh] of [
        [top, 1, top, pad + .5],
        [top+h-1, 1, top+h-pad-.5, pad + .5],
        [top, h, top+pad, h*open],
      ]) ctx.drawImage(img, x*k, src*k, w*k, sh*k, x*d, dest*d, w*d, dh*d);
      if (open < .28) {
        ctx.beginPath();
        ctx.strokeStyle = "rgba(37,26,43," + (1-open/.28) + ")";
        ctx.lineWidth = d*1.9;
        ctx.lineCap = "round";
        ctx.moveTo((cx - w*.33)*d, cy*d);
        ctx.lineTo((cx + w*.33)*d, cy*d);
        ctx.stroke();
      }
    }
  }
  function stop() {
    clearTimeout(timer);
    cancelAnimationFrame(frame);
    for (const mark of last) if (mark._eyelids) mark._eyelids.hidden = true;
    last = [];
  }
  function blink() {
    if (blocked()) return;
    const visible = [...app.querySelectorAll(".bt-mark[data-live][data-bot-id]")].filter(mark => {
      if (!mark.querySelector(".bt-raster")) return false;
      const rect = mark.getBoundingClientRect();
      return rect.width && rect.bottom > 0 && rect.top < innerHeight;
    });
    if (visible.length) {
      const target = visible[cursor++ % visible.length].dataset.botId;
      last = visible.filter(mark => mark.dataset.botId === target);
    }
    const start = performance.now();
    const draw = now => {
      const t = (now - start) / 240;
      if (t >= 1 || blocked() || !last.length) {
        stop();
        if (!blocked()) timer = setTimeout(blink, visible.length > 1 ? 1450 : 3600 + Math.random() * 1300);
        return;
      }
      const open = Math.max(.085, Math.min(1, Math.abs(t - .46) * 2));
      for (const mark of last) if (mark.isConnected) paint(mark, open);
      frame = requestAnimationFrame(draw);
    };
    draw(start);
  }
  function sync() {
    stop();
    app.toggleAttribute("data-motion-paused", blocked());
    if (!blocked()) timer = setTimeout(blink, 1550 + Math.random() * 700);
  }
  const motion = new MutationObserver(sync);
  motion.observe(app, {attributes:true, attributeFilter:["data-bt-motion"]});
  document.addEventListener("visibilitychange", sync);
  reduced.addEventListener?.("change", sync);
  const visibility = value => { window.driVisible = value; sync(); };
  window.pluginBridge.on("visible", visibility);
  sync();
  return () => {
    stop();
    motion.disconnect();
    reduced.removeEventListener?.("change", sync);
    document.removeEventListener("visibilitychange", sync);
    window.pluginBridge.off("visible", visibility);
  };
};
