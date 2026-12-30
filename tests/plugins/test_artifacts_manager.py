"""成果栏（插件 artifacts-manager）与 artifacts 字段驱动测试

覆盖：条目归一化 / kind 推断 / 去重 / 上限截断 / 空列表隐藏 / 坏数据容错 /
增量合并 / 历史回填 / ToolResult.artifacts 透传 / catalog 登记。
"""
from importlib import import_module

import pytest

from plugins.tool_runtime.toolkit.result import ToolResult

_panel_mod = import_module("plugins.artifacts-manager.ui.artifact_panel")
InlineArtifactPanel = _panel_mod.InlineArtifactPanel



from plugins.tool_runtime.toolkit.result import ToolResult


# ── ToolResult.artifacts 透传 ──


def test_tool_result_artifacts_passthrough():
    items = [{"path": "/tmp/a.png", "kind": "image"}]
    r = ToolResult(True, content="ok", artifacts=items)
    assert r.artifacts == items
    assert r.to_dict()["artifacts"] == items


def test_tool_result_artifacts_none_omitted():
    r = ToolResult(True, content="ok")
    assert r.artifacts is None
    assert "artifacts" not in r.to_dict()


def test_tool_result_artifacts_kwargs_only():
    """关键字参数形态（插件侧 _result_with_artifacts 用法）不炸"""
    r = ToolResult(success=True, content="ok", artifacts=[{"path": "p"}], data={"k": 1})
    assert r.data == {"k": 1}
    assert r.artifacts == [{"path": "p"}]


# ── 面板（需要 QApplication）──

pytest.importorskip("PyQt5.QtWidgets")


@pytest.fixture(scope="module")
def qapp():
    from PyQt5.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture()
def panel(qapp):
    p = InlineArtifactPanel()
    yield p
    p.deleteLater()


def _img_items(n, prefix="a"):
    return [{"path": f"/tmp/{prefix}{i}.png", "kind": "image", "name": f"{prefix}{i}.png"} for i in range(n)]


def test_panel_hidden_without_items(panel):
    panel.update_artifacts([])
    assert not panel.isVisible()


def test_panel_hidden_without_items_via_clear(panel):
    panel.update_artifacts(_img_items(2))
    panel.clear_artifacts()
    assert not panel.isVisible()
    assert panel._items == []


def test_panel_signature_skips_rebuild(panel):
    """同签名重复推送不重建（幂等）"""
    items = _img_items(2)
    panel.update_artifacts(items)
    n_items = panel._list_layout.count()
    panel.update_artifacts([dict(x) for x in items])  # 内容相同的新列表
    assert panel._list_layout.count() == n_items


def test_expanded_header_exposes_labeled_options(panel, monkeypatch):
    """展开后标题栏显示文字选项入口，折叠时收起该入口。"""
    monkeypatch.setattr(_panel_mod.Animations, "motion_enabled", lambda: False)
    panel.update_artifacts(_img_items(2))
    panel.show()

    assert not panel._header._options_btn.isVisible()
    panel._on_collapse_clicked()
    assert panel._header._options_btn.isVisible()
    assert panel._header._options_btn.text() == "选项"
    panel._on_collapse_clicked()
    assert not panel._header._options_btn.isVisible()


def test_artifact_sort_option_rebuilds_rows(panel):
    """选项切换到名称排序后，成果行按名称重排。"""
    panel.update_artifacts([
        {"path": "/tmp/zeta.txt", "kind": "text", "name": "zeta.txt"},
        {"path": "/tmp/alpha.txt", "kind": "text", "name": "alpha.txt"},
    ])

    panel._set_sort_mode("name")
    rows = [panel._list_layout.itemAt(i).widget() for i in range(panel._list_layout.count())]
    names = [row.findChildren(_panel_mod.ElidedLabel)[0].text() for row in rows if row.objectName() == "artifactItem"]
    assert names == ["alpha.txt", "zeta.txt"]


def test_panel_dedupes_same_path(panel):
    """同路径重复条目去重保序"""
    items = [{"path": "/tmp/a.png"}, {"path": "/tmp/a.png"}, {"path": "/tmp/b.png"}]
    panel.update_artifacts(items)
    assert len(panel._items) == 2


def test_panel_drops_invalid_items(panel):
    """坏条目（非 dict / 无 path）静默丢弃"""
    panel.update_artifacts(["not-a-dict", 42, {"nope": 1}, {"path": "/tmp/a.png"}])
    assert len(panel._items) == 1
    assert panel._items[0]["path"] == "/tmp/a.png"


@pytest.mark.parametrize(
    "path, expected",
    [
        ("/x/a.png", "image"),
        ("/x/a.JPG", "image"),
        ("/x/a.svg", "image"),
        ("/x/a.mp4", "video"),
        ("/x/a.html", "html"),
        ("/x/a.md", "text"),
        ("/x/a.bin", "file"),
    ],
)
def test_panel_kind_from_ext(panel, path, expected):
    """kind 缺省按扩展名推断"""
    panel.update_artifacts([{"path": path}])
    assert panel._items[0]["kind"] == expected


def test_panel_kind_explicit_wins(panel):
    """显式 kind 优先于扩展名推断"""
    panel.update_artifacts([{"path": "/x/a.png", "kind": "video"}])
    assert panel._items[0]["kind"] == "video"

def test_panel_svg_thumb_decodes(panel, tmp_path):
    """SVG 走图片路径要真能解码出缩略图（Qt qsvg 插件在位）"""
    svg = tmp_path / "a.svg"
    svg.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="120" height="80">'
        '<rect width="120" height="80" fill="#3b82f6"/></svg>',
        encoding="utf-8",
    )
    pix = panel._load_thumb(str(svg))
    assert pix is not None and not pix.isNull()
    dpr = pix.devicePixelRatio()
    assert pix.width() == round(_panel_mod._THUMB_W * dpr)
    assert pix.height() == round(_panel_mod._THUMB_H * dpr)

def test_panel_load_thumb_supports_strip_sizes(panel, tmp_path):
    """折叠方格 64×64：解码不越界（方向 C 统一方格）"""
    svg = tmp_path / "b.svg"
    svg.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="160" height="90">'
        '<rect width="160" height="90" fill="#10b981"/></svg>',
        encoding="utf-8",
    )
    side = _panel_mod._COLLAPSED_THUMB
    pix = panel._load_thumb(str(svg), side, side)
    assert pix is not None and not pix.isNull()
    dpr = pix.devicePixelRatio()
    assert pix.width() == pix.height() == round(side * dpr), "输出必须是精确的方格物理尺寸"


def test_panel_overflow_capped(panel):
    """超上限截断 + 「还有 N 项」提示"""
    panel.update_artifacts(_img_items(25))
    assert len(panel._items) == 25
    # 可见行 = 上限 20 + 提示行；_clear_items 后 stretch 也占一个 layout 项
    widgets = [panel._list_layout.itemAt(i).widget() for i in range(panel._list_layout.count())]
    labels = [w for w in widgets if w is not None and w.metaObject().className() == "QLabel"]
    assert any("还有 5 项" in w.text() for w in labels), "应有溢出提示"


