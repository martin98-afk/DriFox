// Servo 0.8 把内联 SVG 子树缓存成静态图。静态图保持原状，动态图在同一页面的 Canvas 中播放。
let svgCanvasLibrary;
let svgClockId = 0;
const svgPlayers = new Set();
let svgPlaybackPaused = false;
function pauseSvgPlayback(paused) {
    svgPlaybackPaused = paused;
    for (const player of svgPlayers) player.sync();
}
function loadSvgCanvas() {
    if (!svgCanvasLibrary) svgCanvasLibrary = new Promise((resolve, reject) => {
        const script = document.createElement('script');
        script.onload = () => resolve(window.DriFoxSvgCanvas);
        script.onerror = () => { svgCanvasLibrary = null; reject(new Error('无法加载 SVG 动画组件')); };
        script.src = svgCanvasUrl;
        document.head.appendChild(script);
    });
    return svgCanvasLibrary;
}
function svgAnimationRules(svg) {
    const frames = new Map(), selectors = [];
    function visit(rules) {
        for (const rule of rules) {
            if (rule.type === CSSRule.KEYFRAMES_RULE) frames.set(rule.name, rule);
            else if (rule.type === CSSRule.MEDIA_RULE && matchMedia(rule.conditionText).matches) visit(rule.cssRules);
            else if (rule.selectorText && rule.style.animationName) selectors.push(rule);
        }
    }
    const container = svg.closest('[data-block-wrapper], #content-placeholder, .chart-body') || svg;
    for (const style of container.querySelectorAll('style')) {
        if (style.closest('svg') && style.closest('svg') !== svg) continue;
        if (!/animation|@keyframes/i.test(style.textContent)) continue;
        const sheet = new CSSStyleSheet();
        // 此 Servo 版本未实现 prefers-reduced-motion 媒体特性。由宿主系统偏好决定是否启动播放器。
        sheet.replaceSync(style.textContent.replace(/\(\s*prefers-reduced-motion\s*:\s*no-preference\s*\)/gi, '(min-width:0px)'));
        visit(sheet.cssRules);
    }
    return {frames, selectors};
}
function svgCssClocks(svg, nodes, drawings, rules, owner) {
    const id = ++svgClockId;
    const sheet = document.createElement('style');
    owner.appendChild(sheet);
    const keys = new Map();
    for (const [name, rule] of rules.frames) {
        const alias = 'dfxSvg' + id + 'k' + keys.size;
        const props = new Set();
        const steps = Array.from(rule.cssRules, step => {
            for (const key of Array.from(step.style)) if (key !== 'animation-timing-function') props.add(key);
            return step.cssText;
        });
        sheet.sheet.insertRule('@keyframes ' + alias + '{' + steps.join('') + '}', sheet.sheet.cssRules.length);
        keys.set(name, {alias, props});
    }
    const clocks = [];
    nodes.forEach((node, i) => {
        const drawing = drawings[i];
        if (!drawing || !node.style) return;
        const clock = document.createElement('span');
        for (const rule of rules.selectors) {
            if (!node.matches(rule.selectorText)) continue;
            for (const key of Array.from(rule.style)) {
                if (key.startsWith('animation')) clock.style.setProperty(key, rule.style.getPropertyValue(key));
            }
        }
        for (const key of Array.from(node.style)) {
            if (key.startsWith('animation')) clock.style.setProperty(key, node.style.getPropertyValue(key));
        }
        const names = clock.style.animationName.split(',').map(name => name.trim());
        if (!names.some(name => keys.has(name))) return;
        const props = new Set(names.flatMap(name => Array.from(keys.get(name)?.props || [])));
        const base = getComputedStyle(node);
        for (const key of props) {
            const value = key === 'd' && node.hasAttribute('d') ? 'path("' + node.getAttribute('d') + '")' : base.getPropertyValue(key);
            if (value) clock.style.setProperty(key, value);
        }
        clock.style.animationName = names.map(name => keys.get(name)?.alias || 'none').join(',');
        owner.appendChild(clock);
        clocks.push({clock, props, drawing, playState: clock.style.animationPlayState, last: new Map()});
    });
    return clocks;
}
async function startSvgPlayback(svg) {
    svg._stopPlayback?.();
    if (!svgMotionEnabled || !svg.isConnected) return;
    const rules = svgAnimationRules(svg);
    if (!rules.frames.size && !svg.querySelector('animate,animateTransform,animateColor')) return;
    const request = svg._motionRequest = (svg._motionRequest || 0) + 1;
    const lib = await loadSvgCanvas();
    if (!svg.isConnected || svg._motionRequest !== request) return;
    const host = svg.parentElement;
    const owner = document.createElement('div');
    owner.setAttribute('aria-hidden', 'true');
    owner.style.cssText = 'position:absolute;overflow:hidden;visibility:hidden;pointer-events:none;width:1px;height:1px;';
    const canvas = document.createElement('canvas');
    canvas.setAttribute('aria-hidden', 'true');
    canvas.style.cssText = 'position:absolute;pointer-events:none;margin:0;';
    // 查看页的 SVG 与动画画布占同一布局盒，平移和缩放由它们的父元素统一承担。
    const fillsHost = host.classList.contains('chart-pan-layer');
    if (fillsHost) canvas.style.cssText += 'left:0;top:0;width:100%;height:100%;';
    const staticPosition = getComputedStyle(host).position === 'static';
    if (staticPosition) host.style.position = 'relative';
    host.appendChild(owner);
    host.insertBefore(canvas, svg.nextSibling);
    let renderer, observer, watch, clocks = [], frame = 0, visible = true, previous = 0, stopped = false;
    const originalOpacity = svg._motionSourceOpacity = svg.style.opacity;
    const player = {sync};
    function sync() {
        const playing = visible && !svgPlaybackPaused && !stopped;
        for (const item of clocks) {
            const state = playing ? item.playState : 'paused';
            if (item.clock.style.animationPlayState !== state) item.clock.style.animationPlayState = state;
        }
        if (playing) {
            if (!frame) frame = requestAnimationFrame(draw);
        } else {
            cancelAnimationFrame(frame);
            frame = 0;
        }
    }
    function stop() {
        stopped = true;
        cancelAnimationFrame(frame);
        observer?.disconnect();
        watch?.disconnect();
        renderer?.stop();
        svgPlayers.delete(player);
        canvas.remove(); owner.remove();
        svg.style.opacity = originalOpacity;
        if (staticPosition) host.style.position = '';
        svg._stopPlayback = null;
    }
    svg._stopPlayback = stop;
    try {
        const clone = svg.cloneNode(true);
        const nodes = [svg, ...svg.querySelectorAll('*')];
        const copies = [clone, ...clone.querySelectorAll('*')];
        clone.removeAttribute('xmlns');
        clone.style.removeProperty('transform');  // 查看器的缩放由画布位置和尺寸承担
        clone.style.removeProperty('width'); clone.style.removeProperty('height');
        for (const embedded of clone.querySelectorAll('style')) embedded.textContent = '';
        // 将 CSS 选中的原图节点对应到 canvg 的绘图节点，不修改可保存、可点击的原 SVG。
        copies.forEach((copy,i) => copy.setAttribute('data-dfx-index', String(i)));
        // 本地 SVG 光栅器只解码图内资源；Canvas 播放不得额外解析文件或远端图像。
        for (const image of clone.querySelectorAll('image')) {
            const href = image.getAttribute('href') || image.getAttributeNS('http://www.w3.org/1999/xlink', 'href') || '';
            if (!href.startsWith('data:image/')) { stop(); return; }
        }
        const xml = new XMLSerializer().serializeToString(clone);
        renderer = lib.Canvg.fromString(canvas.getContext('2d'), xml, {ignoreMouse:true, fetch: () => Promise.reject(new Error('SVG 动画只读取内嵌资源'))});
        const drawings = [];
        function index(drawing) {
            const idx = drawing.node?.getAttribute?.('data-dfx-index');
            if (idx != null) drawings[Number(idx)] = drawing;
            drawing.children.forEach(index);
        }
        index(renderer.documentElement);
        clocks = svgCssClocks(svg, nodes, drawings, rules, owner);
        if (!clocks.length && !renderer.screen.animations.length) { stop(); return; }
        watch = new MutationObserver(() => { if (!svg.isConnected || svg.parentElement !== host) stop(); });
        watch.observe(document.body, {childList:true, subtree:true});
        if (typeof IntersectionObserver === 'function') {
            observer = new IntersectionObserver(entries => { visible = entries[0].isIntersecting; sync(); });
            observer.observe(svg);
        }
        svgPlayers.add(player);
        sync();
    } catch (error) { stop(); throw error; }
    function draw(now) {
        frame = 0;
        if (!svg.isConnected) { stop(); return; }
        if (previous && now - previous < 40) { sync(); return; }
        try {
            const rect = svg.getBoundingClientRect();
            if (rect.width > 0 && rect.height > 0 && renderer.isReady()) {
                const ratio = Math.min(devicePixelRatio, 2048 / Math.max(rect.width, rect.height));
                const width = Math.max(1, Math.round(rect.width * ratio)), height = Math.max(1, Math.round(rect.height * ratio));
                let dirty = !previous || canvas.width !== width || canvas.height !== height;
                if (canvas.width !== width || canvas.height !== height) {
                    canvas.width = width; canvas.height = height;
                    renderer.resize(width, height);
                }
                if (!fillsHost) {
                    const parent = host.getBoundingClientRect();
                    canvas.style.left = (rect.left - parent.left + host.scrollLeft) + 'px';
                    canvas.style.top = (rect.top - parent.top + host.scrollTop) + 'px';
                    canvas.style.width = rect.width + 'px';
                    canvas.style.height = rect.height + 'px';
                }
                for (const {clock, drawing, props, last} of clocks) {
                    const style = getComputedStyle(clock);
                    for (const key of props) {
                        const value = style.getPropertyValue(key);
                        if (!value || last.get(key) === value) continue;
                        last.set(key, value);
                        dirty = true;
                        if (key === 'd') {
                            const path = /^path\(["'](.*)["']\)$/.exec(value);
                            if (path) drawing.pathParser = new lib.PathParser(path[1]);
                        } else {
                            drawing.getStyle(key, true, true).setValue(value === 'none' && key === 'transform' ? '' : value);
                        }
                    }
                }
                for (const animation of renderer.screen.animations) {
                    if (animation.update(previous ? Math.min(now - previous, 250) : 0)) dirty = true;
                }
                if (dirty) renderer.screen.render(renderer.documentElement, true, false);
                svg.style.opacity = '0';
            }
            previous = now;
            sync();
        } catch (error) { stop(); console.error('SVG animation:', error); }
    }
}
function playChartSvg(svg) {
    startSvgPlayback(svg).catch(error => console.error('SVG animation:', error));
}
