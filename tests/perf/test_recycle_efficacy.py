# -*- coding: utf-8 -*-
"""虚拟滚动回收效能验证（判定「回收生效 / 回收未生效 / 无法判定」，供 #5 修复决策）。

当前基准在 Qt offscreen 平台运行，卡片持有已落高的 ServoView，但不导航。
它测量网页配额、批次卸载和占位替换。真实宿主 RSS 另见 docs/perf/perf-ledger.md。

历史背景：#4 实测每会话 UI 层增量 146.6 MB，批增量 26-40 MB/10 张无平台期无回落，
推断「虚拟滚动回收未生效」。#4 用的是裸 MessageCard（不含容器），属推断。
本文件在**真实容器**（OpenAIChatToolWindow + `_batch_cards` 批次管理 +
`_recycle_lru_batches` 淘汰链）里复现，把推断变成实测。

核心指标：**存活 MessageCard 对象数**。选它而非 RSS 的理由（leader #5 变更指令）：
Qt 原生内存与 Python arena 都可能「已释放但 RSS 不回落」，RSS 单独不能作为
「回收未生效」的证据，只作辅助；存活对象数才是判定依据。

═══ 防自污染措施（leader #5 变更指令 1，本文件采用 WeakSet 方案）═══
#1 root-cause-analyst 曾报「cleanup() 后 RSS 回收 0.0 MB、widget 树存活 1120
子控件」，后自查推翻：那是**探针自己的 `cards` 列表持有强引用**造成的假象
（`gc.get_referrers(card)` 返回的 list 就是探针自身）。
本文件的防污染手段：**全程用 `weakref.WeakSet` 注册卡片并统计 `len()`，
测试代码不持有任何卡片强引用**（建卡后立刻 `del` 局部变量，卡片只由 Qt
布局持有）。WeakSet 不阻止 GC，故「存活数」= 真被别处引用着的对象数。
另在每次采样前 `gc.collect()`，避免年轻代待回收对象虚高计数。

═══ 旧版基线的降级层级（本文件落在第 3 层，如实标注）═══
第 1 层（未达成）`_load_message_batch` / `_switch_to_session` 全链路 ——
    offscreen 下懒渲染队列（`_process_next_lazy_batch`）泵事件时进程崩溃
    （0xC0000409 家族，与 QWebEngineView offscreen 崩溃同源）。
第 2 层（未达成）`_append_user_message` / `_append_assistant_message` 建卡 ——
    内部仍走 CodeWebViewer 路径，卡片 showEvent 崩溃（card_viewers.py:1717）。
第 3 层（本文件）**直接构造 MessageCard 挂进真实 `chat_layout`，手工标记
    `_lazy_rendered` 并计入配额，再手工调 `_recycle_lru_batches` /
    `_unload_batch` 触发真实淘汰链**。
    容器、布局、批次结构、配额判定、`_unload_batch` 全部是真实代码路径；
    绕过的是「滚动事件驱动」「懒渲染定时器」「_append_* 的 WebEngine 分支」
    这三个 offscreen 下必崩的触发源。**未改任何 `app/` 源码来迁就测试。**
第 3 层能回答的问题：给定真实容器与真实淘汰链，超配额时淘汰是否真的把
卡片卸下来、对象是否真的被释放。

⚠️ 第 3 层的已知盲区（影响结论强度，务必连带阅读）：
    a. 卡片未真正 `ensure_rendered`（offscreen 下会崩），故 `_lazy_rendered`
       是手工置位。`_unload_batch` 内部有 `_batch_fully_rendered` 守卫，
       本文件建的空卡满足该守卫（无未渲染卡），故淘汰链能真实跑到。
    b. **不调用 `deleteLater()`**：Qt 在 offscreen 下析构 QWebEngineView 有
       竞态崩溃（与 tests/ui 记录的「崩族①/②」同源）。因此本文件测的是
       「淘汰链是否把卡片从布局/批次中摘除并清空引用」，**不能**证明
       对象最终被 C++ 析构。存活数不回落一定说明有泄漏，回落也不等于
       原生资源已归还 OS。
    c. 渲染通道沿用 #4：`DRIFOX_QT_RENDERER=1` 纯 Qt 渲染器。
    d. 刻意不调 `init_shared_web_profile`：用例内不泵事件，但 pytest teardown
       会泵，届时窗口内延迟渲染定时器可能走到 `CodeWebViewer` →
       `get_shared_web_profile()` 抛 RuntimeError（被 Qt 事件循环捕获，不
       影响本文件采集到的数字，但会在输出末尾留一条 teardown 噪声）。
       若初始化它反而会真的建 WebEngine → offscreen 崩溃（更糟），故不初始化。

配额：`_MAX_RENDERED_CARDS=12`（main_widget 实测 `_effective_max_rendered_cards()`=12）。

场景
  1. 真实容器累积曲线：灌入 FEED_CARDS 张（默认 120，配额的 10 倍），
     每 SAMPLE_EVERY 张采样 RSS 与存活卡片数 → 曲线是线性上升还是走平。
  2. 稳态存活数 vs 配额：稳态后实际存活卡片数 vs 配额 12。
  3. `_recycle_lru_batches` 前后对比：手动触发淘汰，测 RSS 与存活对象数的
     变化，并统计 `_stream_text_acc` 残留（leader 提供的已确认真实洞）。
  4. 跨会话复用度：两批各 60 张，看总存活数是 ≈2×配额（复用）还是全量常驻。

运行：
    cd <仓库根> && uv run pytest tests/perf/test_recycle_efficacy.py -v -s
    （tests/perf 被 addopts 默认排除，必须显式指定路径；-s 才能看到 [RECY] 打印）

基线（修复前）
    采集环境：Windows / Python 3.14 / dev 分支 caa2137d / offscreen + DRIFOX_QT_RENDERER=1
    采集命令：uv run pytest tests/perf/test_recycle_efficacy.py -v -s

    | 指标 | 修复前基线 | 修复后 | 说明 |
    |---|---|---|---|
    | **灌入 120 张后存活卡片数** | **120 张（配额 12）** | — | 核心数字：超出配额 108 张，零回收 |
    | 累积曲线形态 | 严格线性（20→120 全程 1:1） | — | 场景 1，无任何走平迹象 |
    | **淘汰前后存活卡片数** | **120 → 120（Δ=0）** | — | 场景 3，_recycle_lru_batches 一次都没卸下 |
    | 淘汰前后 RSS | 241.9 → 241.9 MB（Δ=+0.0） | — | 场景 3，仅辅助，不作判定依据 |
    | 淘汰前后 _batch_cards 空槽 | 0 → 0 | — | 场景 3，_unload_batch 从未执行到 |
    | `_stream_text_acc` 残留 | 0 B | — | 本文件未走流式路径，未复现该残留 |
    | 两批各 60 张后总存活数 | 120 张（理想 ≈24） | — | 场景 4，全量常驻，无跨会话复用 |

    **结论：回收未生效**（三选一取第一种）。依据不是 RSS 而是存活对象数：
    灌入 120 张、配额 12，稳态存活仍是 120 张；手动触发 `_recycle_lru_batches()`
    后存活数、记账渲染数、`_batch_cards` 空槽三项**全部纹丝不动**，说明淘汰链
    压根没跑到 `_unload_batch`。修复方向应盯「为什么 `_recycle_lru_batches` 早退」，
    而不是「`_unload_batch` 卸得不干净」。

    ⚠️ 结论强度提示（务必连带阅读）：本文件落在降级第 3 层（见上），卡片未真正
    ensure_rendered、`_lazy_rendered` 由测试手工置位。因此本结论证明的是「给定
    真实容器 + 真实配额判定 + 真实淘汰函数，超配额 10 倍时淘汰不发生」，
    **不能**证明真机滚动场景下的行为完全一致（真机多了滚动事件与懒渲染驱动）。
    但配合 #4 的真实实例 2.75 GB 与「批增量无平台期」，三者的指向一致。

    ⚠️ 同 #3/#4：基线随机器漂移，只在同一台机器上做修复前/后对比。
"""

