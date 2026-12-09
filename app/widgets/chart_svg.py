"""在消息卡片中把已布局的图表序列化为可独立显示的 SVG。"""

import json
from functools import cache
from pathlib import Path

from app.utils.design_tokens import Animations


@cache
def _svg_motion_assets():
    web = Path(__file__).resolve().parents[1] / "resources/web"
    return (web / "servo-svg-motion.js").read_text(encoding="utf-8"), (web / "vendor/canvg.min.js").as_uri()


def svg_motion_script(motion_enabled: bool | None = None) -> str:
    if motion_enabled is None:
        motion_enabled = Animations.motion_enabled()
    script, url = _svg_motion_assets()
    return f"const svgCanvasUrl={json.dumps(url)}, svgMotionEnabled={json.dumps(motion_enabled)};\n" + script


SVG_LABEL_SCRIPT = r"""
// 由宿主用系统字体排版。只替换可见字形，保留原始 SVG 的布局、动画和导出图源。
function _labelsForOutlining(svg) {
    if (!svg || !svg.querySelector('text')) return null;
    const copy = svg.cloneNode(true);
    const labels = [...copy.querySelectorAll('text')];
    labels.forEach((label, i) => { label.id = 'dfx-outline-label-' + i; });
    copy.style.removeProperty('width');
    copy.style.removeProperty('height');
    copy.style.removeProperty('transform');
    copy.removeAttribute('xmlns');
    return new XMLSerializer().serializeToString(copy);
}
function _applyLabelOutlines(svg, data) {
    if (!svg) return;
    const xml = new TextDecoder().decode(Uint8Array.from(atob(data), c => c.charCodeAt(0)));
    const outlined = new DOMParser().parseFromString(xml, 'image/svg+xml');
    [...svg.querySelectorAll('text')].forEach((label, i) => {
        const glyphs = outlined.getElementById('dfx-outline-label-' + i);
        if (!glyphs || !glyphs.querySelector('path')) return;
        const group = document.importNode(glyphs, true);
        group.removeAttribute('id');
        group.setAttribute('data-dfx-glyphs', '');
        for (const key of ['class', 'transform', 'opacity', 'visibility', 'clip-path', 'mask', 'filter']) {
            if (label.hasAttribute(key)) group.setAttribute(key, label.getAttribute(key));
        }
        for (const key of ['transform', 'transform-origin', 'animation', 'opacity', 'visibility']) {
            if (label.style.getPropertyValue(key)) group.style.setProperty(key, label.style.getPropertyValue(key));
        }
        label.after(group);
        label.setAttribute('data-dfx-outlined', '');
    });
}
function _clearLabelOutlines(svg) {
    svg.querySelectorAll('[data-dfx-glyphs]').forEach(g => g.remove());
    svg.querySelectorAll('[data-dfx-outlined]').forEach(t => t.removeAttribute('data-dfx-outlined'));
}
"""

