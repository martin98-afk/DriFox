# -*- coding: utf-8 -*-
"""插件开发探针 —— 让 AI 在无源码环境里测任何 UI 插件。

设计原则
--------
探针与被测插件**完全分离**：被测插件不需要自带任何测试代码，加载失败时
探针照样能用（能告诉 AI 「它没加载成功，日志里有这行错」）。

一个工具 ``ui_probe`` 覆盖四层验证：L1 插件状态 → L2 注册项 → L3 控件树
→ L4 截图。参数控制做到哪一层。
"""
from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

from loguru import logger

from app.plugins.sdk import ToolResult, caps_for, post_to_main

# ── 主线程执行工具（Qt 操作必须在主线程） ──────────────────────


def _run_on_main(fn, timeout: float = 5.0) -> Dict[str, Any]:
    """在 Qt 主线程跑 fn，返回它写入 box 的结果。超时返回 error。"""
    box: Dict[str, Any] = {}

    def _wrap():
        try:
            box.update(fn())
        except Exception as e:  # noqa: BLE001 - 探针自身不能把异常抛给调用方
            box["error"] = f"{type(e).__name__}: {e}"

    post_to_main(_wrap)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if box:
            return box
        time.sleep(0.05)
    return {"error": f"主线程执行超时（{timeout}s），可能界面卡住"}


# ── L1：插件加载状态（不碰 Qt，失败也能查） ────────────────


def _plugin_status(name: str) -> List[str]:
    lines: List[str] = []
    pread = caps_for("plugin.read")
    if not pread:
        return ["[L1] plugin.read 能力不可用（探针 manifest 缺声明？）"]
    api = pread()
    info = api["get"](name)
    if info is None:
        lines.append(f"[L1] 插件 {name} **不在已发现列表**")
        lines.append("     → 目录不对、plugin.json 非法，或没挂载成功")
        return lines

    enabled = api["is_enabled"](name)
    blocked = bool(getattr(info, "load_blocked", False))
    path = getattr(info, "path", "?")
    manifest = getattr(info, "manifest", None) or {}

    lines.append(f"[L1] 已发现: True  已启用: {enabled}  被门禁拦截: {blocked}")
    lines.append(f"     路径: {path}")
    ver = manifest.get("version", "(未写)")
    api_ver = manifest.get("api_version", 1)
    comps = [k for k, v in (manifest.get("components") or {}).items() if v]
    caps = manifest.get("capabilities") or []
    lines.append(f"     version={ver} api_version={api_ver}")
    lines.append(f"     components={comps}")
    lines.append(f"     capabilities={len(caps)} 项")

    warnings = getattr(info, "manifest_warnings", None) or []
    if warnings:
        lines.append(f"     ⚠ manifest 警告 {len(warnings)} 条:")
        for w in warnings[:5]:
            lines.append(f"       - {w}")

    return lines


# ── L2：组件注册项 ──────────────────────────────────────────


def _registered(name: str) -> List[str]:
    lines: List[str] = []
    try:
        from app.plugins.registries.ui_plugin_registry import UIPluginRegistry

        reg = UIPluginRegistry.get_instance()

        cards = [
            cid
            for cid, info in reg.get_floating_cards().items()
            if getattr(info, "plugin_name", "") == name
        ]
        lines.append(f"[L2] 浮动卡: {cards or '无'}")

        side = [
            i.item_id
            for i in reg.get_sidebar_items()
            if getattr(i, "plugin_name", "") == name
        ]
        if side:
            lines.append(f"[L2] 侧栏项: {side}")

        btns = [
            b.button_id
            for b in reg.get_input_buttons()
            if getattr(b, "plugin_name", "") == name
        ]
        if btns:
            lines.append(f"[L2] 输入按钮: {btns}")

        wb = [
            w.page_id
            for w in reg.get_workbench_tabs()
            if getattr(w, "plugin_name", "") == name
        ]
        if wb:
            lines.append(f"[L2] 工作台页: {wb}")

        wins = [
            w.window_id
            for w in reg.get_window_infos()
            if getattr(w, "plugin_name", "") == name
        ]
        if wins:
            lines.append(f"[L2] 独立弹窗: {wins}")

        cmds = [
            c for c in reg.get_ui_command_names() if c
        ]
        mine = [c for c in cmds if name.replace("-", "_") in c or name in c]
        if mine:
            lines.append(f"[L2] UI 命令(疑似): {mine[:8]}")
    except Exception as e:  # noqa: BLE001
        lines.append(f"[L2] UI 注册表查询失败: {type(e).__name__}: {e}")

    try:
        tread = caps_for("tool.read")
        if tread:
            tapi = tread()
            tools = [
                n
                for n in tapi["names"]
                if n.startswith(name) or f"_{name}_" in n
            ]
            lines.append(f"[L2] 工具(前缀匹配): {tools or '无'}")
    except Exception as e:  # noqa: BLE001
        lines.append(f"[L2] 工具注册表查询失败: {e}")

    return lines


