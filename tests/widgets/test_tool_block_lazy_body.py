"""工具块 body 懒注入（lazy_body / body_only）回归。

背景：折叠只是 `.cm-collapsible__body{height:0}` 的视觉隐藏，内容照样进 DOM。
工具块 body 是 DOM 内存大头（pygments 高亮实测膨胀 12.7 倍：12KB diff →
154KB HTML + 3200 个 span）。lazy_body 让不可见的块 body 只留空占位，
展开时由 viewer 从渲染源反查该块、以 body_only 重渲染后注入。
"""

import pytest

from plugins.qt_frontend.widgets.card_render_core import (
    _inject_tool_blocks,
    _render_tool_block_content,
    find_tool_segment_by_call_id,
    _render_markdown_to_html_cached,
)
from plugins.qt_frontend.widgets.render_helpers import render_tool_block

_DIFF = "\n".join(
    ["--- a/x.py", "+++ b/x.py"]
    + [f"@@ -{i},5 +{i},6 @@\n ctx_a_{i}\n- old_{i}\n+ new_{i}\n ctx_b_{i}" for i in range(20)]
)
_RESULT = "RESULT_MARKER " + "x" * 400
_SMALL_DIFF = "--- a/x.py\n+++ b/x.py\n@@ -1,2 +1,3 @@\n ctx\n-old\n+new\n"


def test_nested_completion_loads_only_requested_body(tmp_path):
    import base64
    import json
    import shutil
    import subprocess
    from pathlib import Path

    from bs4 import BeautifulSoup
    from tests.widgets.test_tool_block_open_path import TestSkeletonWiring

    browser = shutil.which("chromium") or shutil.which("google-chrome") or Path(
        "C:/Program Files/Google/Chrome/Application/chrome.exe"
    )
    if not Path(browser).is_file():
        pytest.skip("需无界面 Chromium")
    shells = []
    for i in range(12):
        tid = f"nested-{i}"
        segment = f"<tool>\nname: edit\nargs: {{}}\nresult: ok\ndiff:\n{_DIFF}\nsuccess: true\ntool_call_id: {tid}\n</tool>"
        shells.append(_render_tool_block_content(segment, compact=True, lazy_body=True))
    body = _block_html(body_only=True)
    payload = base64.b64encode(body.encode()).decode()
    probe = """
    <script>
    const calls = [];
    console.log = msg => { if (String(msg).startsWith('pywebview_action:tool_body:')) calls.push(msg); };
    const panel = document.createElement('div');
    panel.className = 'dfx-group-body';
    document.getElementById('content-placeholder').appendChild(panel);
    panel.innerHTML = SHELLS;
    panel.appendChild(panel.children[7].cloneNode(true));
    _requestLazyToolBodiesIn(panel);
    const matches = panel.querySelectorAll('.tool-block[data-tool-call-id="nested-7"]');
    const duplicate = matches[0], block = matches[1], btn = block.querySelector('button');
    btn.click(); btn.click();
    _fillToolBody('nested-7', PAYLOAD);
    const detail = block.querySelector('.cm-collapsible__body');
    const closed = detail.offsetHeight === 0;
    btn.click();
    // --dump-dom 在首个动画帧前同步读取。推进真实折叠动画到终帧，再核对展开高度。
    if (detail.hasAttribute('data-fold-motion')) stepFolds(performance.now() + 1000);
    const output = document.createElement('output');
    output.id = 'observed';
    output.textContent = JSON.stringify([calls, closed, detail.offsetHeight > 0,
        !!detail.querySelector('.tool-diff-inline'), panel.querySelectorAll('[data-lazy-body]').length,
        panel.querySelectorAll('.tool-state-pill, .tool-content-pill').length,
        !!duplicate.querySelector('.tool-diff-inline'), !!block.querySelector('.tool-diff-inline')]);
    document.body.appendChild(output);
    </script>
    """.replace("SHELLS", json.dumps("".join(shells))).replace("PAYLOAD", json.dumps(payload))
    page = tmp_path / "nested.html"
    prefix, end, suffix = TestSkeletonWiring._skeleton_html().rpartition("</body>")
    page.write_bytes((prefix + probe + end + suffix).encode())
    run = subprocess.run(
        [str(browser), "--headless", "--disable-gpu", "--disable-background-networking",
         f"--user-data-dir={tmp_path / 'profile'}", "--dump-dom", page.as_uri()],
        capture_output=True, timeout=25, check=True,
    )
    observed = BeautifulSoup(run.stdout, "html.parser").select_one("#observed")
    assert observed and json.loads(observed.get_text()) == [
        ["pywebview_action:tool_body:nested-7"], True, True, True, 12, 0, False, True,
    ]


def _block_html(**kwargs):
    return render_tool_block(
        "edit",
        {"path": "a.py"},
        _RESULT,
        True,
        tool_call_id="tc1",
        diff=_DIFF,
        **kwargs,
    )


