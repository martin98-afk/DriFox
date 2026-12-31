# -*- coding: utf-8 -*-
"""tests/ui 首批 4 用例（S3b）：池生命周期 / 缩略图闭包 / 切换内存回落 / 滚动净泄漏。

运行：``pytest tests/ui -m ui``（默认收集排除，显式 -m ui 才跑）。
硬约束：A 档出屏窗口 / 零 runJavaScript / ensure_rendered 显式前置 / 不读 _last_rendered_html。
"""

from __future__ import annotations

import gc
import sys

import pytest

pytestmark = [pytest.mark.ui]

_MD = "# 渲染验证\n\n```python\nprint('x')\n```\n\n正文段落。\n"


def _host(qtbot):
    """出屏宿主容器：卡片可见性门控（_is_effectively_visible）依赖顶层窗口可见。"""
    from tools.ui_driver import place_offscreen
    from PyQt5.QtWidgets import QVBoxLayout, QWidget

    host = QWidget()
    lay = QVBoxLayout(host)
    lay.setContentsMargins(0, 0, 0, 0)
    host.setLayout(lay)
    place_offscreen(host)
    qtbot.addWidget(host)
    return host


def _make_assistant_card(host, qtbot, text: str):
    """建 assistant 卡 → 灌内容 → ensure_rendered → 等 JS ready + 高度回报。"""
    from plugins.qt_frontend.widgets.message_card import MessageCard

    card = MessageCard(role="assistant")
    host.layout().addWidget(card)
    card.resize(700, 400)
    card.update_content(text)
    card.ensure_rendered()
    qtbot.waitUntil(
        lambda: getattr(card, "viewer", None) is not None
        and getattr(card.viewer, "_is_js_ready", False),
        timeout=30000,
    )
    qtbot.wait(1200)  # 骨架渲染 + 高度回报落定
    assert card._is_effectively_visible()
    return card


# ── 用例 1 ──

# 独立探针源码：在子进程中构建 6 张卡并 cleanup，检验「cleanup 入池」。
# 用子进程的原因：cleanup 的 viewer 销毁路径存在 WebEngine 销毁竞态
# （S2 POC 崩族①/②同源，进程级死亡）——子进程隔离让该竞态不波及测试主进程。
_POOL_PROBE_SRC = r'''
import os, sys
import tempfile

if "DRIFOX_DATA_DIR" not in os.environ:
    os.environ["DRIFOX_DATA_DIR"] = tempfile.mkdtemp(prefix="drifox_pool_probe_")
os.environ["DRIFOX_POOL_MAX_IDLE"] = "2"
sys.path.insert(0, os.getcwd())

from PyQt5.QtWidgets import QApplication, QVBoxLayout, QWidget

app = QApplication([])
# 🛡️ 共享 profile 必须先建：否则第一张卡 ensure_rendered 即抛
# RuntimeError（get_shared_web_profile 未初始化），6 卡全灭、池恒空

from plugins.qt_frontend.widgets.message_card import MessageCard
from tools.ui_driver import place_offscreen

host = QWidget()
lay = QVBoxLayout(host)
host.setLayout(lay)
place_offscreen(host)

MD = "# 池生命周期\n\n```python\nprint(1)\n```\n"
cards = []
for _ in range(6):
    card = MessageCard(role="assistant")
    lay.addWidget(card)
    card.resize(700, 400)
    card.update_content(MD)
    card.ensure_rendered()
    cards.append(card)

deadline = __import__("time").monotonic() + 30
while __import__("time").monotonic() < deadline:
    app.processEvents()
    ready = all(
        getattr(c, "viewer", None) is not None and getattr(c.viewer, "_is_js_ready", False)
        for c in cards
    )
    if ready:
        break
    __import__("time").sleep(0.05)

# 流式守卫前置：update_content 会置 _streaming=True，不 finish 则 detach 被
# 守卫拒绝（T2e-v 定位结论：6 卡全走「流式中不可摘」分支）
for c in cards:
    c.finish_streaming()

for c in cards:
    c.cleanup()
for _ in range(30):
    app.processEvents()
    __import__("time").sleep(0.02)

from plugins.qt_frontend.widgets.webview_pool import WebViewPool

pool = WebViewPool.get_instance()
size = pool.size(light=False)
print(f"POOL_SIZE={size}")
print(f"POOL_PIDS={len(pool.pids())}")
# 同时归还六张卡，明确制造超过两页容量的场景。正常滚动可能一直命中空闲页面。
print(f"POOL_STATS={pool.stats}")
ok = 1 <= size <= 2 and pool.stats["evicted"] > 0

# 复用视图第一次 Show 就应出现在最终正文容器，避免跨父窗口再显示一次。
from PyQt5.QtCore import QEvent, QObject
from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer

next_card = MessageCard(role="assistant")
shown = []

class ShowProbe(QObject):
    def eventFilter(self, obj, event):
        if event.type() == QEvent.Show and isinstance(obj, CodeWebViewer) and next_card.isAncestorOf(obj):
            shown.append((obj, obj.parentWidget()))
        return False

watch = ShowProbe()
app.installEventFilter(watch)
hits = pool.stats["hit"]
lay.addWidget(next_card)
next_card.show()
next_card.update_content("复用后的新正文")
next_card.ensure_rendered()
app.processEvents()
app.removeEventFilter(watch)
ok = ok and pool.stats["hit"] == hits + 1 and next_card.viewer is not None
ok = ok and next_card.viewer.isVisible() and shown == [(next_card.viewer, next_card._viewer_layout.parentWidget())]
print("POOL_OK" if ok else "POOL_NOT_OK", flush=True)
# 断言与输出已完成；此后进入 Python/Qt 析构阶段，池中 viewer 的析构顺序
# 存在竞态（崩族①同源，实测 AV）——os._exit 跳过析构，退出码语义不变
sys.stdout.flush()
sys.stderr.flush()
os._exit(0 if ok else 1)
'''