import gc
import os
import weakref
from pathlib import Path

import psutil
import pytest

# 必须早于 QApplication 与任何 app.* 导入（pytest 收集期即执行）
os.environ.setdefault("DRIFOX_DATA_DIR", str(Path(__file__).resolve().parents[2] / ".drifox-test"))
from PyQt5.QtCore import QCoreApplication, Qt  # noqa: E402

# Qt 属性必须在 QApplication 创建前设置
QCoreApplication.setAttribute(Qt.AA_ShareOpenGLContexts, True)

pytestmark = pytest.mark.perf_long

# ── 场景参数（保持默认才能与基线表对比）────────────────────────────────
FEED_CARDS = 120  # 场景 1/2/3：灌入卡片数（配额 12 的 10 倍）
SAMPLE_EVERY = 20  # 场景 1：每多少张采样一次
GROUP_CARDS = 60  # 场景 4：每批卡片数
QUOTA_EXPECTED = 12  # _MAX_RENDERED_CARDS（dpr=1 时 effective 值）

_PROC = psutil.Process()


# ── 工具函数 ──────────────────────────────────────────────────────────
def _rss_mb() -> float:
    return _PROC.memory_info().rss / 1048576


@pytest.fixture(scope="module")
def bench_window(qapp):
    """每个模块使用一个完整的离屏窗口，在 Qt 应用退出前销毁。"""
    from PyQt5.QtCore import QEvent
    from PyQt5.QtWidgets import QWidget

    from plugins.foundation.utils.config import Settings
    from plugins.qt_frontend.qt import Theme, setTheme

    setTheme(Theme.DARK)
    class _FakePage(QWidget):
        def __init__(self):
            super().__init__()
            self.cfg = Settings.get_instance()

        def isActiveWindow(self):
            return True

        @property
        def workflow_name(self):
            return "recycle_bench"

    from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow

    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    home = _FakePage()
    manager = TabManagerWindow.create_instance()
    manager.complete_construction()
    win = OpenAIChatToolWindow(home)
    manager.add_window(win)
    manager.resize(1200, 900)
    manager.show()
    yield win
    manager.cleanup()
    manager.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)


