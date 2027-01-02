"""沿用 PI Bot Lite 的网页管理协议。所有变更经共享控制器持久化。"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import mimetypes
import os
import re
import tempfile
import threading
import time
import uuid
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from drifox_zero.sdk import use
from loguru import logger

from . import skills as host_skills
from .memory import LIMIT
from .store import new_bot, next_due
from .store import now as _now
from .store import uid as _id

mcp_clients = use("service.tool_service:mcp_clients")

PLUGIN_NAME = "system-bot"


def latest_matches(rows, *, key):
    """两个搜索入口各用原有的时间键，保留时间相同时的遍历顺序。"""
    batch = []
    for row in rows:
        batch.append(row)
        if len(batch) == 1024:
            batch.sort(key=key, reverse=True)
            del batch[200:]
    batch.sort(key=key, reverse=True)
    return batch[:200]


def _extension_matches(data, terms):
    for group, field, fallback in (("bots", "chat", "Bot"), ("rooms", "log", "群聊")):
        for target in data[group]:
            for line in target.get(field) or ():
                text = str(line.get("text") or "")
                # 长正文的关键词可能集中在开头。前缀全命中即可返回，未命中仍检查全文及跨界词。
                if len(text) > 2048:
                    prefix = text[:128].casefold()
                    if all(term in prefix for term in terms):
                        yield target.get("name") or fallback, line, text
                        continue
                folded = text.casefold()
                if all(term in folded for term in terms):
                    yield target.get("name") or fallback, line, text


class Services:
    def __init__(self, c):
        self.c = c
        self.path = c.store.path
        self.lock = threading.RLock()
        self.uploads: dict[str, dict[str, Any]] = {}
        self.skill_uploads: dict[str, dict[str, Any]] = {}
        self.secret_transfers: dict[str, dict[str, Any]] = {}
        self.template_cache: dict[str, dict[str, Any]] = {}
        self.usage_index: dict[str, Any] = {"phase": "idle", "count": 0, "sessions": 0, "errors": 0}

    @property
    def data(self):
        return self.c.data

    def _save_locked(self):
        self.c.refresh()
        if self.c.fault:
            raise ValueError(self.c.fault)

    _schedule_next_at = staticmethod(next_due)

    def _bot(self, bot_id: str) -> dict[str, Any]:
        bot = next((item for item in self.data["bots"] if item["id"] == bot_id), None)
        if bot is None:
            raise ValueError("找不到这个 Bot。")
        return bot

    def _room(self, room_id: str) -> dict[str, Any]:
        room = next((item for item in self.data["rooms"] if item["id"] == room_id), None)
        if room is None:
            raise ValueError("找不到这个群聊。")
        return room

    def project(self, snapshot: dict) -> dict:
        return snapshot

    def _snapshot_locked(self) -> dict[str, Any]:
        return self.project(self._raw_snapshot_locked())

    def _raw_snapshot_locked(self) -> dict[str, Any]:
        return {
            "state": {
                "version": 1,
                "bots": self.data["bots"],
                "rooms": sorted(self.data["rooms"], key=lambda item: item.get("createdAt", "")),
                "jobs": self.data["jobs"],
                "completions": self.data["completions"],
                "memories": self.data["memories"],
                "prefs": self.data["prefs"],
                "sidebarSections": self.data["sidebarSections"],
                "questions": self.data["questions"],
                "views": self.data["views"],
                "asides": self.data["asides"],
                "diagnostics": [],
                "botActivity": {},
                "learningNews": {
                    "pending": [{k: v for k, v in p.items() if k != "content"} for p in self.data["proposals"]],
                    "running": list(self.c.reviews),
                    "reviews": self.data["reviews"],
                },
                "memoryNews": {
                    key.split(":", 1)[-1]: {"at": max(row.get("added") or "" for row in entries)}
                    for key, entries in self.data["memories"].items()
                    if entries
                },
                "permissionRequests": [],
                "startupPreview": False,
                "capabilities": {
                    "nativeBrowser": False,
                    "isolatedBotBrowser": False,
                    "secretEnvironment": False,
                    "speech": False,
                    "imageOcr": False,
                    "historyIndex": True,
                    "externalBotApi": False,
                    "midTurnSteering": False,
                    "botSecretVault": True,
                    "botMcpBridge": False,
                    "taskRecovery": True,
                    "nativeCompaction": False,
                },
                "usageSummaries": {},
                "executing": [],
                "concurrency": "per-group",
                "executionModes": ["serial", "parallel"],
                "adminExecutes": True,
            },
            "cursor": len(self.data["completions"])
            + sum(len(bot["chat"]) for bot in self.data["bots"])
            + sum(len(room["log"]) for room in self.data["rooms"]),
        }

    def _upload_attachment(self, payload: dict[str, Any]) -> dict[str, Any]:
        action = str(payload.get("action") or "")
        if action == "begin":
            try:
                size = int(payload.get("size") or 0)
            except (TypeError, ValueError) as error:
                raise ValueError("附件大小无效。") from error
            if size < 1 or size > 32 * 1024 * 1024:
                raise ValueError("附件大小需要在 1 B 到 32 MB 之间。")
            raw_name = str(payload.get("name") or "attachment").replace("\\", "/").rsplit("/", 1)[-1]
            name = re.sub(r"[^\w.() -]", "_", raw_name).strip(" .")[:180] or "attachment"
            upload_id = _id()
            self.uploads[upload_id] = {
                "name": name,
                "size": size,
                "mimeType": str(payload.get("mimeType") or mimetypes.guess_type(name)[0] or "application/octet-stream"),
                "offset": 0,
                "file": None,
            }
            return {"id": upload_id}
        upload_id = str(payload.get("id") or "")
        upload = self.uploads.get(upload_id)
        if upload is None:
            raise ValueError("附件上传已过期，请重新选择文件。")
        if action == "cancel":
            self._cancel_attachment(upload_id)
            return {"cancelled": True}
        if action == "chunk":
            chunk = str(payload.get("chunk") or "")
            if len(chunk) > 48_000:
                raise ValueError("附件数据块顺序或大小无效。")
            try:
                offset = int(payload.get("offset") or 0)
                data = base64.b64decode(chunk, validate=True)
            except (ValueError, TypeError) as error:
                raise ValueError("附件数据块无效。") from error
            if (
                offset != upload["offset"]
                or len(data) > 36_000
                or upload["offset"] + len(chunk) > ((upload["size"] + 2) // 3) * 4
            ):
                raise ValueError("附件数据块顺序或大小无效。")
            # 在目标目录边收边写，完成时只做原子改名。尚未上传数据的请求不占文件句柄。
            if data:
                if upload["file"] is None:
                    root = self.path.parent / "attachments"
                    root.mkdir(parents=True, exist_ok=True)
                    upload["file"] = tempfile.NamedTemporaryFile(dir=root, suffix=".tmp", delete_on_close=False)
                try:
                    upload["file"].write(data)
                except OSError:
                    self._cancel_attachment(upload_id)
                    raise
            upload["offset"] += len(chunk)
            return {"received": upload["offset"]}
        if action != "finish":
            raise ValueError("未知附件操作。")
        stream = upload["file"]
        if stream is None or stream.tell() != upload["size"]:
            raise ValueError("附件上传未完整，请重新选择文件。")
        suffix = Path(upload["name"]).suffix[:20]
        path = Path(stream.name).with_name(f"{_id()}{suffix}")
        self.uploads.pop(upload_id)
        with stream:
            stream.close()
            os.replace(stream.name, path)
        return {"name": upload["name"], "path": str(path), "size": upload["size"], "mimeType": upload["mimeType"]}

    def _cancel_attachment(self, upload_id):
        stream = self.uploads.pop(upload_id)["file"]
        if stream is not None:
            with stream:
                pass

    def close_uploads(self):
        for key in tuple(self.uploads):
            try:
                self._cancel_attachment(key)
            except OSError as exc:
                logger.warning("清理 Bot 附件临时文件失败: {}", exc)
        self.skill_uploads.clear()
        self.secret_transfers.clear()
        self.template_cache.clear()

    def _attachment_preview(self, payload: dict[str, Any]) -> dict[str, str]:
        with self.lock:
            if payload.get("roomId"):
                line = next(
                    (
                        line
                        for line in self._room(str(payload["roomId"]))["log"]
                        if line.get("id") == payload.get("lineId")
                    ),
                    None,
                )
            else:
                line = next(
                    (
                        line
                        for line in self._bot(str(payload.get("botId") or ""))["chat"]
                        if line.get("id") == payload.get("lineId")
                    ),
                    None,
                )
            attachments = line.get("attachments", []) if line else []
            try:
                item = attachments[int(payload.get("index") or 0)]
            except (IndexError, TypeError, ValueError) as error:
                raise ValueError("找不到这张聊天附件。") from error
            if not isinstance(item, dict):
                raise ValueError("附件记录无效。")
            path = Path(str(item.get("path") or ""))
        root = (self.path.parent / "attachments").resolve()
        try:
            resolved = path.resolve(strict=True)
            if not resolved.is_relative_to(root) or resolved.stat().st_size > 8 * 1024 * 1024:
                raise ValueError("图片预览文件无效或超过 8 MB。")
            mime = str(item.get("mimeType") or mimetypes.guess_type(item.get("name", ""))[0] or "")
            if mime not in {"image/png", "image/jpeg", "image/webp", "image/gif"}:
                raise ValueError("此附件类型不支持内嵌图片预览。")
            data = base64.b64encode(resolved.read_bytes()).decode("ascii")
            return {"dataUrl": f"data:{mime};base64,{data}"}
        except OSError as error:
            raise ValueError("附件文件已丢失。") from error

    def models(self) -> list[dict[str, Any]]:
        from drifox_zero.sdk import caps_for

        providers = caps_for("provider.list", plugin=PLUGIN_NAME, surface="ui")
        enumerate_models = caps_for("model.enumerate", plugin=PLUGIN_NAME, surface="ui")
        if not callable(providers) or not callable(enumerate_models):
            return []
        result = []
        try:
            provider_rows: Any = providers()
        except Exception:
            provider_rows = []
        for provider in provider_rows or []:
            if provider.get("capability_type", "chat") != "chat":
                continue
            provider_id = str(provider.get("id") or "")
            provider_name = str(provider.get("display_name") or provider.get("provider_name") or provider_id)
            try:
                rows: Any = enumerate_models(provider_id)
            except Exception:
                rows = []
            for row in rows or []:
                name = str(row.get("name") or "")
                if not name:
                    continue
                result.append(
                    {
                        "key": f"{provider_name}:{name}",
                        "providerId": provider_id,
                        "providerName": provider_name,
                        "modelId": name,
                        "name": name,
                        "label": name,
                        "alias": name,
                        "isDefault": bool(provider.get("is_current") and row.get("is_current")),
                        "thinkingLevels": ["low", "medium", "high"] if row.get("supports_thinking") else [],
                        "supportsVision": bool(row.get("supports_vision")),
                    }
                )
        return result

    def management(self, channel: str, payload: dict[str, Any] | None = None) -> Any:
        payload = payload if isinstance(payload, dict) else {}
        with self.lock:
            if channel == "team.startup":
                return {"phase": "ready"}
            if channel == "team.appearance":
                try:
                    from drifox_zero.sdk import caps_for

                    reader = caps_for("theme.read", plugin=PLUGIN_NAME, surface="ui")
                    theme: Any = reader() if callable(reader) else {}
                except Exception:
                    theme = {}
                return {"locale": "zh-CN", "base": "dark" if (theme or {}).get("is_dark") else "light"}
            if channel == "team.state":
                return self._snapshot_locked()
            if channel == "team.bootstrap":
                return self._snapshot_locked()["state"]
            if channel == "team.models":
                return self.models()
            if channel == "team.workspaces":
                return self._workspaces_locked()
            if channel == "team.bot.save":
                item = self._save_bot_locked(payload)
                return {"bot": item} if payload.get("compact") else self._snapshot_locked()["state"]
            if channel == "team.bot.patch":
                bot = self._bot(str(payload.get("id") or ""))
                self._patch_bot_locked(bot, payload.get("patch") or {})
                return self._snapshot_locked()["state"]
            if channel == "team.bot.appearance":
                bot = self._bot(str(payload.get("botId") or ""))
                if "avatar" in payload:
                    bot["avatar"] = payload.get("avatar")
                if "color" in payload:
                    bot["color"] = payload.get("color")
                self._save_locked()
                return {"id": bot["id"], "avatar": bot.get("avatar"), "color": bot.get("color")}
            if channel == "team.bot.duplicate":
                source = self._bot(str(payload.get("botId") or ""))
                clone = json.loads(json.dumps(source))
                clone.update(
                    id=_id(),
                    name=source["name"] + " 副本",
                    role="Worker",
                    sessions={},
                    chat=[],
                    createdAt=_now(),
                    planning=False,
                )
                for permission in ("files", "questions", "mcp"):
                    clone.pop(permission, None)
                self.data["bots"].append(clone)
                self._save_locked()
                return self._snapshot_locked()["state"]
            if channel == "team.bot.main":
                selected = self._bot(str(payload.get("id") or payload.get("botId") or ""))
                if not payload.get("enabled", True):
                    self._patch_bot_locked(selected, {"role": "Worker"})
                else:
                    previous = payload.get("replace")
                    if previous and previous != selected["id"]:
                        self._bot(previous)["role"] = "Worker"
                    selected["role"] = "Administrator"
                    if payload.get("primary"):
                        bots = self.data["bots"]
                        bots.remove(selected)
                        bots.insert(0, selected)
                    self._save_locked()
                return self._snapshot_locked()["state"]
            if channel == "team.room.save":
                room = self._save_room_locked(payload)
                return {"room": room} if payload.get("compact") else self._snapshot_locked()["state"]
            if channel == "team.room.patch":
                room = self._room(str(payload.get("id") or ""))
                self._patch_room_locked(room, payload.get("patch") or {})
                return self._snapshot_locked()["state"]
            if channel == "team.pin":
                target = self._room(payload["id"]) if payload.get("kind") == "room" else self._bot(payload["id"])
                if "pinned" in payload:
                    target["pinned"] = bool(payload["pinned"])
                if "hidden" in payload:
                    target["hidden"] = bool(payload["hidden"])
                if "unread" in payload:
                    if payload["unread"]:
                        target["unread"] = True
                    else:
                        self.c.mark_read(target)
                self._save_locked()
                if payload.get("compact"):
                    flags = {k: target[k] for k in ("pinned", "hidden", "unread") if k in payload}
                    return dict(kind=payload.get("kind"), id=target["id"], **flags)
                return self._snapshot_locked()["state"]
            if channel == "team.prefs":
                self.data["prefs"].update({k: v for k, v in payload.items() if k != "compact"})
                self._save_locked()
                if payload.get("compact"):
                    return {"prefs": self.data["prefs"]}
                return self._snapshot_locked()["state"]
            if channel == "team.react":
                target = (
                    self._room(payload["id"])
                    if payload.get("kind") == "room"
                    else self._bot(str(payload.get("id") or ""))
                )
                lines = target["log"] if target in self.data["rooms"] else target["chat"]
                row = next((line for line in lines if line.get("id") == payload.get("lineId")), None)
                if row is not None:
                    row["reaction"] = payload.get("reaction") or ""
                self._save_locked()
                return {
                    "kind": payload.get("kind"),
                    "id": payload.get("id"),
                    "lineId": payload.get("lineId"),
                    "reaction": payload.get("reaction"),
                }
            if channel == "team.memory.view":
                key = (
                    "room:" + str(payload.get("roomId"))
                    if payload.get("roomId")
                    else "bot:" + str(payload.get("botId"))
                )
                entries = list(self.data["memories"].get(key, []))
                own_size = sum(len(row.get("text", "")) for row in entries if row.get("scope") == "own")
                group_size = sum(len(row.get("text", "")) for row in entries if row.get("scope") == "group")
                team_size = sum(len(row.get("text", "")) for row in entries if row.get("scope") == "team")
                return {
                    "entries": entries,
                    "summary": {"text": "\n".join(str(row.get("topic") or row["text"][:96]) for row in entries[-8:])},
                    "sizes": {"own": own_size, "group": group_size, "team": team_size},
                    "limits": {"main": LIMIT},
                    "summarizing": False,
                }
            if channel == "team.memory.add":
                return self._memory_add_locked(payload)
            if channel == "team.memory.forget":
                return self._memory_forget_locked(payload)
            if channel == "team.memory.ask":
                key = ("room:" + payload["roomId"]) if payload.get("roomId") else "bot:" + payload["botId"]
                query = str(payload.get("text") or "").strip()
                if query.startswith(("记住", "添加", "保存")):
                    self._memory_add_locked({**payload, "text": query[2:].lstrip(" ：:")})
                    return {"reply": "已保存到长期记忆。"}
                rows = self.data["memories"].get(key, [])
                hits = [
                    row["text"] for row in rows if query.casefold() in (row.get("topic", "") + row["text"]).casefold()
                ]
                return {"reply": "\n".join(hits or [row["text"] for row in rows[-10:]]) or "暂无记忆。"}
            if channel == "team.capabilities":
                items = self.data["capabilities"]
                bot = self._bot(payload["botId"]) if payload.get("botId") else {}
                workspace = (
                    bot.get("workDir") or self._workspaces_locked().get("current") or str(self.c.store.workspace)
                )
                refs = set(bot.get("capabilities") or [])
                for pack in items:
                    if pack.get("kind") == "pack":
                        refs.update(pack.get("items") or [])
                return {
                    "items": items,
                    "available": True,
                    **host_skills.catalog(workspace, refs, payload.get("refresh", False)),
                }
            if channel == "team.capability.save":
                if str(payload.get("name") or "").startswith(host_skills.PREFIX):
                    raise ValueError("此名称前缀由 DriFox 技能保留。")
                item = {
                    key: payload.get(key)
                    for key in ("name", "kind", "description", "content", "items", "serverId")
                    if payload.get(key) is not None
                }
                existing = next((row for row in self.data["capabilities"] if row.get("name") == item.get("name")), None)
                if existing:
                    existing.update(item)
                else:
                    self.data["capabilities"].append(item)
                self._save_locked()
                return {"items": self.data["capabilities"]}
            if channel == "team.capability.delete":
                self.data["capabilities"] = [
                    row for row in self.data["capabilities"] if row.get("name") != payload.get("name")
                ]
                self._save_locked()
                return {"deleted": True}
            if channel == "team.capability.attach":
                assignments = payload.get("assignments") or []
                if not assignments and payload.get("botId"):
                    assignments = [{"botId": payload["botId"], "names": payload.get("names") or []}]
                mode = "replace"
                if payload.get("botIds"):
                    mode = payload.get("mode")
                    if mode not in ("add", "remove") or not payload.get("names"):
                        raise ValueError("请选择能力和分配方式。")
                    assignments = [{"botId": key, "names": payload["names"]} for key in payload["botIds"]]
                if not assignments:
                    raise ValueError("请选择要分配的 Bot。")
                # 先校验所有对象，避免后面的 Bot 不存在时只改动部分成员。
                bot_ids = [str(row.get("botId") or "") for row in assignments]
                bots = [self._bot(key) for key in bot_ids]
                for bot, assignment in zip(bots, assignments, strict=True):
                    names = list(dict.fromkeys(str(name) for name in assignment.get("names", [])))
                    current = bot.get("capabilities") or []
                    if mode == "add":
                        names = list(dict.fromkeys([*current, *names]))
                    elif mode == "remove":
                        names = [name for name in current if name not in names]
                    bot["capabilities"] = names
                self._save_locked()
                return {
                    "assignments": [
                        {"botId": bot_id, "names": self._bot(bot_id).get("capabilities", [])} for bot_id in bot_ids
                    ]
                }
            if channel == "team.attachment.upload":
                return self._upload_attachment(payload)
            if channel == "team.attachment.preview":
                return self._attachment_preview(payload)
            if channel == "team.connectors":
                return self._connectors_locked()
            if channel == "team.plugins":
                return self._plugins_locked()
            if channel == "team.schedules":
                return self._schedules_locked()
            if channel == "team.schedule.save":
                return self._schedule_save_locked(payload)
            if channel == "team.schedule.toggle":
                return self._schedule_toggle_locked(payload)
            if channel == "team.schedule.delete":
                return self._schedule_delete_locked(payload)
            if channel in {
                "team.secrets",
                "team.secret.set",
                "team.secret.purpose",
                "team.secret.delete",
                "team.secret.export",
                "team.secret.transfer",
            }:
                return self._secrets_locked(channel, payload)
            if channel in {"team.mcp.save", "team.mcp.delete", "team.mcp.login", "team.mcp.tools"}:
                return self._mcp_locked(channel, payload)
            if channel == "team.github":
                return self._github_locked(payload)
            if channel == "team.extensions":
                return self._extensions_locked(payload)
            if channel == "team.skill.import":
                return self._skill_import_locked(payload)
            if channel == "team.file.open":
                return self._open_file_locked(payload)
            if channel == "team.usage":
                return self._usage_locked(payload)
            if channel == "team.template":
                return self._template_locked(payload)
            raise ValueError("DriFox 暂不支持此操作。")

    def _save_bot_locked(self, payload: dict[str, Any]) -> dict[str, Any]:
        bot_id = str(payload.get("id") or "")
        name = str(payload.get("name") or "新 Bot").strip()[:200]
        if not name:
            raise ValueError("Bot 名称不能为空。")
        if any(bot["name"].casefold() == name.casefold() and bot["id"] != bot_id for bot in self.data["bots"]):
            raise ValueError("Bot 名称已存在，请使用不同名称。")
        if bot_id:
            bot = self._bot(bot_id)
            self._patch_bot_locked(bot, payload, allow_flags=False)
            return bot
        bot = new_bot(name, admin=payload.get("role") == "Administrator")
        bot.update(
            roleLabel=str(payload.get("roleLabel") or "")[:200],
            instructions=str(payload.get("instructions") or "")[:16000],
            modelKey=str(payload.get("modelKey") or ""),
            thinkingLevel=str(payload.get("thinkingLevel") or "off"),
            agentMode=str(payload.get("agentMode") or "planner"),
            memory=str(payload.get("memory") or ""),
            workDir=str(payload.get("workDir") or ""),
            avatar=payload.get("avatar"),
            color=payload.get("color") or "#4d6bfe",
            private=payload.get("private") is True,
            unread=False,
            pinned=False,
            hidden=False,
        )
        self.data["bots"].append(bot)
        self._save_locked()
        return bot

    def _patch_bot_locked(self, bot: dict[str, Any], patch: dict[str, Any], *, allow_flags: bool = True) -> None:
        allowed = {
            "name",
            "role",
            "roleLabel",
            "instructions",
            "modelKey",
            "thinkingLevel",
            "agentMode",
            "workDir",
            "memory",
            "avatar",
            "color",
            "private",
        }
        if allow_flags:
            allowed.update(("pinned", "hidden"))
        if patch.get("role") not in (None, "Administrator", "Worker"):
            raise ValueError("未知的智能体角色")
        if patch.get("role") == "Worker" and bot.get("role") == "Administrator":
            if sum(item.get("role") == "Administrator" for item in self.data["bots"]) <= 1:
                raise ValueError("团队至少需要一位管理员。")
        for key, value in patch.items():
            if key in allowed:
                bot[key] = value
        self._save_locked()

    def _save_room_locked(self, payload: dict[str, Any]) -> dict[str, Any]:
        valid = {bot["id"] for bot in self.data["bots"]}
        members = [key for key in dict.fromkeys(map(str, payload.get("members", []))) if key in valid]
        if not members:
            raise ValueError("群聊至少需要一名 Bot 成员。")
        room_id = str(payload.get("id") or "")
        room = next((item for item in self.data["rooms"] if item["id"] == room_id), None) if room_id else None
        if room is None:
            room = {
                "id": _id(),
                "name": "",
                "kind": "room",
                "members": [],
                "adminId": None,
                "notice": "",
                "workDir": "",
                "executionMode": "parallel",
                "replyMode": "admin",
                "createdAt": _now(),
                "log": [],
                "pinned": False,
                "hidden": False,
                "unread": False,
            }
            self.data["rooms"].append(room)
        room.update(
            name=str(payload.get("name") or "新群聊")[:200],
            members=members,
            adminId=payload.get("adminId") if payload.get("adminId") in members else members[0],
            notice=str(payload.get("notice") or "")[:4000],
            workDir=str(payload.get("workDir") or ""),
            executionMode=payload.get("executionMode")
            if payload.get("executionMode") in {"serial", "parallel"}
            else "parallel",
            replyMode=payload.get("replyMode") if payload.get("replyMode") in {"admin", "everyone"} else "admin",
        )
        self._save_locked()
        return room

    def _patch_room_locked(self, room: dict[str, Any], patch: dict[str, Any]) -> None:
        allowed = {
            "name",
            "members",
            "adminId",
            "notice",
            "workDir",
            "executionMode",
            "replyMode",
            "permissionMode",
            "pinned",
            "hidden",
        }
        for key, value in patch.items():
            if key in allowed:
                room[key] = value
        valid = {bot["id"] for bot in self.data["bots"]}
        room["members"] = [member for member in dict.fromkeys(room.get("members", [])) if member in valid]
        if room.get("adminId") not in room["members"]:
            room["adminId"] = room["members"][0] if room["members"] else None
        self._save_locked()

    def _memory_add_locked(self, payload: dict[str, Any]) -> dict[str, Any]:
        key = "room:" + str(payload.get("roomId")) if payload.get("roomId") else "bot:" + str(payload.get("botId"))
        text = str(payload.get("text") or "").strip()
        if not text:
            raise ValueError("记忆内容不能为空。")
        scope = "group" if key.startswith("room:") else str(payload.get("scope") or "own")
        if scope not in {"own", "team", "group"}:
            raise ValueError("记忆范围无效。")
        entries = self.data["memories"].setdefault(key, [])
        if not any(row.get("text") == text[:8000] and row.get("scope") == scope for row in entries):
            entries.append(
                {
                    "id": _id(),
                    "scope": scope,
                    "topic": str(payload.get("topic") or ""),
                    "text": text[:8000],
                    "added": _now(),
                }
            )
        self._save_locked()
        return {"entries": entries}

    def _memory_forget_locked(self, payload: dict[str, Any]) -> dict[str, Any]:
        key = "room:" + str(payload.get("roomId")) if payload.get("roomId") else "bot:" + str(payload.get("botId"))
        entries = self.data["memories"].get(key, [])
        before = len(entries)
        self.data["memories"][key] = [
            row
            for row in entries
            if row.get("text") != payload.get("text")
            or (payload.get("scope") and row.get("scope") != payload["scope"])
            or (payload.get("entryId") and row.get("id") != payload["entryId"])
        ]
        self._save_locked()
        return {"deleted": len(self.data["memories"][key]) < before, "entries": self.data["memories"][key]}

    @staticmethod
    def _estimate_tokens(text: Any) -> int:
        value = str(text or "")
        if not value:
            return 0
        try:
            from drifox_zero.sdk import estimate_tokens

            return max(1, int(estimate_tokens(value)))
        except Exception:  # noqa: BLE001
            return max(1, len(value) // 4)

    @staticmethod
    def _secret_tools():
        from drifox_zero.sdk import caps_for

        read = caps_for("secret.read", plugin=PLUGIN_NAME, surface="ui")
        write = caps_for("secret.write", plugin=PLUGIN_NAME, surface="ui")
        return read, write

    def _secret_get(self, key: str) -> str:
        try:
            read, _ = self._secret_tools()
            return str(read(key) or "") if callable(read) else ""
        except Exception as error:  # noqa: BLE001
            logger.warning("[DriFox Bot] 读取密钥失败：{}", error)
            return ""

    def _secret_set(self, key: str, value: str) -> bool:
        try:
            _, write = self._secret_tools()
            if not callable(write):
                raise RuntimeError("DriFox 当前没有可用的密钥库能力。")
            ok = bool(write(key, str(value or "")))
        except ValueError:
            raise
        except Exception as error:  # noqa: BLE001
            raise ValueError(f"系统密钥库写入失败：{error}") from error
        if not ok:
            raise ValueError("系统密钥库不可用，无法保存密钥。")
        return ok

    def _secret_rows_locked(self, bot_id: str = "") -> list[dict[str, Any]]:
        raw = self.data.get("secrets") if isinstance(self.data.get("secrets"), dict) else {}
        rows: list[dict[str, Any]] = []
        for owner, items in raw.items():
            if bot_id and owner != bot_id:
                continue
            for item in items or []:
                if isinstance(item, dict) and item.get("name"):
                    rows.append(
                        {
                            "botId": owner,
                            "name": str(item.get("name")),
                            "purpose": str(item.get("purpose") or ""),
                        }
                    )
        return rows

    @staticmethod
    def _derive_key(password: str, salt: bytes, iterations: int = 200_000) -> bytes:
        return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations, dklen=32)

    def _secrets_locked(self, channel: str, payload: dict[str, Any]) -> Any:
        if channel == "team.secrets":
            bot_id = str(payload.get("botId") or "")
            return {
                "available": True,
                "error": "",
                "entries": self._secret_rows_locked(bot_id),
                "requests": [],
            }
        if channel == "team.secret.set":
            bot_id = str(payload.get("botId") or "")
            name = str(payload.get("name") or "").strip()[:200]
            value = str(payload.get("value") or "")
            if not bot_id:
                raise ValueError("请选择密钥所属的 Bot。")
            if not name:
                raise ValueError("密钥名称不能为空。")
            if not value:
                raise ValueError("密钥值不能为空。")
            self._secret_set(f"{bot_id}:{name}", value)
            rows = self.data.setdefault("secrets", {}).setdefault(bot_id, [])
            if not any(isinstance(row, dict) and row.get("name") == name for row in rows):
                rows.append({"name": name, "purpose": ""})
            self._save_locked()
            return {"saved": True, "entries": self._secret_rows_locked(bot_id)}
        if channel == "team.secret.purpose":
            bot_id = str(payload.get("botId") or "")
            name = str(payload.get("name") or "")
            purpose = str(payload.get("purpose") or "")[:1000]
            rows = self.data.get("secrets", {}).get(bot_id) or []
            existing = next((row for row in rows if isinstance(row, dict) and row.get("name") == name), None)
            if existing is not None:
                existing["purpose"] = purpose
                self._save_locked()
            return {"saved": True}
        if channel == "team.secret.delete":
            bot_id = str(payload.get("botId") or "")
            name = str(payload.get("name") or "")
            self._secret_set(f"{bot_id}:{name}", "")
            rows = self.data.get("secrets", {}).get(bot_id)
            if rows is not None:
                remaining = [row for row in rows if isinstance(row, dict) and row.get("name") != name]
                if remaining:
                    self.data["secrets"][bot_id] = remaining
                else:
                    self.data["secrets"].pop(bot_id, None)
                self._save_locked()
            return {"deleted": True}
        if channel == "team.secret.export":
            password = str(payload.get("password") or "")
            if not password:
                raise ValueError("请填写迁移密码。")
            entries = []
            for row in self._secret_rows_locked():
                value = self._secret_get(f"{row['botId']}:{row['name']}")
                if value:
                    entries.append({**row, "value": value})
            try:
                from cryptography.hazmat.primitives.ciphers.aead import AESGCM
            except Exception as error:  # noqa: BLE001
                raise ValueError("当前环境缺少加密组件，无法导出密钥。") from error
            salt = os.urandom(16)
            nonce = os.urandom(12)
            key = self._derive_key(password, salt)
            plain = json.dumps({"version": 1, "entries": entries}, ensure_ascii=False).encode("utf-8")
            cipher = AESGCM(key).encrypt(nonce, plain, None)
            return json.dumps(
                {
                    "format": "pi-bot-secrets",
                    "version": 1,
                    "kdf": "pbkdf2-sha256",
                    "iterations": 200000,
                    "salt": base64.b64encode(salt).decode("ascii"),
                    "nonce": base64.b64encode(nonce).decode("ascii"),
                    "ciphertext": base64.b64encode(cipher).decode("ascii"),
                },
                ensure_ascii=False,
            )
        if channel == "team.secret.transfer":
            return self._secret_transfer_locked(payload)
        raise ValueError("未知的密钥操作。")

    def _secret_transfer_locked(self, payload: dict[str, Any]) -> Any:
        action = str(payload.get("action") or "")
        if action == "begin":
            transfer_id = _id()
            self.secret_transfers[transfer_id] = {"chunks": [], "length": 0}
            return {"id": transfer_id}
        transfer_id = str(payload.get("id") or "")
        transfer = self.secret_transfers.get(transfer_id)
        if action == "cancel":
            self.secret_transfers.pop(transfer_id, None)
            return {"cancelled": True}
        if transfer is None:
            raise ValueError("密钥导入已过期，请重新选择文件。")
        if action == "chunk":
            chunk = str(payload.get("chunk") or "")
            try:
                offset = int(payload.get("offset") or 0)
            except (TypeError, ValueError) as error:
                raise ValueError("密钥文件数据位置无效。") from error
            if offset != transfer["length"]:
                raise ValueError("密钥文件数据顺序无效。")
            transfer["chunks"].append(chunk)
            transfer["length"] += len(chunk)
            return {"received": transfer["length"]}
        if action != "commit":
            raise ValueError("未知的密钥文件传输操作。")
        password = str(payload.get("password") or "")
        raw_text = "".join(transfer["chunks"])
        self.secret_transfers.pop(transfer_id, None)
        try:
            document = json.loads(raw_text)
        except ValueError as error:
            raise ValueError("密钥文件不是有效的 JSON。") from error
        if not isinstance(document, dict) or document.get("format") != "pi-bot-secrets":
            raise ValueError("无法识别这个 Bot 密钥备份。")
        try:
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM

            salt = base64.b64decode(document.get("salt") or "")
            nonce = base64.b64decode(document.get("nonce") or "")
            cipher_bytes = base64.b64decode(document.get("ciphertext") or "")
            iterations = int(document.get("iterations") or 200000)
            if not 100000 <= iterations <= 2000000:
                raise ValueError("密钥文件参数无效。")
            key = self._derive_key(password, salt, iterations)
            plain = AESGCM(key).decrypt(nonce, cipher_bytes, None)
            imported_doc = json.loads(plain.decode("utf-8"))
        except Exception as error:  # noqa: BLE001
            raise ValueError("迁移密码错误或密钥文件已损坏。") from error
        count = 0
        for item in imported_doc.get("entries") or []:
            if not isinstance(item, dict):
                continue
            bot_id = str(item.get("botId") or "")
            name = str(item.get("name") or "")
            value = str(item.get("value") or "")
            if not bot_id or not name or not value:
                continue
            self._secret_set(f"{bot_id}:{name}", value)
            rows = self.data.setdefault("secrets", {}).setdefault(bot_id, [])
            existing = next((row for row in rows if isinstance(row, dict) and row.get("name") == name), None)
            if existing is None:
                rows.append({"name": name, "purpose": str(item.get("purpose") or "")})
            elif item.get("purpose"):
                existing["purpose"] = str(item.get("purpose"))
            count += 1
        self._save_locked()
        return {"imported": count}

    def _bot_ids(self) -> set[str]:
        return {str(bot.get("id") or "") for bot in self.data["bots"]}

    def _connectors_locked(self) -> dict[str, Any]:
        native = mcp_clients().get_tool_schemas_by_server()
        servers = []
        for item in self.data.get("mcpServers") or []:
            if not isinstance(item, dict):
                continue
            config = dict(item)
            config["botIds"] = [bid for bid in config.get("botIds") or [] if bid in self._bot_ids()]
            servers.append(config)
        return {
            "available": True,
            "servers": [{"name": name} for name in native],
            "statuses": [],
            "canConfigure": False,
            "bridge": {
                "servers": servers,
                "note": "通过聊天右上角的「工具」授权 DriFox 已连接的 MCP 工具。此处只保存配置，不启动额外进程。",
            },
        }

    def _mcp_locked(self, channel: str, payload: dict[str, Any]) -> Any:
        if channel == "team.mcp.save":
            config = {key: value for key, value in payload.items() if key != "botIds"}
            config["id"] = str(config.get("id") or _id())
            config["name"] = str(config.get("name") or "MCP 连接器").strip()[:120] or "MCP 连接器"
            config["type"] = "http" if config.get("type") == "http" else "stdio"
            config["enabled"] = bool(config.get("enabled"))
            config["botIds"] = [str(bid) for bid in payload.get("botIds") or [] if str(bid) in self._bot_ids()]
            config["allowedTools"] = [str(tool) for tool in config.get("allowedTools") or []][:200]
            existing = next(
                (row for row in self.data["mcpServers"] if isinstance(row, dict) and row.get("id") == config["id"]),
                None,
            )
            if existing is not None:
                existing.clear()
                existing.update(config)
            else:
                self.data["mcpServers"].append(config)
            self._save_locked()
            return {"server": config}
        if channel == "team.mcp.delete":
            server_id = str(payload.get("id") or "")
            self.data["mcpServers"] = [
                row for row in self.data["mcpServers"] if not (isinstance(row, dict) and row.get("id") == server_id)
            ]
            self._save_locked()
            return {"deleted": server_id}
        if channel == "team.mcp.tools":
            name = next(s["name"] for s in self.data["mcpServers"] if s["id"] == payload["serverId"])
            schemas = mcp_clients().get_tool_schemas_by_server().get(name, [])
            granted = self._bot(payload["botId"]).get("mcp", [])
            return [{"name": s["function"]["name"], "granted": s["function"]["name"] in granted} for s in schemas]
        raise ValueError("请先在 DriFox 中完成 MCP 连接。")

    def _github_locked(self, payload: dict[str, Any]) -> dict[str, Any]:
        action = str(payload.get("action") or "status")
        meta = self.data.setdefault("github", {})
        if action == "status":
            token = self._secret_get("github:token")
            return {
                "connected": bool(token),
                "login": str(meta.get("login") or ""),
                "error": str(meta.get("error") or "") if not token else "",
            }
        if action == "connect":
            token = str(payload.get("token") or "").strip()
            if not token:
                raise ValueError("请填写 GitHub 访问令牌。")
            login = self._github_verify(token)
            self._secret_set("github:token", token)
            meta.clear()
            meta.update({"login": login, "connectedAt": _now()})
            self._save_locked()
            return {"connected": True, "login": login}
        if action == "disconnect":
            self._secret_set("github:token", "")
            meta.clear()
            self._save_locked()
            return {"connected": False, "login": ""}
        if action == "retry":
            token = self._secret_get("github:token")
            if not token:
                raise ValueError("尚未连接 GitHub。")
            try:
                login = self._github_verify(token)
            except ValueError as error:
                meta["error"] = str(error)
                self._save_locked()
                raise
            meta.update({"login": login, "error": ""})
            self._save_locked()
            return {"connected": True, "login": login}
        raise ValueError("未知的 GitHub 操作。")

    def _github_verify(self, token: str) -> str:
        try:
            from drifox_zero.sdk import caps_for

            request = caps_for("net.http", plugin=PLUGIN_NAME, surface="ui")
            if not callable(request):
                raise ValueError("DriFox 当前没有可用的网络能力。")
            result: Any = request(
                "https://api.github.com/user",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/vnd.github+json",
                    "User-Agent": "DriFox-Bot",
                },
                timeout=15.0,
            )
        except ValueError:
            raise
        except Exception as error:  # noqa: BLE001
            raise ValueError(f"GitHub 连接失败：{error}") from error
        if not isinstance(result, dict) or not result.get("ok"):
            raise ValueError(f"GitHub 连接失败：{(result or {}).get('error') or '网络错误'}")
        try:
            body = json.loads(result.get("text") or "{}")
        except ValueError:
            body = {}
        status = int(result.get("status") or 0)
        if status != 200:
            raise ValueError(f"GitHub 令牌验证失败（HTTP {status}）：{body.get('message') or '请检查令牌权限。'}")
        return str(body.get("login") or "github")

    def _schedules_locked(self):
        return dict(
            available=True,
            requiresRunningApp=True,
            tasks=[s for s in self.data["schedules"] if s["when"]["kind"] != "file"],
            lastError="",
        )

    def _schedule_save_locked(self, payload: dict[str, Any], *, save=True) -> dict[str, Any]:
        title = str(payload.get("title") or "").strip()[:200]
        prompt = str(payload.get("prompt") or "").strip()
        if not title:
            raise ValueError("任务名称不能为空。")
        if not prompt:
            raise ValueError("任务内容不能为空。")
        kind = "room" if str(payload.get("targetKind")) == "room" else "bot"
        target_id = str(payload.get("targetId") or "")
        if kind == "room":
            target = self._room(target_id)
        else:
            target = self._bot(target_id)
        workspace = str(target.get("workDir") or "")
        raw_when = payload["when"] if isinstance(payload.get("when"), dict) else {}
        when = {key: raw_when.get(key) for key in ("kind", "at", "time", "minutes", "timeZone", "weekdays")}
        if when.get("kind") not in {"at", "every", "daily", "weekly"}:
            raise ValueError("定时类型无效。")
        task_id = str(payload.get("id") or "")
        task = next(
            (row for row in self.data["schedules"] if isinstance(row, dict) and row.get("id") == task_id),
            None,
        )
        if task is None:
            task = {"id": _id(), "createdAt": _now(), "enabled": True, "runs": []}
            self._schedule_next_at(when)
            self.data["schedules"].append(task)
        enabled = bool(task.get("enabled", True))
        task.update(
            {
                "title": title,
                "prompt": prompt,
                "targetKind": kind,
                "targetId": target_id,
                "when": when,
                "workspace": workspace,
                "nextAt": self._schedule_next_at(when) if enabled else None,
                "status": "scheduled" if enabled else "paused",
                "error": "",
            }
        )
        if save:
            self._save_locked()
        return {"task": task}

    def _schedule_toggle_locked(self, payload: dict[str, Any]) -> dict[str, Any]:
        task_id = str(payload.get("id") or "")
        task = next(
            (row for row in self.data["schedules"] if isinstance(row, dict) and row.get("id") == task_id),
            None,
        )
        if task is None:
            raise ValueError("找不到这个定时任务。")
        enabled = bool(payload.get("enabled"))
        task["enabled"] = enabled
        task["status"] = "scheduled" if enabled else "paused"
        task["nextAt"] = self._schedule_next_at(task.get("when") or {}) if enabled else None
        self._save_locked()
        return {"task": task}

    def _schedule_delete_locked(self, payload: dict[str, Any]) -> dict[str, Any]:
        task_id = str(payload.get("id") or "")
        self.data["schedules"] = [
            row for row in self.data["schedules"] if not (isinstance(row, dict) and row.get("id") == task_id)
        ]
        self._save_locked()
        return {"deleted": task_id}

    def _published_workspace(self) -> str:
        from drifox_zero.sdk import caps_for

        try:
            getter = caps_for("workdir.read", plugin=PLUGIN_NAME, surface="ui")
            return str(getter(published_only=True) or "") if callable(getter) else ""
        except Exception as error:  # noqa: BLE001
            logger.debug("[DriFox Bot] 读取当前工作目录失败：{}", error)
            return ""

    def _workspaces_locked(self) -> dict[str, Any]:
        current = ""
        projects: list[dict[str, Any]] = []
        try:
            from drifox_zero.sdk import caps_for

            resolved = caps_for("project.read", plugin=PLUGIN_NAME, surface="ui")
            api = resolved() if callable(resolved) else resolved
            if not isinstance(api, dict):
                api = {}
            current_name = str(api["current"]() or "") if callable(api.get("current")) else ""
            names = list(api["list"]() or []) if callable(api.get("list")) else []
            roots = dict(api["root_dirs"]() or {}) if callable(api.get("root_dirs")) else {}
            for name in names:
                path = str(roots.get(str(name)) or "").strip()
                if path:
                    projects.append({"path": path, "name": str(name)})
            current = str(roots.get(current_name) or "")
        except Exception as error:  # noqa: BLE001
            logger.debug("[DriFox Bot] 读取项目列表失败：{}", error)
        if not current:
            try:
                from drifox_zero.sdk import caps_for

                getter = caps_for("workdir.read", plugin=PLUGIN_NAME, surface="ui")
                current = str(getter() or "") if callable(getter) else ""
            except Exception:  # noqa: BLE001
                current = ""
        if current and not any(item["path"] == current for item in projects):
            projects.insert(0, {"path": current, "name": ""})
        return {"current": current, "projects": projects}

    def _plugins_locked(self) -> dict[str, Any]:
        plugins: list[dict[str, Any]] = []
        try:
            from drifox_zero.sdk import caps_for

            api = caps_for("plugin.read", plugin=PLUGIN_NAME, surface="ui")
            api = api() if callable(api) else {}
            if isinstance(api, dict):
                enabled = api.get("enabled")
                is_enabled = api.get("is_enabled")
                getter = api.get("get")
                names: list[str] = []
                if callable(enabled):
                    values = enabled()
                    if isinstance(values, dict):
                        names = [str(key) for key in values.keys()]
                    elif isinstance(values, (list, tuple, set)):
                        for value in values:
                            name = getattr(value, "name", None)
                            if name is None and isinstance(value, dict):
                                name = value.get("name")
                            if name is None:
                                name = value
                            names.append(str(name))
                for name in names:
                    record = getter(name) if callable(getter) else None
                    version = ""
                    if isinstance(record, dict):
                        manifest = record["manifest"] if isinstance(record.get("manifest"), dict) else {}
                        version = str(record.get("version") or manifest.get("version") or "")
                    else:
                        manifest = getattr(record, "manifest", None)
                        if isinstance(manifest, dict):
                            version = str(manifest.get("version") or "")
                        version = str(getattr(record, "version", None) or version)
                    status = "enabled" if (callable(is_enabled) and is_enabled(name)) else "disabled"
                    plugins.append({"name": name, "version": version, "status": status, "enabled": status == "enabled"})
        except Exception as error:  # noqa: BLE001
            logger.debug("[DriFox Bot] 读取插件列表失败：{}", error)
        return {"plugins": plugins}

    def _extensions_config_locked(self) -> dict[str, Any]:
        raw = self.data.get("extensions") if isinstance(self.data.get("extensions"), dict) else {}
        api = raw["api"] if isinstance(raw.get("api"), dict) else {}
        images = raw["images"] if isinstance(raw.get("images"), dict) else {}
        return {
            "speech": dict(raw.get("speech") or {}) if isinstance(raw.get("speech"), dict) else {},
            "speechGlobal": dict(raw.get("speechGlobal") or {}) if isinstance(raw.get("speechGlobal"), dict) else {},
            "images": {"textOnlyModels": [str(item) for item in images.get("textOnlyModels") or []]},
            "commands": list(raw.get("commands") or []) if isinstance(raw.get("commands"), list) else [],
            "api": {
                "enabled": bool(api.get("enabled")),
                "port": int(api.get("port") or 0),
                "ownerId": str(api.get("ownerId") or ""),
                "botIds": [str(item) for item in api.get("botIds") or []],
                "token": str(api.get("token") or ""),
            },
        }

    def _extensions_view_locked(self) -> dict[str, Any]:
        config = self._extensions_config_locked()
        config["api"]["address"] = ""
        config["api"]["error"] = ""
        return config

    def _extensions_locked(self, payload: dict[str, Any]) -> Any:
        action = str(payload.get("action") or "get")
        if action == "get":
            return {"config": self._extensions_view_locked(), "index": dict(self.usage_index)}
        if action == "save":
            incoming = payload["config"] if isinstance(payload.get("config"), dict) else {}
            current = self._extensions_config_locked()
            incoming_api = incoming["api"] if isinstance(incoming.get("api"), dict) else {}
            incoming_images = incoming["images"] if isinstance(incoming.get("images"), dict) else {}
            merged = {
                "speech": dict(incoming.get("speech") or current.get("speech") or {}),
                "speechGlobal": dict(incoming.get("speechGlobal") or current.get("speechGlobal") or {}),
                "images": {"textOnlyModels": [str(item) for item in incoming_images.get("textOnlyModels") or []]},
                "commands": list(incoming.get("commands") or []) if isinstance(incoming.get("commands"), list) else [],
                "api": {
                    "enabled": bool(incoming_api.get("enabled")),
                    "port": int(incoming_api.get("port") or 0),
                    "ownerId": str(incoming_api.get("ownerId") or ""),
                    "botIds": [str(item) for item in incoming_api.get("botIds") or []],
                    "token": str(incoming_api.get("token") or current["api"].get("token") or ""),
                },
            }
            self.data["extensions"] = merged
            self._save_locked()
            return {"config": self._extensions_view_locked()}
        if action == "speechSave":
            scope = str(payload.get("scope") or "global")
            speech = payload["config"] if isinstance(payload.get("config"), dict) else {}
            ext = self._extensions_config_locked()
            if scope == "global":
                ext["speechGlobal"] = dict(speech)
            else:
                ext.setdefault("speech", {})[scope] = dict(speech)
            self.data["extensions"] = ext
            self._save_locked()
            return {"config": self._extensions_view_locked()}
        if action == "diagnostics":
            return {
                "plugin": PLUGIN_NAME,
                "generatedAt": _now(),
                "events": [
                    {
                        "at": _now(),
                        "event": "drifox-adapter",
                        "message": f"DriFox Bot 运行中，已记录 {len(self.data.get('completions') or [])} 次模型调用。",
                    }
                ],
                "errors": [],
                "index": dict(self.usage_index),
            }
        if action == "pruneImages":
            root = self.path.parent / "attachments"
            files = 0
            total = 0
            if root.is_dir():
                # 未完成的分块上传还不属于用户附件。
                pending = {Path(u["file"].name) for u in self.uploads.values() if u["file"] is not None}
                for item in root.iterdir():
                    if item not in pending and item.is_file():
                        files += 1
                        try:
                            total += item.stat().st_size
                        except OSError:
                            pass
            return {"files": files, "bytes": total}
        if action == "index":
            count = sum(len(bot.get("chat") or []) for bot in self.data["bots"]) + sum(
                len(room.get("log") or []) for room in self.data["rooms"]
            )
            sessions = len(self.data["bots"]) + len(self.data["rooms"])
            self.usage_index = {"phase": "completed", "count": count, "sessions": sessions, "errors": 0}
            return {"index": dict(self.usage_index)}
        if action == "cancelIndex":
            if self.usage_index.get("phase") == "indexing":
                self.usage_index["phase"] = "idle"
            return {"index": dict(self.usage_index)}
        if action == "search":
            terms = [term.casefold() for term in str(payload.get("query") or "").split() if term.strip()]
            if not terms:
                return {"results": []}
            rows = latest_matches(_extension_matches(self.data, terms), key=lambda row: str(row[1].get("at") or ""))
            return {
                "results": [
                    {
                        "name": name,
                        "who": line.get("who") or "",
                        "at": line.get("at") or "",
                        "text": text[:2000],
                        "sessionId": None,
                    }
                    for name, line, text in rows
                ]
            }
        if action == "apiToken":
            ext = self._extensions_config_locked()
            token = uuid.uuid4().hex
            ext["api"]["token"] = token
            self.data["extensions"] = ext
            self._save_locked()
            return {"token": token}
        raise ValueError(f"未知扩展操作：{action}")

    @staticmethod
    def _parse_at(value: Any) -> int:
        text = str(value or "")
        if not text:
            return 0
        try:
            from datetime import datetime

            return int(datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp() * 1000)
        except ValueError:
            return 0

    def _usage_locked(self, payload: dict[str, Any]) -> dict[str, Any]:
        from datetime import datetime

        try:
            from_ms = int(payload.get("fromMs") or 0)
        except TypeError, ValueError:
            from_ms = 0
        try:
            to_ms = int(payload.get("toMs") or time.time() * 1000)
        except TypeError, ValueError:
            to_ms = int(time.time() * 1000)
        bot_filter = str(payload.get("botId") or "")
        model_filter = str(payload.get("modelKey") or "")
        bots_by_id = {bot["id"]: bot for bot in self.data["bots"]}
        total_tokens = 0
        total_output = 0
        total_calls = 0
        incomplete = False
        bots: dict[str, dict[str, Any]] = {}
        models: dict[str, dict[str, Any]] = {}
        days: dict[str, int] = {}
        activity: dict[str, int] = {}
        buckets: list[dict[str, Any]] = []
        for row in self.data.get("completions") or []:
            if not isinstance(row, dict):
                continue
            at_ms = self._parse_at(row.get("at"))
            if from_ms and at_ms < from_ms:
                continue
            if to_ms and at_ms > to_ms:
                continue
            bot_id = str(row.get("botId") or "")
            if bot_filter and bot_id != bot_filter:
                continue
            model_key = str(row.get("modelKey") or "")
            if model_filter and model_key != model_filter:
                continue
            usage = row["usage"] if isinstance(row.get("usage"), dict) else {}
            tokens = usage.get("tokens")
            output_tokens = usage.get("outputTokens")
            if tokens is None:
                incomplete = True
                tokens = 0
            if output_tokens is None:
                output_tokens = 0
            tokens = int(tokens or 0)
            output_tokens = int(output_tokens or 0)
            total_tokens += tokens
            total_output += output_tokens
            total_calls += 1
            bot_row = bots.setdefault(
                bot_id,
                {
                    "id": bot_id,
                    "name": (bots_by_id.get(bot_id) or {}).get("name") or bot_id,
                    "tokens": 0,
                    "outputTokens": 0,
                    "calls": 0,
                },
            )
            bot_row["tokens"] += tokens
            bot_row["outputTokens"] += output_tokens
            bot_row["calls"] += 1
            model_id = model_key or "default"
            model_row = models.setdefault(
                model_id,
                {
                    "id": model_id,
                    "name": model_key or "默认模型",
                    "providerName": "",
                    "tokens": 0,
                    "calls": 0,
                },
            )
            model_row["tokens"] += tokens
            model_row["calls"] += 1
            if at_ms:
                day_id = datetime.fromtimestamp(at_ms / 1000).strftime("%Y-%m-%d")
                days[day_id] = days.get(day_id, 0) + tokens
                activity[day_id] = activity.get(day_id, 0) + tokens
            buckets.append({"at": at_ms, "botId": bot_id, "modelKey": model_key or "default", "tokens": tokens})
        return {
            "total": {
                "tokens": total_tokens,
                "outputTokens": total_output,
                "calls": total_calls,
                "records": total_calls,
                "incomplete": incomplete,
            },
            "bots": list(bots.values()),
            "models": list(models.values()),
            "days": [{"id": key, "tokens": value} for key, value in sorted(days.items())],
            "activity": [{"id": key, "tokens": value} for key, value in sorted(activity.items())],
            "buckets": buckets,
            "coverage": "流式调用按模型返回的 Token 统计，未返回用量的调用只计次数。旧版导入记录可能为估算值。"
            if total_calls
            else "暂无模型调用记录。",
        }

    def _template_locked(self, payload: dict[str, Any]) -> dict[str, Any]:
        action = str(payload.get("action") or "export")
        if action == "export":
            document = self.c.store.template()
            return {
                "text": json.dumps(document, ensure_ascii=False, indent=2),
                "note": "模板不包含聊天记录、记忆、密钥或授权，导入前请检查提示词。",
            }
        if action == "preview":
            text = str(payload.get("text") or "")
            if len(text.encode("utf-8")) > 1024 * 1024:
                raise ValueError("团队模板最多 1 MB。")
            try:
                document = json.loads(text)
            except ValueError as error:
                raise ValueError("模板不是有效的 JSON。") from error
            if not isinstance(document, dict) or not isinstance(document.get("bots"), list):
                raise ValueError("模板缺少 bots 列表。")
            template_id = _id()
            self.template_cache[template_id] = document
            preview = {
                "bots": [
                    {
                        "name": str(item.get("name") or "Bot"),
                        "role": str(item.get("role") or "Worker"),
                        "roleLabel": str(item.get("roleLabel") or ""),
                        "skillReferences": list(item.get("capabilities") or []),
                    }
                    for item in document["bots"]
                    if isinstance(item, dict)
                ],
                "rooms": [item for item in document.get("rooms") or [] if isinstance(item, dict)],
            }
            return {"id": template_id, "preview": preview, "note": "预览为即将创建的 Bot 与群聊；确认后才会写入。"}
        if action == "commit":
            if not payload.get("confirm"):
                raise ValueError("请确认后再创建团队配置。")
            template_id = str(payload.get("id") or "")
            document = self.template_cache.get(template_id)
            if not isinstance(document, dict):
                raise ValueError("模板预览已过期，请重新读取。")
            self.c.store.import_team(document)
            created_bots = len(document["bots"])
            created_rooms = len(document.get("rooms", []))
            self.template_cache.pop(template_id, None)
            self._save_locked()
            return {"bots": created_bots, "groups": created_rooms}
        raise ValueError("未知的团队模板操作。")

    @staticmethod
    def _parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
        meta: dict[str, str] = {}
        body = text
        if text.startswith("---"):
            parts = re.split(r"^---\s*$", text, maxsplit=2, flags=re.MULTILINE)
            if len(parts) >= 3:
                for raw_line in parts[1].splitlines():
                    if ":" in raw_line:
                        key, _, value = raw_line.partition(":")
                        meta[key.strip().lower()] = value.strip().strip("\"'")
                body = parts[2].lstrip("\n")
        return meta, body

    def _skill_upload_entries(self, upload: dict[str, Any]) -> Iterator[tuple[str, bytes]]:
        text = b"".join(upload["chunks"])
        if upload.get("format") == "zip":
            try:
                raw = base64.b64decode(text)
                archive = zipfile.ZipFile(io.BytesIO(raw))
            except Exception as error:  # noqa: BLE001
                raise ValueError("无法读取 ZIP 安装包。") from error
            with archive:
                for info in archive.infolist():
                    if info.is_dir():
                        continue
                    name = info.filename.replace("\\", "/")
                    if name.startswith("__MACOSX/") or "/__MACOSX/" in name or Path(name).name.startswith("."):
                        continue
                    if info.file_size > 4 * 1024 * 1024:
                        raise ValueError("Skill 安装包中的单个文件超过 4 MB。")
                    yield name, archive.read(info)
            return
        try:
            rows = json.loads(text or "[]")
        except ValueError as error:
            raise ValueError("Skill 文件数据无效。") from error
        for row in rows if isinstance(rows, list) else []:
            if not isinstance(row, dict):
                continue
            path = str(row.get("path") or "").replace("\\", "/").lstrip("/")
            if not path:
                continue
            try:
                data = base64.b64decode(str(row.get("data") or ""))
            except Exception as error:  # noqa: BLE001
                raise ValueError("Skill 文件数据无效。") from error
            yield path, data

    def _parse_skill_upload(self, upload: dict[str, Any]) -> list[dict[str, Any]]:
        # 附带资源仅参与校验和计数；逐个解包，预览期间不保留所有文件的正文。
        paths = []
        by_dir: dict[str, tuple[str, bytes]] = {}
        loose_docs = []
        for path, data in self._skill_upload_entries(upload):
            paths.append(path)
            if Path(path).name.lower() == "skill.md":
                parent = Path(path).parent.as_posix()
                by_dir.setdefault("" if parent == "." else parent, (path, data))
            elif path.lower().endswith(".md") and not by_dir and len(loose_docs) < 2:
                loose_docs.append((path, data))
        if not paths:
            raise ValueError("没有可导入的文件。")
        if not by_dir and len(loose_docs) == 1:
            by_dir[""] = loose_docs[0]
        skills: list[dict[str, Any]] = []
        for directory, (doc_path, doc_data) in by_dir.items():
            content = doc_data.decode("utf-8", errors="replace")
            meta, body = self._parse_frontmatter(content)
            fallback = Path(doc_path).name.rsplit(".", 1)[0]
            name = (
                str(
                    meta.get("name") or (Path(directory).name if directory else upload.get("name") or fallback)
                ).strip()[:64]
                or "skill"
            )
            if name.startswith(host_skills.PREFIX):
                raise ValueError("导入的技能使用了 DriFox 保留的名称前缀。")
            files = sum(not directory or p == directory or p.startswith(directory + "/") for p in paths)
            skills.append(
                {
                    "name": name,
                    "description": str(meta.get("description") or "")[:400],
                    "content": body[:60000],
                    "files": files,
                    "characters": len(body),
                }
            )
        if not skills:
            raise ValueError("没有找到 SKILL.md 或 Markdown 文件。")
        return skills

    def _skill_import_locked(self, payload: dict[str, Any]) -> Any:
        action = str(payload.get("action") or "")
        if action == "begin":
            upload_id = _id()
            self.skill_uploads[upload_id] = {
                "format": "zip" if str(payload.get("format")) == "zip" else "files",
                "name": str(payload.get("name") or "local-skills")[:200],
                "chunks": [],
                "length": 0,
            }
            return {"id": upload_id}
        upload_id = str(payload.get("id") or "")
        upload = self.skill_uploads.get(upload_id)
        if action == "cancel":
            self.skill_uploads.pop(upload_id, None)
            return {"cancelled": True}
        if upload is None:
            raise ValueError("Skill 导入会话已过期，请重新选择文件。")
        if action == "chunk":
            if "parsed" in upload:
                raise ValueError("Skill 已预览，修改内容请重新选择文件。")
            chunk = str(payload.get("chunk") or "")
            try:
                offset = int(payload.get("offset") or 0)
            except (TypeError, ValueError) as error:
                raise ValueError("Skill 数据块位置无效。") from error
            if offset != upload["length"]:
                raise ValueError("Skill 数据块顺序无效。")
            # 网页偏移按 UTF-16 码元计算。跨块的代理项转为 JSON 转义，由解析器配对。
            upload["chunks"].append(chunk.encode("utf-8", "backslashreplace"))
            upload["length"] += len(chunk) if chunk.isascii() else len(chunk.encode("utf-16-le", "surrogatepass")) // 2
            return {"received": upload["length"]}
        if action == "preview":
            if "parsed" not in upload:
                upload["parsed"] = self._parse_skill_upload(upload)
                del upload["chunks"]
            skills = upload["parsed"]
            return {
                "skills": [{k: skill[k] for k in ("name", "description", "files", "characters")} for skill in skills],
                "canCreatePack": len(skills) > 1,
            }
        if action == "commit":
            parsed = upload.get("parsed")
            if not isinstance(parsed, list) or not parsed:
                raise ValueError("请先预览 Skill 再确认导入。")
            pack_name = str(payload.get("packName") or upload.get("name") or "导入的能力包").strip()[:64]
            if payload.get("createPack") and pack_name.startswith(host_skills.PREFIX):
                raise ValueError("能力包使用了 DriFox 保留的名称前缀。")
            imported = []
            existing = {
                str(item.get("name")): item
                for item in self.data["capabilities"]
                if isinstance(item, dict) and item.get("name")
            }
            for skill in parsed:
                name = str(skill.get("name") or "").strip()
                if not name:
                    continue
                entry = existing.get(name)
                if entry is not None:
                    entry.update(
                        {
                            "kind": "skill",
                            "description": skill.get("description") or entry.get("description") or "",
                            "content": skill.get("content") or entry.get("content") or "",
                        }
                    )
                else:
                    entry = {
                        "name": name,
                        "kind": "skill",
                        "description": skill.get("description") or "",
                        "content": skill.get("content") or "",
                    }
                    self.data["capabilities"].append(entry)
                    existing[name] = entry
                imported.append({"name": name})
            if payload.get("createPack") and len(imported) > 1:
                items = [item["name"] for item in imported]
                existing_pack = existing.get(pack_name)
                if existing_pack is not None:
                    existing_pack.update(
                        {
                            "kind": "pack",
                            "items": items,
                            "description": existing_pack.get("description") or "导入的 Skill 组合",
                        }
                    )
                else:
                    self.data["capabilities"].append(
                        {"name": pack_name, "kind": "pack", "description": "导入的 Skill 组合", "items": items}
                    )
            self._save_locked()
            self.skill_uploads.pop(upload_id, None)
            return {"imported": imported}
        raise ValueError("未知的 Skill 导入操作。")

    def _work_dir_for_line(self, payload: dict[str, Any]) -> str:
        kind = str(payload.get("kind") or "bot")
        target_id = str(payload.get("id") or "")
        work_dir = ""
        try:
            target = self._room(target_id) if kind == "room" else self._bot(target_id)
            if line_id := payload.get("lineId"):
                from .store import lines

                row = next((r for r in lines(target) if r.get("id") == line_id), {})
                if row.get("fileBase"):
                    return str(row["fileBase"])
            work_dir = str(target.get("workDir") or "")
        except ValueError:
            work_dir = ""
        if work_dir:
            return work_dir
        return str(self._workspaces_locked().get("current") or self.c.store.workspace)

    def _open_file_locked(self, payload: dict[str, Any]) -> Any:
        href = str(payload.get("href") or "").strip()
        if not href:
            raise ValueError("没有可打开的文件链接。")
        from PyQt5.QtWidgets import QMessageBox

        from .delivery import local_path

        if payload.get("delivery"):
            from .delivery import source

            candidate, _ = source(self.c, {**payload, "path": href})
        else:
            path = local_path(href, allow_folder=True)
            if not path:
                raise ValueError("仅支持打开本地文件。")
            candidate = Path(path)
            if not candidate.is_absolute():
                base = self._work_dir_for_line(payload)
                if not base:
                    raise ValueError("无法定位这个文件的位置。")
                candidate = Path(base) / path
        if (
            QMessageBox.question(
                None,
                "打开本地文件",
                "确认打开以下文件？\n" + str(candidate),
                defaultButton=QMessageBox.StandardButton.No,
            )
            != QMessageBox.StandardButton.Yes
        ):
            return {"cancelled": True}
        try:
            candidate = candidate.resolve(strict=True)
        except OSError as error:
            raise ValueError("文件不存在或无法访问。") from error
        try:
            from drifox_zero.sdk import caps_for

            api = caps_for("file.open", plugin=PLUGIN_NAME, surface="ui")
            opener = api.get("open") if isinstance(api, dict) else None
            if callable(opener):
                opener(str(candidate))
                return {"opened": str(candidate)}
        except Exception as error:  # noqa: BLE001
            raise ValueError(f"无法打开文件：{error}") from error
        raise ValueError("DriFox 当前没有可用的文件打开能力。")
