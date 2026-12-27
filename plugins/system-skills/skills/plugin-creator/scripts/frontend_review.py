"""对同一份用户插件源码执行多方案试验。每份候选有自己的桌面、数据和事务副本。"""

import json
import re
import runpy
import secrets
import shutil
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

_engine = runpy.run_path(str(Path(__file__).with_name("frontend_trial.py")))
_digest = _engine["_fingerprint"]
_save = _engine["_save"]
_archive = _engine["_archive"]


def _read(path):
    if path.resolve() != path:
        raise ValueError("设计记录路径已变化")
    return json.loads(path.read_bytes())


def _current(out):
    pointer = out / "passed.json"
    return _read(pointer) if pointer.is_file() else {}


def _verify(out, name, entry):
    rev = entry.get("revision")
    if not isinstance(rev, str) or not re.fullmatch("[a-f0-9]{6,32}", rev):
        raise ValueError("无效的试运行编号")
    source = out / ("rev-" + rev) / "source" / name
    if not source.is_dir() or source.resolve() != source or _digest(source) != entry.get("sha256"):
        raise ValueError("已通过版本损坏，请重新试运行")
    return source


@contextmanager
def _lock(out):
    lock = out / ".publishing"
    try:
        lock.mkdir()
    except FileExistsError as exc:
        raise ValueError("该草稿正在提交，请稍后重试") from exc
    try:
        yield
    finally:
        lock.rmdir()


def _commit(draft, expected, old, new, *, reason, comparison=None):
    """先准备完整副本。移动旧稿后再次核对，失败则连同指针一起保留。"""
    out = _archive(draft)
    source = _verify(out, draft.name, new)
    with tempfile.TemporaryDirectory(dir=out) as td:
        tmp = Path(td)
        pending = tmp / draft.name
        shutil.copytree(source, pending)
        if _digest(pending) != new["sha256"]:
            raise ValueError("候选副本已变化")
        saved = out / ("rejected-" + secrets.token_hex(8))
        decision = {**new, "reason": reason}
        if comparison is not None:
            decision["pending_round"] = comparison["round_id"]
            comparison["baseline"] = decision
            _save(out / ("round-" + decision["pending_round"]) / "report.json", comparison)
        _save(tmp / "next.json", decision)
        with _lock(out):
            if _current(out) != old or not draft.is_dir() or _digest(draft) != expected:
                raise ValueError("检测到并行修改，已保留当前草稿，请重新试运行")
            if expected == new["sha256"] or (comparison is not None and comparison.get("working_sha256") == expected):
                (tmp / "next.json").replace(out / "passed.json")
                return None, decision
            draft.rename(saved)
            try:
                if _digest(saved) != expected:
                    raise ValueError("提交期间源码被修改")
                pending.rename(draft)
                try:
                    (tmp / "next.json").replace(out / "passed.json")
                except BaseException:
                    draft.rename(pending)
                    raise
            except BaseException:
                if not draft.exists():
                    saved.rename(draft)
                raise
    return saved, decision


def _sheet(folder, rows):
    from PyQt5.QtCore import Qt
    from PyQt5.QtGui import QImage, QPainter

    # 从实测帧等比缩放，每行依次是宽、窄屏。无需创建新的 QApplication。
    canvas = QImage(1350, 456 * len(rows), QImage.Format.Format_RGB32)
    canvas.fill(0xFF303030)
    signatures = []
    painter = QPainter(canvas)
    try:
        for i, row in enumerate(rows):
            colors = []
            for j, shot in enumerate(("wide", "narrow")):
                image = QImage(str(folder.parent / ("rev-" + row["revision"]) / (shot + ".png")))
                if image.isNull():
                    raise ValueError("缺少实测帧")
                image.setDevicePixelRatio(1)
                thumb = image.scaled(
                    666, 448, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
                )
                painter.drawImage(j * 675 + 3, 456 * i + 4, thumb)
                colors.extend(
                    thumb.pixel(x, y) & 0xF0F0F0
                    for x in range(3, thumb.width(), 9)
                    for y in range(3, thumb.height(), 9)
                )
            signatures.append(colors)
    finally:
        painter.end()
    for i, current in enumerate(signatures):
        for j, other in enumerate(signatures[:i]):
            if len(current) == len(other) and current:
                changed = sum(x != y for x, y in zip(current, other)) / len(current)
                rows[i].setdefault("画面差异占比", {})[rows[j]["name"]] = round(changed, 3)
                if changed < 0.012 and rows[i]["name"] != "previous":
                    rows[i]["risks"].append("画面与 " + rows[j]["name"] + " 几乎相同，请确认设计参数用于渲染")
    if not canvas.save(str(folder / "comparison.png")):
        raise ValueError("保存对照图失败")


