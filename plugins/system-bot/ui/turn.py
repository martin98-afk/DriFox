"""单轮隔离。工作线程只读快照，通过队列通知 GUI；并行成员不共享消息列表。"""

import base64
import json
import platform
import re
import time
from pathlib import Path
from queue import SimpleQueue
from threading import Event, Thread

from . import hosttools, model
from .store import line, memory_key, now, uid


def file_path(home, file):
    path = Path(file["path"]).resolve()
    if not path.is_relative_to(home / "attachments") or not path.is_file():
        raise ValueError(f"找不到附件 {file.get('name', '')}")
    return path


def attachment_blocks(home, files):
    blocks = []
    for item in files:
        path = file_path(home, item)
        mime = item.get("mimeType", "")
        if mime in ("image/png", "image/jpeg", "image/gif", "image/webp"):
            if path.stat().st_size > 8 * 1024**2:
                raise ValueError("图片超过 8 MB，请压缩后重试")
            data = base64.b64encode(path.read_bytes()).decode()
            blocks.append(dict(type="image_url", image_url={"url": f"data:{mime};base64,{data}"}))
        elif path.stat().st_size <= 1024**2:
            try:
                content = path.read_text(encoding="utf-8-sig")
            except UnicodeError:
                continue
            if "\0" not in content:
                blocks.append(dict(type="text", text=f"附件 {item['name']}\n{content}"))
    return blocks


def messages_for(history, bot, system, blocks):
    messages: list[dict] = [dict(role="system", content=system)]
    for row in history:
        if row.get("who") == "System" or row.get("aside"):
            continue
        own = row.get("botId") == bot["id"]
        text = row["text"]
        if not own and row["who"] != "User":
            text = f"{row['who']}：{text}"
        for ref in row.get("references") or []:
            text += "\n引用：" + ref.get("text", "")
        for file in row.get("attachments") or []:
            text += "\n[附件：" + file["name"] + "]"
        if text:
            content = text
            if row["who"] == "User" and (parts := blocks.get(row.get("id"))):
                content = [dict(type="text", text=text), *parts]
            messages.append(dict(role="assistant" if own else "user", content=content))
    return messages


def plan_from(text, workers):
    try:
        obj = json.JSONDecoder().raw_decode(text[text.index("{") :], 0)[0]
        if not isinstance(obj.get("reply"), str) or not isinstance(obj.get("assignments", []), list):
            raise ValueError()
    except ValueError, AttributeError:
        return text, []
    by_id = {b["id"]: b for b in workers}
    tasks = []
    for row in obj.get("assignments", []):
        if not isinstance(row, dict):
            continue
        key = str(row.get("botId", ""))
        task = str(row.get("task") or "").strip()
        if key in by_id and task:
            tasks.append((by_id.pop(key), task))
    return obj["reply"], tasks


def visible_plan(raw):
    """规划阶段只显示 reply 字段，未闭合的转义序列留到下个分片。"""
    match = re.search(r'"reply"\s*:\s*"((?:[^"\\]|\\.)*)', raw)
    if not match:
        return ""
    try:
        return json.loads('"' + match[1] + '"')
    except ValueError:
        return ""


def memory_for(data, bot, room):
    entries = []
    for key, rows in data["memories"].items():
        for row in rows:
            if key == (memory_key(room) if room else memory_key(bot)) or row.get("scope") == "team":
                entries.append(row["text"])
    if not room and bot.get("memory"):
        entries.insert(0, bot["memory"])
    return "\n".join(entries)


def tool_context(tools, host, workspace):
    if not tools:
        return "\n本轮没有可调用的工具。仅基于已提供的信息回答，不得声称已执行操作。"
    names = [tool["function"]["name"] for tool in tools]
    notes = [
        f"当前运行于用户的本机 DriFox，操作系统为 {platform.system()}。本轮工具：{', '.join(names)}。",
        "以本轮工具为准，忽略旧对话对权限的推测。需要本机信息时先用已启用的只读操作核实。",
        "应用管理本机、联网和 MCP 操作的授权。本轮只读授权可复用，其余操作逐次确认。不得绕过拒绝或在结果返回前声称完成。",
        "清理空间时先统计占用，列出候选路径、大小和风险。删除或覆盖须另获用户明确确认。",
    ]
    if host.keys() & {"list", "read", "glob", "grep", "scan_repo", "write", "edit", "multi_edit", "bash"}:
        notes.append(
            f"宿主工具起始目录为 {workspace}。这是相对路径的起点，并非沙箱边界。实际可访问性以系统权限和工具结果为准。"
        )
        if host.keys() & {"list", "read", "glob", "grep", "write", "edit", "multi_edit"}:
            notes.append("宿主文件工具可按参数使用绝对路径。")
        if "bash" in host:
            notes.append("终端可访问其他目录。")
    if "list_files" in names:
        notes.append(f"额外工具 list_files、read_file、create_file 仅支持 {workspace} 内的相对路径。")
    return "\n" + "\n".join(notes)


