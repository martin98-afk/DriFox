# -*- coding: utf-8 -*-
"""临时探针：真窗测量历史会话页在侧栏拖拽 resize 下的帧延迟与重活来源。"""

import importlib.util
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PyQt5.QtCore import QTimer, Qt, QEvent
from PyQt5.QtWidgets import QApplication, QWidget, QVBoxLayout
from PyQt5.QtTest import QTest

QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
QApplication.setAttribute(Qt.AA_EnableHighDpiScaling)
QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps)

app = QApplication(sys.argv)

UI_DIR = ROOT / "plugins" / "history-manager" / "ui"
spec = importlib.util.spec_from_file_location(
    "history_ui_probe", str(UI_DIR / "__init__.py"), submodule_search_locations=[str(UI_DIR)]
)
pkg = importlib.util.module_from_spec(spec)
sys.modules["history_ui_probe"] = pkg
spec.loader.exec_module(pkg)
from history_ui_probe.history_web_page import HistoryPage  # noqa: E402

# ── 假数据：贴近截图（10 个项目、~45 条会话、长中文标题）──────────────
PROJECTS = [
    ("Dr iFox", ["消息卡片复用与历史会话", "修复新建会话排队消息残留", "排查新建会话路径与置顶", "修复会话置顶状态不保存", "历史页 resize 跟随优化", "统一会话 P2b 接入"]),
    ("Dr iFox-Servo", ["排查host内存堆积问题", "帧传递延迟排查", "共享内存重映射"]),
    ("Dr iFoxPlugins", ["优化音乐播放器内存占用", "优化插件市场UI布局", "开发Blender建模插件", "检查PTC及读写工具可用性", "插件热重载状态同步"]),
    ("DriFox-Desktop", ["窗口标题栏动画调优", "历史页虚拟滚动性能", "主题切换闪烁修复", "右键菜单圆角适配", "托盘图标刷新失败", "代码块高亮对比度"]),
    ("drifox-plugins2", ["模型配置按会话解析", "MCP 服务器状态面板", "插件市场版本检查", "发布工作流校验"]),
    ("scratch-a", ["测试长会话标题截断与滑动的交互细节表现"]),
    ("scratch-b", ["临时脚本"]),
    ("notes", ["读书笔记整理", "会议纪要归档"]),
    ("toolbox", ["批量重命名工具", "截图 OCR 对照"]),
    ("misc", ["杂项试验"]),
    ("alpha", ["会话归档入口整理", "欢迎页卡片优化"]),
    ("beta", ["终端集成试验", "补丁预览对比"]),
    ("gamma", ["自动标题异步落库"]),
    ("delta", ["拖拽排序条目标记"]),
    ("epsilon", ["更新日志渲染"]),
    ("zeta", ["截图粘贴预览"]),
    ("eta", ["多窗口同步状态"]),
    ("theta", ["输入法组词兼容"]),
    ("iota", ["设置页搜索"]),
    ("kappa", ["快捷键补全"]),
    ("lambda", ["主题编辑器预设"]),
    ("mu", ["字体回退链检测"]),
    ("nu", ["文件树虚拟化"]),
]
rows = []
for pi, (proj, titles) in enumerate(PROJECTS):
    for ti, title in enumerate(titles):
        rows.append(
            {
                "id": f"{proj}-{ti}",
                "title": title,
                "desc": "",
                "project": proj,
                "branch": "main" if ti % 3 == 0 else "",
                "team": "",
                "members": [],
                "selected": pi == 0 and ti == 0,
                "pinned": False,
                "state": "",
                "meta": f"{ti + 1} 分钟前",
            }
        )
DATA = {
    "tab": "history",
    "rows": rows,
    "projects": [p for p, _ in PROJECTS],
    "preferences": {
        "pinned": [],
        "folded": [],
        "hidden": [],
        "aliases": {},
        "sort": "recent",
        "layout": "group",
        "order": [],
    },
    "windowId": "",
    "filter": "__all__",
    "filterAll": "__all__",
    "finder": False,
    "embedded": True,
}

HistoryPage._data = lambda self: DATA
HistoryPage._runtime_states = staticmethod(lambda: {})
HistoryPage._save_preferences = lambda self: True
HistoryPage._load_preferences = staticmethod(lambda: dict(DATA["preferences"]))