def test_panel_size_not_duplicated_on_repeat(panel):
    """重复推送不同 size 的同路径 → 视为新数据重建（文件可能已更新）"""
    panel.update_artifacts([{"path": "/tmp/a.png", "size": 1}])
    panel.update_artifacts([{"path": "/tmp/a.png", "size": 2}])
    assert len(panel._items) == 1
    assert panel._items[0]["size"] == 2


# ── catalog 登记 ──


def test_catalog_has_artifacts_show():
    from drifox_zero.capabilities import catalog
    from drifox_zero.contracts.capabilities import CapabilityLevel

    spec = catalog.get("ui.artifacts.show")
    assert spec is not None
    assert spec.level is CapabilityLevel.MEDIUM
    assert spec.surfaces == frozenset({"ui", "tool"})


def test_capability_registered_both_surfaces():
    """两 surface 都注册了 ui.artifacts.show（经捕获型 registry 验证）"""
    from plugins.qt_frontend.capabilities import tool_core, ui_core

    class CaptureRegistry:
        def __init__(self):
            self.calls = {}

        def register(self, cap_id, provider, **kwargs):
            self.calls[(cap_id, kwargs.get("surface", "ui"))] = provider

        def has(self, cap_id, surface):
            return (cap_id, surface) in self.calls

    reg = CaptureRegistry()
    ui_core.register(reg)
    tool_core.register(reg)
    assert reg.has("ui.artifacts.show", "ui")
    assert reg.has("ui.artifacts.show", "tool")


def test_tool_surface_show_without_window_returns_zero():
    """tool surface 无窗口时返回恒 0 空实现（不炸）

    ``_artifacts_show`` 是 ``tool_core.register`` 内的嵌套工厂（该模块惯例），
    经 register 捕获取用。
    """
    from plugins.qt_frontend.capabilities import tool_core

    holder = {}

    class CaptureRegistry:
        def register(self, cap_id, provider, **kwargs):
            if cap_id == "ui.artifacts.show":
                holder["provider"] = provider

    tool_core.register(CaptureRegistry())
    assert "provider" in holder, "ui.artifacts.show 未在 tool surface 注册"
    provider = holder["provider"](None)
    assert provider([{"path": "/tmp/a.png"}]) == 0
    assert provider([]) == 0


# ── ui surface provider（主线程直跑，不依赖窗口就返回 0）──


def test_ui_provider_bad_items_zero(qapp, monkeypatch):
    from plugins.qt_frontend.capabilities import ui_core

    provider = ui_core._ui_artifacts_show(object())  # host 无卡片属性
    assert provider([]) == 0
    assert provider("not-a-list") == 0


def test_ui_provider_delivers_on_main_thread(qapp):
    """主线程调用直接落到 push_inline_items（用假卡片验证）"""
    from plugins.qt_frontend.capabilities import ui_core

    delivered = []

    class FakeCard:
        def push_inline_items(self, panel_id, items):
            delivered.extend(items)
            return len(items)

    class FakeHost:
        _current_assistant_card = FakeCard()
        _tool_card_map = {}

    provider = ui_core._ui_artifacts_show(FakeHost())
    n = provider([{"path": "/tmp/a.png"}, {"path": "/tmp/b.png"}])
    assert n == 2
    assert len(delivered) == 2


def test_ui_provider_call_id_targeting(qapp):
    """target="call" 经 _tool_card_map 定位原卡"""
    from plugins.qt_frontend.capabilities import ui_core

    delivered = []

    class FakeCard:
        def __init__(self, tag):
            self.tag = tag

        def push_inline_items(self, panel_id, items):
            delivered.append(self.tag)
            return len(items)

    old_card, origin_card = FakeCard("latest"), FakeCard("origin")
    host = type("H", (), {})()
    host._current_assistant_card = old_card
    host._tool_card_map = {"call-1": origin_card}

    provider = ui_core._ui_artifacts_show(host)
    provider([{"path": "/tmp/a.png"}], target="call", call_id="call-1")
    assert delivered == ["origin"], "应挂到 call_id 对应的发起卡，而非最新卡"


def test_ui_provider_missing_card_zero(qapp):
    from plugins.qt_frontend.capabilities import ui_core

    host = type("H", (), {})()  # 无 _current_assistant_card / _find_latest_assistant_card
    provider = ui_core._ui_artifacts_show(host)
    assert provider([{"path": "/tmp/a.png"}]) == 0


# ── 合并语义（面板 update_items 契约）──


def test_panel_update_items_merges_instead_of_replacing(panel):
    """同轮多次推送必须累积：整体替换会把先到的条目顶掉"""
    panel.update_items([{"path": "/tmp/a.png"}, {"path": "/tmp/b.png"}])
    panel.update_items([{"path": "/tmp/c.png"}])
    assert [it["path"] for it in panel._items] == ["/tmp/a.png", "/tmp/b.png", "/tmp/c.png"]


def test_panel_update_items_updates_same_path_in_place(panel):
    """同路径重复推送原位更新，不改变顺序"""
    panel.update_items([{"path": "/tmp/a.png", "size": 1}, {"path": "/tmp/b.png"}])
    panel.update_items([{"path": "/tmp/a.png", "size": 2}])
    assert [it["path"] for it in panel._items] == ["/tmp/a.png", "/tmp/b.png"]
    assert panel._items[0]["size"] == 2


def test_panel_update_items_ignores_empty_push(panel):
    """空列表不隐含清空；显式清理走 clear_artifacts"""
    panel.update_items([{"path": "/tmp/a.png"}])
    panel.update_items([])
    assert len(panel._items) == 1
    panel.clear_artifacts()
    assert panel._items == []


def test_panel_restore_items_is_idempotent(panel):
    """历史回填重复调用不产生重复行"""
    items = [{"path": "/tmp/a.png"}, {"path": "/tmp/b.png"}]
    panel.restore_items(items)
    panel.restore_items(items)
    assert [it["path"] for it in panel._items] == ["/tmp/a.png", "/tmp/b.png"]


def test_plugin_history_loader_collects_tool_artifacts():
    """会话重载：从 batch 的 tool 消息收集成果（空 content 也要收）"""
    ui_mod = import_module("plugins.artifacts-manager.ui")

    batch = [
        {"role": "assistant", "content": "done"},
        {"role": "tool", "content": "ok", "artifacts": [{"path": "/tmp/a.png"}]},
        {"role": "tool", "content": "", "artifacts": [{"path": "/tmp/b.png"}]},
        {"role": "tool", "content": "no-artifacts"},
    ]
    items = ui_mod._load_history(batch, None)
    assert [it["path"] for it in items] == ["/tmp/a.png", "/tmp/b.png"]


# ── 折叠态缩略图带 / 溢出展开 / 拖拽 ──

