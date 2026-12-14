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
    const defaultThickness = 10;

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
        schedule();
    }

    function createTrack(vertical) {
        const rail = document.createElement("div");
        const thumb = document.createElement("div");
        rail.style.cssText = "position:absolute;display:none;pointer-events:auto;background:rgba(128,128,128,.18);border-radius:6px;user-select:none;";
        thumb.style.cssText = "position:absolute;box-sizing:border-box;background:#777f8b;border:1px solid rgba(255,255,255,.7);border-radius:6px;";
        rail.appendChild(thumb);
        shadow.appendChild(rail);
        const bar = {rail, thumb, vertical, target: null, start: 0, travel: 0, range: 0, offset: 0};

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

    function sync(bar, target, box, corner) {
        const {vertical, rail, thumb} = bar;
        const config = targetStyle(target);
        const thickness = config.thickness;
        const range = vertical ? target.scrollHeight - target.clientHeight : target.scrollWidth - target.clientWidth;
        const length = (vertical ? box.bottom - box.top : box.right - box.left) - (corner ? thickness : 0);
        if (length <= thickness || range < 1) return hide(bar);
        const page = vertical ? target.clientHeight : target.clientWidth;
        const size = Math.min(length, Math.max(24, length * page / (page + range)));
        const pos = vertical ? target.scrollTop : target.scrollLeft;
        Object.assign(bar, {
            target,
            range,
            travel: length - size,
            start: vertical ? box.top : box.left,
            thickness,
            inset: Math.min(config.inset, Math.max(0, (thickness - 2) / 2))
        });
        bar.offset = Math.max(0, Math.min(bar.travel, bar.travel * pos / range));
        Object.assign(rail.style, {
            display: "block", left: (vertical ? box.right - thickness : box.left) + "px",
            top: (vertical ? box.top : box.bottom - thickness) + "px",
            width: (vertical ? thickness : length) + "px", height: (vertical ? length : thickness) + "px",
            background: config.track, borderRadius: config.radius + "px", opacity: String(config.opacity)
        });
        Object.assign(thumb.style, {
            left: (vertical ? bar.inset : bar.offset) + "px", top: (vertical ? bar.offset : bar.inset) + "px",
            width: (vertical ? thickness - bar.inset * 2 : size) + "px",
            height: (vertical ? size : thickness - bar.inset * 2) + "px",
            background: config.thumb,
            border: config.borderWidth + "px solid " + config.border,
            borderRadius: config.radius + "px"
        });
    }

    function hide(bar) {
        bar.target = null;
        bar.rail.style.display = "none";
        if (dragging?.bar === bar) dragging = null;
    }

    function axes(element, page) {
        const style = getComputedStyle(element);
        const body = page && element === root && style.overflow === "visible" ? getComputedStyle(document.body) : null;
        if (style.scrollbarWidth === "none") return [false, false];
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
        bars.forEach((bar, index) => visible[index] ? sync(bar, target, box, visible[1-index]) : hide(bar));
    }

    function schedule() {
        if (scheduled) return;
        scheduled = true;
        requestAnimationFrame(() => {
            scheduled = false;
            update(pageBars, document.scrollingElement, true);
            update(innerBars, hovered, false);
        });
    }

    const observer = new ResizeObserver(schedule);
    observer.observe(root);
    observer.observe(document.body);
    // 定高容器追加内容时，自身的边框尺寸不变；合并同一帧内的 DOM 变更。
    new MutationObserver(() => {
        if (hovered || !root.classList.contains("dfx-full-card")) schedule();
    }).observe(document.body, {subtree: true, childList: true, characterData: true});
    function selectTarget(element) {
        if (dragging || element === host) return;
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

    document.addEventListener("mouseover", e => selectTarget(e.target), true);
    document.addEventListener("focusin", e => selectTarget(e.target), true);
    document.addEventListener("scroll", schedule, true);
    document.addEventListener("drifox-scrollbar-refresh", schedule);
    window.addEventListener("scroll", schedule);
    window.addEventListener("resize", schedule);
    window.addEventListener("mousemove", event => {
        if (!dragging) return;
        const {bar, grab} = dragging;
        if (!bar.travel) return;
        const point = bar.vertical ? event.clientY : event.clientX;
        setScroll(bar.target, bar.vertical, (point - bar.start - grab) * bar.range / bar.travel);
        event.preventDefault();
        event.stopPropagation();
    }, true);
    window.addEventListener("mouseup", () => { dragging = null; }, true);
    window.addEventListener("blur", () => { dragging = null; });
    schedule();
})();