# ── L3：控件树 ──────────────────────────────────────────────


def _inspect_widget(card_id: str, limits: int = 15) -> Dict[str, Any]:
    def _do() -> Dict[str, Any]:
        from PySide6.QtWidgets import QLabel, QPushButton, QWidget

        from app.plugins.registries.ui_plugin_registry import UIPluginRegistry

        reg = UIPluginRegistry.get_instance()
        w = reg.get_floating_card_widget(card_id)
        if w is None:
            return {
                "error": f"卡片 {card_id} 未创建（先调 ui_probe 带 open_card=true）"
            }

        children = w.findChildren(QWidget)
        zero = [
            type(c).__name__
            for c in children
            if c.isVisible() and (c.width() <= 1 or c.height() <= 1)
        ]
        labels = [lb.text()[:40] for lb in w.findChildren(QLabel) if lb.text().strip()]
        buttons = [b.text()[:30] for b in w.findChildren(QPushButton)]

        return {
            "visible": w.isVisible(),
            "size": [w.width(), w.height()],
            "has_layout": w.layout() is not None,
            "child_count": len(children),
            "labels": labels[:limits],
            "buttons": buttons[:limits],
            "zero_size_visible": zero[:8],
            "classes": sorted({type(c).__name__ for c in children})[:limits],
        }

    return _run_on_main(_do)


# ── L4：截图 ────────────────────────────────────────────────


def _grab(card_id: str) -> Dict[str, Any]:
    def _do() -> Dict[str, Any]:
        from PySide6.QtCore import QBuffer, QByteArray, QIODevice

        from app.plugins.registries.ui_plugin_registry import UIPluginRegistry

        reg = UIPluginRegistry.get_instance()
        w = reg.get_floating_card_widget(card_id)
        if w is None:
            return {"error": f"卡片 {card_id} 未创建"}
        if not w.isVisible():
            return {"error": f"卡片 {card_id} 已建但不可见，无法截图"}
        pix = w.grab()
        if pix.isNull():
            return {"error": "grab() 返回空图（控件尺寸为 0？）"}
        ba = QByteArray()
        buf = QBuffer(ba)
        buf.open(QIODevice.WriteOnly)
        pix.save(buf, "PNG")
        buf.close()
        return {
            "png": bytes(ba.data()),
            "size": [pix.width(), pix.height()],
        }

    return _run_on_main(_do, timeout=8.0)


# ── 交互：点按钮 ────────────────────────────────────────────


def _click(card_id: str, button_text: str) -> Dict[str, Any]:
    def _do() -> Dict[str, Any]:
        from PySide6.QtWidgets import QPushButton

        from app.plugins.registries.ui_plugin_registry import UIPluginRegistry

        reg = UIPluginRegistry.get_instance()
        w = reg.get_floating_card_widget(card_id)
        if w is None:
            return {"error": f"卡片 {card_id} 未创建"}
        all_btns = w.findChildren(QPushButton)
        match = [b for b in all_btns if b.text() == button_text]
        if not match:
            return {
                "error": f"找不到按钮 {button_text!r}",
                "available": [b.text() for b in all_btns][:15],
            }
        btn = match[0]
        if not btn.isEnabled():
            return {"error": f"按钮 {button_text!r} 是禁用状态"}
        btn.click()
        return {"clicked": True}

    return _run_on_main(_do)


# ── 工具入口 ────────────────────────────────────────────────


