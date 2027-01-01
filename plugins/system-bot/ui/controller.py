"""左右两区共用一个控制器，所有持久化和 Qt 操作都在主线程执行。"""

import time
from collections.abc import Iterator
from copy import deepcopy
from itertools import islice
from queue import Empty
from threading import Thread

from PyQt5.QtCore import QObject, QTimer, pyqtSignal
from PyQt5.QtWidgets import QApplication

from . import activity, contact, conversation, model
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
    shutting_down = pyqtSignal()
    progress = pyqtSignal(str, object)
    aside_progress = pyqtSignal(dict)
    materials_loaded = pyqtSignal(dict)
    error = pyqtSignal(str)
    action = pyqtSignal(dict)
    compact_changed = pyqtSignal(bool)
    compact = False

    def __init__(self, base=None):
        super().__init__()
        from drifox_zero.sdk import get_app_data_dir

        # 注册页签时无需加载工具执行、恢复与会话服务。
        from .api import Api

        # 同一主对话可以有多个独立活动。运行槽只在本机内存使用，持久化按任务 ID 关联。
        self.active = {}
        self.queue = []
        self.closing = False
        self.sides = {}
        self.reviews = {}
        self.pending = {}
        self.tool_previews = {}
        self.materials = {}
        self.reading = False
        self.fault = ""
        self.closed = False
        self._checkpoint_tasks = None
        self._checkpoint_pending = False
        self._checkpoint_inflight = False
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
        self.skip_approval = self.store.skip_approval()
        self.current = self.primary
        activity.associate_legacy(self.primary, self.data["jobs"])
        self.api = Api(self)
        if base is None:
            from drifox_zero.sdk import pool_for

            try:
                if pool := pool_for("system-bot", surface="ui"):
                    self._checkpoint_tasks = pool.branch("task.background", owner=self)
            except (KeyError, PermissionError, RuntimeError):
                pass  # 旧宿主/独立测试仍保留同步持久化契约。
        self.clock.start(5000)
        self._restore_materials()

    def _restore_materials(self):
        from .turn import recent_materials

        rows = islice(reversed(lines(self.primary)), 128)
        recent = (r for r in rows if r.get("who") == "User" and r.get("activityId") and r.get("attachments"))
        uploads = [(r["id"], deepcopy(r["attachments"][:4])) for r in islice(recent, 8)]
        if not uploads:
            return

        def load():
            restored = recent_materials(self.store.home, uploads)
            try:
                self.materials_loaded.emit(restored)
            except RuntimeError:
                pass  # 窗口可能在索引完成前关闭。

        self.materials_loaded.connect(self._merge_materials)
        Thread(target=load, daemon=True, name="bot-attachments").start()

    def _merge_materials(self, restored):
        if not self.closed:
            self.materials = dict(list((restored | self.materials).items())[-8:])

    @property
    def primary(self):
        return next(b for b in self.data["bots"] if b.get("role") == "Administrator")

    def running(self, target_id):
        return {k: t for k, t in self.active.items() if t.job.get("targetId", k) == target_id}

    def submit(self, target, text, files, refs, client, no_tools, activity_id="", *, spoken=False):
        """主对话即时回执。不同活动独立执行，同一活动的补充在已有交付之后接续。"""
        if target is not self.primary or self.fault or self.closed or self.closing or not (text.strip() or files):
            raise ValueError(self.fault or "当前无法发送消息。")
        job, user = activity.submission(
            target, self.data["jobs"], text, files, refs, client, no_tools, activity_id, self.materials
        )
        contact.bind(target, self.members(target), self.data["jobs"], job, user)
        if spoken:
            job["spoken"] = True
        lines(target).append(user)
        self.data["jobs"].append(job)
        # 可立即启动时由 start 在执行前持久化一次；排队的消息同样必须先落盘再确认。
        self.queue.append((job, user))
        self.launch_ready()
        if job["status"] == "queued" and not self.fault:
            self.refresh()
        if self.fault:
            if (job, user) in self.queue:
                self.queue.remove((job, user))
            lines(target)[:] = [r for r in lines(target) if r.get("runId") != job["id"]]
            self.data["jobs"].remove(job)
            raise ValueError(self.fault)
        return job

    def launch_ready(self):
        if self.closing or self.closed or self.fault:
            return
        for job, user in self.queue.copy():
            running = self.running(job["targetId"])
            if len(running) >= activity.MAX_ACTIVE or any(
                not t.job.get("activityId") or t.job["activityId"] == job["activityId"] for t in running.values()
            ):
                continue
            self.queue.remove((job, user))
            target = self.store.get(job["targetId"])
            try:
                if self.start(
                    target,
                    user["text"],
                    user.get("attachments"),
                    user.get("references"),
                    manual=True,
                    no_tools=bool(job.get("noTools")),
                    submitted=(job, user),
                ):
                    continue
                error = self.fault or "暂时无法启动任务"
            except (ValueError, KeyError, OSError, TypeError) as exc:
                error = str(exc)
            job.update(status="error", endedAt=now(), error=error)
            lines(target).append(
                line("System", error, recoveryId=job["id"], runId=job["id"], activityId=job["activityId"])
            )
            self.refresh()

    def cancel_queued(self, job_id):
        for job, user in self.queue:
            if job["id"] == job_id:
                self.queue.remove((job, user))
                job.update(status="stopped", endedAt=now(), error="已取消排队", unstarted=True)
                lines(self.store.get(job["targetId"])).append(
                    line("System", "已取消排队", runId=job["id"], activityId=job["activityId"])
                )
                self.refresh()
                return True
        return False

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

    def checkpoint(self):
        """高频快照交给 Zero 的受管任务；最多一个写者和一个合并的待写标记。"""
        if self.fault or self.closed:
            return False
        if self._checkpoint_tasks is None or self.closing:
            return self.save()
        # 正在写盘时只标脏，不反复深拷贝整个对话历史。
        self._checkpoint_pending = True
        self._launch_checkpoint()
        return not self.fault

    def _launch_checkpoint(self):
        if self._checkpoint_inflight or self.fault or self.closed or self.closing or not self._checkpoint_pending:
            return
        self._checkpoint_pending = False
        self._checkpoint_inflight = True
        store = self.store

        def done(_):
            self._checkpoint_inflight = False
            if not self.closed:
                self._launch_checkpoint()

        def fail(error):
            self._checkpoint_inflight = False
            self._checkpoint_pending = False
            if not self.closed:
                self.fault = f"保存失败，已暂停发送。{error}"
                self.error.emit(self.fault)
                self.changed.emit()

        try:
            snapshot = store.capture()
            self._checkpoint_tasks["task.background"](
                lambda task: store.write_snapshot(snapshot), name="bot-checkpoint", on_done=done, on_error=fail
            )
        except (KeyError, PermissionError, RuntimeError, OSError, ValueError, TypeError) as exc:
            fail(exc)

    def refresh(self):
        self.save()
        self.changed.emit()

    def select(self, target):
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
        submitted=None,
        activity_id="",
    ):
        from .turn import Turn

        key = target["id"]
        busy = key in self.sides if aside else not submitted and bool(self.running(key))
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
        restore_helpers = bool(recovery and recovery["job"].get("autoTeam") and resume)
        if restore_helpers:
            members = [target]
        source_job = submitted[0] if submitted else recovery["job"] if recovery else {}
        message = source_job.get("messageBody")
        if message:
            direct = source_job["directIds"]
            available = {b["id"] for b in members if b["id"] != key and not b.get("private") and not b.get("temporary")}
            if not set(direct) <= available:
                raise ValueError("收件成员已变更，未发送。请重新核对。")
            no_tools = True
        else:
            direct = [] if aside or resume else direct_members(target, members, prompt)
        if resume and resume.get("direct"):
            direct = [s["botId"] for s in resume["steps"]]
        if direct or message:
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
            memory = (
                "" if review or message else memory_for(self.data, bot, target if "members" in target else None, text)
            )
            assigned = {} if message else dict.fromkeys(bot.get("capabilities") or [])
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
        job: dict = {}
        if submitted:
            job, user = submitted
        else:
            user = line(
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
        if message:
            context = []
        elif submitted:
            context = conversation.history(target, job, self.data["jobs"], user, self.data["questions"])
        elif aside and target is self.primary:
            context = activity.aside_history(target, self.data["jobs"], text, activity_id, self.materials)
        elif aside and activity_id:
            if not any(j.get("activityId") == activity_id and j.get("targetId") == key for j in self.data["jobs"]):
                raise ValueError("活动已不存在")
            context = [r for r in context if r.get("activityId") == activity_id]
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
                activityId=activity_id,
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
        if submitted:
            job.update(status="running", startedAt=now())
        else:
            log.append(user)
            job = dict(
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
            source = recovery["job"] if recovery else {}
            topic = source.get("activityId")
            if task and target is self.primary:
                topic = task.get("activityId") or task["id"]
                source = task
            if topic:
                job.update(
                    activityId=topic,
                    activityTitle=source.get("activityTitle") or source.get("title") or activity.title(text, files),
                )
                user.update(runId=job["id"], activityId=job["activityId"])
                if task:
                    history = [*activity.history(target, job, self.data["jobs"]), user]
        # 没有预先建好的团队时，允许主助手临时并行查证。不会向团队列表写入占位成员。
        if (
            (submitted or (recovery and recovery["job"].get("autoTeam")))
            and not direct
            and (not no_tools or activity.WANTS_TEAM.search(text) or restore_helpers)
            and (len(participants) == 1 and (target.get("agentMode", "planner") == "planner" or restore_helpers))
        ):
            job["autoTeam"] = True
            for helper in activity.helpers(participants[0]):
                participants.append(helper)
                configs[helper["id"]] = configs[key]
        if review:
            job["materialReview"] = True
        if message:
            job.update(messageBody=message, noTools=True)
        elif review or no_tools or (recovery and recovery["job"].get("noTools")):
            job["noTools"] = user["noTools"] = True
        if direct:
            job["directIds"] = direct
            job["directResults"] = {key: row["id"] for key, row in resume["outputs"].items()} if resume else {}
            job["directMode"] = target.get("executionMode", "parallel")
        if recovery:
            if original := recovery.get("original"):
                for field in ("replyTo", "replyRootMessageId"):
                    if field in original:
                        user[field] = original[field]
            user["recoveryRootId"] = recovery["root"]
            job.update(recoveryOf=recovery["id"], rootUserId=recovery["root"], task=recovery["task"])
            if scope := recovery["job"].get("dialogueScope"):
                job["dialogueScope"] = scope
            recovery["job"]["dismissed"] = True
        if user.get("replyRootMessageId"):
            job["replyRootMessageId"] = user["replyRootMessageId"]
        if not submitted:
            self.data["jobs"].append(job)
        if task:
            task.update(lastRun=now(), status="running", jobId=job["id"])
        if not self.save():
            if not submitted:
                log.pop()
                self.data["jobs"].pop()
            if recovery:
                recovery["job"].pop("dismissed", None)
            return False
        turn = Turn(self.store.home, deepcopy(snapshot), history, participants, configs, job, aside)
        if recovery:
            turn.resume = deepcopy(recovery.get("plan"))
        if submitted and suggestion(self.data, target, user):
            turn.pending_memory = True
        # 只用于前台新发的对话。定时、恢复、重试均不继承。
        turn.interactive = bool(manual and not task and not recovery and not job.get("noTools"))
        slot = key if key not in self.active else job["id"]
        self.active[slot] = turn
        self.pending[slot] = []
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

    def set_skip_approval(self, enabled):
        if self.closed or self.fault or enabled == self.skip_approval:
            return
        self.store.set_skip_approval(enabled)
        self.skip_approval = enabled
        if enabled:
            for pending in self.pending.values():
                pending[:] = [req for req in pending if not self._skip_request(req)]
        self.changed.emit()

    def _skip_request(self, request):
        if not self.skip_approval or not request.get("optional") or "card" in request:
            return False
        request["answer"] = "auto"
        request["done"].set()
        return True

    def add_request(self, key, request):
        job = self.active[key].job
        name = request["name"]
        if job.get("activityId"):
            request["activityTitle"] = job["activityTitle"]
        if name in ("ask_user", "ask_form"):
            card = dict(
                id=request["id"],
                targetId=job["targetId"],
                activityId=job.get("activityId"),
                runId=job["id"],
                botId=request["botId"],
                roomId=self.active[key].job["roomId"],
                at=now(),
                status="pending",
            )
            if name == "ask_user":
                detail = request["detail"]
                if isinstance(detail, dict):
                    card.update(text=detail["text"], choices=detail["choices"], multiSelect=detail["multiSelect"])
                else:
                    card["text"] = detail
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
        finished = False
        for key, turn in list(self.active.items()):
            if self.active.get(key) is not turn:
                continue
            target = self.store.get(turn.job.get("targetId", key))
            log = lines(target)
            changed_rows = {}
            checkpoint = False
            new_requests = False
            for event, *args in _chat_events(turn.events):
                if event == "finish":
                    self.finish(key, *args)
                    finished = True
                    break
                if event == "begin":
                    if turn.job.get("activityId"):
                        args[0].update(runId=turn.job["id"], activityId=turn.job["activityId"])
                        if root := turn.job.get("replyRootMessageId"):
                            args[0]["replyRootMessageId"] = root
                    log.append(args[0])
                    changed_rows[args[0]["id"]] = None
                elif event == "usage":
                    self.data["completions"].append(args[0])
                elif event == "recipients":
                    turn.job.update(
                        directIds=args[0],
                        messageBody=args[1],
                        directMode=turn.target.get("executionMode", "parallel"),
                        directResults={},
                        noTools=True,
                    )
                    checkpoint = True
                elif event == "modelIssue":
                    turn.job["modelIssue"] = args[0]
                elif event == "material":
                    if len(self.materials) >= 8:
                        self.materials.pop(next(iter(self.materials)))
                    self.materials[turn.job["userId"]] = args[0]
                elif event == "activity":
                    activity.label_work(turn.job, target, self.data, *args)
                    checkpoint = True
                    new_requests = True
                elif event == "ask":
                    if turn.job.get("noTools"):
                        # 切换时可能还有其他成员的请求已入队、尚未显示。
                        args[0]["answer"] = False
                        args[0]["done"].set()
                    elif not self._skip_request(args[0]):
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
                    elif event == "update":
                        row.setdefault("updates", []).append(dict(text=value, at=now()))
                        row["text"] = ""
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
                    if new_requests:
                        self.save()
                    else:
                        self.checkpoint()
                if new_requests:
                    # 同一拍到达的审批共用一次快照和一次界面刷新，避免逐个重建审批栏。
                    self.changed.emit()
                elif changed_rows:
                    self.progress.emit(key, changed_rows)
        if self.queue and finished:
            self.launch_ready()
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
        for row in reversed(lines(self.store.get(turn.job["targetId"]))):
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
        target = self.store.get(turn.job["targetId"])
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
            if not turn.job.get("activityId") or msg.get("runId") == turn.job["id"]:
                close_pending(msg, status)
        if status == "completed" and turn.job.get("activityId"):
            replies = [r for r in lines(target) if r.get("runId") == turn.job["id"] and r.get("botId")]
            activity.note_outcome(turn.job, replies)
            activity.label_reanswered(turn.job, target, self.data)
        if status != "completed" and turn.job.get("activityId"):
            turn.job.pop("needsInput", None)
            for queued, user in list(self.queue):
                if queued["activityId"] == turn.job["activityId"]:
                    self.queue.remove((queued, user))
                    message = "前一条任务未完成，这条补充暂未执行。"
                    queued.update(status="interrupted", endedAt=now(), unstarted=True, error=message)
                    lines(target).append(
                        line(
                            "System",
                            message,
                            runId=queued["id"],
                            recoveryId=queued["id"],
                            activityId=queued["activityId"],
                        )
                    )
        log = lines(target)
        log[:] = [
            m
            for m in log
            if m["text"]
            or m.get("attachments")
            or m.get("tools")
            or m.get("updates")
            or (turn.job.get("activityId") and m.get("runId") != turn.job["id"])
        ]
        if detail:
            note = line("System", detail, recoveryId=turn.job["id"])
            if status == "error" and turn.job.get("modelIssue") and not turn.job.get("toolCalls"):
                note["modelIssue"] = turn.job["modelIssue"]
            if turn.job.get("activityId"):
                note.update(runId=turn.job["id"], activityId=turn.job["activityId"])
            log.append(note)
        if self.current != target or not self.reading:
            target["unread"] = True
        for task in self.data["schedules"]:
            if task["id"] == turn.job.get("scheduleId"):
                task.update(status=status, error=detail)
                task.setdefault("runs", []).append(dict(at=now(), status=status, error=detail))
        self.refresh()

    def stop(self, key):
        turn = self.active.get(key)
        if turn:
            turn.token.stop()
            self.drain()
            if self.active.get(key) is turn:
                self.finish(key, "stopped", "已停止生成")
                self.launch_ready()

    def shutdown(self):
        if self.closed:
            return
        self.closing = True
        self.shutting_down.emit()
        for job, _ in self.queue:
            job.update(status="interrupted", unstarted=True, endedAt=now(), error="已退出，未自动重发")
        if self.queue:
            self.queue.clear()
            self.save()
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
        if self._checkpoint_pending or self._checkpoint_inflight:
            self.save()  # 退出/卸载是持久化屏障，不能丢掉未运行的最后一份快照。
        self._checkpoint_pending = False
        if self._checkpoint_tasks is not None:
            self._checkpoint_tasks.close()
            self._checkpoint_tasks = None
        self.closed = True
        if hasattr(self, "api"):
            self.api.close_uploads()
            self.api.close_restore()

    def due(self):
        if self.fault or self.closed:
            return
        for task in self.data["schedules"]:
            key = task.get("targetId")
            if not task.get("enabled") or self.running(key):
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
