# -*- coding: utf-8 -*-
"""test_welcome_panel.py — 欢迎卡片「助手」tab 渲染契约。

覆盖四处已修问题，每条都能独立复现原始故障：

1. 开关像素：旋钮 right = 17 + 16 = 33 < 轨道内容宽 34（border-box 36 含 2px 边）。
   旧值 left:18px → 18+16=34 撞内壁，圆角裁掉 2px。
2. 开关动画：状态变更后整块 HTML 重渲，transition 无处可过渡。靠 mark_toggle →
   一次性 .anim + keyframes 补出位移。
3. tooltip：不再用 title（WebEngine 原生气泡不受 Qt 主题控制，浅色下仍黑底），
   统一 data-tip 自绘；宽度必须 max-content，否则绝对定位 shrink-to-fit 挤成竖条。
4. 管理入口 / 设为主助手：欢迎卡片里可直达。
"""

from __future__ import annotations

import importlib.util
import os
import sys
import types
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_ROOT = Path(__file__).resolve().parents[3]
_UI_DIR = _ROOT / "plugins" / "assistant_hub" / "ui"

_pkg_name = "ui_plugin_assistant_hub"
if _pkg_name not in sys.modules:
    pkg = types.ModuleType(_pkg_name)
    pkg.__path__ = [str(_UI_DIR)]
    sys.modules[_pkg_name] = pkg

if "assistant_hub_manager" not in sys.modules:
    _spec = importlib.util.spec_from_file_location(
        "assistant_hub_manager", str(_ROOT / "plugins" / "assistant_hub" / "assistant_manager.py")
    )
    _mgr_mod = importlib.util.module_from_spec(_spec)
    sys.modules["assistant_hub_manager"] = _mgr_mod
    _spec.loader.exec_module(_mgr_mod)


def _load(name: str, file: str):
    full = f"{_pkg_name}.{name}"
    if full in sys.modules:
        return sys.modules[full]
    spec = importlib.util.spec_from_file_location(full, str(_UI_DIR / file))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[full] = mod
    spec.loader.exec_module(mod)
    return mod


wp = _load("welcome_panel", "welcome_panel.py")


@pytest.fixture(autouse=True)
def _clean_state():
    wp._toggled.clear()
    wp._selected.clear()
    wp._tabs.clear()
    yield
    wp._toggled.clear()
    wp._selected.clear()
    wp._tabs.clear()


# ── 1. 开关像素 ────────────────────────────────────────────


def test_switch_knob_stays_inside_track():
    """旋钮右缘不得撞到轨道内壁：left + width <= 36 - 2*border(1px)。"""
    import re

    css = wp._CSS
    track = re.search(r"\.ah2-sw\{[^}]*?width:(\d+)px;height:(\d+)px", css)
    assert track, "轨道尺寸规则缺失"
    track_w = int(track.group(1))

    knob = re.search(r"\.ah2-sw::after\{[^}]*?top:(\d+)px;left:(\d+)px;width:(\d+)px;height:(\d+)px", css)
    assert knob, "旋钮基础规则缺失"
    left_off = int(knob.group(2))
    knob_w = int(knob.group(3))

    on = re.search(r"\.ah2-sw\.on::after\{left:(\d+)px", css)
    assert on, "开启态旋钮位移缺失"
    on_left = int(on.group(1))

    # border-box：36 宽含左右各 1px 边 → 可用内容宽 34
    inner = track_w - 2
    assert left_off + knob_w <= inner, "关闭态旋钮溢出轨道"
    assert on_left + knob_w <= inner, f"开启态旋钮 {on_left}+{knob_w} 撞内壁 {inner}，会被圆角裁边"


def test_switch_has_both_track_states():
    """开/关两态都得有实底：关闭态若 transparent，看起来像禁用控件。"""
    import re

    css = wp._CSS
    base = re.search(r"\.ah2-sw\{[^}]*?background:([^;}]+)", css)
    assert base and base.group(1).strip() != "transparent"
    assert re.search(r"\.ah2-sw\.on\{[^}]*background:var\(--ah-c\)", css)


# ── 2. 开关动画 ────────────────────────────────────────────


def test_toggle_marks_anim_once():
    """mark_toggle 后第一次渲染带 .anim，第二次不带（一次性）。"""
    wp.mark_toggle("w1", "build", "memory")
    first = wp._sw_html(True, "build", "memory", wp._take_toggle_anim("w1", "build", "memory"))
    second = wp._sw_html(True, "build", "memory", wp._take_toggle_anim("w1", "build", "memory"))
    assert "anim" in first
    assert "anim" not in second


def test_toggle_anim_expires():
    """超时未渲染（切走标签页）不应在很久以后突然播动画。"""
    wp.mark_toggle("w1", "build", "memory")
    for key in list(wp._toggled):
        wp._toggled[key] -= wp._TOGGLE_ANIM_TTL + 0.1
    assert wp._take_toggle_anim("w1", "build", "memory") is False