def _run_one(name, root, entry, host, steps, challenge) -> dict:
    plugin = root / entry / "plugin-drafts" / name
    shutil.copytree(root / "seed" / name, plugin)
    _save(plugin / "ui/active-design.json", dict(name=entry, format="drifox.frontend.v1"))
    report = {}
    try:
        _engine["trial"](plugin, host, steps, report=report, challenge=challenge)
    except (OSError, ValueError, TypeError) as exc:
        folder = report.get("folder")
        if folder and (Path(folder) / "failure.png").is_file():
            shutil.copyfile(Path(folder) / "failure.png", root / (entry + "-failed.png"))
        return dict(name=entry, error=str(exc).split("草稿 /")[0][-520:])
    snap = Path(report["folder"])
    rev = secrets.token_hex(8)
    report.pop("folder")
    report["revision"] = rev
    _save(snap / "report.json", report)
    dest = root.parent / ("rev-" + rev)
    snap.rename(dest)
    return _row(entry, rev, _digest(plugin), report)


def _row(entry, rev, digest, report):
    views = report["layout"]
    risks = sorted(set(w for side in views.values() for w in side["warnings"]))
    data = {
        s: {
            "正文": v["reply"],
            "字号": v["font_px"],
            "对比估算": v["contrast_estimate"],
            "发送": v["send"],
            "输入": v["editor"],
            "主色": v["colors"][:2],
            "发送距离": v["send_gap"],
        }
        for s, v in views.items()
    }
    return dict(
        name=entry,
        revision=rev,
        sha256=digest,
        risks=risks,
        views=data,
        animation=report["animation_samples_changed"],
        stop_ms=report.get("stop_ms"),
        steps=report["steps"],
    )


_SERIOUS = {"不能键盘聚焦", "实绘文字与背景反差可能偏低", "发送热区偏小"}


def _risk(row):
    warnings = set(row["risks"])
    return (len(warnings & _SERIOUS), len(warnings))


def _pointer(row, round_id):
    return dict(revision=row["revision"], sha256=row["sha256"], name=row["name"], round_id=round_id)


def _summary(data, folder, report):
    if report is not None:
        report.update(data, folder=str(folder))
    rows = [{k: v for k, v in row.items() if k not in ("revision", "sha256")} for row in data["rows"]]
    status = ""
    if data.get("rolled_back"):
        status = "新方案全部退化，已自动恢复之前的通过稿。"
    elif data["baseline"].get("provisional") and not data.get("decision"):
        status = "工具暂存可用稿，尚未选版。务必看图选版。若无明确缺陷，不必无限重试落选案。"
    elif data.get("working_sha256") and not data.get("decision"):
        status = "新稿仍可继续编辑和试验，choose 后才会切换保留版本。"
    decision = data.get("decision")
    guidance = (
        f"已选 {decision['name']}。{decision['reason']}。"
        if decision
        else "对比可读性、层次、留白、触达和题意，说明取舍后调用 choose，"
        f"传 name、ui=frontend、round_id={data['round_id']}、winner=方案名、reason=视觉及交互理由。"
    )
    return (
        f"多方案实测 {data['round_id']}，每行一案，左宽右窄，单位像素。顺序 {data['order']}。"
        f"所有通过稿都经过真实 Qt 控件和回环对话。{guidance}"
        f"{status}当前保留 {data['kept']}，previous 为旧稿实测，不能选择带 blocked 的退化稿。"
        + json.dumps(rows, ensure_ascii=False)
        + f"。对照图 {folder}/comparison.png"
    )


def _latest(out):
    pointer = _current(out)
    key = pointer.get("pending_round") or pointer.get("round_id", "")
    if not re.fullmatch("[a-f0-9]{16}", key):
        raise ValueError("还没有成功的多方案试验")
    return _read(out / ("round-" + key) / "report.json")


def review(draft, report, winner=""):
    out = _archive(draft)
    data = _latest(out)
    key = data["round_id"]
    if not re.fullmatch("[a-f0-9]{16}", key):
        raise ValueError("无效的试验编号")
    old = _current(out)
    if not old.get("pending_round") and old.get("round_id") == key:
        data.update(decision=old, kept=old["name"])
    if winner:
        if data.get("decision") and winner == old["name"]:
            row = next((r for r in data["rows"] if r.get("revision") == old["revision"]), None)
        else:
            row = next((r for r in data["rows"] if r["name"] == winner and "revision" in r), None)
        if row is None:
            raise ValueError("请选用本轮有实测图的方案名")
        folder = _verify(out, draft.name, row).parents[1]
        if report is not None:
            report.update(row, folder=str(folder), detail=True)
        return f"{winner} 的原始截图目录 {folder}，wide.png、narrow.png，附加动作完成后另有 scenario.png"
    return _summary(data, out / ("round-" + key), report)


def choose(draft, round_id, winner, reason, report):
    out = _archive(draft)
    data = _latest(out)
    if not round_id or data["round_id"] != round_id:
        raise ValueError("对比记录已过期，用 review 获取最近一轮")
    if not isinstance(reason, str) or not 8 <= len(reason.strip()) <= 1200:
        raise ValueError("请说明视觉和交互取舍")
    row = next((r for r in data["rows"] if "revision" in r and r["name"] == winner), None)
    if row is None:
        raise ValueError("只能选本轮通过交互验证的方案")
    old = _current(out)
    if old != data["baseline"] or old.get("pending_round") != round_id:
        raise ValueError("选择已生效或已过期，请重新试运行")
    new = _pointer(row, round_id)
    if winner == "previous":
        new["name"] = row.get("original_name", old["name"])
    if row.get("blocked"):
        raise ValueError("已阻止退化版本。请保留旧版或修复后复测")
    _commit(draft, data.get("working_sha256", old["sha256"]), old, new, reason=reason)
    if report is not None:
        report.update(_current(out), folder=str(out / ("rev-" + new["revision"])))
    return f"已保留 {winner}，对应试运行 {new['revision']}，全套设计仍在草稿内。{reason}"