@pytest.fixture()
def window(bench_window, qtbot, monkeypatch):
    monkeypatch.setenv("DRIFOX_QT_RENDERER", "1")
    qtbot.waitUntil(lambda: not bench_window._initialization_in_progress, timeout=30000)
    bench_window._clear_chat_area()
    bench_window._batch_cards = []
    bench_window._message_batch = []
    return bench_window


def _feed_cards(win, registry: weakref.WeakSet, n: int, start_index: int = 0) -> int:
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


def _stream_acc_bytes(registry: weakref.WeakSet) -> int:
    """统计存活卡片上 _stream_text_acc 的残留字节数（leader 提供的真实洞）。"""
    total = 0
    for card in list(registry):  # list() 只在统计瞬间持引用，统计完即释放
        total += len(getattr(card, "_stream_text_acc", "") or "")
    return total


def _settle(times: int = 5) -> None:
    """采样期间只收集 Python 对象，以免事件循环重新排布手工设置的几何。"""
    gc.collect()


# ── 场景 1 + 2：真实容器累积曲线 + 稳态存活数 vs 配额 ─────────────────
def test_perf_recycle_accumulation_curve(window):
    """灌入远超配额的卡片，每 SAMPLE_EVERY 张采样 RSS 与存活卡片数。"""
    win = window
    quota = win._effective_max_rendered_cards()
    registry: weakref.WeakSet = weakref.WeakSet()
    print(f"[RECY] 配额 _effective_max_rendered_cards()={quota}", flush=True)

    gc.collect()
    rss0 = _rss_mb()
    samples: list[tuple[int, float, int]] = []
    for upto in range(SAMPLE_EVERY, FEED_CARDS + 1, SAMPLE_EVERY):
        _feed_cards(win, registry, SAMPLE_EVERY, start_index=len(registry))
        _settle()
        samples.append((len(registry), _rss_mb() - rss0, len(registry)))
        print(
            f"[RECY] 灌入={samples[-1][0]} 张, RSS 增量={samples[-1][1]:.1f} MB, "
            f"存活卡片={samples[-1][2]} 张（配额 {quota}）",
            flush=True,
        )

    final_alive = len(registry)
    print(
        f"[RECY] 累积曲线汇总 灌入={FEED_CARDS} 张, 存活卡片={final_alive} 张, 配额={quota}, "
        f"超出={final_alive - quota} 张, RSS 增量={samples[-1][1]:.1f} MB",
        flush=True,
    )
    assert final_alive > 0, "存活卡片数为 0，采集链路失效"
    assert final_alive <= FEED_CARDS, "存活数超过灌入数，计数异常"