def test_panel_collapsed_strip_lists_only_images(panel):
    panel.update_artifacts([{"path": "/tmp/a.png"}, {"path": "/tmp/b.png"}, {"path": "/tmp/c.html"}])
    _set_strip_width(panel, 420)
    panel._rebuild_thumb_strip()
    thumbs, _ = _strip_parts(panel)
    assert len(thumbs) == 2, "折叠带只放图片条目"
    assert not panel._thumb_strip.isHidden(), "折叠态缩略图带应可见"

def test_panel_collapsed_strip_hidden_after_expand(panel):
    panel.update_artifacts([{"path": "/tmp/a.png"}])
    panel._on_collapse_clicked()
    assert panel._thumb_strip.isHidden()

def test_panel_collapsed_strip_hides_when_only_files(panel):
    """纯文件成果不渲染图片画廊（无图片占位）"""
    panel.update_artifacts([{"path": "/tmp/report.md", "kind": "text", "name": "report.md"}])
    assert panel._thumb_strip.isHidden()

def test_panel_collapsed_strip_gallery_slots_and_overflow(panel):
    """折叠态只留大图缩略图：放得下不出 +N，无文字，带内边距与间距"""
    from PyQt5.QtCore import Qt
    from PyQt5.QtWidgets import QLabel

    size = _panel_mod._COLLAPSED_THUMB
    gap = _panel_mod._COLLAPSED_GAP
    pad_x = _panel_mod._COLLAPSED_PAD_X
    pad_y = _panel_mod._COLLAPSED_PAD_Y
    border = _panel_mod._COLLAPSED_BORDER
    fit_w = 5 * size + 4 * gap + 2 * pad_x + 2 * border
    items = _img_items(5) + [{"path": "/tmp/report.md", "kind": "text", "name": "report.md"}]
    panel.update_artifacts(items)
    _set_strip_width(panel, fit_w)
    panel._rebuild_thumb_strip()

    thumbs, overflow = _strip_parts(panel)
    summary = panel._thumb_strip.findChild(QLabel, "artifactSummary")
    margins = panel._thumb_strip.layout().contentsMargins()

    assert panel._collapsed_slot_count(5) == 5, "刚好放得下 5 张大图"
    assert len(thumbs) == 5, "5 图 ≤ 5 槽时全部展示"
    assert overflow == [], "放得下时不得出现 +N"
    assert all(w.width() == size and w.height() == size for w in thumbs), "大图恒为方图"
    assert (margins.left(), margins.right(), margins.top(), margins.bottom()) == (pad_x, pad_x, pad_y, pad_y)
    assert panel._strip_layout.spacing() == gap
    assert panel._strip_layout.itemAt(0).alignment() & Qt.AlignVCenter
    assert summary is not None and summary.isHidden() and summary.text() == ""
    assert panel._thumb_strip.findChildren(_panel_mod._ClampedTextLabel) == [], "折叠态不显示说明文字"
    assert all(isinstance(w, _panel_mod._BorderedThumbLabel) for w in thumbs)
    for thumb in thumbs:
        assert 0 < thumb._normal_color.alpha() < 255
        assert thumb._hover_color == _panel_mod.parse_color(_panel_mod.Colors.BORDER_ACCENT)
    assert all(w._radius == int(_panel_mod.BorderRadius.MD.rstrip("px")) for w in thumbs)

def test_missing_image_thumb_shows_kind_fallback(panel):
    """文件缺失/清理后显示 IMG 徽标与缺失说明，而非无解释的 ✕"""
    panel.update_artifacts(_img_items(1))
    panel.show()
    thumbs, _ = _strip_parts(panel)
    label = thumbs[0]
    panel._apply_thumb(label, "/nonexistent/xx.png", 64, 64)
    assert label.text() == "IMG"
    assert "不存在" in label.toolTip()


def test_expand_collapse_without_motion_lands_final_state(panel, monkeypatch):
    """reduced-motion：跳过补间直落终值（列表放开限高、画廊回归），不悬在中间态"""
    monkeypatch.setattr(_panel_mod.Animations, "motion_enabled", lambda: False)
    panel.update_artifacts(_img_items(2))
    panel.show()

    panel._on_collapse_clicked()  # 展开
    assert panel._list_wrap.isVisible()
    assert panel._list_wrap.maximumHeight() == _panel_mod._QWIDGETSIZE_MAX
    assert panel._thumb_strip.isHidden()

    panel._on_collapse_clicked()  # 折叠回
    assert panel._list_wrap.isHidden()
    assert not panel._thumb_strip.isHidden()
    assert panel._list_wrap.maximumHeight() == _panel_mod._QWIDGETSIZE_MAX