def compare(draft, host, check, steps, report):
    out = _archive(draft)
    out.mkdir(parents=True, exist_ok=True)
    old = _current(out)
    expected = _digest(draft)
    key = secrets.token_hex(8)
    folder = out / ("round-" + key)
    folder.mkdir()
    seed = folder / "seed" / draft.name
    try:
        shutil.copytree(draft, seed)
        if _digest(seed) != expected:
            raise ValueError("来源已变化")
        if check(seed, "frontend") != ["ui"]:
            raise ValueError("多方案只支持独立 UI 草稿")
        options = _read(seed / "ui/designs.json")
        if (
            not isinstance(options, dict)
            or not 2 <= len(options) <= 4
            or any(
                not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_-]{0,30}", k)
                or k.lower() in ("seed", "previous")
                or not isinstance(v, dict)
                for k, v in options.items()
            )
            or len({k.lower() for k in options}) != len(options)
        ):
            raise ValueError("ui/designs.json 需要 2 至 4 个方案，英文名映射到参数字典")
        with ThreadPoolExecutor(max_workers=2) as workers:
            futures = [workers.submit(_run_one, draft.name, folder, o, host, steps, key[:6]) for o in options]
            rows = [f.result() for f in futures]
        good = [r for r in rows if "revision" in r]
        if not good:
            if report is not None:
                report.update(folder=str(folder), ok=False, rows=rows)
            raise ValueError("所有设计均失败。" + json.dumps(rows, ensure_ascii=False) + f" 见 {folder}")
        if len(good) > 1:
            same_geometry = (
                len(
                    {
                        json.dumps(
                            [
                                [v["editor"], v["send"], v.get("anchors")]
                                for v in _read(out / ("rev-" + r["revision"]) / "report.json")["layout"].values()
                            ]
                        )
                        for r in good
                    }
                )
                == 1
            )
            if same_geometry:
                for row in good:
                    row["risks"].append("主要布局相同，请检查各案是否只有换色")
        if old.get("round_id") and old.get("sha256") != expected:
            # 旧稿作为可见参照。仅使用已保存的实测帧，历史风险与新版本按相同规则判断。
            source = _verify(out, draft.name, old)
            history = _read(source.parents[1] / "report.json")
            prior = _row("previous", old["revision"], old["sha256"], history)
            prior["original_name"] = old["name"]
            for row in good:
                regressions = set(row["risks"]) - set(prior["risks"])
                severe = regressions & _SERIOUS
                if severe:
                    row["blocked"] = sorted(severe)
            rows.append(prior)
            good.append(prior)
        _sheet(folder, good)
    except (OSError, SyntaxError, ValueError, TypeError, RecursionError) as exc:
        if old.get("round_id") and old.get("sha256") != expected:
            saved, _ = _commit(draft, expected, old, old, reason=old.get("reason", ""))
            if report is not None:
                report.update(rolled_back=True, rejected=str(saved))
            raise ValueError(f"{exc}\n已自动回滚至 {old['name']}。失败稿保存在 {saved}") from exc
        raise ValueError(str(exc)) from exc
    finally:
        for child in folder.iterdir():
            if child.is_dir() and not child.is_symlink():
                shutil.rmtree(child, ignore_errors=True)
    # 优先保留无明显可用性问题的版本。已有保留稿时先还原它，等待创作者明确择优。
    # 未选版时只提升到风险更低且通过同一组交互的方案。已明确选择的版本只能由 choose 更换。
    best = min((r for r in good if not r.get("blocked")), key=_risk)
    previous = next((r for r in good if r["name"] == "previous"), None)
    improve = (
        previous is not None
        and old.get("provisional")
        and _risk(best) < _risk(previous)
        and set(previous["steps"]).issubset(best["steps"])
    )
    keep = old if old.get("round_id") and not improve else dict(_pointer(best, key), provisional=True)
    data: dict = dict(round_id=key, rows=rows, order=[r["name"] for r in good], kept=keep["name"])
    # 旧版的不可变副本仍可恢复。新稿有可选方案时保留可编辑源码，
    # 让随后追加的交互测试和修复真正作用于刚看过的版本。
    if keep is old and any(r["name"] != "previous" and not r.get("blocked") for r in good):
        data["working_sha256"] = expected
    elif keep is old and expected != keep["sha256"]:
        data["rolled_back"] = True
    _commit(draft, expected, old, keep, reason=keep.get("reason", "暂存通过版，等待视觉评审"), comparison=data)
    return _summary(data, folder, report)