win = QWidget()
win.setWindowTitle("probe-history-resize")
layout = QVBoxLayout(win)
layout.setContentsMargins(0, 0, 0, 0)
page = HistoryPage(win, {"embedded": True})
layout.addWidget(page)
win.resize(360, 1500)
win.show()


def until(predicate, timeout=20.0):
    deadline = time.perf_counter() + timeout
    while not predicate():
        if time.perf_counter() >= deadline:
            raise TimeoutError("wait timeout")
        QTest.qWait(10)


until(lambda: page._ready, 20)
view = page.view
servo = page._servo_view
assert servo is not None


def run_js_sync(js, timeout=5.0):
    box = {}

    def cb(value):
        box["v"] = value

    servo.runJavaScript(js, cb)
    deadline = time.perf_counter() + timeout
    while "v" not in box and time.perf_counter() < deadline:
        QTest.qWait(2)
    return box.get("v")


until(lambda: run_js_sync("1+1", 0.2) == 2, 20)
QTest.qWait(300)

# 诊断：DOM 规模与视口
info = page._view.page().runJavaScript if False else None
js_results = {}


try:
    js_results["dom"] = run_js_sync(
        "JSON.stringify({rows:document.querySelectorAll('.list-item').length,"
        "fit:document.querySelectorAll('[data-fit]').length,"
        "all:document.querySelectorAll('*').length,"
        "w:innerWidth,h:innerHeight,dpr:devicePixelRatio,font:getComputedStyle(document.body).font})"
    )
except Exception as e:  # noqa: BLE001
    js_results["dom"] = f"err {e}"

# ── 埋点 ────────────────────────────────────────────────────────────
stats = {
    "resize_sent": 0,
    "frame_buffer_sent": 0,
    "frames": 0,
    "frame_full": 0,
    "frame_partial": 0,
    "frame_times": [],
    "frame_sizes": [],
    "resize_sent_times": [],
    "present_times": [],
    "present_gaps": [],
    "events": [],
}
drag_t0 = [0.0]

orig_send = servo._send


def hooked_send(command, **fields):
    if command == "resize":
        stats["resize_sent"] += 1
        stats["resize_sent_times"].append(time.perf_counter())
    elif command == "frame_buffer":
        stats["frame_buffer_sent"] += 1
    return orig_send(command, **fields)


servo._send = hooked_send

orig_present = servo._present_frame


def hooked_present(pixels, width, height, first=0, end=None, generation=None, first_col=0, end_col=None):
    now = time.perf_counter()
    full = (first in (0, None) and (end in (None, height)))
    if end_col is None or (first_col == 0 and end_col == width):
        col_full = True
    else:
        col_full = False
    stats["frames"] += 1
    stats["frame_full" if (full and col_full) else "frame_partial"] += 1
    if stats["present_times"]:
        stats["present_gaps"].append((now - stats["present_times"][-1]) * 1000)
    stats["present_times"].append(now)
    stats["frame_sizes"].append((width, height))
    stats["events"].append(
        (
            round((now - drag_t0[0]) * 1000, 1),
            width,
            height,
            first,
            end,
            first_col,
            width if end_col is None else end_col,
            generation,
        )
    )
    return orig_present(pixels, width, height, first, end, generation, first_col, end_col)


servo._present_frame = hooked_present

# 记录 resize 发送 → 下一帧到达的延迟
resize_wait = []

# 主线程阻塞：10ms 心跳定时器
hb = {"count": 0, "max_gap": 0.0, "last": time.perf_counter()}


def heartbeat():
    now = time.perf_counter()
    gap = (now - hb["last"]) * 1000
    if gap > hb["max_gap"]:
        hb["max_gap"] = gap
    hb["last"] = now
    hb["count"] += 1


hb_timer = QTimer()
hb_timer.setInterval(10)
hb_timer.timeout.connect(heartbeat)
hb_timer.start()

import psutil  # noqa: E402

servo_pid = servo._process.processId() if servo._process is not None else None
servo_proc = psutil.Process(servo_pid) if servo_pid else None


def cpu_times():
    if servo_proc is None:
        return (0.0, 0.0)
    try:
        t = servo_proc.cpu_times()
        return (t.user, t.system)
    except Exception:  # noqa: BLE001
        return (0.0, 0.0)


