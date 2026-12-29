"""补全浮层装满一屏后，分别计量深浅切换、原主题刷新和首帧。"""

from statistics import median
from time import thread_time_ns

import pytest

from plugins.qt_frontend.utils import design_tokens
from plugins.qt_frontend.widgets.cards.floating.command_card import CommandCard
from plugins.qt_frontend.widgets.cards.floating.file_mention_card import FileMentionCard


@pytest.mark.perf
@pytest.mark.parametrize("kind", ["command", "file"])
def test_completion_appearance(qapp, qtbot, monkeypatch, kind):
    if kind == "command":
        card = CommandCard()
        card._all_items = [dict(type=kind, name=f"demo-{i}", description="编辑项目文件") for i in range(500)]
    else:
        card = FileMentionCard()
        monkeypatch.setattr(card, "_collect_mention_items", lambda: [])
        monkeypatch.setattr(card, "_collect_session_items", lambda: [])
        card._file_cache = [
            dict(type=kind, name=f"demo-{i}.py", path=f"/src/{i}", relative_path=f"src/demo-{i}.py") for i in range(500)
        ]
    qtbot.addWidget(card)
    card.resize(580, 400)
    card.show()
    card.load_items("demo")
    if kind == "file":
        card._flush_pending_filter()
    qapp.processEvents()
    assert len(card._filtered_items) >= 500
    assert not card.grab().isNull()
    theme = design_tokens.current_theme().copy()
    samples = []
    try:
        with monkeypatch.context() as patch:
            patch.setattr(design_tokens, "current_theme", lambda: theme)
            for i in range(10):
                fg, bg = ("#fafafa", "#181818") if i % 2 else ("#151515", "#f7f7f7")
                theme.update(card_bg=bg, text_primary=fg, text_secondary=fg, scrollbar_handle_bg=fg)
                start = thread_time_ns()
                card.refresh_style()
                styled = thread_time_ns()
                assert not card.grab().isNull()
                drawn = thread_time_ns()
                card.refresh_style()
                end = thread_time_ns()
                qapp.processEvents()
                samples.append(((styled - start) / 1e6, (drawn - start) / 1e6, (end - drawn) / 1e6))
    finally:
        design_tokens.Colors.refresh()
        card.dismiss()
    print(kind, "切换 / 含抓帧 / 同主题刷新 CPU ms", [round(median(v), 2) for v in zip(*samples[2:])])
