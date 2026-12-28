from plugins.qt_frontend.widgets.error_card import ErrorCard


def test_error_card_folds_raw_details_by_default(qapp):
    card = ErrorCard()
    error = "[连接中断] 请稍后重试。\n\n详情: Connection reset by peer"
    card.set_error(error)

    assert card._summary.text() == "请稍后重试。"
    assert card._detail.isHidden()
    assert not card._toggle_btn.isHidden()

    card._toggle_btn.click()
    assert not card._detail.isHidden()
    assert card._detail.text() == "Connection reset by peer"

    copied = []
    card.copyRequested.connect(copied.append)
    card._copy_btn.click()
    assert copied == [error]

    card._toggle_btn.click()
    assert card._detail.isHidden()


def test_assistant_reply_stays_open_through_retry_and_failure(qapp):
    from plugins.qt_frontend.widgets.message_card import MessageCard

    card = MessageCard(role="assistant", animate_entry=False)
    bubble = card._assistant_bubble
    open_style = card.styleSheet()
    card.start_retry_anim("ConnectionError", 1, 3, 5)
    assert not card._retry_status_widget.isHidden()
    assert card._retry_attempt_label.text() == "第 1/3 次重试"
    assert card._retry_wait_label.text() == "等待 5s"
    assert card.styleSheet() == open_style

    card.stop_retry_anim()
    assert card._retry_status_widget.isHidden()
    card.start_retry_anim("ConnectionError", 3, 3, 0)
    assert card._retry_wait_label.text().startswith("重试中")
    card.set_error_state(True, "[连接失败] 请稍后重试。")
    assert card.styleSheet() == open_style
    assert bubble._color.alpha() == bubble._border_color.alpha() == 0
    assert card._retry_status_widget.isHidden()
    assert not card._error_card.isHidden()
    card.refresh_theme()
    assert card.styleSheet() == open_style
    assert bubble._color.alpha() == bubble._border_color.alpha() == 0