# ── 拖拽模拟：侧栏宽度 360→420→360，每 16ms 一步，重复 3 轮 ──────────
stats_before_drag = dict(stats)
cpu0 = cpu_times()
t0 = time.perf_counter()
drag_t0[0] = t0
hb["max_gap"] = 0.0
hb["last"] = time.perf_counter()
hb_before_drag = hb["count"]

steps = []
widths = []
for rep in range(3):
    for w in range(360, 521, 16):
        widths.append(w)
    for w in range(520, 359, -16):
        widths.append(w)

for idx, w in enumerate(widths):
    t_step = time.perf_counter()
    win.resize(w, 1000)
    Qt_pause = 0.016 - (time.perf_counter() - t_step)
    if Qt_pause > 0:
        QTest.qWait(int(Qt_pause * 1000) or 1)
    # 记录每一步期间的帧
    steps.append((w, time.perf_counter() - t0))

QTest.qWait(600)  # 停手等待收敛

drag_elapsed = time.perf_counter() - t0
cpu1 = cpu_times()
hb_timer.stop()

# 统计
frames_during = stats["frames"] - stats_before_drag["frames"]
resize_during = stats["resize_sent"] - stats_before_drag["resize_sent"]
fb_during = stats["frame_buffer_sent"] - stats_before_drag["frame_buffer_sent"]
gaps = stats["present_gaps"]

# 每步宽度下 Servo 当前图像尺寸（滞后多少）
img_sizes = []
for w, ts in steps[::8]:
    img_sizes.append((w, ts))

# JS 侧 fit 计时：注入包装测下一次 fitAll 耗时
fit_info = run_js_sync(
    """(() => {
      if (window.__fitProbe) return 'already';
      const orig = window.fitAll;
      if (!orig) return 'no-fitAll';
      window.__fitProbe = {n:0, total:0, max:0};
      window.fitAll = function(root){
        const t = performance.now();
        const r = orig.apply(this, arguments);
        const dt = performance.now() - t;
        __fitProbe.n++; __fitProbe.total += dt; if (dt > __fitProbe.max) __fitProbe.max = dt;
        return r;
      };
      return 'wrapped';
    })()"""
)

fit_res = run_js_sync("JSON.stringify(window.__fitProbe || null)")
probe_env = run_js_sync(
    "JSON.stringify({resizeObserver: typeof ResizeObserver, fitAll: typeof fitAll, fitText: typeof fitText})"
)
fit_direct = run_js_sync(
    "(() => { if (typeof fitAll !== 'function') return null; const t = performance.now(); fitAll(); return performance.now() - t; })()"
)
out = {
    "dom": js_results.get("dom"),
    "probe_env": probe_env,
    "fit_direct_ms": fit_direct,
    "fit_probe": fit_res,
    "steps": len(widths),
    "drag_elapsed_ms": round(drag_elapsed * 1000, 1),
    "resize_sent_during": resize_during,
    "frames_during": frames_during,
    "frame_full": stats["frame_full"],
    "frame_partial": stats["frame_partial"],
    "frame_buffer_rebuilds_during": fb_during,
    "frame_gap_ms": {
        "n": len(gaps),
        "avg": round(sum(gaps) / len(gaps), 1) if gaps else 0,
        "max": round(max(gaps), 1) if gaps else 0,
        "p50": round(sorted(gaps)[len(gaps) // 2], 1) if gaps else 0,
    },
    "main_thread_max_stall_ms": round(hb["max_gap"], 1),
    "heartbeat_ticks": hb["count"] - hb_before_drag,
    "servo_cpu_during": {
        "user": round(cpu1[0] - cpu0[0], 3),
        "sys": round(cpu1[1] - cpu0[1], 3),
    },
    "qt_cpu_thread": "n/a",
    "frame_sizes_tail": stats["frame_sizes"][-6:],
    "frame_events": stats["events"][:100],
    "fit_probe_wrap": fit_info,
    "last_resize_to_last_frame_ms": round((stats["present_times"][-1] - stats["resize_sent_times"][-1]) * 1000, 1) if stats["present_times"] and stats["resize_sent_times"] else None,
}

print(json.dumps(out, ensure_ascii=False, indent=2))

page._discard_view()
win.close()
QTest.qWait(100)
app.quit()