class TestRenderToolBlockLazy:
    def test_lazy_body_has_no_payload(self):
        """折叠态懒占位：不含结果原文、不含 diff 高亮节点。"""
        html = _block_html(collapsed=True, lazy_body=True)
        assert 'data-lazy-body="1"' in html
        assert "RESULT_MARKER" not in html
        assert "tool-diff-inline" not in html
        assert 'data-tool-call-id="tc1"' in html

    def test_lazy_body_much_smaller(self):
        """折叠态只留空占位，body 内容（diff 高亮）不构造——体积差就是省下的部分。"""
        shell = _block_html(collapsed=True, lazy_body=True)
        content = _block_html(collapsed=True, body_only=True)
        assert len(shell) * 3 < len(content)

    def test_collapsed_always_lazy_without_flag(self):
        """折叠态不依赖 lazy_body 参数：原始模式（lazy_body=False）同样不构造 body。"""
        html = _block_html(collapsed=True)
        assert 'data-lazy-body="1"' in html
        assert "RESULT_MARKER" not in html
        assert "tool-diff-inline" not in html

    def test_no_collapse_is_also_lazy(self, monkeypatch):
        """无折叠态块（render_mode=expand）同样懒化：工具区折叠时也不可见。"""
        from plugins.tool_runtime.toolkit.registry import ToolRegistry

        monkeypatch.setattr(ToolRegistry.get_instance(), "get_render_mode", lambda _name: "expand")
        html = render_tool_block(
            "edit",
            {"path": "a.py"},
            _RESULT,
            True,
            collapsed=False,
            tool_call_id="tc1",
            diff=_DIFF,
            lazy_body=True,
        )
        assert 'data-lazy-body="1"' in html
        assert "tool-block--no-collapse" in html
        assert 'class="tool-block__body"' in html
        assert "RESULT_MARKER" not in html
        assert "tool-diff-inline" not in html

    def test_no_tool_call_id_not_lazy(self):
        """无 tool_call_id 无法反查源文本 → 不懒化（否则展开后空白）。"""
        html = render_tool_block("edit", {"path": "a.py"}, _RESULT, True, collapsed=True, lazy_body=True)
        assert 'data-lazy-body="1"' not in html
        assert "RESULT_MARKER" in html or "tool-diff-inline" in html

    def test_body_only_matches_expanded_body(self):
        """body_only 产出 = 展开态的工具块内容（供注入回填）。"""
        body = render_tool_block(
            "edit", {"path": "a.py"}, None, True,
            collapsed=False, tool_call_id="tc1", diff=_SMALL_DIFF, body_only=True,
        )
        full = render_tool_block(
            "edit", {"path": "a.py"}, None, True,
            collapsed=False, tool_call_id="tc1", diff=_SMALL_DIFF,
        )
        assert "tool-diff-inline" in body
        assert "<button" not in body  # 只有内容，不含 header/折叠壳
        assert len(body) < len(full)

    def test_lazy_key_matches_full_key(self):
        """懒占位与完整块的 data-block-key 一致（展开态跨重渲染保持）。"""
        import re

        full = _block_html(collapsed=True)
        lazy = _block_html(collapsed=True, lazy_body=True)
        pat = r'data-block-key="([^"]+)"'
        assert re.search(pat, full).group(1) == re.search(pat, lazy).group(1)


class TestFindToolSegment:
    _MD = (
        "正文\n\n<tool>\nname: bash\nargs: {}\nresult: hello\nsuccess: true\ntool_call_id: t-1\n</tool>\n\n"
        "尾部\n\n<tool>\nname: read\nargs: {}\nresult: world\nsuccess: true\ntool_call_id: t-2\n</tool>"
    )

    def test_find_by_id(self):
        seg = find_tool_segment_by_call_id(self._MD, "t-2")
        assert seg is not None and "world" in seg
        assert "hello" not in seg

    def test_id_in_result_or_replaced_field_is_not_the_target(self):
        first = "<tool>\nname: probe\nresult: t-2\ntool_call_id: t-2\ntool_call_id: t-1\n</tool>"
        second = "<tool>\r\nname: probe\r\nresult: ok\r\ntool_call_id: t-2\r\n</tool>"
        assert find_tool_segment_by_call_id(first, "t-2") is None
        assert find_tool_segment_by_call_id(first + second, "t-2") == second

    def test_missing_id(self):
        assert find_tool_segment_by_call_id(self._MD, "nope") is None

    def test_fence_content_not_matched(self):
        """代码块里的 <tool> 示例是假块，不得被反查命中。"""
        md = "```text\n<tool>\nname: bash\nresult: fake\nsuccess: true\ntool_call_id: t-9\n</tool>\n```"
        assert find_tool_segment_by_call_id(md, "t-9") is None


