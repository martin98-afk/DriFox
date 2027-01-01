"""只在 GUI 线程写团队快照。旧数据只读，附件复制到独立目录。"""

import json
import mimetypes
import os
import shutil
import uuid
from copy import deepcopy
from threading import Lock
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from .tool_reply import SavedReplies


def uid():
    return uuid.uuid4().hex


def now():
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


def lines(target):
    return target["log" if "members" in target else "chat"]


def line(who, text, **fields) -> dict:
    return dict(id=uid(), who=who, text=text, at=now(), **fields)


def new_bot(name, admin=False) -> dict:
    return dict(
        id=uid(),
        name=name,
        role="Administrator" if admin else "Worker",
        roleLabel="团队协调" if admin else "",
        agentMode="planner" if admin else "agent",
        instructions="",
        modelKey="",
        sessions={},
        workDir="",
        capabilities=[],
        thinkingLevel="off",
        color="#4d6bfe",
        chat=[],
        createdAt=now(),
    )


def next_due(when, start=None):
    """以本地日期计算每日、每周任务，下次时间存为毫秒。"""
    if not start:
        zone = when.get("timeZone")
        start = datetime.now(ZoneInfo(zone)) if zone and when["kind"] in {"daily", "weekly"} else datetime.now()
    kind = when["kind"]
    if kind == "at":
        raw = when["at"]
        return int(raw) if isinstance(raw, (int, float)) else int(datetime.fromisoformat(raw).timestamp() * 1000)
    if kind == "every":
        minutes = int(when["minutes"])
        if minutes < 1:
            raise ValueError("间隔至少 1 分钟")
        return int((start + timedelta(minutes=minutes)).timestamp() * 1000)
    if kind == "file":
        return None
    hour, minute = map(int, when["time"].split(":")[:2])
    for offset in range(8):
        day = start + timedelta(days=offset)
        candidate = day.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if candidate > start and (kind == "daily" or (kind == "weekly" and day.isoweekday() in when["weekdays"])):
            return int(candidate.timestamp() * 1000)
    raise ValueError("请选择有效的任务周期")


def legacy(raw):
    """旧 Lite 格式独立保存消息桶，可能同时存在多个指向同一人的桶。"""
    bots = [new_bot("Chief", True)]
    for old in raw["bots"]:
        bot = new_bot(old["name"])
        bot.update(
            id=old["id"], instructions=old.get("role", ""), modelKey=old.get("model", ""), color=old.get("color")
        )
        bots.append(bot)
    rooms = []
    for old in raw.get("rooms", []):
        members = old.get("member_ids", [])
        log = [
            line(
                "User" if m.get("role") == "user" else m.get("name", "Bot"),
                m.get("text", ""),
                attachments=m.get("attachments", []),
            )
            for m in raw.get("messages", {}).get(old["id"], [])
        ]
        if old.get("kind") == "group":
            rooms.append(dict(id=old["id"], name=old["name"], members=members, log=log))
        else:
            dest = old.get("bot_id") or next(iter(members), None)
            next(b for b in bots if b["id"] == dest)["chat"].extend(log)
    return dict(bots=bots, rooms=rooms)


def close_pending(row, status):
    for event in row.get("toolEvents") or []:
        if event.get("status") == "running":
            event["status"] = "cancelled" if status in ("stopped", "interrupted") else "failed"
    for step in row.get("assignments") or []:
        if step.get("status") in ("queued", "running"):
            step["status"] = "cancelled" if status == "stopped" else status


