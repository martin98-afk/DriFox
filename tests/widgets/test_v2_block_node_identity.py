# -*- coding: utf-8 -*-
"""v2 通道「正式块」身份判据回归测试。

背景（2026-10-29 真机现象）：流式结束后编辑类工具（write/edit/multi_edit）的
完成框沉底残留在正文末尾。

根因链：
1. ``MessageCard.append_tool_result`` 把完成框 JS 注入 ``#content-placeholder``，
   注入节点**带** ``data-block-key``（值来自 ``render_tool_block`` 内层指纹
   ``tool-<sha1>``，与 patch 用的 key 不同尺度）；
2. ``window._blockNodes`` 按 ``hasAttribute('data-block-key')`` 判正式块 → 注入块
   被算进块序列（patch 的 base 索引错位）；
3. ``window._v2AfterPatch`` 去重同样按 key 判定 → 注入块被当成正式块跳过 →
   同 id 的重复框永不删除；编辑类工具又因 ``data-keep-in-content`` 不走搬移分支，
   只能靠去重清 → 永久沉底。

修复：判据统一改 ``data-block-wrapper``（``patchBlocks`` 包装层专有）。
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = (ROOT / "app/widgets/card_viewers.py").read_text(encoding="utf-8")


def _block_nodes_body() -> str:
    i = SRC.index("window._blockNodes = function (container)")
    return SRC[i : i + 900]


def test_block_nodes_only_counts_wrappers():
    """块序列只认 patchBlocks 包装层，注入的完成框不得参与 splice 索引。"""
    body = _block_nodes_body()
    assert "data-block-wrapper" in body
    assert "hasAttribute('data-block-key')" not in body, (
        "按 data-block-key 判定会把 JS 注入的完成框算进块序列（它也带该属性）→ patch base 错位"
    )


def test_after_patch_deduplicates_only_matching_injected_nodes(qtbot):
    """同一真实页面覆盖分组、自身/后代 ID、合法但与 Object 原型重名的 ID。"""
    from app.core.infra.webengine_profile import init_shared_web_profile
    from app.widgets.card_viewers import CodeWebViewer

    init_shared_web_profile()
    viewer = CodeWebViewer()
    qtbot.addWidget(viewer)
    viewer.show()
    qtbot.waitUntil(lambda: viewer._is_js_ready)
    state = viewer._run_js_sync("""
        (function() {
            const root = document.getElementById('content-placeholder');
            root.innerHTML = '<div data-block-wrapper data-tool-call-id="top"></div>' +
                '<div class="dfx-group-body" data-group-hidden><div class="dfx-group-items">' +
                '<div data-block-wrapper data-tool-call-id="self"><span data-tool-call-id="child"></span></div>' +
                '</div></div>';
            const wrappers = window._blockNodes(root);
            const ids = ['top', 'self', 'child', 'new', 'constructor', ''];
            const injected = ids.map(id => {
                const tool = document.createElement('div');
                tool.dataset.blockKey = 'temporary';
                tool.dataset.toolCallId = id;
                root.appendChild(tool);
                return tool;
            });
            window._v2AfterPatch(true, true);
            return [injected.map(tool => tool.isConnected), wrappers.map(block => block.isConnected)];
        })()
    """)
    assert state == [[False, False, False, True, True, True], [True, True]]


def test_skeleton_version_bumped():
    """骨架 JS 变更必须递增缓存版本，否则旧骨架继续跑旧判据。"""
    core = (ROOT / "app/widgets/card_render_core.py").read_text(encoding="utf-8")
    i = core.index("_SKELETON_CACHE_VERSION = ")
    version = int(core[i : i + 80].split("=")[1].split("\n")[0].strip())
    assert version >= 55, f"v2 正式块判据变更需 >= v55，当前 {version}"
