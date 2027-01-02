// Servo 0.8 实现了滚动布局与输入，但没有绘制滚动条。轨道不占用正文布局。
(() => {
    const root = document.documentElement;
    if (!root || !document.body || root.querySelector(":scope > [data-drifox-scrollbars]")) return;

    const host = document.createElement("div");
    host.setAttribute("data-drifox-scrollbars", "");
    host.setAttribute("aria-hidden", "true");
    host.style.cssText = "all:initial!important;position:fixed!important;inset:0!important;pointer-events:none!important;z-index:2147483647!important;";
    const shadow = host.attachShadow({mode: "closed"});
    root.appendChild(host);

    let hovered = null;
    let dragging = null;
    let scheduled = false;
    let layoutDirty = true;    // 结构/样式/几何需重算
    let scrollIdleTimer = 0;
    const SCROLL_IDLE_MS = 120;
    const defaultThickness = 10;

    // Qt 仅在鼠标整格前预告。临时在冒泡末端接管默认动作，不拆分或重发 DOM 事件。
    const duration = 160;
    let motion = null, frame = 0, pending = 0, expiry = 0;
    function stopMotion() {
        if (frame) cancelAnimationFrame(frame);
        motion = null;
        frame = 0;
    }
    function disarm() {
        pending = 0;
        clearTimeout(expiry);
        window.removeEventListener("wheel", notch);
    }
    function interrupt() {
        disarm();
        stopMotion();
    }
    function tick() {
        frame = 0;
        const m = motion;
        if (!m || !m.node.isConnected || Math.abs(m.node.scrollTop - m.last) >= 1 || document.hidden) {
            stopMotion();
            return;
        }
        // 每格独立缓入缓出，按总目标减余程取整，丢帧不改变最终距离。
        const now = performance.now();
        while (m.steps.length && now - m.steps[0].start >= duration) m.steps.shift();
        let y = m.goal;
        for (const step of m.steps) {
            const t = (now - step.start) / duration;
            y -= step.dy * (1 - t) ** 2 * (1 + 2 * t);
        }
        y = Math.round(y);
        if (m.last !== y) {
            setScroll(m.node, true, y);
            m.last = y;
        }
        if (m.steps.length) frame = requestAnimationFrame(tick);
        else motion = null;
    }
    // Only opted-in open roots expose internal wheel targets. A composed wheel
    // bubbles once to window, after the page has had a chance to cancel it.
    const surfaces = new WeakSet();
    function wheelTarget(event) {
        return surfaces.has(event.target?.shadowRoot) ? event.composedPath()[0] : event.target;
    }
    function notch(event) {
        if (!event.isTrusted || !pending) return;
        if (!--pending) disarm();
        const dy = event.deltaY;
        if (!dy || event.deltaX || dragging || event.buttons || event.ctrlKey || event.metaKey ||
            event.altKey || event.shiftKey || event.defaultPrevented || !event.cancelable ||
            wheelTarget(event).closest?.("input,textarea,select,[contenteditable],canvas,video")) {
            stopMotion();
            return;
        }
        for (let el = wheelTarget(event); el?.nodeType === 1; el = el.parentElement) {
            const page = el === document.scrollingElement;
            if (el.scrollHeight <= el.clientHeight || !axes(el, page, true)[0]) continue;
            const style = getComputedStyle(el);
            const top = el.scrollTop, limit = el.scrollHeight - el.clientHeight;
            if (style.scrollBehavior === "smooth" || (style.scrollSnapType && style.scrollSnapType !== "none") ||
                top < 0 || style.flexDirection === "column-reverse") break;
            // Servo 的 scrollTop 保留亚像素，scrollHeight 与 clientHeight 则取整。
            if (dy > 0 ? top > limit - 1 : top <= 0) {
                if (["contain", "none"].includes(style.overscrollBehaviorY)) break;
                continue;
            }
            event.preventDefault();
            const restart = !motion || motion.node !== el || Math.abs(motion.last - top) >= 1 || (motion.goal - top) * dy <= 0;
            if (restart) {
                stopMotion();
                motion = {node:el, last:top, goal:top, steps:[]};
            }
            const goal = Math.max(0, Math.min(limit, motion.goal + dy));
            if (goal !== motion.goal) {
                motion.steps.push({dy:goal - motion.goal, start:performance.now() - (restart ? 16 : 0)});
                motion.goal = goal;
            }
            if (restart) tick();
            return;
        }
        stopMotion();
    }
    if (/*DRIFOX_NOTCH*/false) {
        window.__drifoxNotch = enabled => {
            if (!enabled) return interrupt();
            pending++;
            clearTimeout(expiry);
            expiry = setTimeout(disarm, 250);
            window.addEventListener("wheel", notch, {passive:false});
        };
        for (const type of ["blur", "resize", "mousedown", "keydown", "visibilitychange", "drifox-elastic-cancel"])
            window.addEventListener(type, interrupt, true);
    }

    // 仅本地插件界面：真正触及边界后上报一次矩形。Qt 直接平移最新画面，
    // 不逐帧写样式、重排虚拟列表或等待 Servo 的下一次页面绘制。
    let cancelEdgeOnScroll;
    if (/*DRIFOX_WHEEL*/false) {
        let current = null;
        function finish(cancel) {
            if (!current) return;
            const node = current;
            current = null;
            if (cancel) console.log("drifox-scroll-edge:[]");
            node.dispatchEvent(new Event("drifox-elastic-end"));
        }
        window.__drifoxWheelDone = () => finish(false);
        function cancel() { finish(true); }
        function wheel(event) {
            const dy = event.deltaY;
            if (!dy || dragging || event.buttons || event.ctrlKey || event.metaKey || event.altKey ||
                event.shiftKey || event.defaultPrevented || Math.abs(event.deltaX) > Math.abs(dy)) return;
            let node = null;
            for (let el = wheelTarget(event); el?.nodeType === 1 && el !== root; el = el.parentElement) {
                if (el.scrollHeight <= el.clientHeight + 1 || !axes(el, false, true)[0]) continue;
                if (dy < 0 ? el.scrollTop > 0 : el.scrollTop + el.clientHeight < el.scrollHeight - 1) return;
                if (["contain", "none"].includes(getComputedStyle(el).overscrollBehaviorY)) return;
                node = el;
            }
            const page = document.scrollingElement;
            if (node && page && axes(page, true, true)[0] &&
                (dy < 0 ? page.scrollTop > 0 : page.scrollTop + page.clientHeight < page.scrollHeight - 1)) return;
            if (!node || node.dataset.drifoxElastic === "off") return;
            if (current && current !== node) cancel();
            const style = getComputedStyle(node);
            if (style.transform !== "none" || (style.clipPath && style.clipPath !== "none")) return;
            const rect = node.getBoundingClientRect();
            const bar = innerBars[0];
            const inset = bar.visible && bar.target === node ? targetStyle(node).thickness : 0;
            if (!current) {
                current = node;
                node.dispatchEvent(new Event("drifox-elastic-start"));
            }
            console.log("drifox-scroll-edge:" + JSON.stringify([
                rect.left / innerWidth, rect.top / innerHeight,
                (rect.right - inset) / innerWidth, rect.bottom / innerHeight, dy
            ]));
        }
        window.addEventListener("wheel", wheel, {passive:true});
        cancelEdgeOnScroll = e => { if (e.target === current) cancel(); };
        window.addEventListener("scroll", cancelEdgeOnScroll, true);
        window.addEventListener("resize", cancel);
        window.addEventListener("blur", cancel);
        document.addEventListener("visibilitychange", cancel);
        document.addEventListener("mousedown", cancel, true);
        document.addEventListener("drifox-elastic-cancel", cancel);
    }

    function targetStyle(target) {
        const style = getComputedStyle(target);
        const number = (name, fallback, minimum = 0) => {
            const value = Number.parseFloat(style.getPropertyValue(name));
            return Number.isFinite(value) ? Math.max(minimum, value) : fallback;
        };
        return {
            thickness: number("--drifox-scrollbar-size", defaultThickness, 2),
            inset: number("--drifox-scrollbar-thumb-inset", 1),
            borderWidth: number("--drifox-scrollbar-thumb-border-width", 1),
            radius: number("--drifox-scrollbar-radius", 6),
            opacity: number("--drifox-scrollbar-opacity", 1),
            track: style.getPropertyValue("--drifox-scrollbar-track").trim() || "rgba(128,128,128,.18)",
            thumb: style.getPropertyValue("--drifox-scrollbar-thumb").trim() || "#777f8b",
            border: style.getPropertyValue("--drifox-scrollbar-thumb-border-color").trim() || "rgba(255,255,255,.7)"
        };
    }

    function setScroll(target, vertical, value) {
        if (target === document.scrollingElement) {
            window.scrollTo(vertical ? window.scrollX : value, vertical ? value : window.scrollY);
        } else if (vertical) {
            target.scrollTop = value;
        } else {
            target.scrollLeft = value;
        }
    }

    function createTrack(vertical) {
        const rail = document.createElement("div");
        const thumb = document.createElement("div");
        rail.style.cssText = "position:absolute;display:none;pointer-events:auto;background:rgba(128,128,128,.18);border-radius:6px;user-select:none;";
        thumb.style.cssText = "position:absolute;box-sizing:border-box;background:#777f8b;border:1px solid rgba(255,255,255,.7);border-radius:6px;";
        rail.appendChild(thumb);
        shadow.appendChild(rail);
        const bar = {rail, thumb, vertical, target: null, start: 0, travel: 0, range: 0, offset: 0,
                     visible: false, railStyle: {}, thumbStyle: {}};

        rail.addEventListener("mousedown", event => {
            if (event.button !== 0 || !bar.target) return;
            event.preventDefault();
            event.stopPropagation();
            const point = vertical ? event.clientY : event.clientX;
            if (event.target === thumb) {
                dragging = {bar, grab: point - bar.start - bar.offset};
            } else {
                const page = vertical ? bar.target.clientHeight : bar.target.clientWidth;
                const position = vertical ? bar.target.scrollTop : bar.target.scrollLeft;
                setScroll(bar.target, vertical, position + (point < bar.start + bar.offset ? -page : page));
            }
        });
        return bar;
    }

    const pageBars = [createTrack(true), createTrack(false)];
    const innerBars = [createTrack(true), createTrack(false)];

    // 仅写入变化的属性，避免重复内联样式触发样式失效。
    function applyStyle(style, cache, values) {
        for (const key in values) {
            if (cache[key] === values[key]) continue;
            cache[key] = values[key];
            style[key] = values[key];
        }
    }

    function sync(bar, target, box, corner, config) {
        const {vertical, rail, thumb} = bar;
        const thickness = config.thickness;
        const range = vertical ? target.scrollHeight - target.clientHeight : target.scrollWidth - target.clientWidth;
        const length = (vertical ? box.bottom - box.top : box.right - box.left) - (corner ? thickness : 0);
        if (length <= thickness || range < 1) return hide(bar);
        const page = vertical ? target.clientHeight : target.clientWidth;
        const size = Math.min(length, Math.max(24, length * page / (page + range)));
        const pos = vertical ? target.scrollTop : target.scrollLeft;
        Object.assign(bar, {
            target,
            visible: true,
            range,
            travel: length - size,
            start: vertical ? box.top : box.left,
            thickness,
            inset: Math.min(config.inset, Math.max(0, (thickness - 2) / 2))
        });
        followPosition(bar, pos);
        applyStyle(rail.style, bar.railStyle, {
            display: "block", left: (vertical ? box.right - thickness : box.left) + "px",
            top: (vertical ? box.top : box.bottom - thickness) + "px",
            width: (vertical ? thickness : length) + "px", height: (vertical ? length : thickness) + "px",
            background: config.track, borderRadius: config.radius + "px", opacity: String(config.opacity)
        });
        applyStyle(thumb.style, bar.thumbStyle, {
            left: (vertical ? bar.inset : 0) + "px", top: (vertical ? 0 : bar.inset) + "px",
            width: (vertical ? thickness - bar.inset * 2 : size) + "px",
            height: (vertical ? size : thickness - bar.inset * 2) + "px",
            background: config.thumb,
            border: config.borderWidth + "px solid " + config.border,
            borderRadius: config.radius + "px"
        });
    }

    function hide(bar) {
        if (dragging?.bar === bar) dragging = null;
        bar.target = null;
        bar.range = 0;
        if (!bar.visible) return;
        bar.visible = false;
        applyStyle(bar.rail.style, bar.railStyle, {display: "none"});
    }

    function followPosition(bar, position) {
        moveThumb(bar, Math.max(0, Math.min(bar.travel, bar.travel * position / bar.range)));
    }

    // 轨道几何不随每个滚轮事件变化。拖动和内容滚动共用相同的位移。
    function moveThumb(bar, offset) {
        if (offset === bar.offset) return;
        bar.offset = offset;
        const axis = bar.vertical ? "Y" : "X";
        applyStyle(bar.thumb.style, bar.thumbStyle, {transform: "translate" + axis + "(" + offset + "px)"});
    }

    function axes(element, page, input = false) {
        const style = getComputedStyle(element);
        const body = page && element === root && style.overflow === "visible" ? getComputedStyle(document.body) : null;
        if (!input && style.scrollbarWidth === "none") return [false, false];
        const permitted = value => value === "auto" || value === "scroll" || (page && value === "visible");
        return [permitted(body?.overflowY || style.overflowY) && element.scrollHeight > element.clientHeight + 1,
                permitted(body?.overflowX || style.overflowX) && element.scrollWidth > element.clientWidth + 1];
    }

    function update(bars, target, page) {
        if (!target || !target.isConnected || (page && root.classList.contains("dfx-full-card"))) {
            bars.forEach(hide);
            return;
        }
        const visible = axes(target, page);
        const rect = page ? {left: 0, top: 0, right: innerWidth, bottom: innerHeight} : target.getBoundingClientRect();
        const box = {left: Math.max(0, rect.left), top: Math.max(0, rect.top),
                     right: Math.min(innerWidth, rect.right), bottom: Math.min(innerHeight, rect.bottom)};
        if (!page) {
            for (let parent = target.parentElement; parent && parent !== root; parent = parent.parentElement) {
                const style = getComputedStyle(parent);
                if (style.overflowX === "visible" && style.overflowY === "visible") continue;
                const clip = parent.getBoundingClientRect();
                if (style.overflowX !== "visible") {
                    box.left = Math.max(box.left, clip.left);
                    box.right = Math.min(box.right, clip.right);
                }
                if (style.overflowY !== "visible") {
                    box.top = Math.max(box.top, clip.top);
                    box.bottom = Math.min(box.bottom, clip.bottom);
                }
            }
        }
        if (box.left >= box.right || box.top >= box.bottom) return bars.forEach(hide);
        const config = visible.some(Boolean) ? targetStyle(target) : null;
        bars.forEach((bar, index) => visible[index] ? sync(bar, target, box, visible[1-index], config) : hide(bar));
    }

    // A modal lives above the document overlay and makes it inert. Keep the
    // same rails and drag state, but paint them inside the active dialog.
    let modalHost = null;
    function placeInnerBars() {
        const dialog = hovered?.isConnected && surfaces.has(hovered.getRootNode())
            ? hovered.closest("dialog[open]") : null;
        if ((modalHost?.parentElement ?? null) === dialog) return;
        modalHost?.remove();
        modalHost = dialog ? host.cloneNode(false) : null;
        const layer = modalHost ? modalHost.attachShadow({mode: "closed"}) : shadow;
        if (modalHost) dialog.appendChild(modalHost);
        for (const bar of innerBars) layer.appendChild(bar.rail);
    }

    function flush() {
        scheduled = false;
        // 虚拟列表滚动时会频繁增删行。等手势结束再测轨道尺寸和祖先裁剪。
        if (dragging || scrollIdleTimer) return;
        if (!layoutDirty) return;
        layoutDirty = false;
        update(pageBars, document.scrollingElement, true);
        placeInnerBars();
        update(innerBars, hovered, false);
    }

    function schedule() {
        layoutDirty = true;
        if (scheduled || scrollIdleTimer || dragging) return;
        scheduled = true;
        requestAnimationFrame(flush);
    }

    function onScroll(event) {
        if (dragging) return;
        // 在捕获阶段读取真实位置，避免页面自己的滚动监听器更新虚拟列表后再测量。
        // 仅处理本次滚动的可见轴，先读完两轴再写样式。禁止用滚轮增量猜测位置。
        const page = event.target === document || event.target === window;
        const target = page ? document.scrollingElement : event.target;
        const [vertical, horizontal] = page ? pageBars : innerBars;
        const y = vertical.visible && vertical.target === target ? target.scrollTop : null;
        const x = horizontal.visible && horizontal.target === target ? target.scrollLeft : null;
        if (y !== null) followPosition(vertical, y);
        if (x !== null) followPosition(horizontal, x);
        window.clearTimeout(scrollIdleTimer);
        scrollIdleTimer = window.setTimeout(() => {
            scrollIdleTimer = 0;
            schedule();
        }, SCROLL_IDLE_MS);
    }

    function endDrag() {
        if (!dragging) return;
        dragging = null;
        schedule();
    }

    const observer = new ResizeObserver(schedule);
    observer.observe(root);
    observer.observe(document.body);
    // 定高容器追加内容时，自身的边框尺寸不变；合并同一帧内的 DOM 变更。
    // 观察整个文档（含 head 里的 #theme）使换肤改写主题样式也能刷新滚动条配色。
    const changes = new MutationObserver(() => {
        if (hovered || !root.classList.contains("dfx-full-card")) schedule();
    });
    const options = {subtree: true, childList: true, characterData: true};
    changes.observe(root, options);
    function selectTarget(element) {
        if (dragging || element === host || element === modalHost) return;
        while (element && element !== root && element !== document.scrollingElement) {
            if (axes(element, false).some(Boolean)) break;
            element = element.parentElement;
        }
        if (element === root || element === document.scrollingElement) element = null;
        if (element === hovered) return;
        if (hovered && hovered !== document.body) observer.unobserve(hovered);
        hovered = element;
        if (hovered) observer.observe(hovered);
        schedule();
    }

    function trackTarget(event) {
        if (!surfaces.has(event.target.shadowRoot)) selectTarget(event.target);
    }
    // scroll is non-composed. Moving between two children of the same host
    // also produces no mouseover outside its shadow tree.
    function bindSurface(element) {
        const surface = element.shadowRoot;
        if (!surface || surfaces.has(surface)) return;
        surfaces.add(surface);
        changes.observe(surface, {...options, attributeFilter: ["open"]});
        surface.addEventListener("mouseover", trackTarget, true);
        surface.addEventListener("focusin", trackTarget, true);
        surface.addEventListener("scroll", onScroll, true);
        // Pagination moved the coordinate origin, not the reading position.
        // Carry only the remaining distance, without restarting the steps.
        surface.addEventListener("drifox-scroll-anchor", event => {
            if (motion?.node !== event.target || !Number.isFinite(event.detail) ||
                Math.abs(motion.last - event.detail) >= 1) return;
            const top = event.target.scrollTop;
            motion.goal += top - motion.last;
            motion.last = top;
        }, true);
        if (cancelEdgeOnScroll) surface.addEventListener("scroll", cancelEdgeOnScroll, true);
    }
    document.addEventListener("drifox-scroll-surface", e => bindSurface(e.target));
    document.querySelectorAll("[data-drifox-scroll-surface]").forEach(bindSurface);
    document.addEventListener("mouseover", trackTarget, true);
    document.addEventListener("focusin", trackTarget, true);
    window.addEventListener("scroll", onScroll, true);
    document.addEventListener("drifox-scrollbar-refresh", schedule);
    window.addEventListener("resize", schedule);
    window.addEventListener("mousemove", event => {
        if (!dragging) return;
        const {bar, grab} = dragging;
        if (!bar.travel) return;
        const point = bar.vertical ? event.clientY : event.clientX;
        const offset = Math.max(0, Math.min(bar.travel, point - bar.start - grab));
        moveThumb(bar, offset);
        setScroll(bar.target, bar.vertical, offset * bar.range / bar.travel);
        event.preventDefault();
        event.stopPropagation();
    }, true);
    window.addEventListener("mouseup", endDrag, true);
    window.addEventListener("blur", endDrag);
    schedule();
})();
