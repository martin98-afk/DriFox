"""页面离开、销毁和前后任务交叠时的工作树回调。"""

from importlib import import_module
from threading import Event, Thread
from types import SimpleNamespace

import pytest
from PyQt5 import sip


@pytest.fixture
def turn_page(qapp, tmp_path, monkeypatch):
    module = import_module("plugins.worktree-manager.ui.turn_changes")
    jobs = []
    pool = SimpleNamespace(start=jobs.append)
    monkeypatch.setattr(module, "QThreadPool", SimpleNamespace(globalInstance=lambda: pool))
    page = module.TurnChangesPage(tmp_path)
    page.cancel_pending()
    jobs.pop()()
    yield page, jobs
    if not sip.isdeleted(page):
        sip.delete(page)


@pytest.mark.parametrize("fail", [False, True])
def test_destroy_with_job_in_flight(turn_page, fail):
    page, jobs = turn_page
    started, release = Event(), Event()
    received = []

    def delayed():
        started.set()
        assert release.wait(5)
        if fail:
            raise OSError("模拟读取失败")
        return "旧项目"

    page._job(delayed, received.append)
    run = jobs.pop()
    thread = Thread(target=run)
    thread.start()
    try:
        assert started.wait(5)
        sip.delete(page)
    finally:
        release.set()
        thread.join(5)
    assert not thread.is_alive() and not received


def test_replaced_and_cancelled_jobs_do_not_deliver(turn_page, qtbot):
    page, jobs = turn_page
    received = []
    page._job(lambda: "旧结果", received.append)
    jobs.pop()()
    page._job(lambda: "新结果", received.append)
    jobs.pop()()
    qtbot.waitUntil(lambda: received == ["新结果"])
    page._job(lambda: received.append("不应启动"), received.append)
    page.cancel_pending()
    jobs.pop()()
    assert not page._job_timer.isActive()
    assert received == ["新结果"]
