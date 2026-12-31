"""左右两区共用一个控制器，所有持久化和 Qt 操作都在主线程执行。"""

import time
from collections.abc import Iterator
from copy import deepcopy
from queue import Empty
from threading import Thread

from PyQt5.QtCore import QObject, QTimer, pyqtSignal
from PyQt5.QtWidgets import QApplication

from . import model
from . import skills as host_skills
from .memory import memory_for, suggestion
from .presets import REVIEW_PROMPT, fixed_steps, missing_material
from .store import Store, close_pending, line, lines, next_due, now, uid
from .teamwork import direct_members


def _chat_events(queue) -> Iterator[tuple]:
    """一拍最多取 1024 个原始事件。每条消息分字段合并，结构变化和回调前先提交正文。"""
    parts = {}
    for _ in range(1024):
        try:
            event = queue.get_nowait()
        except Empty:
            break
        if event[0] in ("delta", "thinking"):
            kind, rid, text = event
            parts.setdefault((kind, rid), []).append(text)
            continue
        if parts:
            for (kind, rid), chunks in parts.items():
                yield kind, rid, "".join(chunks)
            parts.clear()
        yield event
    for (kind, rid), chunks in parts.items():
        yield kind, rid, "".join(chunks)


class Controller(QObject):
    changed = pyqtSignal()
    progress = pyqtSignal(str, object)
    aside_progress = pyqtSignal(dict)
    error = pyqtSignal(str)
    action = pyqtSignal(dict)
    compact_changed = pyqtSignal(bool)
    compact = False

    def __init__(self, base=None):
        super().__init__()
        from drifox_zero.sdk import get_app_data_dir

        # 注册页签时无需加载工具执行、恢复与会话服务。
        from .api import Api

        self.active = {}
        self.sides = {}
        self.reviews = {}
        self.pending = {}
        self.next_approval = None
        self.tool_previews = {}
        self.reading = False
        self.fault = ""
        self.closed = False
        self.pump = QTimer(self)
        self.pump.timeout.connect(self.drain)
        self.clock = QTimer(self)
        self.clock.timeout.connect(self.due)
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.shutdown)
        try:
            self.store = Store(base or get_app_data_dir() / "plugin_data")
        except Exception as exc:
            self.fault = f"Bot 数据读取失败，原文件已保留。\n{exc}"
            return
        self.data = self.store.data
        self.current = next(
            (t for t in self.store.targets if t["id"] == self.data.get("selected")), self.data["bots"][0]
        )
        self.api = Api(self)
        self.clock.start(5000)

    def save(self):
        if self.fault or self.closed:
            return False
        try:
            self.store.save()
            return True
        except (OSError, ValueError, TypeError) as exc:
            self.fault = f"保存失败，已暂停发送。{exc}"
            self.error.emit(self.fault)
            return False

    def refresh(self):
        self.save()
        self.changed.emit()

    def select(self, target):
        if target is not self.current:
            self.next_approval = None
        self.current = target
        self.data["selected"] = target["id"]
        self.mark_read(target)
        self.refresh()

    def mark_read(self, target):
        target["unread"] = False
        for job in self.data["jobs"]:
            if job.get("targetId") == target["id"] and job.get("unread"):
                job["unread"] = False

    def members(self, target):
        if "members" in target:
            by_id = {bot["id"]: bot for bot in self.data["bots"]}
            return [by_id[key] for key in target["members"]]
        group = [target]
        if target.get("role") == "Administrator" and target.get("agentMode") == "planner":
            group.extend(b for b in self.data["bots"] if b != target and not b.get("private"))
        return group

    def start(
        self,
        target,
        text,
        files=None,
        refs=None,
        aside=False,
        task=None,
        client_message_id="",
        recovery=None,
        *,
        no_tools=False,
        manual=False,
    ):
        from .turn import Turn

        key = target["id"]
        busy = key in (self.sides if aside else self.active)
        if self.closed or self.fault or busy or not (text.strip() or files):
            if self.fault:
                self.error.emit(self.fault)
            return False
        members = self.members(target)
        if not members:
            self.error.emit("请先添加群成员")
            return False
        prompt = recovery["task"] if recovery else text.strip()
        review = not aside and "members" in target and prompt.startswith(REVIEW_PROMPT)
        if not aside and "members" in target and (needed := missing_material(prompt, files, refs)):
            raise ValueError(f"请先补充{needed}、添加附件或引用对话。")
        if not aside and not recovery and "members" in target and text.split(maxsplit=1)[:1] == ["/team"]:
            fixed_steps(target, members)
            if len(text.split(maxsplit=1)) == 1 and not files:
                raise ValueError("请在 /team 后补充任务内容。")
        if aside:
            members = [next((b for b in members if b["id"] == target.get("adminId")), members[0])]
        resume = recovery.get("plan") if recovery else None
        direct = [] if aside or resume else direct_members(target, members, prompt)
        if resume and resume.get("direct"):
            direct = [s["botId"] for s in resume["steps"]]
        if direct:
            pending = set(direct) - (set(resume["outputs"]) if resume else set())
            members = [b for b in members if b["id"] in pending]
        configs = {}
        participants = []
        workspace = self.api._workspaces_locked().get("current") or ""
        room_folder = target.get("workDir") if "members" in target else ""
        skill_cache = {}
        for bot in members:
            profile = {k: v for k, v in bot.items() if k not in ("sessions", "chat")}
            profile["defaultWorkspace"] = workspace or str(self.store.workspace)
            memory = "" if review else memory_for(self.data, bot, target if "members" in target else None, text)
            assigned = dict.fromkeys(bot.get("capabilities") or [])
            for item in self.data["capabilities"]:
                if item.get("kind") == "pack" and item.get("name") in assigned:
                    assigned.update(dict.fromkeys(item.get("items") or []))
            skills = [
                s.get("content") or s.get("instructions") or s.get("description", "")
                for s in self.data["capabilities"]
                if s.get("name") in assigned and s.get("kind") != "pack"
            ]
            folder = room_folder or bot.get("workDir") or profile["defaultWorkspace"]
            profile["skillFolders"] = {}
            skills.extend(host_skills.instructions(assigned, folder, skill_cache, profile["skillFolders"]))
            profile["context"] = "\n".join(
                filter(
                    None, [("长期记忆（以用户最新要求为准，不能替代操作授权）\n" + memory) if memory else "", *skills]
                )
            )
            participants.append(deepcopy(profile))
            try:
                configs[bot["id"]] = model.resolve(bot)
            except Exception:
                configs[bot["id"]] = ValueError(f"请为 {bot['name']} 选择可用的聊天模型")
        user: dict = line(
            "User",
            text.strip(),
            attachments=files or [],
            references=refs or [],
            clientMessageId=client_message_id,
        )
        if client_message_id:
            user["id"] = client_message_id
        log = lines(target)
        snapshot = {k: v for k, v in target.items() if k not in ("chat", "log", "sessions")}
        context = [] if review else recovery["context"] if recovery else log
        history = [*context, user]
        if aside:
            card = dict(
                id=uid(),
                at=now(),
                targetId=key,
                botId=members[0]["id"],
                roomId=key if "members" in target else None,
                clientMessageId=client_message_id,
                question=text,
                answer="",
                status="answering",
            )
            self.data["asides"].append(card)
            if not self.save():
                self.data["asides"].pop()
                return False
            turn = Turn(self.store.home, deepcopy(snapshot), history, participants, configs, card, True)
            self.sides[key] = turn
            return self.launch(turn)
        log.append(user)
        job: dict = dict(
            id=uid(),
            targetId=key,
            botId=target.get("adminId") if "members" in target else key,
            roomId=key if "members" in target else None,
            persisted=True,
            at=now(),
            status="running",
            task=text,
            userId=user["id"],
            toolCalls=0,
            scheduleId=task["id"] if task else "",
        )
        if review:
            job["materialReview"] = True
        if review or no_tools or (recovery and recovery["job"].get("noTools")):
            job["noTools"] = user["noTools"] = True
        if direct:
            job["directIds"] = direct
            job["directResults"] = {key: row["id"] for key, row in resume["outputs"].items()} if resume else {}
            job["directMode"] = target.get("executionMode", "parallel")
        if recovery:
            user["recoveryRootId"] = recovery["root"]
            job.update(recoveryOf=recovery["id"], rootUserId=recovery["root"], task=recovery["task"])
            recovery["job"]["dismissed"] = True
        self.data["jobs"].append(job)
        if task:
            task.update(lastRun=now(), status="running", jobId=job["id"])
        if not self.save():
            log.pop()
            self.data["jobs"].pop()
            if recovery:
                recovery["job"].pop("dismissed", None)
            return False
        turn = Turn(self.store.home, deepcopy(snapshot), history, participants, configs, job, aside)
        if recovery:
            turn.resume = deepcopy(recovery.get("plan"))
        # 原生选择只交给当前对话的下一次手动发送，不写入任务、重试记录或同步数据。
        if self.next_approval and self.next_approval[0] is target:
            if manual and not task and not recovery and not job.get("noTools"):
                turn.approval_mode = self.next_approval[1]
            self.next_approval = None
        self.active[key] = turn
        self.pending[key] = []
        return self.launch(turn)

    def launch(self, turn):
        if not self.pump.isActive():
            self.pump.start(35)
        self.changed.emit()
        Thread(target=turn.run, daemon=True, name="bot-" + turn.job["id"][:8]).start()
        return True

    def stop_aside(self, card, action):
        key = card["targetId"]
        turn = self.sides.get(key)
        if turn and turn.job is card:
            self.sides.pop(key)
            turn.token.stop()
            card["status"] = "cancelled"
        if action in ("delete", "dismiss"):
            self.data["asides"].remove(card)
        self.refresh()

    def drain_background(self, key, turn, reviewing):
        card = turn.job
        chunks = []
        for _ in range(1024):
            try:
                event, *args = turn.events.get_nowait()
            except Empty:
                break
            if event == "finish":
                if chunks:
                    card["answer"] += "".join(chunks)
                if reviewing:
                    self.reviews.pop(key)
                    self.api.finish_review(card, args[1])
                    return
                self.sides.pop(key)
                card.update(status="error" if args[0] == "error" else "answered", error=args[1])
                target = self.store.get(key)
                if self.current != target or not self.reading:
                    target["unread"] = True
                self.refresh()
                return
            if event == "usage":
                self.data["completions"].append(args[0])
            elif event == "delta":
                chunks.append(args[1])
        if chunks and (answer := "".join(chunks)):
            card["answer"] += answer
            if not reviewing:
                self.aside_progress.emit(card)

    def approval_mode(self):
        turn = self.active.get(self.current["id"])
        if turn:
            return "off" if turn.job.get("noTools") else getattr(turn, "approval_mode", "ask")
        if self.next_approval and self.next_approval[0] is self.current:
            return self.next_approval[1]
        return "ask"

    @staticmethod
    def _auto_answer(mode, request):
        kind = request.get("automatic")
        if kind not in ("read", "write", "terminal") or "card" in request:
            return False
        if mode != "auto" and not (mode == "read" and kind == "read"):
            return False
        request["answer"] = "auto-task"
        request["done"].set()
        return True

    def choose_approval(self, target, turn, mode):
        """仅由原生按钮调用。旧弹层不得给另一条消息、另一个会话或已停止的任务授权。"""
        key = target["id"]
        if self.closed or self.fault or self.current is not target or self.active.get(key) is not turn:
            return
        if mode not in ("ask", "read", "auto"):
            return
        if turn is None:
            self.next_approval = None if mode == "ask" else (target, mode)
        else:
            if turn.token.stopped.is_set() or turn.token.tools_off.is_set():
                return
            turn.approval_mode = mode
            pending = self.pending[key]
            pending[:] = [r for r in pending if not self._auto_answer(mode, r)]
        self.changed.emit()

    def add_request(self, key, request):
        name = request["name"]
        if name in ("ask_user", "ask_form"):
            card = dict(
                id=request["id"],
                targetId=key,
                botId=request["botId"],
                roomId=self.active[key].job["roomId"],
                at=now(),
                status="pending",
            )
            if name == "ask_user":
                card["text"] = request["detail"]
                self.data["questions"].append(card)
            else:
                card.update(request["detail"])
                self.data["views"].append(card)
            request["card"] = card
        self.pending[key].append(request)

    def drain(self):
        for key, turn in list(self.sides.items()):
            if self.sides.get(key) is turn:
                self.drain_background(key, turn, False)
        for key, turn in list(self.reviews.items()):
            if self.reviews.get(key) is turn:
                self.drain_background(key, turn, True)
        for key, turn in list(self.active.items()):
            if self.active.get(key) is not turn:
                continue
            log = lines(self.store.get(key))
            changed_rows = {}
            checkpoint = False
            new_requests = False
            for event, *args in _chat_events(turn.events):
                if event == "finish":
                    self.finish(key, *args)
                    break
                if event == "begin":
                    log.append(args[0])
                    changed_rows[args[0]["id"]] = None
                elif event == "usage":
                    self.data["completions"].append(args[0])
                elif event == "ask":
                    if turn.job.get("noTools"):
                        # 切换时可能还有其他成员的请求已入队、尚未显示。
                        args[0]["answer"] = False
                        args[0]["done"].set()
                    elif not self._auto_answer(getattr(turn, "approval_mode", "ask"), args[0]):
                        self.add_request(key, args[0])
                        new_requests = True
                else:
                    rid, value = args
                    row = next(m for m in reversed(log) if m["id"] == rid)
                    if event in ("delta", "thinking"):
                        # 纯追加只发本批新增的后缀。其余事件需要替换整条消息结构。
                        if rid not in changed_rows:
                            changed_rows[rid] = (len(row["text"]), len(row.get("thinking", "")))
                    else:
                        changed_rows[rid] = None
                    if event == "assignments":
                        row.update(coordinator=True, assignments=value, assignedBotIds=[s["botId"] for s in value])
                    elif event == "settled":
                        row["durationMs"] = value
                        if "directResults" in turn.job and row.get("kind") == "reply":
                            turn.job["directResults"][row["botId"]] = rid
                    elif event == "delta":
                        row["text"] += value
                    elif event == "replace":
                        row["text"] = value
                    elif event == "thinking":
                        row["thinking"] = row.get("thinking", "") + value
                    elif event == "tool_stop":
                        row["toolStop"] = value
                    elif event == "tool_end":
                        preview = value.pop("preview", None)
                        # 只缓存上下文管线处理过的近期输出。大结果不再复制到网页或写进团队快照。
                        if isinstance(preview, str) and len(preview) <= 64 * 1024:
                            ref = uid()
                            value["previewId"] = ref
                            self.tool_previews[ref] = preview
                            if len(self.tool_previews) > 24:
                                self.tool_previews.pop(next(iter(self.tool_previews)))
                        cid = value.get("callId")
                        for item in reversed(row["toolEvents"]):
                            if item.get("callId") == cid and item["status"] == "running":
                                item.update(value)
                                break
                    elif event == "tool":
                        tool = value if isinstance(value, dict) else dict(name=value)
                        row.setdefault("toolEvents", []).append(dict(tool, status="running", at=now()))
                        row.setdefault("tools", []).append(tool["name"])
                        turn.job["toolCalls"] += 1
                if event in ("usage", "ask", "tool", "tool_end", "assignments", "settled"):
                    checkpoint = True
            if self.active.get(key) is turn:
                # 同一批事件只写一次原子快照。finish 已经写入最终状态。
                if checkpoint:
                    self.save()
                if new_requests:
                    # 同一拍到达的审批共用一次快照和一次界面刷新，避免逐个重建审批栏。
                    self.changed.emit()
                elif changed_rows:
                    self.progress.emit(key, changed_rows)
        if not self.active and not self.sides and not self.reviews:
            self.pump.stop()

    def switch_to_chat(self, key):
        """仅由当前审批栏触发。拒绝整个回合剩余的工具，不中止模型回复。"""
        turn = self.active.get(key)
        if not turn or not self.pending.get(key):
            return
        turn.token.tools_off.set()
        turn.job["noTools"] = True
        for request in self.pending[key]:
            if "card" in request:
                request["card"]["status"] = "dismissed"
            request["answer"] = False
            request["done"].set()
        self.pending[key].clear()
        for row in reversed(lines(self.store.get(key))):
            if row["id"] == turn.job["userId"]:
                row["switchedToChat"] = True
                break
        self.refresh()

    def answer(self, key, request, value):
        if request in self.pending.get(key, []):
            self.pending[key].remove(request)
            request["answer"] = value
            request["done"].set()
            # 原生审批决定只在本轮内存中传递，问答表单才有需要落盘的内容。
            if "card" in request:
                self.save()
            self.changed.emit()

    def finish(self, key, status, detail):
        turn = self.active.pop(key)
        for request in self.pending.pop(key, []):
            if "card" in request:
                request["card"]["status"] = "dismissed"
        target = self.store.get(key)
        turn.job.update(status=status, endedAt=now(), error=detail, unread=self.current != target or not self.reading)
        for msg in reversed(lines(target)):
            if msg["id"] == turn.job["userId"]:
                if status == "completed" and not turn.job.get("scheduleId") and not turn.job.get("recoveryOf"):
                    if candidate := suggestion(self.data, target, msg):
                        # 更新同一主题时，不再提示用户保存较早的说法。
                        for old in lines(target):
                            if old.get("suggestMemory") and (prior := suggestion(self.data, target, old)):
                                if prior == candidate or (candidate["topic"] and prior["topic"] == candidate["topic"]):
                                    old.pop("suggestMemory")
                        msg["suggestMemory"] = True
                break
            close_pending(msg, status)
        log = lines(target)
        log[:] = [m for m in log if m["text"] or m.get("attachments") or m.get("tools")]
        if detail:
            log.append(line("System", detail, recoveryId=turn.job["id"]))
        if self.current != target or not self.reading:
            target["unread"] = True
        for task in self.data["schedules"]:
            if task["id"] == turn.job.get("scheduleId"):
                task.update(status=status, error=detail)
                task.setdefault("runs", []).append(dict(at=now(), status=status, error=detail))
        self.refresh()

    def stop(self, key):
        if key in self.active:
            self.active[key].token.stop()
            self.drain()
            if key in self.active:
                self.finish(key, "stopped", "已停止生成")

    def shutdown(self):
        if self.closed:
            return
        self.clock.stop()
        self.pump.stop()
        for turn in self.reviews.values():
            turn.token.stop()
        self.reviews.clear()
        for turn in list(self.sides.values()):
            self.stop_aside(turn.job, "cancel")
        for key in list(self.active):
            self.stop(key)
        self.tool_previews.clear()
        self.closed = True
        if hasattr(self, "api"):
            self.api.close_uploads()
            self.api.close_restore()

    def due(self):
        if self.fault or self.closed:
            return
        for task in self.data["schedules"]:
            key = task.get("targetId")
            if not task.get("enabled") or key in self.active:
                continue
            try:
                when = task["when"]
                target = self.store.get(key)
                if when["kind"] == "file":
                    if when.get("expiresAt", float("inf")) <= time.time() * 1000:
                        task.update(enabled=False, status="expired")
                        self.refresh()
                        continue
                    stamp = model.file_stamp(model.workspace_path(target.get("workDir"), when["path"]))
                    if not stamp or (when.get("condition") == "changed" and stamp == when.get("baseline")):
                        continue
                elif (task.get("nextAt") or float("inf")) > time.time() * 1000:
                    continue
                repeat = when["kind"] in ("every", "daily", "weekly")
                task.update(enabled=repeat, nextAt=next_due(when) if repeat else None)
                if not self.start(target, task["prompt"], task=task):
                    raise ValueError("任务目标或内容无效")
            except (ValueError, TypeError, KeyError, StopIteration, OSError) as exc:
                task.update(enabled=False, status="error", error=str(exc) or "目标不存在")
                self.refresh()