def normalize(data):
    if not isinstance(data, dict) or not isinstance(data.get("bots"), list) or not isinstance(data.get("rooms"), list):
        raise ValueError("团队文件缺少智能体或群聊列表")
    for key in ("jobs", "completions", "capabilities", "schedules", "archives", "asides", "questions", "views"):
        data.setdefault(key, [])
    for key in ("memories", "secrets", "extensions", "github"):
        data.setdefault(key, {})
    data.setdefault("proposals", [])
    data.setdefault("reviews", {})
    prefs = data.setdefault("prefs", {"motion": "normal"})
    # 旧客户端也会将默认蓝和独立浅色一并写入。只迁移一次，之后以用户选择为准。
    if not prefs.get("paletteVersion"):
        old_default = "appearanceMode" not in prefs and not prefs.get("accent")
        old_light = (
            prefs.get("appearanceMode") == "independent"
            and prefs.get("appearance") == "light"
            and str(prefs.get("accent")).lower() == "#4d6bfe"
        )
        if prefs.get("theme") == "deepseek" and (old_default or old_light):
            prefs.update(theme="drifox", appearanceMode="host", accent=None)
        prefs["paletteVersion"] = 1
    prefs.setdefault("theme", "drifox")
    prefs.setdefault("appearanceMode", "host")
    data.setdefault("mcpServers", [])
    data.setdefault("avatars", [])
    data.setdefault("sidebarSections", {}).setdefault("departments", [])
    if not data["bots"]:
        # 新安装也使用内置蓝翼。已有头像（包括按旧 ID 分配的默认造型）原样保留。
        data["bots"].append(dict(new_bot("Chief", True), avatar={"shape": "pi-teacup"}))
    bots = {b["id"]: b for b in data["bots"]}
    for bot in bots.values():
        bot.setdefault("chat", [])
        bot.setdefault("role", "Worker")
        bot.setdefault("sessions", {})
        bot.setdefault("capabilities", [])
        bot.setdefault("workDir", "")
        bot.setdefault("modelKey", "")
        bot.pop("planning", None)
    if not any(b.get("role") == "Administrator" for b in bots.values()):
        data["bots"][0]["role"] = "Administrator"
    groups = []
    for room in data["rooms"]:
        members = [m for m in room["members"] if m in bots]
        if room.get("kind") == "bot" and members:
            history = bots[members[0]]["chat"]
            known = {m.get("id") for m in history}
            history.extend(m for m in room.get("log", []) if not m.get("id") or m["id"] not in known)
            continue
        room["members"] = members
        room.setdefault("log", [])
        room.setdefault("kind", "room")
        room.setdefault("replyMode", "admin")
        room.setdefault("executionMode", "parallel")
        room.pop("pendingMessages", None)
        if room.get("adminId") not in members:
            room["adminId"] = next(iter(members), None)
        groups.append(room)
    data["rooms"] = groups
    seen = set()
    for target in [*data["bots"], *groups]:
        if not target["id"] or target["id"] in seen or not isinstance(target["name"], str):
            raise ValueError("团队成员标识缺失或重复")
        seen.add(target["id"])
        for entry in lines(target):
            if not isinstance(entry, dict) or not isinstance(entry.get("text"), str):
                raise ValueError("无效的历史消息")
            if "id" not in entry:
                entry["id"] = uid()
            close_pending(entry, "interrupted")
    for card in data["questions"] + data["views"]:
        if card.get("status") == "pending":
            card["status"] = "dismissed"
    for card in data["asides"]:
        if card.get("status") == "answering":
            card["status"] = "cancelled"
    for job in data["jobs"]:
        if job.get("status") in ("running", "queued"):
            if job["status"] == "queued":
                job.update(unstarted=True, error="已退出，未自动重发")
            job.update(status="interrupted", endedAt=now())
    return data


