"""在同样的设置卡上回放多张不同路径的本地背景图。"""

from time import perf_counter

import pytest
from PyQt5.QtCore import QTimer, Qt
from PyQt5.QtGui import QImage


@pytest.mark.ui
def test_preview_load(ui_app, qtbot, tmp_path, monkeypatch):
    from plugins.qt_frontend.widgets.cards.settings import llm_settings_card as settings, theme_style_card as themes

    monkeypatch.setattr(settings, "_THEME_PREVIEW_CACHE", {})
    image = QImage(3840, 2160, QImage.Format_RGB32)
    image.fill(Qt.darkBlue)
    path = tmp_path / "source.png"
    assert image.save(str(path))
    entries = []
    for i in range(12):
        target = tmp_path / f"theme{i}.png"
        target.write_bytes(path.read_bytes())
        entries.append(dict(id=f"test{i}", image=str(target), name=f"样例 {i}", accent="#3890ff"))
    monkeypatch.setattr(themes, "collect_theme_entries", lambda _: entries)
    monkeypatch.setattr(themes, "_resolve_theme_image_source", lambda entry: entry["image"])
    card = settings.LLMSettingsCard()
    qtbot.addWidget(card)
    card.resize(1050, 690)
    card.show()
    qtbot.wait(500)
    timer = QTimer()
    ticks = []
    timer.setTimerType(Qt.PreciseTimer)
    timer.timeout.connect(lambda: ticks.append(perf_counter()))
    ticks.append(perf_counter())
    timer.start(8)
    card._set_active_page("appearance")
    bound = perf_counter()
    section = card.appearanceWebSection

    def ready():
        for group in section._schema["sections"]:
            for row in group["rows"]:
                if row.get("key") == "theme_style":
                    return all(o.get("image") for o in row["options"])
        return False

    qtbot.waitUntil(ready, timeout=10000)
    ticks.append(perf_counter())
    timer.stop()
    gaps = [round(1000 * (b - a), 2) for a, b in zip(ticks, ticks[1:])]
    assert len(settings._THEME_PREVIEW_CACHE) == len(entries)
    print(
        "主题预览切页、补图及最长心跳间隔 ms",
        round(1000 * (bound - ticks[0]), 2),
        round(1000 * (ticks[-1] - ticks[0]), 2),
        sorted(gaps)[-12:],
    )