def test_toggle_anim_keyframes_both_directions():
    """开→关与关→开都要有动画，只补一个方向会出现「点下去瞬移、点回来滑动」。"""
    css = wp._CSS
    assert "@keyframes ah2SwToOn" in css
    assert "@keyframes ah2SwToOff" in css
    assert "@keyframes ah2SwTrackToOn" in css
    assert "@keyframes ah2SwTrackToOff" in css
    # 关闭方向由基础 .anim 承担，开启方向由 .anim.on 覆盖（后者必须在后面）
    assert css.index(".ah2-sw.anim::after") < css.index(".ah2-sw.anim.on::after")
    assert "ah2SwToOff" in css.split(".ah2-sw.anim::after")[1].split("}")[0]
    assert "ah2SwToOn" in css.split(".ah2-sw.anim.on::after")[1].split("}")[0]


# ── 3. tooltip ─────────────────────────────────────────────


def test_switch_uses_data_tip_not_title():
    html = wp._sw_html(True, "build", "memory")
    assert "data-tip=" in html
    assert "title=" not in html


def test_tip_has_width_max_content():
    """绝对定位 auto 宽按 shrink-to-fit 收窄到父容器 → 中文被逐字折成竖排。"""
    assert "width:max-content" in wp._CSS


def test_no_title_attribute_left_in_panel():
    """面板内所有提示都走 data-tip：残留 title 意味着仍会出现黑底原生气泡。"""
    html = wp.render_welcome_panel({"window_id": "w-tip"})
    assert " title=" not in html


# ── 4. 管理 / 设为主助手 ───────────────────────────────────


def test_promote_button_only_on_non_primary():
    mgr_mod = sys.modules["assistant_hub_manager"]

    class _A:
        def __init__(self, aid, primary):
            self.id = aid
            self.name = aid
            self.color = "#7C3AED"
            self.primary = primary
            self.tool_access = "full"

    class _Mgr:
        def assistant_avatar_path(self, aid):
            return None

        def prompt_stats(self, aid):
            return {}

    primary_html = wp._render_agent_card(_Mgr(), _A("a1", True), False)
    other_html = wp._render_agent_card(_Mgr(), _A("a2", False), False)
    assert wp.ACTION_PRIMARY not in primary_html, "主助手卡不该出现提权入口"
    assert wp.ACTION_PRIMARY in other_html
    assert mgr_mod  # 仅为确认 manager 模块已装配


def test_promote_is_nested_context_tag():
    """提权入口必须自带 data-type：外层也要 data-type，_closestTag 先命中最内层。"""

    class _A:
        id = "a2"
        name = "花子"
        color = "#7C3AED"
        primary = False
        tool_access = "full"

    class _Mgr:
        def assistant_avatar_path(self, aid):
            return None

        def prompt_stats(self, aid):
            return {}

    html = wp._render_agent_card(_Mgr(), _A(), False)
    outer = html.index(f'data-type="{wp.ACTION_SELECT}"')
    inner = html.index(f'data-type="{wp.ACTION_PRIMARY}"')
    assert outer < inner, "提权入口必须在卡片内部（DOM 更深处）才会优先命中"


def test_promote_hidden_until_card_hover():
    """平时不显示星标（否则每张非主助手卡都挂个星星，视觉噪音）。"""
    css = wp._CSS
    base = css.split(".ah2-promote{")[1].split("}")[0]
    assert "opacity:0" in base.replace(" ", "")
    hover = css.split(".ah2-ag:hover .ah2-promote{")[1].split("}")[0]
    assert "opacity:1" in hover.replace(" ", "")


def test_promote_vertically_centered():
    """星标靠 top:50% + translateY(-50%) 居中；漏掉 translateY 会整体下移半格。"""
    css = wp._CSS
    base = css.split(".ah2-promote{")[1].split("}")[0].replace(" ", "")
    assert "top:50%" in base
    assert "translateY(-50%)" in base
    # hover 放大时必须保留 translateY，否则点上去会跳一下
    hover = css.split(".ah2-promote:hover{")[1].split("}")[0].replace(" ", "")
    assert "translateY(-50%)" in hover


def test_hovered_card_raises_stacking_context():
    """悬停卡片必须提层叠，否则 tooltip 被后面的兄弟卡片压住。

    .ah2-ag:hover 带 transform:translateY(-1px)，这会创建层叠上下文；tooltip 是
    卡片内部的 ::before，z-index:30 只在卡片内部生效，越不过兄弟卡（实测被
    「新建助手」压住）。必须给悬停卡自身提 z-index。
    """
    css = wp._CSS
    hover = css.split(".ah2-ag:hover{")[1].split("}")[0].replace(" ", "")
    assert "z-index:" in hover, "悬停卡片未提层叠，tooltip 会被兄弟卡压住"


