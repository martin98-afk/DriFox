"""离屏窗口配额基准共用的输入、控件与回收拍。"""

import weakref


def feed_cards(win, registry: weakref.WeakSet, n: int, start_index: int = 0) -> int:
    """往真实容器灌 n 张卡片，登记进 _batch_cards；返回新建张数。

    防污染：卡片只经 WeakSet 登记，局部变量用完即 del，测试代码零强引用。

    每批登记可用于重建的消息，并模拟 300px 的落定高度。
    """
    from plugins.qt_frontend.widgets.message_card import MessageCard
    from plugins.qt_frontend.widgets.servo_view import ServoView

    made = 0
    for i in range(n):
        card = MessageCard("assistant")
        card.resize(900, 300)
        win.chat_layout.addWidget(card)
        # [E11-#11] 手工几何：布局未激活（不 show、不泵事件）时 addWidget 的
        # 子项 geometry 全部重叠在 (0,0)，viewport 扫描会判「全部可见」→
        # 全批保护 → 淘汰空转（第二拦截点）。纵向排开模拟布局结果：
        # 出屏窗口视口 ~900px 只覆盖前 3 张，远端批次距离判定才可信。
        card.setGeometry(0, (start_index + i) * 300, 900, 300)
        card._message_index = start_index + i
        card._lazy_rendered = True
        # 只验证配额和占位，不导航。每卡持有一个真实的网页控件，但不启动宿主。
        card.viewer = ServoView(card)
        card.viewer.setFixedHeight(300)
        card._viewer_async_height = False
        win._message_batch.append([{"role": "assistant", "content": str(start_index + i)}])
        win._batch_cards.append([card])
        registry.add(card)
        del card  # 不持有强引用
        made += 1
    # 队列排空：已手工置位 _lazy_rendered，无需懒渲染（不改业务代码，只清本实例队列）
    win._pending_lazy_cards.clear()
    win._recount_rendered_cards()
    win._visible_batch_end = len(win._batch_cards)
    win._visible_batch_start = max(0, win._visible_batch_end - win._initial_visible_batch_count)
    return made


def drain_quota(win, quota):
    # 真实淘汰链：温和层 LRU → 内部调 _unload_batch
    # 正常窗口按每帧时间预算分批卸载。此基准不泵事件，直接推进后续回收拍。
    for _ in range(len(win._batch_cards)):
        previous = win._rendered_card_count
        win._recycle_lru_batches()
        # 基准手工排布卡片，换入的占位也放回对应几何位置。
        for idx, placeholder in win._batch_placeholders.items():
            placeholder.setGeometry(0, idx * 300, 900, 300)
        if win._rendered_card_count <= quota or win._rendered_card_count == previous:
            break