@pytest.mark.parametrize("width", [560, 880])
def test_artifact_collapse_clips_grid_without_moving_rows(qtbot, monkeypatch, width):
    from PyQt5.QtCore import Qt
    from PyQt5.QtWidgets import QVBoxLayout, QWidget

    monkeypatch.setattr(_panel_mod.Animations, "motion_enabled", staticmethod(lambda: True))
    host = QWidget()
    qtbot.addWidget(host)
    panel = InlineArtifactPanel(host)
    QVBoxLayout(host).addWidget(panel, 0, Qt.AlignTop)
    host.resize(width, 800)
    host.show()
    panel.update_artifacts(_img_items(8))
    qtbot.waitExposed(host)
    panel._on_collapse_clicked()
    qtbot.waitUntil(lambda: panel._list_anim is None)
    body = panel._list_wrap
    rows = [panel._list_layout.itemAt(i).widget() for i in range(8)]
    original = [row.geometry() for row in rows]
    full = body.height()
    panel._on_collapse_clicked()
    anim = panel._list_anim
    anim.pause()
    anim.setCurrentTime(anim.duration() // 2)
    qtbot.waitUntil(lambda: 0 < body.height() < full)
    assert [row.geometry() for row in rows] == original


def test_animating_sizehint_reports_clamped_height(qapp):
    """等高交接动画：动画中 sizeHint ≈ 折叠态占高（宿主补偿不跳变，标题不抖）"""
    from PyQt5.QtWidgets import QVBoxLayout, QWidget

    host = QWidget()
    host.resize(420, 400)
    lay = QVBoxLayout(host)
    lay.setContentsMargins(0, 0, 0, 0)
    panel = InlineArtifactPanel()
    lay.addWidget(panel)
    host.show()
    try:
        panel.update_artifacts(_img_items(3))
        folded_h = panel.sizeHint().height()
        strip_h = panel._strip_visual_height()
        assert strip_h > 0, "折叠态画廊应有占高"

        panel._on_collapse_clicked()  # 展开：列表从画廊占高长出
        anim = panel._list_anim
        assert anim is not None and anim.state() == _panel_mod.QAbstractAnimation.Running
        assert int(anim.startValue()) == strip_h, "展开应从画廊占高起步（等高交接）"
        anim_h = panel.sizeHint().height()
        assert abs(anim_h - folded_h) <= 4, f"动画起点占高应与折叠态一致 anim={anim_h} folded={folded_h}"

        anim.stop()
        panel._on_list_anim_done(True)  # 模拟动画收尾：放开限高
        expanded_h = panel.sizeHint().height()
        assert expanded_h > folded_h + 10, "动画结束后 sizeHint 应回到全展开高"
    finally:
        panel.deleteLater()
        host.deleteLater()


def _strip_parts(panel):
    """取折叠画廊内的缩略图（现在包在 slot 容器里）与溢出入口"""
    from PyQt5.QtWidgets import QLabel

    thumbs = []
    overflow = []
    for i in range(panel._strip_layout.count()):
        w = panel._strip_layout.itemAt(i).widget()
        if w is None:
            continue
        if w.objectName() == "artifactThumbnail":
            thumbs.append(w)
        elif w.objectName() == "artifactOverflow":
            overflow.append(w)
        else:
            thumbs.extend(w.findChildren(QLabel, "artifactThumbnail"))
    return thumbs, overflow


def test_panel_description_falls_back_to_caption(panel):
    """新字段 description 优先；旧数据只有 caption 时按说明显示"""
    panel.update_artifacts([
        {"path": "/tmp/a.png", "description": "新说明"},
        {"path": "/tmp/b.md", "caption": "旧字段说明"},
    ])
    assert [it["description"] for it in panel._items] == ["新说明", "旧字段说明"]


def test_clamped_label_recomputes_height_on_font_change(qapp):
    """QSS polish 改字体后必须按新行高重算固定高，否则第二行会压到 meta"""
    label = _panel_mod._ClampedTextLabel(
        "很长的成果说明" * 10, max_lines=2, font_px=11, fixed_width=120
    )
    old_h = label.height()
    old_line_h = label._line_h
    font = label.font()
    font.setPixelSize(42)
    label.setFont(font)
    qapp.processEvents()
    assert label._line_h > old_line_h
    assert label.height() == 2 * label._line_h
    assert label.height() > old_h


def test_panel_row_renders_two_line_description(panel):
    """展开行有独立说明标签，最多两行，末行省略"""
    panel.update_artifacts([
        {
            "path": "/tmp/report.md",
            "kind": "text",
            "name": "report.md",
            "description": "完整分析结论与行动建议，附数据口径说明和可直接复用的后续步骤",
        }
    ])
    row = next(
        w
        for w in (panel._list_layout.itemAt(i).widget() for i in range(panel._list_layout.count()))
        if w is not None and w.objectName() == "artifactItem"
    )
    desc = row.findChild(_panel_mod._ClampedTextLabel, "artifactDescription")
    assert desc is not None
    assert desc.text().startswith("完整分析结论")
    assert row.minimumHeight() >= _panel_mod._LIST_ROW_H_WITH_DESC

    desc._relayout(120)
    assert len(desc._display_lines) == 2
    assert desc._display_lines[-1].endswith("…")


def test_collapsed_strip_recovers_when_width_settles_after_mount(qapp):
    """首次挂载：update 早于布局时先算出空槽 +N，布局给出真实宽度后必须自己恢复缩略图"""
    from PyQt5.QtWidgets import QVBoxLayout, QWidget

    host = QWidget()
    host.resize(924, 300)
    lay = QVBoxLayout(host)
    lay.setContentsMargins(0, 0, 0, 0)
    panel = InlineArtifactPanel()
    lay.addWidget(panel)
    try:
        panel.update_artifacts(_img_items(2))
        host.show()
        qapp.processEvents()
        qapp.processEvents()
        thumbs, overflow = _strip_parts(panel)
        assert len(thumbs) == 2 and overflow == [], "布局完成后应直接显示缩略图，而不是 +2"
    finally:
        panel.deleteLater()
        host.deleteLater()


def test_row_height_no_overlap_after_width_shrink(qapp, monkeypatch):
    """展宽时说明一行、缩窄后折两行：行高固定兜底，meta 不得压到说明上"""
    from PyQt5.QtWidgets import QVBoxLayout, QWidget

    monkeypatch.setattr(_panel_mod.Animations, "motion_enabled", lambda: False)
    host = QWidget()
    host.resize(1000, 500)
    lay = QVBoxLayout(host)
    lay.setContentsMargins(0, 0, 0, 0)
    panel = InlineArtifactPanel()
    lay.addWidget(panel)
    try:
        panel.update_artifacts([{
            "path": "/tmp/a.png",
            "kind": "image",
            "name": "趋势图.png",
            "description": "近 12 个月营收同比趋势图",
            "size": 60200,
        }])
        host.show()
        panel._on_collapse_clicked()
        qapp.processEvents()
        row = next(
            w for w in (panel._list_layout.itemAt(i).widget() for i in range(panel._list_layout.count()))
            if w is not None and w.objectName() == "artifactItem"
        )
        desc = row.findChild(_panel_mod._ClampedTextLabel, "artifactDescription")
        assert len(desc._display_lines) == 1

        host.resize(300, 500)
        for _ in range(3):
            qapp.processEvents()
        meta = row.findChildren(_panel_mod.ElidedLabel)[-1]
        assert len(desc._display_lines) == 2
        assert desc.y() + desc.height() <= meta.y(), "说明第二行与 meta 重叠"
    finally:
        panel.deleteLater()
        host.deleteLater()


def test_collapsed_single_image_uses_full_size_after_layout(qapp):
    """首次挂载宽度未就绪：单图也要在宽度确定后变成完整方格，不留隐形上下空档"""
    from PyQt5.QtWidgets import QVBoxLayout, QWidget

    host = QWidget()
    host.resize(924, 300)
    lay = QVBoxLayout(host)
    lay.setContentsMargins(0, 0, 0, 0)
    panel = InlineArtifactPanel()
    lay.addWidget(panel)
    try:
        panel.update_artifacts(_img_items(1))
        host.show()
        qapp.processEvents()
        qapp.processEvents()
        thumbs, _ = _strip_parts(panel)
        assert len(thumbs) == 1
        assert thumbs[0].width() == _panel_mod._COLLAPSED_THUMB
        assert panel._thumb_strip.height() == (
            _panel_mod._COLLAPSED_THUMB
            + 2 * _panel_mod._COLLAPSED_PAD_Y
            + 2 * _panel_mod._COLLAPSED_BORDER
        )
    finally:
        panel.deleteLater()
        host.deleteLater()


def test_collapsed_strip_has_no_text_and_shows_description_in_tooltip(panel):
    """折叠态不放文字：说明只进缩略图 tooltip，缩略图用大图方格"""
    panel.update_artifacts([
        {
            "path": "/tmp/a.png",
            "kind": "image",
            "name": "a.png",
            "description": "近 12 个月营收与同比增速折线图",
        }
    ])
    _set_strip_width(panel, 420)
    panel._rebuild_thumb_strip()
    thumbs, _ = _strip_parts(panel)
    assert len(thumbs) == 1
    assert thumbs[0].width() == thumbs[0].height() == _panel_mod._COLLAPSED_THUMB
    assert "近 12 个月营收与同比增速折线图" in thumbs[0].toolTip()
    assert panel._thumb_strip.findChildren(_panel_mod._ClampedTextLabel) == []


def test_single_expanded_item_fills_full_row(panel):
    """只有一个成果时不按多列留空半行：退成单列铺满"""
    panel.update_artifacts([
        {"path": "/tmp/only.png", "kind": "image", "name": "only.png", "description": "孤图"}
    ])
    panel.resize(1000, 400)
    panel._rebuild_rows()
    assert panel._list_cols == 1
    row = next(
        w
        for w in (panel._list_layout.itemAt(i).widget() for i in range(panel._list_layout.count()))
        if w is not None and w.objectName() == "artifactItem"
    )
    buttons = [b for b in row.findChildren(_panel_mod.QPushButton) if b.objectName() == "artifactActionButton"]
    assert [b.text() for b in buttons] == ["打开", "文件夹"]


def test_expanded_rows_reflow_to_grid_when_wide(panel):
    """展开态按宽度自动换列：宽时多列，窄时回到单列"""
    panel.update_artifacts([
        {"path": f"/tmp/r{i}.md", "kind": "text", "name": f"报告{i}.md", "description": f"第 {i} 份报告"}
        for i in range(4)
    ])
    panel.resize(1000, 600)
    panel._rebuild_rows()
    assert panel._list_cols == 2
    positions = [
        panel._list_layout.getItemPosition(i)
        for i in range(panel._list_layout.count())
        if panel._list_layout.itemAt(i).widget() is not None
    ]
    assert {p[1] for p in positions} == {0, 1}

    panel.resize(520, 600)
    panel._rebuild_rows()
    assert panel._list_cols == 1
    positions = [
        panel._list_layout.getItemPosition(i)
        for i in range(panel._list_layout.count())
        if panel._list_layout.itemAt(i).widget() is not None
    ]
    assert {p[1] for p in positions} == {0}


def test_expand_recomputes_columns_after_width_change(panel):
    """折叠期间宽度变了：展开前必须重新按当前宽度排网格"""
    panel.update_artifacts([
        {"path": f"/tmp/r{i}.md", "kind": "text", "name": f"报告{i}.md", "description": f"第 {i} 份报告"}
        for i in range(4)
    ])
    panel.resize(1000, 600)
    panel._list_cols = 1  # 模拟折叠期行仍是窄宽布局
    panel._on_collapse_clicked()
    assert panel._list_cols == 2


def _set_strip_width(panel, width: int) -> None:
    """顶层窗口受 Qt 最小尺寸约束；直接缩画廊容器模拟任意可用宽"""
    panel._thumb_strip.resize(width, 100)
    assert panel._thumb_strip.width() == width


def _add_solid_png(path, w: int, h: int) -> None:
    from PyQt5.QtGui import QColor, QImage, QPainter

    img = QImage(w, h, QImage.Format_ARGB32)
    p = QPainter(img)
    p.fillRect(img.rect(), QColor(200, 60, 60))
    p.end()
    img.save(path)


def test_strip_slots_boundary_table(panel):
    """大图边界表：+N 占格；放得下不溢出；窄栏只留计数入口；超宽 12 上限"""
    thumb = _panel_mod._COLLAPSED_THUMB
    gap = _panel_mod._COLLAPSED_GAP
    pad_x = _panel_mod._COLLAPSED_PAD_X
    border = _panel_mod._COLLAPSED_BORDER
    step = thumb + gap

    def slots_for(width):
        content_w = max(0, width - 2 * pad_x - 2 * border)
        return (content_w + gap) // step

    panel.update_artifacts(_img_items(20))
    _set_strip_width(panel, 420)
    panel._rebuild_thumb_strip()
    thumbs, overflow = _strip_parts(panel)
    slots_420 = slots_for(420)
    assert panel._collapsed_slot_count(20) == slots_420
    assert len(thumbs) == slots_420 - 1 and overflow and overflow[0].text() == f"+{20 - (slots_420 - 1)}"
    assert panel._collapsed_slot_count(slots_420) == slots_420, "恰好塞满"
    assert panel._collapsed_slot_count(slots_420 + 1) == slots_420

    panel.update_artifacts(_img_items(7))
    panel._rebuild_thumb_strip()
    thumbs, overflow = _strip_parts(panel)
    assert len(thumbs) == slots_420 - 1 and overflow and overflow[0].text() == f"+{7 - (slots_420 - 1)}"

    # 极窄：一格都放不下 → 只留 +N 计数入口
    _set_strip_width(panel, 64)
    panel._rebuild_thumb_strip()
    thumbs, overflow = _strip_parts(panel)
    assert slots_for(64) == 0
    assert panel._collapsed_slot_count(7) == 0
    assert len(thumbs) == 0 and overflow and overflow[0].text() == "+7"

    _set_strip_width(panel, 414)
    panel._rebuild_thumb_strip()
    thumbs, overflow = _strip_parts(panel)
    slots_414 = slots_for(414)
    assert panel._collapsed_slot_count(7) == slots_414
    assert len(thumbs) == slots_414 - 1 and overflow and overflow[0].text() == f"+{7 - (slots_414 - 1)}"

    _set_strip_width(panel, 150)
    panel._rebuild_thumb_strip()
    thumbs, overflow = _strip_parts(panel)
    assert slots_for(150) == 1
    assert panel._collapsed_slot_count(7) == 1
    assert len(thumbs) == 0 and overflow and overflow[0].text() == "+7"

    panel.update_artifacts(_img_items(20))
    wide = 12 * step - gap + 2 * pad_x + 2 * border
    _set_strip_width(panel, wide)
    panel._rebuild_thumb_strip()
    thumbs, overflow = _strip_parts(panel)
    assert panel._collapsed_slot_count(20) == 12, "超宽按上限 12 截断"
    assert len(thumbs) == 11 and overflow and overflow[0].text() == "+9"


def test_strip_single_image_shrinks_on_narrow_width(panel, monkeypatch):
    """单图特例：极窄时仍显示 1 格并等比缩格（内容宽扣掉左右 pad）"""
    panel.update_artifacts(_img_items(1))
    monkeypatch.setattr(panel._thumb_strip, "width", lambda: 60)
    panel._rebuild_thumb_strip()
    thumbs, overflow = _strip_parts(panel)
    content_w = 60 - 2 * _panel_mod._COLLAPSED_PAD_X - 2 * _panel_mod._COLLAPSED_BORDER
    side = max(24, min(_panel_mod._COLLAPSED_THUMB, content_w))
    assert len(thumbs) == 1 and overflow == []
    assert thumbs[0].width() == side and thumbs[0].height() == side, "极窄栏等比缩格仍保持正方形"


def test_strip_thumb_covers_without_distortion(panel, tmp_path):
    """1:4 / 4:1 图都 cover 填充到 64×64 方格，不压扁（裁切而非拉伸）"""
    from PyQt5.QtGui import QColor, QImage, QPainter

    def make(path, w, h, split_horizontal):
        img = QImage(w, h, QImage.Format_RGB32)
        p = QPainter(img)
        p.fillRect(img.rect(), QColor(220, 40, 40))
        if split_horizontal:
            p.fillRect(0, 0, w // 2, h, QColor(40, 80, 220))
        else:
            p.fillRect(0, 0, w, h // 2, QColor(40, 80, 220))
        p.end()
        img.save(path)

    wide = str(tmp_path / "wide.png")
    tall = str(tmp_path / "tall.png")
    make(wide, 800, 200, True)
    make(tall, 100, 400, False)
    side = _panel_mod._COLLAPSED_THUMB
    for path, is_wide in ((wide, True), (tall, False)):
        pix = panel._load_thumb(path, side, side)
        assert pix is not None and not pix.isNull()
        dpr = pix.devicePixelRatio()
        assert pix.width() == pix.height() == round(side * dpr), "必须精确方格"
        img = pix.toImage()
        mid = int(round((side / 2) * dpr))
        if is_wide:
            assert img.pixelColor(mid, 1).alpha() == 255, "宽图 cover 后顶部中央必须不透明（fit 会留透明）"
        else:
            assert img.pixelColor(1, mid).alpha() == 255, "竖图 cover 后左侧中央必须不透明（fit 会留透明）"


def test_strip_thumb_rounded_corners(panel, tmp_path):
    """圆角必须真裁 pixmap：左上角透明、中心不透明（QSS border-radius 不裁）"""
    path = str(tmp_path / "solid.png")
    _add_solid_png(path, 200, 120)
    side = _panel_mod._COLLAPSED_THUMB
    pix = panel._load_thumb(path, side, side)
    dpr = pix.devicePixelRatio()
    img = pix.toImage()
    mid = int(round((side / 2) * dpr))
    assert img.pixelColor(0, 0).alpha() == 0, "左上角应被圆角裁掉"
    assert img.pixelColor(mid, mid).alpha() == 255, "中心保持不透明"

def test_strip_thumb_dpr_scales_decode(panel, tmp_path, monkeypatch):
    """DPR 路径：物理像素 = 逻辑尺寸 × DPR，pixmap 带回 devicePixelRatio"""
    path = str(tmp_path / "dpr.png")
    _add_solid_png(path, 200, 120)
    side = 64
    monkeypatch.setattr(panel, "_dpr", lambda: 2.0)
    pix = panel._load_thumb(path, side, side)
    assert pix is not None
    assert pix.devicePixelRatio() == 2.0
    assert pix.width() == pix.height() == round(side * 2)

def test_strip_blocks_are_fixed_squares(panel):
    """折叠态所有块（大图缩略图 + 溢出 +N）恒为方图"""
    size = _panel_mod._COLLAPSED_THUMB
    panel.update_artifacts(_img_items(8))
    _set_strip_width(panel, 420)
    panel._rebuild_thumb_strip()
    thumbs, overflow = _strip_parts(panel)
    content_w = 420 - 2 * _panel_mod._COLLAPSED_PAD_X - 2 * _panel_mod._COLLAPSED_BORDER
    slots = (content_w + _panel_mod._COLLAPSED_GAP) // (size + _panel_mod._COLLAPSED_GAP)
    assert len(thumbs) == slots - 1 and overflow and overflow[0].text() == f"+{8 - (slots - 1)}"
    assert all(w.width() == size and w.height() == size for w in thumbs + overflow)

def test_panel_overflow_expand_all(panel):
    MAX_VISIBLE_ITEMS = _panel_mod.MAX_VISIBLE_ITEMS

    panel.update_artifacts(_img_items(25))
    rows = [panel._list_layout.itemAt(i).widget() for i in range(panel._list_layout.count())]
    assert len([w for w in rows if w is not None]) == MAX_VISIBLE_ITEMS + 1, "20 行 + 溢出提示"
    panel._expand_all()
    rows = [panel._list_layout.itemAt(i).widget() for i in range(panel._list_layout.count())]
    assert len([w for w in rows if w is not None]) == 25

def test_panel_make_drag_carries_file_url(panel, tmp_path):
    from PyQt5.QtWidgets import QFrame

    f = tmp_path / "a.png"
    f.write_bytes(b"x")
    drag = panel._make_drag(str(f), QFrame())
    assert drag is not None
    from pathlib import Path

    assert [Path(u.toLocalFile()) for u in drag.mimeData().urls()] == [f]

def test_panel_make_drag_missing_file_returns_none(panel, tmp_path):
    from PyQt5.QtWidgets import QFrame

    assert panel._make_drag(str(tmp_path / "nope.png"), QFrame()) is None

# ── 落库归一化与历史恢复 ──

def test_normalize_message_keeps_artifacts():
    from plugins.conversation_engine.core.conversation.message_content import normalize_message

    out = normalize_message(
        {
            "role": "tool",
            "tool_call_id": "c1",
            "name": "gen",
            "content": "ok",
            "artifacts": [
                {
                    "path": "/tmp/a.png",
                    "kind": "image",
                    "description": "销售趋势图",
                    "width": 1024,
                    "height": 768,
                    "meta": {"duration": 3, "note": "x" * 500, "bad": ["list"]},
                },
                {"path": "", "kind": "image"},
                "not-a-dict",
            ],
        }
    )
    assert out is not None
    assert len(out["artifacts"]) == 1
    art = out["artifacts"][0]
    assert art["path"] == "/tmp/a.png"
    assert art["kind"] == "image"
    assert art["description"] == "销售趋势图"
    assert art["width"] == 1024
    assert len(art["meta"]["note"]) == 200, "meta 长字符串截断"
    assert "bad" not in art["meta"], "非标量 meta 丢弃"

def test_normalize_artifacts_capped():
    from plugins.conversation_engine.core.conversation.message_content import normalize_artifact_items

    items = [{"path": f"/tmp/{i}.png"} for i in range(80)]
    assert len(normalize_artifact_items(items)) == 50


def test_normalize_artifacts_description_truncated():
    from plugins.conversation_engine.core.conversation.message_content import normalize_artifact_items

    out = normalize_artifact_items([{"path": "/tmp/a.png", "description": "说" * 500}])
    assert len(out[0]["description"]) == 300

def test_kind_badge_shows_letter(qapp):
    """徽标必须有字：构造期漏 setText 会渲成空白色块"""
    _KindBadge = _panel_mod._KindBadge

    assert _KindBadge("text").text() == "TXT"
    assert _KindBadge("file").text() == "FILE"
    assert _KindBadge("image").text() == "IMG"
    assert _KindBadge("html").text() == "HTML"

def test_kind_meta_label_is_human_readable(qapp):
    """meta 行用可读类型词而非单字母缩写"""
    assert _panel_mod._KIND_LABEL["text"] == "文本"
    assert _panel_mod._KIND_LABEL["image"] == "图像"
    assert _panel_mod._KIND_LABEL["file"] == "文件"

def test_gallery_container_is_theme_styled(panel):
    """折叠时只有缩略图有边框，展开清单保留可辨识的底色和边框。"""
    from PyQt5.QtGui import QColor

    panel.update_artifacts(_img_items(2) + [{"path": "/tmp/report.md", "kind": "text"}])
    css = panel._thumb_strip.styleSheet()
    assert "background: transparent" in css
    assert "border: none" in css
    assert "artifactSummary" in css or panel._summary_label.styleSheet(), "摘要行应有主题样式"

    derived = _panel_mod._derived_card_border()
    surface = _panel_mod._panel_card_surface()
    ratio = _panel_mod._contrast_ratio(QColor(derived), surface)
    assert ratio >= 1.5, f"派生边框对卡片合成底对比不足: {ratio:.3f}"

    panel.show()
    panel._on_collapse_clicked()  # 展开
    list_css = panel._list_wrap.styleSheet()
    assert "border-radius" in list_css, "展开列表保留圆角"
    assert f"border: 1px solid {derived}" in list_css
    assert "artifactListCard" in list_css
    assert ", 250)" in list_css

def test_derived_border_lifts_true_black(panel, monkeypatch):
    """true-black 现状 BORDER 不达标时必须派生更亮值（不改 design_tokens）"""
    from PyQt5.QtGui import QColor

    monkeypatch.setattr(_panel_mod.Colors, "refresh", lambda: None)
    monkeypatch.setattr(_panel_mod.Colors, "BORDER", "#2A2A2A")
    monkeypatch.setattr(_panel_mod.Colors, "CARD_BG", "rgba(18, 18, 18, {alpha})")
    monkeypatch.setattr(_panel_mod.Colors, "ASSISTANT_CARD_BG", "rgba(20, 20, 20, 150)")
    monkeypatch.setattr(_panel_mod.Colors, "CONTENT_BG", "#101010")
    monkeypatch.setattr("plugins.qt_frontend.utils.theme_manager.theme_manager.is_light_theme", lambda *a, **k: False)

    surface = _panel_mod._panel_card_surface()
    derived = _panel_mod._derived_card_border()
    assert derived != "#2A2A2A", "不达标时不得原值返回"
    assert _panel_mod._contrast_ratio(QColor(derived), surface) >= 1.5

def test_plugin_registers_inline_panel(qapp, fresh_registry):
    """插件把成果栏注册到卡片内嵌面板槽位"""
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

    ui_mod = import_module("plugins.artifacts-manager.ui")
    from plugins.qt_frontend.capabilities.ui_entry import UIEntry

    ui_mod.register_ui(UIEntry(UIPluginRegistry.get_instance(), "artifacts-manager"))
    info = UIPluginRegistry.get_instance().get_card_inline_panel("artifacts")
    assert info is not None
    assert info.widget_class is InlineArtifactPanel


def test_card_push_inline_items_delivers_to_panel(qapp, fresh_registry):
    """宿主通用投递：ensure_inline_panel + update_items 落到插件面板"""
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
    from plugins.qt_frontend.widgets.message_card import MessageCard

    ui_mod = import_module("plugins.artifacts-manager.ui")
    from plugins.qt_frontend.capabilities.ui_entry import UIEntry

    ui_mod.register_ui(UIEntry(UIPluginRegistry.get_instance(), "artifacts-manager"))
    card = MessageCard(role="assistant")
    try:
        n = card.push_inline_items("artifacts", [{"path": "/tmp/a.png"}])
        assert n == 1
        panel = card.get_inline_panel("artifacts")
        assert panel is not None
        assert [it["path"] for it in panel._items] == ["/tmp/a.png"]
        card.push_inline_items("artifacts", [{"path": "/tmp/b.png"}])
        assert [it["path"] for it in panel._items] == ["/tmp/a.png", "/tmp/b.png"]
    finally:
        card.deleteLater()


def test_card_gallery_height_handoff(qapp, monkeypatch, fresh_registry):
    from PyQt5.QtTest import QTest
    from PyQt5.QtWidgets import QVBoxLayout, QWidget
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
    from plugins.qt_frontend.widgets.message_card import MessageCard

    monkeypatch.setattr(_panel_mod.Animations, "motion_enabled", staticmethod(lambda: True))
    from plugins.qt_frontend.capabilities.ui_entry import UIEntry

    import_module("plugins.artifacts-manager.ui").register_ui(UIEntry(UIPluginRegistry.get_instance(), "artifacts-manager"))
    host = QWidget()
    layout = QVBoxLayout(host)
    card = MessageCard(role="assistant")
    from PyQt5.QtCore import Qt
    layout.addWidget(card, 0, Qt.AlignTop)
    layout.addStretch()
    host.resize(680, 900)
    host.show()
    try:
        card.push_inline_items("artifacts", _img_items(4))
        panel = card.get_inline_panel("artifacts")
        QTest.qWait(25)
        strip = panel._strip_visual_height()
        folded = card.height()
        panel._on_collapse_clicked()
        QTest.qWait(55)
        target = int(panel._list_anim.endValue())
        mid = card.height()
        QTest.qWait(_panel_mod.Animations.ENTER_MS + 40)
        assert folded < mid < card.height()
        assert abs(panel._list_wrap.height() - target) <= 2, (target, panel._list_wrap.height())
        panel._on_collapse_clicked()
        assert int(panel._list_anim.endValue()) == strip, (strip, folded, mid, card.height())
        QTest.qWait(45)
        current = panel._list_wrap.maximumHeight()
        panel._on_collapse_clicked()
        assert int(panel._list_anim.startValue()) == current
        QTest.qWait(_panel_mod.Animations.ENTER_MS + 40)
        panel._on_collapse_clicked()
        QTest.qWait(_panel_mod.Animations.EXIT_MS + 50)
        assert card.height() == folded
        assert not panel._thumb_strip.isHidden()
    finally:
        host.close()
        host.deleteLater()
        qapp.processEvents()


if __name__ == "__main__":
    pytest.main([__file__, "-v"])


def test_joined_artifacts_restyle_existing_rows_and_adapt_to_width(panel, qapp):
    """先到的成果加入共用面板后切换为轻量行，窄栏保留完整操作。"""
    panel.resize(620, 340)
    items = [{"path": "/tmp/game.html", "description": "检查资源路径" * 24}]
    panel.update_artifacts(items)
    panel.set_tabbed(True)
    panel.show()
    qapp.processEvents()
    assert panel._header._options_btn.isHidden()
    row = panel._list_layout.itemAt(0).widget()
    assert row.findChild(_panel_mod.QLabel, "artifactFileIcon") is not None
    assert [b.accessibleName() for b in row.findChildren(_panel_mod.QPushButton)] == ["打开成果", "打开所在文件夹"]
    note = row.findChild(_panel_mod.QLabel, "artifactDescription")
    assert note.isVisible() and "…" in note.text()
    panel.resize(300, 340)
    qapp.processEvents()
    row = panel._list_layout.itemAt(0).widget()
    buttons = row.findChildren(_panel_mod.QPushButton)
    assert len(buttons) == 2 and all(not b.text() and not b.icon().isNull() for b in buttons)
    assert all(b.geometry().right() < row.width() for b in buttons)
    assert row.findChild(_panel_mod.QLabel, "artifactDescription") is None
    assert "检查资源路径" in row.toolTip()
    panel.resize(900, 340)
    panel.update_artifacts(items + [{"path": "/tmp/code.zip", "size": 1536000}])
    qapp.processEvents()
    assert panel._list_cols == 1 and panel._header._options_btn.isHidden()
    menu = _panel_mod.QMenu(panel)
    panel._add_sort_actions(menu)
    menu.actions()[1].trigger()
    assert panel._list_layout.itemAt(0).widget().findChild(_panel_mod.QLabel, "artifactName").text() == "code.zip"


@pytest.mark.parametrize("images_first", [False, True])
def test_joined_gallery_keeps_large_images_and_file_actions(panel, qtbot, tmp_path, images_first):
    from PyQt5.QtCore import Qt
    from PyQt5.QtGui import QImage

    panel.resize(620, 360)
    path = str(tmp_path / "preview.png")
    image = QImage(160, 90, QImage.Format_RGB32)
    image.fill(Qt.blue)
    assert image.save(path)
    if images_first:
        panel.restore_items([{"path": path}])
    panel.set_tabbed(True)
    if not images_first:
        panel.update_items([{"path": path}])
    assert panel.inline_tab()["open"]
    assert panel._list_wrap.isHidden()
    panel.update_items([{"path": "/tmp/index.html"}])
    qtbot.waitUntil(lambda: bool(_strip_parts(panel)[0]) and _strip_parts(panel)[0][0].pixmap() is not None)
    thumb = _strip_parts(panel)[0][0]
    assert thumb.isVisible() and thumb.width() == thumb.height() == 84
    assert panel._list_layout.count() == 1
    assert panel._list_wrap.y() >= panel._thumb_strip.geometry().bottom()
    # QUrl 在 Windows 上返回正斜杠，校验拖拽目标对应的本地路径。
    from pathlib import Path

    assert Path(panel._make_drag(path, thumb).mimeData().urls()[0].toLocalFile()) == Path(path)
    with qtbot.waitSignal(panel.previewImageRequested) as signal:
        qtbot.mouseClick(thumb, Qt.LeftButton)
    assert signal.args == [path]
    panel.update_artifacts([{"path": "/tmp/index.html"}])
    assert panel._thumb_strip.isHidden() and not panel.inline_tab()["open"]


def test_joined_gallery_overflow_does_not_toggle_file_list(panel, qtbot):
    from PyQt5.QtCore import Qt

    panel.resize(420, 500)
    panel.set_tabbed(True)
    panel.update_items(_img_items(7) + [{"path": "/tmp/index.html"}])
    qtbot.waitUntil(lambda: len(_strip_parts(panel)[0]) == 3)
    thumbs, more = _strip_parts(panel)
    assert more[0].text() == "+4"
    height = panel._thumb_strip.height()
    qtbot.mouseClick(more[0], Qt.LeftButton)
    qtbot.waitUntil(lambda: len(_strip_parts(panel)[0]) == 7)
    assert panel._list_wrap.isVisible() and panel._list_layout.count() == 1
    assert not panel._collapsed and panel._header.isHidden()
    assert panel._thumb_strip.height() > height
    panel.resize(300, 500)
    qtbot.waitUntil(lambda: panel._strip_slot_count == 3)
    thumbs, more = _strip_parts(panel)
    qtbot.waitUntil(lambda: thumbs[3].y() > thumbs[0].y())
    assert more[0].text() == "收起"
    qtbot.mouseClick(more[0], Qt.LeftButton)
    assert panel._thumb_strip.height() == height
    assert len(_strip_parts(panel)[0]) == 2
    panel.resize(800, 500)
    qtbot.waitUntil(lambda: len(_strip_parts(panel)[0]) == 7)
    assert not _strip_parts(panel)[1]


def test_joined_media_gallery_routes_preview_and_plays_gif_on_hover(panel, qtbot, tmp_path, monkeypatch):
    from PyQt5.QtCore import QEvent, Qt
    from PyQt5.QtWidgets import QApplication

    # 两帧 1×1 GIF。用本地数据验证动画，不依赖外部解码器。
    gif = tmp_path / "demo.GIF"
    gif.write_bytes(
        bytes.fromhex(
            "47494638396101000100800000000000ffffff"
            "21f90400050000002c0000000001000100000202440100"
            "21f90400050000002c00000000010001000002024c01003b"
        )
    )
    svg = tmp_path / "icon.svg"
    svg.write_bytes(b'<svg xmlns="http://www.w3.org/2000/svg" width="12" height="12"><circle r="8"/></svg>')
    opened = []
    monkeypatch.setattr(panel, "_open_with_opener_chain", opened.append)
    monkeypatch.setattr(_panel_mod.Animations, "motion_enabled", lambda: True)
    panel.resize(620, 250)
    panel.set_tabbed(True)
    panel.restore_items([{"path": str(path)} for path in (gif, svg, tmp_path / "movie.mp4", tmp_path / "file.txt")])
    thumbs, more = _strip_parts(panel)
    assert len(thumbs) == 3 and not more and panel._list_layout.count() == 1
    motion, vector, video = thumbs
    qtbot.waitUntil(lambda: motion.pixmap() is not None and vector.pixmap() is not None)
    QApplication.sendEvent(motion, QEvent(QEvent.Enter))
    qtbot.waitUntil(lambda: motion._movie.currentFrameNumber() == 1)
    QApplication.sendEvent(motion, QEvent(QEvent.Leave))
    assert motion._movie is None
    QApplication.sendEvent(motion, QEvent(QEvent.Enter))
    panel.hide()
    assert motion._movie is None
    panel.show()
    monkeypatch.setattr(_panel_mod.Animations, "motion_enabled", lambda: False)
    QApplication.sendEvent(motion, QEvent(QEvent.Enter))
    assert motion._movie is None
    with qtbot.waitSignal(panel.previewImageRequested) as signal:
        qtbot.mouseClick(vector, Qt.LeftButton)
    assert signal.args == [str(svg)]
    qtbot.mouseClick(motion, Qt.LeftButton)
    qtbot.mouseClick(video, Qt.LeftButton)
    assert opened == [str(gif), str(tmp_path / "movie.mp4")]


def test_video_poster_is_loaded_off_gui_thread_and_cached(panel, qtbot, monkeypatch):
    from threading import get_ident

    from PyQt5.QtCore import QBuffer, QIODevice, Qt
    from PyQt5.QtGui import QImage

    buf = QBuffer()
    buf.open(QIODevice.WriteOnly)
    image = QImage(32, 24, QImage.Format_RGB32)
    image.fill(Qt.blue)
    assert image.save(buf, "PNG")
    png = bytes(buf.data())
    calls = []

    def poster(path):
        calls.append(get_ident())
        return png

    monkeypatch.setattr(_panel_mod, "video_poster", poster)
    panel.resize(620, 250)
    panel.update_items([{"path": "/tmp/test.webm"}])
    thumb = _strip_parts(panel)[0][0]
    qtbot.waitUntil(lambda: thumb.pixmap() is not None)
    assert len(calls) == 1 and calls[0] != get_ident()
    assert thumb.width() == thumb.height() == 84
    panel.set_tabbed(True)
    assert panel.inline_tab()["open"] and panel._list_wrap.isHidden()
    assert _strip_parts(panel)[0][0].pixmap() is not None