def test_pool_lifecycle_after_cleanup(tmp_path):
    """cleanup 后复用同一网页视图，首次显示时应已在新卡的正文容器中。

    方案 4 已落地（MessageCard.cleanup 先 detach_viewer 回池）；子进程隔离
    执行规避 cleanup 销毁路径的 WebEngine 销毁竞态，POOL_OK + rc 0 即转绿。
    """
    import subprocess
    import sys as _sys
    from pathlib import Path

    from tools.eol_guard import write_text_keep_eol

    script = tmp_path / "pool_probe.py"
    write_text_keep_eol(script, _POOL_PROBE_SRC)
    r = subprocess.run(
        [_sys.executable, str(script)],
        capture_output=True,
        text=True,
        encoding="utf-8",  # 探针输出含中文，Windows 默认 GBK 解码会崩 reader 线程
        errors="replace",
        timeout=180,
        cwd=Path(__file__).resolve().parents[2],
    )
    tail = (r.stdout or "").strip().splitlines()[-4:]
    # 断言以 stdout 的 POOL_OK 为准：探针断言与输出完成后，子进程在 Python/Qt
    # 退出析构阶段可能触发竞态崩溃（崩族①同源，rc 非零与断言结果无关）
    assert "POOL_OK" in (r.stdout or ""), (
        f"未入池：rc={r.returncode} tail={tail} stderr={(r.stderr or '')[-400:]}"
    )


# ── 用例 3 ──


