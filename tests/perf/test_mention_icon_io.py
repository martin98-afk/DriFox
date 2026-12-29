"""离屏测量含真实文件胶囊的输入框重绘，延迟仅注入测试目录查询。"""

import os
from statistics import median
from threading import get_ident
from time import perf_counter_ns, sleep

import pytest

from plugins.qt_frontend.widgets.bottom_input_area import SendableTextEdit


@pytest.mark.perf
@pytest.mark.parametrize("delay", [0.0, 0.001])
def test_redraw_visible_file_mentions(qtbot, qapp, tmp_path, monkeypatch, delay):
    edit = SendableTextEdit()
    qtbot.addWidget(edit)
    edit.resize(880, 280)
    edit.show()
    paths = [tmp_path / f"draft-{i:02d}.py" for i in range(24)]
    for file in paths:
        file.touch()
    names = {str(file) for file in paths}
    isdir = os.path.isdir
    probes = []
    main = get_ident()

    def detect(path):
        if path in names:
            probes.append(get_ident())
            if delay:
                sleep(delay)
        return isdir(path)

    monkeypatch.setattr(os.path, "isdir", detect)
    edit.insert_attachments([str(file) for file in paths])
    qapp.processEvents()
    viewport = edit.viewport()
    assert viewport is not None
    samples = []
    for _ in range(24):
        start = perf_counter_ns()
        assert not viewport.grab().isNull()
        samples.append((perf_counter_ns() - start) / 1e6)
        qapp.processEvents()
    qtbot.waitUntil(lambda: len(probes) >= len(names))
    print(
        f"24 文件重绘 单次目录查询延迟 {delay * 1000:g} ms "
        f"P50={median(samples):.3f} P95={sorted(samples)[22]:.3f} ms "
        f"主线程查询={probes.count(main)} 合计={len(probes)}"
    )