def write_json(path, data):
    temp = path.with_name(uid() + ".tmp")
    try:
        with temp.open("xb") as file:
            os.chmod(temp, 0o600)
            file.write(json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode())
            file.flush()
            os.fsync(file.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


class Store:
    def __init__(self, base: Path):
        self.home = base.resolve() / "system-bot"
        self.path = self.home / "team.json"
        self.workspace = self.home / "workspace"
        previous = base.resolve() / "pi-bot-lite"
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.stamp = self._stamp()
        self._write_lock = Lock()
        self._revision = self._saved_revision = 0
        self._saved_replies = None
        pending = self.home / "backups" / "pending.json"
        if pending.exists() and self.path.exists():
            restored = normalize(json.loads(pending.read_bytes()))
            current = json.loads(self.path.read_bytes())
            normalize(current)
            write_json(pending.parent / (uid() + ".json"), dict(at=now(), team=current))
            write_json(self.path, restored)
            pending.unlink()
            self.stamp = self._stamp()
        if self.path.exists():
            self.data = normalize(json.loads(self.path.read_bytes()))
        else:
            source = previous / "team.json"
            if source.exists():
                raw = json.loads(source.read_bytes())
            elif (previous / "data.json").exists():
                raw = legacy(json.loads((previous / "data.json").read_bytes()))
            else:
                raw = dict(bots=[], rooms=[])
            self.data = normalize(raw)
            for task in self.data["schedules"]:
                # 旧插件的任务从未真正执行，迁移不应触发自动请求。
                task.update(enabled=False, status="paused")
            for target in self.targets:
                for message in lines(target):
                    for file in message.get("attachments") or []:
                        src = Path(file.get("path", "")).resolve()
                        if src.is_file() and src.is_relative_to(previous / "attachments"):
                            file.update(self.attach(src, file.get("name")))
            self.save()
        self._saved_replies = SavedReplies(self.data)

    def snapshot(self):
        return self._saved_replies.snapshot(self.data) if self._saved_replies else self.data

    def skip_approval(self):
        # 仅信任这台设备的独立选择，团队备份、通用偏好和导入数据均不能开启。
        try:
            setting = json.loads((self.home / "approval.json").read_bytes())
            return isinstance(setting, dict) and setting.get("enabled") is True
        except OSError, ValueError:
            return False

    def set_skip_approval(self, enabled):
        write_json(self.home / "approval.json", {"enabled": enabled})

    @property
    def targets(self):
        return self.data["bots"] + self.data["rooms"]

    def get(self, key):
        return next(t for t in self.targets if t["id"] == key)

    def _stamp(self):
        try:
            st = self.path.stat()
            return st.st_ino, st.st_size, st.st_mtime_ns
        except FileNotFoundError:
            return None

    def capture(self):
        """主线程做值快照，后台任务不读取仍在变化的 GUI 对象。"""
        self._revision += 1
        return self._revision, deepcopy(self.snapshot())

    def write_snapshot(self, snapshot):
        """单写者串行原子提交；迟到快照不得覆盖较新的持久化结果。"""
        revision, data = snapshot
        with self._write_lock:
            if revision <= self._saved_revision:
                return
            if self._stamp() != self.stamp:
                raise OSError("团队文件已被外部修改，已暂停写入。请备份后重新打开 Bot。")
            write_json(self.path, data)
            self.stamp = self._stamp()
            self._saved_revision = revision

    def save(self):
        # 同步提交期间 GUI 不变，不必复制整份历史。
        self._revision += 1
        self.write_snapshot((self._revision, self.snapshot()))

    def attach(self, src, name=None):
        if not src.is_file() or not 0 < src.stat().st_size <= 32 * 1024**2:
            raise ValueError("请选择不超过 32 MB 的非空文件")
        directory = self.home / "attachments"
        directory.mkdir(exist_ok=True)
        dest = directory / (uid() + src.suffix[:16])
        shutil.copyfile(src, dest)
        return dict(
            path=str(dest),
            name=name or src.name,
            size=dest.stat().st_size,
            mimeType=mimetypes.guess_type(name or src.name)[0] or "",
        )

    def remove(self, target):
        key = target["id"]
        if "members" not in target:
            if target.get("role") == "Administrator":
                raise ValueError("请先将另一位智能体设为管理员")
            for room in self.data["rooms"]:
                if room["members"] == [key]:
                    raise ValueError(f"请先为「{room['name']}」添加其他成员")
            for room in self.data["rooms"]:
                if key in room["members"]:
                    room["members"].remove(key)
                    if key == room["adminId"]:
                        room["adminId"] = room["members"][0]
        if lines(target):
            self.data["archives"].append(
                dict(
                    id=key,
                    name=target["name"],
                    kind="room" if "members" in target else "bot",
                    lines=lines(target),
                    deletedAt=now(),
                )
            )
        self.data["rooms" if "members" in target else "bots"].remove(target)
        self.data["memories"].pop(memory_key(target), None)
        self.data["reviews"].pop(key, None)
        self.data["proposals"] = [p for p in self.data["proposals"] if p["botId"] != key]
        for field in ("schedules", "jobs", "completions", "asides", "questions", "views"):
            self.data[field] = [
                t for t in self.data[field] if key not in (t.get("targetId"), t.get("roomId"), t.get("botId"))
            ]

    def template(self):
        def clean(t, keys):
            return {k: t[k] for k in keys.split() if k in t}

        bots = [
            clean(t, "name role roleLabel instructions modelKey thinkingLevel agentMode color capabilities")
            for t in self.data["bots"]
        ]
        names = {b["id"]: b["name"] for b in self.data["bots"]}
        rooms = [
            dict(
                clean(t, "name notice executionMode replyMode"),
                admin=names.get(t["adminId"]),
                members=[names[m] for m in t["members"]],
            )
            for t in self.data["rooms"]
        ]
        return dict(version=1, kind="pi-bot-team-template", bots=bots, rooms=rooms)

    def import_team(self, doc):
        bots, rooms = [], []
        names = {}
        occupied = {t["name"].casefold() for t in self.targets}
        for item in doc["bots"]:
            name = item["name"].strip()
            if not name or name in names:
                raise ValueError("模板内的智能体名称不能为空或重复")
            display = name
            while display.casefold() in occupied:
                display += " 副本"
            occupied.add(display.casefold())
            bot = new_bot(display)
            names[name] = bot["id"]
            for field in ("instructions", "roleLabel", "modelKey", "thinkingLevel", "agentMode", "color"):
                if isinstance(item.get(field), str):
                    bot[field] = item[field]
            bot["capabilities"] = [s for s in item.get("capabilities", []) if isinstance(s, str)]
            bots.append(bot)
        if not bots:
            raise ValueError("模板没有智能体")
        for item in doc.get("rooms", []):
            members = [names[name] for name in item["members"]]
            rooms.append(
                dict(
                    id=uid(),
                    kind="room",
                    createdAt=now(),
                    workDir="",
                    name=str(item["name"]),
                    members=members,
                    log=[],
                    adminId=names.get(item.get("admin"), members[0]),
                    notice=str(item.get("notice", "")),
                    executionMode=item.get("executionMode", "parallel"),
                    replyMode=item.get("replyMode", "admin"),
                )
            )
        self.data["bots"].extend(bots)
        self.data["rooms"].extend(rooms)
        return bots[0]


def memory_key(target):
    return ("room:" if "members" in target else "bot:") + target["id"]