def test_agent_card_tip_opens_upward():
    """助手条处向下展开会顶到 body.welcome-page 的 overflow 边界被裁掉。

    助手条靠近页面底部，向下展开没有空间；向上则落在记忆/经验面板的留白上。
    """
    import re

    css = wp._CSS
    m = re.search(r"\.ah2-ag \[data-tip\]:hover::before\{([^}]*)\}", css)
    assert m, "助手条 tooltip 定位规则缺失"
    body = m.group(1).replace(" ", "")
    assert "top:auto" in body, "未取消向下展开"
    assert "bottom:calc(100%+6px)" in body, "未改为向上展开"


def test_tip_position_rule_does_not_hit_promote():
    """.ah2 [data-tip] 的 position:relative 会覆盖星标的 absolute。

    两者权重相同（.ah2 + 类 = 0,2,0 vs 单类 0,1,0 —— 实际 [data-tip] 那条更高），
    星标一旦被降级成 relative 就变成 flex item：挤占卡片右侧宽度、top:50% 改
    为相对自身偏移，整颗星掉到卡片下沿外（实测 centerOffset 26px）。
    """
    css = wp._CSS
    # 定位规则必须把星标排除掉
    assert ".ah2 [data-tip]:not(.ah2-promote){position:relative}" in css
    # 不允许存在未排除星标的通用规则
    assert ".ah2 [data-tip]{position:relative}" not in css.replace(
        ".ah2 [data-tip]:not(.ah2-promote){position:relative}", ""
    )
    # 星标自身必须还是 absolute
    base = css.split(".ah2-promote{")[1].split("}")[0].replace(" ", "")
    assert "position:absolute" in base


def test_agent_card_has_promote_class():
    """有星标的卡要带 has-promote（右侧让位），主助手卡不带。"""

    class _Mgr:
        def assistant_avatar_path(self, aid):
            return None

        def prompt_stats(self, aid):
            return {}

    class _A:
        def __init__(self, primary):
            self.id = "a2"
            self.name = "花子"
            self.color = "#7C3AED"
            self.primary = primary
            self.tool_access = "full"

    assert "has-promote" in wp._render_agent_card(_Mgr(), _A(False), False)
    assert "has-promote" not in wp._render_agent_card(_Mgr(), _A(True), False)


def test_manage_button_uses_open_action():
    """「编辑助手 ›」走 ACTION_OPEN，并带当前选中助手 id（点击后据此定位）。"""
    html = wp.render_welcome_panel({"window_id": "w-open"})
    assert f'data-type="{wp.ACTION_OPEN}"' in html
    assert "编辑助手" in html
    assert "管理 ›" not in html


def test_no_data_content_ends_with_pipe():
    """data-content 不得以 "|" 结尾——会吃掉 pywebview 的 ||| 分隔符。

    派发协议是 ``pywebview_action:context|||<content>|||<type>``，content 直接
    拼接进去。尾随竖线会变成 4 个连续竖线，split("|||") 从中间切开：

        content="build|" → parts[2] == "|assistant-hub-open"

    action 变成带前导竖线的字符串，注册表查不到 → 静默丢弃，用户视角「点了
    没反应」。两段式 "build|memory" 只有一个竖线、不与分隔符相连，所以正常。
    """
    import re

    html = wp.render_welcome_panel({"window_id": "w-pipe"})
    bad = [m for m in re.findall(r'data-content="([^"]*)"', html) if m.endswith("|")]
    assert not bad, f"data-content 以竖线结尾会被协议吃掉：{bad}"


def test_no_data_content_has_triple_pipe():
    """含 "|||" 的 content 会直接截断消息，同样必须禁止。"""
    import re

    html = wp.render_welcome_panel({"window_id": "w-pipe2"})
    bad = [m for m in re.findall(r'data-content="([^"]*)"', html) if "|||" in m]
    assert not bad, f"data-content 含 ||| 会截断消息：{bad}"


def test_promote_offset_from_right_edge():
    """星标贴卡片右缘会顶到圆角，需留出内边距（用户在 6px 时要求再往左）。"""
    import re

    base = wp._CSS.split(".ah2-promote{")[1].split("}")[0].replace(" ", "")
    right = int(re.search(r"right:(\d+)px", base).group(1))
    assert right >= 12, f"星标距右缘 {right}px 太贴边"


def test_open_action_switches_back_to_assistant_page():
    """卡片上次停在「子代理」页时，唤出后必须切回「助手」页才看得到编辑区。"""
    import inspect

    sys.path.insert(0, str(_ROOT / "plugins" / "assistant_hub" / "ui"))
    ui_init = _ROOT / "plugins" / "assistant_hub" / "ui" / "__init__.py"
    src = ui_init.read_text(encoding="utf-8")
    handler = src.split("def _on_welcome_open(")[1].split("\ndef ")[0]
    assert '_switch_page("assistant")' in handler, "唤出后未切回助手页"
    assert "reveal_floating_card" in handler, "应走幂等唤出而非 toggle"
    assert inspect.ismodule(wp)