class TestRenderChainLazy:
    def test_inject_tool_blocks_lazy(self):
        md = "<tool>\nname: bash\nargs: {}\nresult: hello\nsuccess: true\ntool_call_id: t-3\n</tool>"
        html = _inject_tool_blocks(md, True, compact=True, lazy_body=True)
        assert 'data-lazy-body="1"' in html
        assert "hello" not in html

    def test_cached_render_lazy_vs_full(self):
        """整条 markdown 渲染链：折叠块（compact）一律空占位，lazy_body 参数不再改变产物。"""
        md = "\n\n".join(
            f"<tool>\nname: edit\nargs: {{\"path\": \"f{i}.py\"}}\nresult: r{i}\n"
            f"diff:\n{_DIFF}\nsuccess: true\ntool_call_id: t-{i}\n</tool>"
            for i in range(6)
        )
        full = _render_markdown_to_html_cached(md, compact=True, lazy_body=False)
        lazy = _render_markdown_to_html_cached(md, compact=True, lazy_body=True)
        assert "tool-diff-inline" not in full
        assert full == lazy

    def test_body_only_via_segment(self):
        """展开链路：从渲染源反查段 → body_only 重渲染得到完整内容。"""
        seg = find_tool_segment_by_call_id(
            "<tool>\nname: edit\nargs: {}\nresult: x\ndiff:\n" + _DIFF + "\nsuccess: true\ntool_call_id: t-7\n</tool>",
            "t-7",
        )
        body = _render_tool_block_content.__wrapped__(seg, compact=True, body_only=True)
        assert "tool-diff-inline" in body


class TestWiringGuards:
    """信号链路必须跨过 Page/Viewer 类边界。

    console 分发在 ConsoleMonitorPage（Page）上，而渲染源（_markdown_text、
    工具 markdown 缓存）在 CodeWebViewer（Viewer）上。直接在 Page 里调
    Viewer 的方法 = AttributeError 被 except 吞掉 → 点开无任何反应。
    """

    def test_page_has_tool_body_signal(self):
        from plugins.qt_frontend.widgets.card_viewers import ConsoleMonitorPage

        assert hasattr(ConsoleMonitorPage, "toolBodyRequested")

    def test_viewer_has_serve_tool_body(self):
        from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer

        assert callable(getattr(CodeWebViewer, "_serve_tool_body", None))

    def test_fill_tool_body_prefers_requested_duplicate(self):
        """同一工具在两个容器短暂各有一份时，回填点击的懒节点。"""
        from tests.widgets.test_tool_block_open_path import TestSkeletonWiring

        src = TestSkeletonWiring._skeleton_html()
        request_start = src.find("window._requestToolBodyFor = function")
        request_end = src.find("window._requestLazyToolBodiesIn", request_start)
        request = src[request_start:request_end]
        start = src.find("window._fillToolBody = function")
        end = src.find("// 折叠动画期间暂停高度报告", start)
        body = src[start:end]
        assert "_toolBodyRequestNodes.set(cid, block)" in request
        assert "var requested = _toolBodyRequestNodes.get(callId)" in body
        requested = body.find("if (requested && requested.isConnected")
        selected = body.find("block = requested", requested)
        tagged = body.find("nodes[i].dataset.lazyLoading === '1'", selected)
        fallback = body.find("if (!block) for (var i = 0; i < nodes.length; i++)", tagged)
        assert 0 <= requested < selected < tagged < fallback


class TestContentToMarkdownSlim:
    def test_inline_tool_payload_omitted(self):
        """inline 形态（read 类）的 result/diff/echarts 不进渲染源 markdown。"""
        from plugins.conversation_engine.core.conversation.message_content import content_to_markdown
        from plugins.tool_runtime.toolkit.registry import ToolRegistry

        reg = ToolRegistry.get_instance()
        try:
            if reg.get_render_mode("read") != "inline":
                pytest.skip("registry 未加载 read 工具（插件未注册）")
        except Exception:
            pytest.skip("registry 不可用")

        md = content_to_markdown(
            [
                {
                    "type": "tool_result",
                    "name": "read",
                    "arguments": {"path": "a.py"},
                    "result": "SECRET_RESULT_TEXT",
                    "diff": "SECRET_DIFF_TEXT",
                    "success": True,
                    "tool_call_id": "t-inline",
                }
            ]
        )
        assert "SECRET_RESULT_TEXT" not in md
        assert "SECRET_DIFF_TEXT" not in md
        assert "a.py" in md  # 参数保留（单行卡预览要用）

    def test_expand_tool_payload_kept(self):
        """非 inline 形态（有 body）的结果仍进渲染源。"""
        from plugins.conversation_engine.core.conversation.message_content import content_to_markdown
        from plugins.tool_runtime.toolkit.registry import ToolRegistry

        try:
            if ToolRegistry.get_instance().get_render_mode("bash") == "inline":
                pytest.skip("bash 被注册成 inline，本例不适用")
        except Exception:
            pytest.skip("registry 不可用")

        md = content_to_markdown(
            [
                {
                    "type": "tool_result",
                    "name": "bash",
                    "arguments": {"command": "echo hi"},
                    "result": "KEPT_RESULT_TEXT",
                    "success": True,
                    "tool_call_id": "t-bash",
                }
            ]
        )
        assert "KEPT_RESULT_TEXT" in md
