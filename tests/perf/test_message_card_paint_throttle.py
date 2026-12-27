"""静止的历史卡片和等待首字的消息不应承担活跃流式消息的计时开销。"""

from statistics import median
from time import perf_counter

from PyQt5.QtCore import QCoreApplication, QEvent, QTimer, QVariantAnimation
from PyQt5.QtTest import QSignalSpy

from plugins.qt_frontend.widgets.message_card import MessageCard


def test_waiting_for_first_chunk_has_no_paint_timer(qtbot):
    card = MessageCard("assistant")
    qtbot.addWidget(card)
    card.show()
    ticks = QSignalSpy(card._anim_timer.timeout)
    card.start_streaming_anim()
    qtbot.wait(220)
    assert len(ticks) == 0
    assert not card._anim_timer.isActive()
    card.stop_streaming_anim()


def test_history_card_construction(qapp):
    durations = []
    counts = []
    for _ in range(7):
        cards = []
        try:
            start = perf_counter()
            for role in ("user", "assistant") * 40:
                card = MessageCard(role, animate_entry=False)
                cards.append(card)
                if role == "assistant":
                    card.set_meta_info(elapsed=3.0)
                    card.finish_streaming(history=True)
            durations.append((perf_counter() - start) * 1000)
            counts.append(sum(isinstance(c, (QTimer, QVariantAnimation)) for card in cards for c in card.children()))
        finally:
            for card in cards:
                card.cleanup()
                card.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    print(f"40 轮历史卡片构造中位数 {median(durations[1:]):.3f} ms，直接挂载的计时器和动画最多 {max(counts)} 个")
    # 与会话恢复一致，不播放入场淡入。没有页脚插件的静态卡不应创建计时器或动画。
    assert max(counts) == 0
