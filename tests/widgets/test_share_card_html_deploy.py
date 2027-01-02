"""分享弹窗发布回执、链接过期与 HTML 页面回归。"""

import re
from pathlib import Path
from unittest.mock import Mock

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_SHARE = REPO_ROOT / "plugins" / "qt_frontend" / "widgets" / "cards" / "floating" / "share_card.py"


@pytest.fixture(scope="module")
def share_src() -> str:
    return SRC_SHARE.read_text(encoding="utf-8")


def test_deploy_thread_is_background_qthread(share_src: str):
    """部署走 QThread 子类，不阻塞 UI"""
    assert re.search(r"class\s+_EdgeOneDeployThread\s*\(\s*QThread\s*\)", share_src) is not None


def test_deploy_thread_calls_edgeone_deployer(share_src: str):
    """线程内调用 EdgeOneDeployer.deploy_html"""
    assert "from ....dependencies import share_publication" in share_src
    assert "share_publication.publish_page(" in share_src


def test_explicit_upload_and_copy_again(qtbot, monkeypatch, tmp_path):
    from plugins.integrations.net.edgeone_deployer import EdgeOneDeployer
    from plugins.qt_frontend.widgets.cards.floating import share_card as ui

    monkeypatch.setenv("DRIFOX_DATA_DIR", str(tmp_path))
    deploy = Mock()
    deploy.deploy_html.return_value = ("https://example.org/shared", "")
    monkeypatch.setattr(EdgeOneDeployer, "get_instance", lambda: deploy)
    clipboard = Mock()
    monkeypatch.setattr(ui.QApplication, "clipboard", lambda: clipboard)
    monkeypatch.setattr(ui, "_session_export_notice", Mock())
    card = ui.ShareCardContent()
    card._show_info = Mock()
    qtbot.addWidget(card)
    record = {"session_id": "test", "messages": [{"role": "user", "content": "问题"}]}
    card.set_messages(record)
    card.show()
    assert "30 分钟" in card._notice.text()
    card._copy_btn.click()
    deploy.deploy_html.assert_not_called()
    clipboard.reset_mock()
    card._upload_btn.click()
    assert not card._upload_btn.isEnabled() and "发布中" in card._upload_btn.text()
    card._upload_btn.click()
    qtbot.waitUntil(lambda: card._recopy.isVisible())
    assert card._upload_btn.isEnabled()
    deploy.deploy_html.assert_called_once()
    clipboard.setText.assert_called_once_with("https://example.org/shared")
    card.set_messages(record)
    card._recopy.click()
    assert clipboard.setText.call_count == 2
    deploy.deploy_html.assert_called_once()
    card._expiry.timeout.emit()
    assert not card._recopy.isVisible() and not card._url.text()


def test_theme_tokens_cover_role_and_code_colors(share_src: str):
    """角色 / 代码 / 工具配色必须从主题取，不得硬编码（否则亮色主题下白字不可见）"""
    for key in (
        "user_card_bg",
        "user_card_accent",
        "assistant_card_bg",
        "assistant_card_accent",
        "syntax_step",
        "syntax_tool",
        "tag_accent_text",
        "divider_color",
    ):
        assert f'_pick("{key}"' in share_src, f"缺少主题 token 映射: {key}"


def test_no_white_hardcode_in_css_body(share_src: str):
    """导出模板的 CSS 里不得再用 #fff / 白色半透明叠加（亮色主题下会白底白字）"""
    css_start = share_src.find('return f"""<!DOCTYPE html>')
    assert css_start > 0
    css = share_src[css_start : share_src.find("class ShareCardContent")]
    for bad in ("color: #fff;", "color: #c4cedd", "color: #9bddff", "color: #5fd18c", "rgba(255, 255, 255, 0.04)"):
        assert bad not in css, f"仍存在硬编码颜色: {bad}"


def test_markdown_uses_theme_aware_pygments(share_src: str):
    """代码块走 codehilite + 按主题明暗选择高亮配色"""
    assert '"codehilite"' in share_src
    assert "def _pygments_style_for_theme" in share_src
    assert '"friendly" if theme_manager.is_light_theme() else "dracula"' in share_src


# ── 侧栏导航（乱飞回归）──────────────────────────────────────────


def test_nav_highlight_not_using_intersection_observer_entries(share_src: str):
    """导航高亮不得依赖 IntersectionObserver 的 entries 做「取最靠上可见项」

    entries 只含状态发生变化的元素，滚动中未跨界的目标不在集合里，
    取「最靠上的可见项」会取到残缺集合的结果导致高亮来回跳。
    """
    assert "new IntersectionObserver" not in share_src


def test_nav_highlight_computes_from_document_order(share_src: str):
    """高亮按 DOM 顺序全量比较 getBoundingClientRect，而非对象键顺序"""
    assert "entries.push(" in share_src
    assert "getBoundingClientRect().top <= baseY" in share_src


def test_sidebar_auto_scrolls_to_active_item(share_src: str):
    """高亮项滚出侧栏可视区时，侧栏需自动滚动跟随"""
    assert "sidebar.scrollTop = Math.max(0, linkTop - 8)" in share_src
    assert "linkBottom - sidebar.clientHeight + 8" in share_src


# ── 窄屏布局（导航消失回归）──────────────────────────────────────


def test_narrow_breakpoint_keeps_sidebar_sticky(share_src: str):
    """窄屏断点不得把侧栏改为 static

    原实现 .sidebar 在 <=760px 时 position: static，滚动越过它之后导航
    永久消失、正文撑满全宽（用户感知为「消息突然占满屏幕、左边列表没了」）。
    """
    m = re.search(r"@media \(max-width: 760px\) \{\{(.*?)\n\}}\n", share_src, re.S)
    assert m is not None, "缺少窄屏断点"
    block = m.group(1)
    assert "position: static" not in block, "窄屏侧栏不能是 static（滚走即消失）"
    assert "position: sticky" in block, "窄屏侧栏应保持 sticky 常驻"


def test_narrow_breakpoint_uses_horizontal_nav(share_src: str):
    """窄屏导航转为横向滚动条，并有横向溢出滚动"""
    m = re.search(r"@media \(max-width: 760px\) \{\{(.*?)\n\}}\n", share_src, re.S)
    block = m.group(1)
    assert "flex-direction: row" in block
    assert "overflow-x: auto" in block
    # .nav-snip（摘要）在横向条里隐藏，避免撑爆
    assert ".nav-snip {{ display: none; }}" in block


def test_narrow_breakpoint_stretches_children(share_src: str):
    """窄屏 column 布局下子元素须拉伸，否则正文只剩侧栏宽度"""
    m = re.search(r"@media \(max-width: 760px\) \{\{(.*?)\n\}}\n", share_src, re.S)
    block = m.group(1)
    assert "align-items: stretch" in block
    assert ".main {{ width: 100%; }}" in block


def test_sidebar_follow_supports_horizontal(share_src: str):
    """侧栏跟随需同时处理纵向（宽屏列表）与横向（窄屏条）"""
    assert "sidebar.scrollLeft = Math.max(0, linkLeft - 8)" in share_src
    assert "linkRight - sidebar.clientWidth + 8" in share_src