CHART_SVG_SCRIPT = SVG_LABEL_SCRIPT + r"""
// Servo 的 SVG 光栅器与 HTML 样式计算分开。先在该图范围内计算样式，
// 再把具体值写回原图；源文件和主题切换仍使用作者的声明。
let _svgScopeId = 0;
function _resolveWidgetSvg(svg) {
    svg._stopPlayback?.();
    _clearLabelOutlines(svg);
    const nodes = [svg, ...svg.querySelectorAll('*')];
    if (!svg._chartStyles) {
        svg._chartSource = svg.outerHTML;
        svg._chartStyles = nodes.map(el => el.getAttribute('style'));
    } else {
        nodes.forEach((el, i) => {
            const original = svg._chartStyles[i];
            if (original == null) el.removeAttribute('style');
            else el.setAttribute('style', original);
        });
    }
    const scope = 'dfx-svg-' + (++_svgScopeId);
    const host = svg.parentElement;
    host.setAttribute('data-svg-scope', scope);
    const css = document.createElement('style');
    document.head.prepend(css);
    try {
        // 表现属性的优先级为零。将含变量的表现属性交给 HTML CSS 级联求值。
        nodes.forEach((el,i) => {
            if (el.namespaceURI !== svg.namespaceURI) return;
            for (const a of el.attributes) {
                if (!/^(fill|stroke|color|stop-color|stroke-width|font-size|opacity|fill-opacity|stroke-opacity)$/.test(a.name) ||
                    !a.value.includes('var(')) continue;
                el.setAttribute('data-svg-paint', i);
                const index = css.sheet.insertRule(':where([data-svg-scope="'+scope+'"] [data-svg-paint="'+i+'"]) {}',
                                                   css.sheet.cssRules.length);
                css.sheet.cssRules[index].style.setProperty(a.name, a.value);
            }
        });
        for (const embedded of svg.querySelectorAll('style')) {
            const sheet = new CSSStyleSheet();
            sheet.replaceSync(embedded.textContent);
            for (const rule of sheet.cssRules) {
                if (!rule.selectorText || !rule.style) continue;
                const selector = rule.selectorText.replace(/:root\b/g, 'svg');
                const index = css.sheet.insertRule(':where([data-svg-scope="'+scope+'"]) :is('+selector+') {}',
                                                   css.sheet.cssRules.length);
                const scoped = css.sheet.cssRules[index].style;
                for (let i = 0; i < rule.style.length; i++) {
                    const key = rule.style.item(i);
                    scoped.setProperty(key, rule.style.getPropertyValue(key), rule.style.getPropertyPriority(key));
                }
            }
        }
        const clone = _chartSvgClone(svg, false);
        [clone, ...clone.querySelectorAll('*')].forEach((copy,i) => {
            if (nodes[i]?.localName === copy.localName && copy.hasAttribute('style'))
                nodes[i].setAttribute('style', copy.getAttribute('style'));
        });
    } finally {
        css.remove();
        host.removeAttribute('data-svg-scope');
        nodes.forEach(el => el.removeAttribute('data-svg-paint'));
    }
    const labels = _labelsForOutlining(svg);
    if (labels) {
        svg.setAttribute('data-label-request', String(_svgScopeId));
        console.log('pywebview_action:outline_widget:' + _svgScopeId + ':' + _b64EncodeUtf8(labels));
    }
    playChartSvg(svg);
}
function _chartSvgClone(svg, convertLabels = true) {
    const ns = 'http://www.w3.org/2000/svg';
    const clone = svg.cloneNode(true);
    const originals = [svg, ...svg.querySelectorAll('*')];
    const copies = [clone, ...clone.querySelectorAll('*')];
    const paint = ['color', 'fill', 'fill-opacity', 'fill-rule', 'stroke', 'stroke-width',
        'stroke-opacity', 'stroke-dasharray', 'stroke-dashoffset', 'stroke-linecap',
        'stroke-linejoin', 'opacity', 'marker-start', 'marker-mid', 'marker-end',
        'stop-color', 'stop-opacity', 'font-size', 'font-weight', 'font-style',
        'text-anchor', 'dominant-baseline', 'visibility'];
    const defaults = {
        'fill-opacity': '1', 'fill-rule': 'nonzero', 'stroke-opacity': '1', 'stroke-width': '1px',
        'stroke-dasharray': 'none', 'stroke-dashoffset': '0px', 'stroke-linecap': 'butt',
        'stroke-linejoin': 'miter', opacity: '1', 'marker-start': 'none', 'marker-mid': 'none',
        'marker-end': 'none', 'stop-opacity': '1', 'font-weight': '400', 'font-style': 'normal',
        'text-anchor': 'start', 'dominant-baseline': 'auto', visibility: 'visible', display: 'inline'
    };
    function family(style, text) {
        // usvg 按所选字族排版，通用西文字族的逐字回退可能缺少汉字。
        if (!/[\u3400-\u9fff\uf900-\ufaff]/.test(text)) return style.fontFamily;
        return '"Microsoft YaHei", "微软雅黑", "PingFang SC", "Noto Sans CJK SC", ' + style.fontFamily;
    }
    function localReference(value) {
        // 某些浏览器把同文档的 marker 和渐变引用展开成带页面地址的 URL。
        return value.replace(/url\(["']?([^)"']+)["']?\)/g, function(original, href) {
            if (href[0] === '#') return 'url(' + href + ')';
            try {
                const url = new URL(href, document.baseURI);
                if (url.hash && url.href.split('#')[0] === location.href.split('#')[0])
                    return 'url(' + url.hash + ')';
            } catch (_) {}
            return original;
        });
    }
    function copyLabel(original, copy) {
        let root = original, probe = null, toSvg;
        const matrix = original.getScreenCTM?.();
        if (matrix && original.getBoundingClientRect().width > 0) {
            const inverse = matrix.inverse();
            toSvg = (x, y) => new DOMPoint(x, y).matrixTransform(inverse);
        } else {
            // Servo 未给 foreignObject 建 HTML 布局盒。用相同尺寸的普通 HTML 盒测量文字换行。
            const width = parseFloat(original.getAttribute('width'));
            const height = parseFloat(original.getAttribute('height'));
            if (!(width > 0 && height > 0)) return;
            probe = document.createElement('div');
            probe.style.cssText = 'position:fixed;left:0;top:0;visibility:hidden;pointer-events:none;';
            probe.style.width = width + 'px';
            probe.style.height = height + 'px';
            for (const child of original.childNodes) probe.appendChild(child.cloneNode(true));
            document.body.appendChild(probe);
            const dest = probe.querySelectorAll('*');
            original.querySelectorAll('*').forEach((el, i) => {
                const style = getComputedStyle(el);
                for (const key of ['color','font-family','font-size','font-style','font-weight','line-height',
                                   'text-align','white-space','align-items','justify-content','display'])
                    dest[i].style.setProperty(key, style.getPropertyValue(key));
            });
            // Servo 的文本节点 Range 可能没有矩形，元素 Range 则能取得真实行盒。
            const textNodes = [];
            const iter = document.createTreeWalker(probe, NodeFilter.SHOW_TEXT);
            while (iter.nextNode()) if (iter.currentNode.textContent.trim()) textNodes.push(iter.currentNode);
            for (const node of textNodes) {
                const span = document.createElement('span');
                node.replaceWith(span);
                span.appendChild(node);
            }
            const box = probe.getBoundingClientRect();
            const left = parseFloat(original.getAttribute('x')) || 0;
            const top = parseFloat(original.getAttribute('y')) || 0;
            toSvg = (x, y) => ({x: left + x - box.left, y: top + y - box.top});
            root = probe;
        }
        const group = document.createElementNS(ns, 'g');
        if (original.hasAttribute('transform')) group.setAttribute('transform', original.getAttribute('transform'));
        const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
        const range = document.createRange();
        // HTML 标签的换行、对齐与字号取自聊天卡中已完成的布局。
        while (walker.nextNode()) {
            const node = walker.currentNode;
            if (!node.textContent.trim()) continue;
            const style = getComputedStyle(node.parentElement);
            range.selectNodeContents(probe ? node.parentElement : node);
            let runs = [[node.textContent, range.getBoundingClientRect()]];
            if (range.getClientRects().length > 1) {
                runs = [];
                let offset = 0;
                const chars = [...node.textContent];
                let spans = null;
                if (probe) {
                    spans = chars.map(ch => {
                        const span = document.createElement('span');
                        span.textContent = ch;
                        return span;
                    });
                    node.after(...spans);
                    node.textContent = '';
                }
                for (const [index, ch] of chars.entries()) {
                    if (!spans) {
                        range.setStart(node, offset);
                        offset += ch.length;
                        range.setEnd(node, offset);
                    }
                    const rect = spans ? spans[index].getBoundingClientRect() : range.getBoundingClientRect();
                    const last = runs[runs.length - 1];
                    if (last && Math.abs(rect.top - last[1].top) < 0.5) last[0] += ch;
                    else runs.push([ch, rect]);
                }
                if (spans) {
                    for (const span of spans) span.remove();
                    node.textContent = chars.join('');
                }
            }
            for (const [value, rect] of runs) {
                if (!rect.height || !value.trim()) continue;
                const size = parseFloat(style.fontSize);
                const start = toSvg(rect.left, rect.top);
                const end = toSvg(rect.left, rect.bottom);
                const label = document.createElementNS(ns, 'text');
                label.setAttribute('x', start.x);
                label.setAttribute('y', (start.y + end.y) / 2 + size * 0.34);
                label.style.fill = style.color;
                label.style.fontFamily = family(style, value);
                label.style.fontSize = style.fontSize;
                label.style.fontWeight = style.fontWeight;
                label.style.fontStyle = style.fontStyle;
                label.style.textAnchor = 'start';
                label.textContent = value;
                group.appendChild(label);
            }
        }
        if (probe) probe.remove();
        if (group.childElementCount) copy.replaceWith(group);
    }
    originals.forEach(function(el, index) {
        if (el.namespaceURI !== ns) return;
        const copy = copies[index];
        if (el.localName === 'foreignObject') {
            // Mermaid 默认把节点和边标签放进 XHTML。仅展开图表的文字标签。
            if (convertLabels && el.closest('.label, .edgeLabel, .cluster-label') && !el.textContent.trim()) {
                copy.remove();
            } else if (convertLabels && (el.closest('.label, .edgeLabel, .cluster-label') ||
                       !el.querySelector(':not(div,span,p,b,strong,i,em,small,br,sub,sup,label)'))) {
                copyLabel(el, copy);
            }
            return;
        }
        if (!el.matches('svg,g,path,line,polyline,polygon,rect,circle,ellipse,text,tspan,use,marker,stop')) return;
        const style = getComputedStyle(el);
        const parent = el.parentElement && getComputedStyle(el.parentElement);
        for (const prop of paint) {
            const value = style.getPropertyValue(prop);
            if (!value) continue;
            if (value === defaults[prop] && parent && parent.getPropertyValue(prop) === value &&
                !copy.hasAttribute(prop) && !copy.style.getPropertyValue(prop)) continue;
            copy.style.setProperty(prop, localReference(value));
        }
        if (el.matches('text,tspan')) copy.style.fontFamily = family(style, el.textContent);
    });
    return clone;
}
function _standaloneChartSvg(svg) {
    const clone = svg._chartStyles && !svg.querySelector('foreignObject') ? svg.cloneNode(true) : _chartSvgClone(svg);
    // Servo 的 HTML 解析器可生成无命名空间的 xmlns 属性。XMLSerializer 会另外生成命名空间。
    _clearLabelOutlines(clone);
    if (svg._stopPlayback) clone.style.opacity = svg._motionSourceOpacity || '';
    clone.removeAttribute('data-label-request');
    clone.removeAttributeNS('http://www.w3.org/2000/xmlns/', 'xmlns');
    return new XMLSerializer().serializeToString(clone);
}
"""