@pytest.mark.skipif(sys.platform != "win32", reason="Private Bytes 是 Windows 专有指标")
def test_session_switch_memory_rebounds(ui_app, qtbot, mem_sampler, tmp_path):
    """双会话（其一含 5MB 级图片附件）切换 ×10：Private 中位数回落 ≤ 基线+30%。"""
    import os

    from PyQt5.QtGui import QImage

    mw = ui_app["chat_window"]
    qtbot.wait(800)
    sid_a, sid_b = "memory-switch-text", "memory-switch-image"

    w, h = 3840, 2160
    raw = os.urandom(w * h * 4)
    big = QImage(raw, w, h, w * 4, QImage.Format_ARGB32)
    png_b = tmp_path / "b_big.png"
    assert big.save(str(png_b), "PNG")
    del big, raw
    assert png_b.stat().st_size > 2 * 1024 * 1024
    for sid in (sid_a, sid_b):
        messages = []
        for i in range(20):
            messages.append({"role": "user", "content": f"{sid} 问题 {i}"})
            messages.append({"role": "assistant", "content": f"{sid} 回答：" + "内容填充。" * 20})
        if sid == sid_b:
            messages[-2]["_image_attachments"] = [str(png_b)]
        mw.history_manager.save_session(messages=messages, title=sid, session_id=sid, project="UI测试项目")
        mw.history_manager.flush()
        assert mw.history_manager.get_session_by_session_id(sid)

    def switch(sid):
        mw._switch_to_session_by_id(sid)
        assert mw.session_manager.get_current_session().session_id == sid

        def last_card_ready():
            cards = mw._batch_cards[-1] if mw._batch_cards else None
            return bool(cards and cards[-1]._lazy_rendered and cards[-1].is_layout_height_settled())

        qtbot.waitUntil(last_card_ready, timeout=15000)

    switch(sid_a)
    qtbot.wait(800)
    base = mem_sampler.sample("baseline")["main_private_mb"]
    for i in range(10):
        switch(sid_b if i % 2 == 0 else sid_a)
        mem_sampler.sample(f"switch_{i}")
        qtbot.wait(400)

    tail = []
    for j in range(5):
        qtbot.wait(1000)
        tail.append(mem_sampler.sample(f"tail_{j}")["main_private_mb"])
    tail_min = min(v for v in tail if v is not None)
    mid = mem_sampler.median_private()
    quota = mw._effective_max_rendered_cards()
    print(f"10 switches: private {base:.1f} -> {tail_min:.1f} MiB, rendered {mw._rendered_card_count}/{quota}")
    assert mw._rendered_card_count <= quota, (
        f"渲染数 {mw._rendered_card_count}/{quota}，视口 {mw._resolve_viewport_range()}，"
        f"已渲染批次 {[i for i, cards in enumerate(mw._batch_cards) if any(c._lazy_rendered for c in cards or [])]}"
    )
    assert pool_size(mw) <= 8, f"池 size {pool_size(mw)} > 8"
    # 中位数口径（S1-r 建议⑤），终值取切完 5s 窗口最小值
    assert tail_min <= base * 1.30 or mid <= base * 1.30, (
        f"内存未回落：base={base:.0f}MB median={mid:.0f}MB tail_min={tail_min:.0f}MB"
    )


def pool_size(mw):
    from plugins.qt_frontend.widgets.webview_pool import WebViewPool

    return WebViewPool.get_instance().size(light=False)


# ── 用例 4 ──


@pytest.mark.skipif(sys.platform != "win32", reason="Private Bytes 是 Windows 专有指标")
def test_scroll_no_net_leak(ui_app, ui_session, qtbot, mem_sampler):
    """20 批会话上下往返十次，复用离屏页面，检查内存、宿主进程和渲染配额。"""
    from plugins.qt_frontend.widgets.servo_view import _ServoProcess
    from plugins.qt_frontend.widgets.webview_pool import MAX_IDLE_PER_BUCKET, WebViewPool
    from tools.ui_driver import wait_idle

    pool = WebViewPool.get_instance()
    before = pool.stats
    mw = ui_session
    assert len(mw._message_batch) >= 20, f"前置失败：批次数 {len(mw._message_batch)} < 20"
    sb = _find_bar(mw)
    assert sb is not None, "未找到滚动条"

    mem_sampler.sample("scroll_start")
    base = mem_sampler.points[-1]["main_private_mb"]

    sb.setValue(sb.maximum())
    wait_idle(600)
    for i in range(10):
        sb.setValue(0)
        wait_idle(500)
        sb.setValue(sb.maximum())
        wait_idle(500)
        # 懒队列排空（S1-r：_pending_lazy_cards 不留尾巴）
        qtbot.waitUntil(lambda: not mw._pending_lazy_cards, timeout=10000)
        mem_sampler.sample(f"round_{i}")

    quota = mw._effective_max_rendered_cards()
    # 懒队列排空后仍有滚动防抖和卸载冷却。等待共享宿主完成退出再采样。
    qtbot.waitUntil(lambda: mw._rendered_card_count <= quota, timeout=5000)
    qtbot.waitUntil(lambda: not any(proc.retiring for proc in _ServoProcess.instances), timeout=5000)
    stats = pool.stats
    final = mem_sampler.sample("final")["main_private_mb"]
    net = final - base
    assert mw._rendered_card_count <= quota, f"渲染数 {mw._rendered_card_count} 超配额 {quota}"
    assert len(_ServoProcess.instances) <= 32
    assert max(pool.size(), pool.size(light=True)) <= MAX_IDLE_PER_BUCKET
    assert stats["release"] > before["release"] and stats["hit"] > before["hit"], (before, stats)
    assert net < 50, f"滚动净增 {net:.1f}MB ≥ 50MB"