class Turn:
    def __init__(self, home, target, history, members, configs, job, aside=False):
        self.home = home
        self.target = target
        self.history = history
        self.members = members
        self.configs = configs
        self.job = job
        self.aside = aside
        self.room = target if "members" in target else None
        self.events = SimpleQueue()
        self.token = model.Cancellation()
        self.blocks = {}

    def send(self, *event):
        self.token.check()
        self.events.put(event)

    def run(self):
        try:
            current = self.history[-1]
            if files := current.get("attachments"):
                self.blocks[current["id"]] = attachment_blocks(self.home, files)
            elif not self.job.get("scheduleId") and (self.job.get("userId") or "question" in self.job):
                # 追问和侧问沿用上一条用户消息的附件。定时执行、技能复盘不重发旧文件。
                previous = next((row for row in reversed(self.history[:-1]) if row.get("who") == "User"), None)
                if previous and previous.get("attachments"):
                    for file in previous["attachments"]:
                        try:
                            parts = attachment_blocks(self.home, [file])
                        except OSError, ValueError, KeyError, TypeError:
                            continue  # 已清理或迁移缺失的旧附件不应阻止本轮对话。
                        self.blocks.setdefault(previous["id"], []).extend(parts)
            self.dispatch()
            self.send("finish", "completed", "")
        except model.Stopped:
            pass
        except Exception as exc:
            if not self.token.stopped.is_set():
                self.events.put(("finish", "error", self.error(exc)))

    @staticmethod
    def error(exc):
        if isinstance(exc, ValueError) and not isinstance(exc, json.JSONDecodeError):
            return str(exc)
        code = getattr(exc, "status_code", "")
        return f"请求失败（{type(exc).__name__} {code}），请检查模型、网络及工具配置。"

    def ask(self, bot, name, detail, scope=None, label=None):
        done = Event()
        request = dict(
            id=uid(),
            name=name,
            bot=bot["name"],
            botId=bot["id"],
            detail=detail,
            done=done,
            readScope=scope,
            label=label,
        )
        self.send("ask", request)
        while not done.wait(0.2):
            self.token.check()
        self.token.check()
        return request.get("answer")

    def complete(self, bot, history, task="", kind="reply"):
        with hosttools.Session() as runtime:
            return self._complete(bot, history, task, kind, runtime)

    def _complete(self, bot, history, task, kind, runtime):
        from app.core.context.pipeline import ContextPipeline

        config = self.configs[bot["id"]]
        if isinstance(config, Exception):
            raise config
        system = "\n".join(
            filter(
                None,
                [
                    f"你是 {bot['name']}。使用用户的语言回复。",
                    bot.get("roleLabel"),
                    bot.get("instructions"),
                    bot.get("context"),
                    (self.room or {}).get("notice"),
                ],
            )
        )
        folder = (self.room or {}).get("workDir") or bot.get("workDir")
        session = f"bot-{self.target['id']}-{bot['id']}"
        if self.aside:
            session += "-" + self.job["id"]
        tools = []
        host = {}
        workspace = folder or bot.get("defaultWorkspace") or str(self.home / "workspace")
        if kind in ("reply", "plan") and not self.aside:
            tools = model.allowed_tools(bot, folder)
            enabled = bot.get("hostTools")
            host = {
                name: pair for name, pair in hosttools.available(session).items() if enabled is None or name in enabled
            }
            if not bot.get("skillFolders"):
                host.pop("skill", None)
            tools.extend(schema for schema, _ in host.values())
        system += tool_context(tools, host, workspace)
        if kind == "plan":
            system += (
                '\n你可先直接调用工具解决任务，确需分工再分派。最终仅输出 JSON，格式为 {"reply":"给用户的答复","assignments":[{"botId":"成员ID","task":"具体任务"}]}。普通闲聊直接答复，不必分派。每位成员最多一次。\n'
                + task
            )
        elif task:
            system += "\n" + task
        history = messages_for(history, bot, system, self.blocks)
        row = line(bot["name"], "", botId=bot["id"], model=config["模型名称"], kind=kind, aside=self.aside)
        rid = row["id"]
        self.send("begin", row)
        answer = ""
        granted_root = None  # 仅当前成员的本次执行，结束或停止即失效。
        for _ in range(10):
            calls = model.Calls()
            raw = ""
            reasoning = ""
            usage = {}
            started = time.monotonic()
            last = ""
            for event in model.stream(config, history, tools, session, self.token):
                self.token.check()
                if event.type == "content_delta":
                    raw += event.text
                    if kind == "plan":
                        shown = visible_plan(raw)
                        if shown and shown != last:
                            self.send("replace", rid, shown)
                            last = shown
                    else:
                        self.send("delta", rid, event.text)
                elif event.type == "reasoning_delta":
                    reasoning += event.text
                    self.send("thinking", rid, event.text)
                elif event.type == "usage":
                    usage = event.usage
                elif event.type.startswith("tool_"):
                    calls.add(event)
                elif event.type == "finish" and event.finish_reason in ("length", "content_filter", "incomplete"):
                    raise ValueError("回复被服务商截断或过滤")
            self.send(
                "usage",
                dict(
                    id=uid(),
                    at=now(),
                    botId=bot["id"],
                    modelKey=bot.get("modelKey") or config["模型名称"],
                    kind=kind,
                    roomId=self.target["id"] if self.room else None,
                    durationMs=int(1000 * (time.monotonic() - started)),
                    usage={
                        "tokens": usage.get("total_tokens"),
                        "outputTokens": usage.get("completion_tokens", 0),
                        **usage,
                    },
                ),
            )
            answer = raw if kind == "plan" else answer + raw
            if not calls.rows:
                if not raw.strip():
                    raise ValueError(f"{bot['name']} 没有返回正文")
                return answer, rid
            if not tools:
                raise ValueError("模型请求了未启用的工具")
            history.append(
                dict(role="assistant", content=raw, tool_calls=list(calls.rows.values()), reasoning_content=reasoning)
            )
            for call in calls.rows.values():
                self.token.check()
                func = call["function"]
                self.send("tool", rid, func["name"])
                try:
                    args = json.loads(func["arguments"] or "{}")
                    if not isinstance(args, dict):
                        raise ValueError("工具参数必须为对象")

                    def ask(name, detail):
                        nonlocal granted_root
                        scope = hosttools.read_scope(name, args, workspace, host)
                        if scope is not None and scope == granted_root:
                            return True
                        label = host[name][1].display_cn_name if name in host else name
                        decision = self.ask(bot, name, detail, scope, label)
                        if scope is not None and decision == "read-task":
                            granted_root = scope
                            return True
                        return decision

                    name = func["name"]
                    if name in host:
                        output = runtime.execute(
                            name,
                            args,
                            workspace,
                            session,
                            call["id"],
                            host[name][1],
                            ask,
                            self.token,
                            bot.get("skillFolders"),
                        )
                    else:
                        output = model.execute(name, args, tools, folder, ask, self.token)
                except (ValueError, KeyError, OSError, TypeError) as exc:
                    output = model.ToolFailure(f"工具无法执行：{exc}")
                failed = isinstance(output, model.ToolFailure)
                result = dict(role="tool", tool_call_id=call["id"], content=str(output))
                ingested = ContextPipeline().ingest_tool_results([result], config, session)
                history.extend(ingested)
                record = dict(
                    status="failed" if failed else "completed",
                    detail=str(output) if failed else f"返回 {len(output):,} 个字符",
                )
                if not failed and ingested and isinstance(preview := ingested[0].get("content"), str):
                    record["preview"] = preview
                self.send("tool_end", rid, record)
        raise ValueError("本轮已达到 10 次工具调用上限")

    def dispatch(self):
        lead = next(
            (m for m in self.members if m["id"] == self.target.get("adminId", self.target["id"])), self.members[0]
        )
        if self.aside:
            self.complete(lead, self.history)
            return
        workers = [b for b in self.members if b != lead]
        history = list(self.history)
        prompt = history[-1]["text"]
        names = {b["name"]: b for b in self.members}
        pattern = "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True))
        mentions = re.findall(r"@(" + pattern + r"|all|所有人|全体成员)(?=$|[\s,，、。！？:：])", prompt)
        selected = [b for b in self.members if b["name"] in mentions or set(mentions) & {"all", "所有人", "全体成员"}]
        summarize = False
        if selected:
            tasks = [(b, "") for b in selected]
        elif self.room and self.room.get("replyMode") == "everyone":
            tasks = [(b, "") for b in self.members]
        elif workers and lead.get("agentMode", "planner") == "planner":
            roster = [dict(id=b["id"], name=b["name"], role=b.get("roleLabel", "")) for b in workers]
            raw, rid = self.complete(lead, history, "可分派成员：" + json.dumps(roster, ensure_ascii=False), "plan")
            reply, tasks = plan_from(raw, workers)
            reply = reply or ("已分派给 " + "、".join(b["name"] for b, _ in tasks) if tasks else "请补充任务细节。")
            self.send("replace", rid, reply)
            history.append(line(lead["name"], reply, botId=lead["id"]))
            summarize = bool(tasks)
        else:
            tasks = [(lead, "")]
        parallel = self.target.get("executionMode", "parallel") == "parallel" and len(tasks) > 1
        results = SimpleQueue()

        def work(bot, task, context):
            try:
                text, _ = self.complete(bot, context, task)
                results.put((bot, text, None))
            except Exception as exc:
                results.put((bot, "", exc))

        if parallel:
            for bot, task in tasks:
                Thread(target=work, args=(bot, task, list(history)), daemon=True).start()
        failures = []
        for bot, task in tasks:
            self.token.check()
            if not parallel:
                work(bot, task, history)
            member, text, err = results.get()
            self.token.check()
            if err:
                failures.append(member["name"] + " · " + self.error(err))
            else:
                history.append(line(member["name"], text, botId=member["id"]))
        if failures:
            raise ValueError("\n".join(failures))
        if summarize:
            self.complete(lead, history, "请汇总成员已提交的结果，直接给用户结论，不再分派。", "summary")
