"""通过本机 HTTP 页面测量固定绘制量的动画回调和同步读回。"""

import json
import os
from pathlib import Path
import time

import psutil
import pytest

from tests.perf.test_servo_shared_canvas import cpu_ms, p95
from tests.widgets.test_servo_web_input import remote  # noqa: F401

pytestmark = [
    pytest.mark.perf,
    pytest.mark.skipif(not os.getenv("DRIFOX_SERVO_HOST"), reason="显式指定宿主运行 WebGL 基准"),
]


def test_webgl_animation_commands(remote, qtbot):  # noqa: F811
    view, evaluate = remote
    host = psutil.Process(int(view._process.processId()))
    assert Path(host.exe()).samefile(os.environ["DRIFOX_SERVO_HOST"])
    assert evaluate("""(() => {
        const g = scene.getContext("webgl2", {antialias:false});
        if (!g) return false;
        const program = g.createProgram();
        function attach(type, code) {
            const shader = g.createShader(type);
            g.shaderSource(shader, "#version 300 es\\n" + code);
            g.compileShader(shader);
            g.attachShader(program, shader);
        }
        attach(g.VERTEX_SHADER, `uniform mat4 m;
            void main() {
                vec2 p = vec2(gl_VertexID == 1 ? 3. : -1., gl_VertexID == 2 ? 3. : -1.);
                gl_Position = m * vec4(p, 0., 1.);
            }`);
        attach(g.FRAGMENT_SHADER, `precision highp float; uniform vec4 c;
            out vec4 color; void main(){color = c;}`);
        g.linkProgram(program);
        if (!g.getProgramParameter(program, g.LINK_STATUS)) return false;
        g.useProgram(program);
        const m = g.getUniformLocation(program, "m"), c = g.getUniformLocation(program, "c");
        const matrix = new Float32Array([1,0,0,0, 0,1,0,0, 0,0,1,0, 0,0,0,1]);
        const vao = g.createVertexArray();
        g.bindVertexArray(vao);
        g.bindBuffer(g.ELEMENT_ARRAY_BUFFER, g.createBuffer());
        g.bufferData(g.ELEMENT_ARRAY_BUFFER, new Uint16Array([0,1,2]), g.STATIC_DRAW);
        let last = 0, frames = 0, gaps = [], errors = 0;
        const pixel = new Uint8Array(4);
        window.result = null;
        window.tick = function tick() {
            const now = performance.now();
            if (last) gaps.push(now - last);
            last = now;
            const red = frames % 2;
            for (let i=0; i<800; ++i) {
                g.bindVertexArray(vao);
                g.uniformMatrix4fv(m, false, matrix);
                g.uniform4f(c, red, i === 799 ? 1 : 0, 0, 1);
                g.drawElements(g.TRIANGLES, 3, g.UNSIGNED_SHORT, 0);
            }
            g.readPixels(0,0,1,1,g.RGBA,g.UNSIGNED_BYTE,pixel);
            if (pixel[0] !== red*255 || pixel[1] !== 255 || pixel[2] || pixel[3] !== 255 ||
                g.getError() !== g.NO_ERROR) ++errors;
            if (++frames < 80) requestAnimationFrame(tick);
            else window.result = JSON.stringify({gaps, errors, frames});
        };
        return true;
    })()""")
    start = time.monotonic()
    cpu = cpu_ms(host)
    evaluate("requestAnimationFrame(tick)")
    results = []
    while time.monotonic() - start < 30:
        qtbot.wait(50)
        value = evaluate("window.result")
        if value:
            results.append(json.loads(value))
            break
    assert results
    result = results[0]
    gaps = result.pop("gaps")
    result.update(host_ms=cpu_ms(host) - cpu, elapsed_ms=round((time.monotonic() - start) * 1000), p95_ms=p95(gaps))
    print("WEBGL_RESULT", json.dumps(result), flush=True)
    assert result["frames"] == 80 and len(gaps) == 79
    assert result["errors"] == 0