def ui_probe(
    plugin_name: str = "",
    card_id: str = "",
    open_card: bool = False,
    close_after: bool = False,
    screenshot: bool = True,
    inspect_tree: bool = True,
    click_button: str = "",
    wait_ms: int = 600,
    **kwargs,
) -> ToolResult:
    """探测一个插件（或它的卡片）：加载状态、注册项、控件树、截图、按钮点击。"""
    lines: List[str] = []
    ok = True
    images = None

    if not plugin_name and not card_id:
        return ToolResult(
            success=False,
            error="至少给 plugin_name 或 card_id 之一",
        )

    # L1
    if plugin_name:
        lines.extend(_plugin_status(plugin_name))

    # 卡片 id 缺省时，从注册表里反查该插件的卡
    cid = card_id
    if not cid and plugin_name:
        try:
            from app.plugins.registries.ui_plugin_registry import UIPluginRegistry

            reg = UIPluginRegistry.get_instance()
            cards = [
                k
                for k, info in reg.get_floating_cards().items()
                if getattr(info, "plugin_name", "") == plugin_name
            ]
            if cards:
                cid = cards[0]
                lines.append(f"[L2] 自动选中卡片: {cid}")
        except Exception:
            pass

    # L2
    if plugin_name:
        lines.extend(_registered(plugin_name))

    # 开卡片
    if cid and open_card:
        show = caps_for("ui.card.show")
        if not show:
            lines.append("[L3] ui.card.show 能力不可用，无法自动开卡")
            ok = False
        else:
            try:
                show(cid)
                time.sleep(max(0, wait_ms) / 1000.0)
                lines.append(f"[L3] 已请求显示卡片 {cid}")
            except Exception as e:  # noqa: BLE001
                lines.append(f"[L3] 开卡失败: {e}")
                ok = False

    # L3 控件树
    if cid and inspect_tree:
        info = _inspect_widget(cid)
        if "error" in info:
            lines.append(f"[L3] {info['error']}")
            ok = False
        else:
            lines.append(
                f"[L3] 可见={info['visible']} 尺寸={info['size']} "
                f"有布局={info['has_layout']} 子控件={info['child_count']}"
            )
            if info["classes"]:
                lines.append(f"[L3] 控件类型: {info['classes']}")
            if info["labels"]:
                lines.append(f"[L3] 文本: {info['labels']}")
            if info["buttons"]:
                lines.append(f"[L3] 按钮: {info['buttons']}")
            if info["zero_size_visible"]:
                lines.append(
                    f"[L3] ⚠ 零尺寸可见控件 {info['zero_size_visible']}（布局没生效？）"
                )
                ok = False

    # 点击
    if cid and click_button:
        res = _click(cid, click_button)
        if "error" in res:
            lines.append(f"[L4] 点击失败: {res['error']}")
            if res.get("available"):
                lines.append(f"[L4] 可用按钮: {res['available']}")
            ok = False
        else:
            lines.append(f"[L4] 已点击按钮 {click_button!r}")
            time.sleep(max(0, wait_ms) / 1000.0)

    # L4 截图
    if cid and screenshot:
        shot = _grab(cid)
        if "error" in shot:
            lines.append(f"[L4] 截图失败: {shot['error']}")
        else:
            import base64

            images = {
                "mime": "image/png",
                "data": base64.b64encode(shot["png"]).decode(),
            }
            lines.append(f"[L4] 已截图 {shot['size']}，见附图")

    # 收尾
    if cid and close_after:
        hide = caps_for("ui.card.hide")
        if hide:
            try:
                hide(cid)
                lines.append(f"[清理] 已关闭卡片 {cid}")
            except Exception as e:  # noqa: BLE001
                lines.append(f"[清理] 关卡失败: {e}")

    return ToolResult(success=ok, content="\n".join(lines), image_data=images)


def register(registry):
    registry.register(
        name="ui_probe",
        description=(
            "探测插件状态与 UI：查插件是否加载/被拦截、注册了哪些组件、"
            "卡片的控件树与尺寸、截图（视觉模型可见）、点击指定按钮。"
            "开发 UI 插件时用它验证，被测插件不需要自带测试代码。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "plugin_name": {
                    "type": "string",
                    "description": "插件名，如 my-plugin。用于查加载状态与注册项",
                },
                "card_id": {
                    "type": "string",
                    "description": "卡片 ID。省略时自动选该插件注册的第一张卡",
                },
                "open_card": {
                    "type": "boolean",
                    "description": "是否先打开卡片再探测（卡未创建时必填 true）",
                },
                "screenshot": {
                    "type": "boolean",
                    "description": "是否截图返回（默认 true，需视觉模型才能看）",
                },
                "inspect_tree": {
                    "type": "boolean",
                    "description": "是否检查控件树（默认 true）",
                },
                "click_button": {
                    "type": "string",
                    "description": "要点击的按钮文本，如「刷新」。省略则不点",
                },
                "close_after": {
                    "type": "boolean",
                    "description": "探测完是否关闭卡片（默认 false，方便你接着看）",
                },
                "wait_ms": {
                    "type": "integer",
                    "description": "开卡/点击后等待毫秒数，默认 600",
                },
            },
        },
        handler=ui_probe,
        danger="safe",
        metadata={
            "ui_managed": True,
            "no_prune": True,
            "no_offload": True,
        },
    )
    logger.info("[devtools] ui_probe 已注册")