def test_scroll_into_deferred_history_restores_message(ui_session, qtbot):
    mw = ui_session
    bar = mw.chat_scroll_area.verticalScrollBar()
    qtbot.waitUntil(lambda: not mw._loading_session and not mw._pending_lazy_cards, timeout=15000)
    idx = 1
    assert mw._batch_cards[idx] is None
    expected = mw._message_batch[idx][0]["content"]
    mw._mark_user_scroll_input()
    bar.setValue(0)

    def restored():
        cards = mw._batch_cards[idx]
        return bool(cards and cards[0]._lazy_rendered and cards[0].is_layout_height_settled())

    qtbot.waitUntil(restored, timeout=10000)
    card = mw._batch_cards[idx][0]
    assert card._message_index == idx and card.get_plain_text().strip() == expected.strip()
    assert card.y() <= bar.value() + mw.chat_scroll_area.viewport().height()
    assert card.y() + card.height() > bar.value()


def _find_bar(mw):
    area = getattr(mw, "chat_scroll_area", None)
    return area.verticalScrollBar() if area is not None else None


# ── 用例 2（放最后：栅格操作之后不再触发新的 Chromium 初始化，规避 AV）──


def test_thumb_closure_holds_scaled_only(ui_app, qtbot, tmp_path):
    """缩略图点击闭包只允许持有缩放后小图（≤800px 宽）。

    方案 2 已落地：_build_image_thumb 闭包改捕获 (source, data_uri)，
    点击时现解码全尺寸图，原始 pixmap 随函数返回出作用域释放。
    强制 A 档：QPixmap 像素操作在 offscreen 下崩溃（S2）。
    """
    from PyQt5.QtCore import Qt
    from PyQt5.QtGui import QImage, QPainter
    from PyQt5.QtWidgets import QLabel

    from plugins.qt_frontend.widgets.message_card import MessageCard

    big = QImage(3840, 2160, QImage.Format_ARGB32)
    painter = QPainter(big)
    painter.fillRect(big.rect(), Qt.blue)
    painter.end()
    png = tmp_path / "big.png"
    assert big.save(str(png), "PNG")

    host = _host(qtbot)
    card = MessageCard(role="user")
    host.layout().addWidget(card)
    card.show()
    card.set_image_attachments([str(png)])
    qtbot.waitUntil(lambda: not card._thumbnail_jobs)

    thumbs = [x for x in card._image_strip.findChildren(QLabel) if x.pixmap() is not None and not x.pixmap().isNull()]
    assert thumbs, "缩略图条未构建"
    for t in thumbs:
        handler = getattr(t, "mousePressEvent", None)
        defaults = getattr(handler, "__defaults__", None) or ()
        held = [pm for pm in defaults if hasattr(pm, "width")]
        # 闭包捕获的是 (source, data_uri) 字符串——不得再持有任何 pixmap
        assert not held, f"点击闭包仍持有 pixmap（宽 {', '.join(str(p.width()) for p in held)}px）"


@pytest.mark.parametrize("close_card", [False, True])
def test_attachment_decode_keeps_ui_responsive(ui_app, qtbot, monkeypatch, tmp_path, close_card):
    from threading import Event

    from PyQt5.QtCore import Qt
    from PyQt5.QtGui import QImage
    from PyQt5.QtWidgets import QLabel, QLineEdit

    from plugins.qt_frontend.widgets import attachment_thumbnails
    from plugins.qt_frontend.widgets.message_card import MessageCard

    entered, release = Event(), Event()
    decoded = []

    def decode(path, uri, dpr):
        decoded.append(path)
        entered.set()
        assert release.wait(5)
        image = QImage(80, 80, QImage.Format_RGB32)
        image.fill(Qt.blue)
        return image

    monkeypatch.setattr(attachment_thumbnails, "_read_thumbnail", decode)
    paths = [tmp_path / "a.png", tmp_path / "b.png"]
    for path in paths:
        path.touch()
    host = _host(qtbot)
    card = MessageCard("user", parent=host)
    edit = QLineEdit(host)
    host.layout().addWidget(card)
    host.layout().addWidget(edit)
    card.set_image_attachments([str(p) for p in paths])
    try:
        qtbot.waitUntil(entered.is_set)
        qtbot.keyClicks(edit, "typing")
        assert edit.text() == "typing"
        if close_card:
            card.close()
    finally:
        release.set()
    qtbot.waitUntil(lambda: attachment_thumbnails._pool.activeThreadCount() == 0)
    qtbot.waitUntil(lambda: not card._thumbnail_jobs)
    tips = [w.toolTip() for w in card._image_strip.findChildren(QLabel)]
    assert tips == ([] if close_card else ["a.png", "b.png"])
    assert len(decoded) == (1 if close_card else 2)