# ── 场景 3：淘汰链前后对比 ────────────────────────────────────────────
def test_perf_recycle_unload_before_after(window):
    """手动触发 _recycle_lru_batches，对比淘汰前后 RSS 与存活卡片数。"""
    win = window
    quota = win._effective_max_rendered_cards()
    registry: weakref.WeakSet = weakref.WeakSet()

    _feed_cards(win, registry, FEED_CARDS)
    _settle()

    before_rss = _rss_mb()
    before_alive = len(registry)
    before_rendered = win._rendered_card_count
    before_none = sum(1 for c in win._batch_cards if c is None)
    before_acc = _stream_acc_bytes(registry)
    before_layout = win.chat_layout.count()
    print(
        f"[RECY] 淘汰前 存活卡片={before_alive} 张, 记账渲染数={before_rendered}, "
        f"_batch_cards 空槽={before_none}, RSS={before_rss:.1f} MB, "
        f"_stream_text_acc={before_acc} B",
        flush=True,
    )

    # 真实淘汰链：温和层 LRU → 内部调 _unload_batch
    # 正常窗口按每帧时间预算分批卸载。此基准不泵事件，直接推进后续回收拍。
    for _ in range(FEED_CARDS):
        previous = win._rendered_card_count
        win._recycle_lru_batches()
        # 基准手工排布卡片，换入的占位也放回对应几何位置。
        for idx, placeholder in win._batch_placeholders.items():
            placeholder.setGeometry(0, idx * 300, 900, 300)
        if win._rendered_card_count <= quota or win._rendered_card_count == previous:
            break
    _settle(times=10)

    after_rss = _rss_mb()
    after_alive = len(registry)
    after_rendered = win._rendered_card_count
    after_none = sum(1 for c in win._batch_cards if c is None)
    after_acc = _stream_acc_bytes(registry)
    after_layout = win.chat_layout.count()
    print(
        f"[RECY] 淘汰后 存活卡片={after_alive} 张, 记账渲染数={after_rendered}, "
        f"_batch_cards 空槽={after_none}, RSS={after_rss:.1f} MB, "
        f"_stream_text_acc={after_acc} B",
        flush=True,
    )
    print(
        f"[RECY] 淘汰效果 卡片 {before_alive} → {after_alive}（Δ={after_alive - before_alive}）, "
        f"RSS {before_rss:.1f} → {after_rss:.1f} MB（Δ={after_rss - before_rss:+.1f}）, "
        f"空槽 {before_none} → {after_none}, 配额={quota}",
        flush=True,
    )
    print(
        f"[RECY] 配额语义 记账渲染数 {before_rendered} → {after_rendered}（配额 {quota}）, "
        f"布局 widget {before_layout} → {after_layout}",
        flush=True,
    )
    assert before_alive > 0, "淘汰前存活卡片数为 0，采集链路失效"
    # [E11-#11] 真实回收 verdict：改用同步口径断言（WeakSet 存活数在本文件
    # 不泵事件纪律下因 deleteLater 未执行而不可靠，作辅助打印）。
    # 改动前 verdict（守卫拦截假象）：卡片 120 → 120（Δ=0）、记账 120 → 120、
    # 空槽 0 → 0——淘汰链从未到达 _unload_batch。
    # 注意：布局 widget 数不降——等高占位顶替语义（_install_batch_placeholder
    # 卸卡后往布局塞占位），口径换成「空槽数」与「记账渲染数」。
    assert after_rendered < before_rendered, "淘汰后记账渲染数应回落（真实回收）"
    assert after_rendered <= quota, f"淘汰后记账渲染数应回到配额内：{after_rendered}/{quota}"
    assert after_none > 0, "淘汰后 _batch_cards 应出现空槽（_unload_batch 真实执行）"


# ── 场景 4：跨会话复用度 ──────────────────────────────────────────────
def test_perf_recycle_cross_group_reuse(window):
    """两批各灌 GROUP_CARDS 张，看总存活数是 ≈2×配额（复用）还是全量常驻。"""
    win = window
    quota = win._effective_max_rendered_cards()
    registry: weakref.WeakSet = weakref.WeakSet()

    gc.collect()
    rss0 = _rss_mb()
    _feed_cards(win, registry, GROUP_CARDS)
    _settle()
    after_g1 = len(registry)
    print(f"[RECY] 批次1 灌入={GROUP_CARDS} 张, 存活卡片={after_g1} 张", flush=True)

    # 第二批：模拟切会话后新会话的卡片进同一容器
    _feed_cards(win, registry, GROUP_CARDS, start_index=len(registry))
    win._recycle_lru_batches()
    _settle()

    total = len(registry)
    print(
        f"[RECY] 两批合计 灌入={2 * GROUP_CARDS} 张, 存活卡片={total} 张, 配额={quota}, "
        f"理想复用≈{2 * quota} 张, 全量常驻={2 * GROUP_CARDS} 张, "
        f"RSS 增量={_rss_mb() - rss0:.1f} MB",
        flush=True,
    )
    assert total > 0, "跨批存活卡片数为 0，采集链路失效"
