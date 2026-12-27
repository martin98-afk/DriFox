// Mermaid 在离屏 SVG 中测量节点。Servo 0.8 尚未实现 SVGGraphicsElement.getBBox。
(() => {
    const svgNS = 'http://www.w3.org/2000/svg';
    const sample = document.createElementNS(svgNS, 'text');
    if (typeof sample.getBBox === 'function') return;
    const ctx = document.createElement('canvas').getContext('2d');
    const n = (el, key) => parseFloat(el.getAttribute(key)) || 0;
    const box = (x, y, width, height) => new DOMRect(x, y, width, height);
    function union(points) {
        if (!points.length) return box(0, 0, 0, 0);
        let left = Infinity, right = -Infinity, top = Infinity, bottom = -Infinity;
        for (const [x,y] of points) {
            left = Math.min(left, x); right = Math.max(right, x);
            top = Math.min(top, y); bottom = Math.max(bottom, y);
        }
        return box(left, top, right-left, bottom-top);
    }
    function transform(el) {
        let matrix = new DOMMatrix();
        for (const match of (el.getAttribute('transform') || '').matchAll(/(matrix|translate|rotate|scale|skewX|skewY)\s*\(([^)]*)\)/g)) {
            const p = match[2].trim().split(/[ ,]+/).map(Number);
            switch (match[1]) {
                case 'matrix': matrix = matrix.multiply(new DOMMatrix(p)); break;
                case 'translate': matrix = matrix.translate(p[0], p[1] || 0); break;
                case 'scale': matrix = matrix.scale(p[0], p[1] ?? p[0]); break;
                case 'rotate':
                    matrix = matrix.translate(p[1] || 0,p[2] || 0).rotate(p[0]).translate(-p[1] || 0,-p[2] || 0);
                    break;
                case 'skewX': matrix = matrix.skewX(p[0]); break;
                case 'skewY': matrix = matrix.skewY(p[0]); break;
            }
        }
        return matrix;
    }
    function textBox(el) {
        const style = getComputedStyle(el);
        const size = parseFloat(style.fontSize) || 16;
        ctx.font = [style.fontStyle, style.fontWeight, size + 'px', style.fontFamily || 'sans-serif'].join(' ');
        const lines = Array.from(el.querySelectorAll('tspan')).filter(t => !t.children.length);
        const widths = (lines.length ? lines : [el]).map(line => ctx.measureText(line.textContent).width);
        const width = Math.max(...widths);
        const offset = style.textAnchor === 'middle' ? width / 2 : style.textAnchor === 'end' ? width : 0;
        return box(n(el,'x') - offset, n(el,'y') - size * 0.8, width, size * Math.max(1, lines.length) * 1.1);
    }
    function bounds(el) {
        switch (el.localName) {
            case 'text': case 'tspan': return textBox(el);
            case 'rect': case 'image': case 'foreignObject':
                return box(n(el,'x'), n(el,'y'), n(el,'width'), n(el,'height'));
            case 'circle': case 'ellipse': {
                const rx = n(el,'r') || n(el,'rx'), ry = n(el,'r') || n(el,'ry');
                return box(n(el,'cx')-rx, n(el,'cy')-ry, 2*rx, 2*ry);
            }
            case 'line': return union([[n(el,'x1'),n(el,'y1')],[n(el,'x2'),n(el,'y2')]]);
            case 'polygon': case 'polyline': {
                const values = (el.getAttribute('points') || '').trim().split(/[ ,]+/).map(Number);
                const points = [];
                for (let i = 1; i < values.length; i += 2) points.push([values[i-1],values[i]]);
                return union(points);
            }
            default: {
                const points = [];
                for (const child of el.children) {
                    if (child.namespaceURI !== svgNS || ['defs','style','marker','title','desc'].includes(child.localName)) continue;
                    const b = bounds(child);
                    if (!b.width && !b.height) continue;
                    const m = transform(child);
                    for (const x of [b.left,b.right]) for (const y of [b.top,b.bottom]) {
                        const p = m.transformPoint(new DOMPoint(x,y));
                        points.push([p.x,p.y]);
                    }
                }
                return union(points);
            }
        }
    }
    SVGElement.prototype.getBBox = function() { return bounds(this); };
    SVGElement.prototype.getComputedTextLength = function() { return textBox(this).width; };
})();
