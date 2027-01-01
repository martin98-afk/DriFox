# 临时副本的观测入口，仅用于安装版的离屏试运行。
def _observe_surface(original):
    def observe(registry):
        import json
        from pathlib import Path
        import traceback

        from PyQt5.QtCore import QTimer
        from PyQt5.QtWidgets import QApplication

        app = QApplication.instance()
        if app.platformName() != "offscreen":
            raise RuntimeError("试运行只允许离屏模式")
        base = Path(__file__).resolve().parents[3]
        surfaces = registry["ui.surfaces"]
        result = {"ok": False}

        def drive():
            original(registry)
            registered = {row["entry_id"] for row in surfaces("stats")}
            for _ in range(60):
                rows = surfaces("resolve", target="window")
                if rows:
                    break
                yield 150
            if not rows:
                raise RuntimeError("等待聊天窗口超时")
            window = rows[0]["widget"]
            for name, width in (("wide", 1280), ("narrow", 820)):
                window.resize(width, 800)
                yield 1200
                if not window.grab().save(str(base / (name + ".png"))):
                    raise RuntimeError("窗口截图失败")
                result[name] = surfaces("snapshot")
                result[name + "_stats"] = surfaces("stats")
            if not any(row["paints"] for row in result["narrow_stats"]):
                raise ValueError("未检测到绘制。请检查目标、适用场景及绘制回调。新对话中没有历史气泡。")
            if any(row["fps"] and row["matched"] for row in result["narrow_stats"]):
                # 静置后先采样，不调用 grab，以免截图掩盖停帧。
                yield 6000
                before = {row["entry_id"]: row["paints"] for row in surfaces("stats")}
                yield 3000
                result["idle_paints"] = {
                    row["entry_id"]: row["paints"] - before.get(row["entry_id"], 0) for row in surfaces("stats")
                }
            missing = registered.difference(row["entry_id"] for row in surfaces("stats"))
            if missing:
                raise ValueError(f"试运行期间以下绘制已停止，请检查回调或主动撤销逻辑 {sorted(missing)}")
            result["ok"] = True

        steps = drive()

        # register_ui 必须同步完成，等待窗口时才交还事件循环。
        def advance():
            try:
                QTimer.singleShot(next(steps), advance)
                return
            except StopIteration:
                pass
            except Exception:
                result["error"] = traceback.format_exc()[-1400:]
            (base / "observation.json").write_bytes(json.dumps(result, ensure_ascii=False).encode())
            QTimer.singleShot(0, app.quit)

        advance()

    return observe


register_ui = _observe_surface(register_ui)  # noqa: F821
