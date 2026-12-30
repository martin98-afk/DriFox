"""用真实项目弹窗测量连续修改，行构造次数和首尾选择可见性独立验证。"""

from statistics import median
from time import perf_counter

import pytest
from PyQt5.QtCore import QCoreApplication, QEvent
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.widgets.cards.settings.setting_results import SettingResults
from plugins.qt_frontend.widgets.cards.settings.setting_search import Setting
from plugins.qt_frontend.widgets.new_project_dialog import NewProjectDialog

pytestmark = pytest.mark.perf


def test_project_workspaces(qtbot, qapp):
    parent = QWidget()
    qtbot.addWidget(parent)
    parent.resize(1050, 750)
    parent.show()
    paths = [f"/tmp/example/工程-{i}" for i in range(60)]
    dialog = NewProjectDialog(parent, workspaces=paths, project_name="测试")
    dialog.show()
    qtbot.waitUntil(lambda: dialog._rows.count() == len(paths))
    qtbot.wait(200)
    samples = {"切换主目录": [], "移除": [], "添加": []}

    def measure(name, action, arg):
        start = perf_counter()
        action(arg)
        qapp.processEvents()
        dialog.widget.grab()
        samples[name].append((perf_counter() - start) * 1000)
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        qapp.processEvents()

    for _ in range(10):
        paths.insert(0, paths.pop())
        measure("切换主目录", dialog._make_primary, len(paths) - 1)
        assert dialog.workspaces == paths
        measure("移除", dialog._remove_workspace, len(paths) - 1)
        assert dialog.workspaces == paths[:-1]
        measure("添加", dialog.add_workspaces, paths[-1:])
        assert dialog.workspaces == paths
    for name, costs in samples.items():
        print(f"60 个工作区 {name}，含处理事件和抓图，中位 {median(costs[1:]):.3f} ms，最大 {max(costs[1:]):.3f} ms")
    dialog.hide()


def test_setting_results_wrap(qtbot, qapp):
    view = SettingResults(None)
    qtbot.addWidget(view)
    view.resize(173, 554)
    view.show()
    items = [
        Setting("plugins", ("插件设置", f"sample-{i // 20}", "配置", f"语音播报选项{i % 20}"), str(i))
        for i in range(6000)
    ]
    view.replace(items, "语音")
    qapp.processEvents()
    samples = []
    for _ in range(10):
        for step, expected in ((-1, items[-1]), (1, items[0])):
            start = perf_counter()
            assert view.move_result(step) == expected
            qapp.processEvents()
            view.grab()
            samples.append((perf_counter() - start) * 1000)
            assert view.viewport().rect().contains(view.visualRect(view.currentIndex()))
            assert view.model().rowCount() < 100
    print(f"6000 条结果首尾跳转至抓图，中位 {median(samples[2:]):.3f} ms，最大 {max(samples[2:]):.3f} ms")


def test_setting_results_long_navigation(qtbot, qapp):
    from time import thread_time_ns

    view = SettingResults(None)
    qtbot.addWidget(view)
    view.resize(168, 454)
    items = [
        Setting("plugins", ("插件设置", f"工具组{i // 20}", "权限" if i % 2 else "配置管理与消息策略", f"选项{i}"))
        for i in range(6000)
    ]
    view.show()
    view.replace(items, "选项")
    qapp.processEvents()
    samples = []
    for row in range(1, 2401):
        start = thread_time_ns()
        item = view.move_result(1)
        qapp.processEvents()
        samples.append((thread_time_ns() - start) / 1e6)
        assert item == items[row] and view.currentIndex().data() == " › ".join(item.path)
    model = view.model()
    assert model is not None
    print(
        f"设置连续浏览 2400 项，最后 400 步 CPU 合计 {sum(samples[-400:]):.2f} ms，"
        f"最大 {max(samples[-400:]):.2f} ms，挂载 {model.rowCount()} 行"
    )
    assert model.rowCount() <= 192
