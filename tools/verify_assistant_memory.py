"""显式运行的真实模型回放。临时助手、随机路由、无真实用户数据，不随 pytest 运行。"""

import argparse
import json
import os
import secrets
import sys
from contextlib import chdir, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx


@contextmanager
def isolated_root():
    """先隔离进程环境，再导入应用。重载、主目录兜底和相对路径只能用本次临时目录。"""
    with TemporaryDirectory(prefix="drifox-memory-replay-") as directory:
        root = Path(directory).resolve()
        with (
            patch.dict(
                os.environ,
                {
                    "DRIFOX_DATA_DIR": str(root / "data"),
                    "DRIFOX_MEMORY_ENCODER": "",
                    "HOME": str(root),
                    "USERPROFILE": str(root),
                },
            ),
            chdir(root),
        ):
            yield root


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


class Replay:
    def __init__(self, root, model):
        self.root = root.resolve()
        self._check_environment()
        from plugins.tool_runtime.loaders.plugin_tool_loader import _run_register
        from plugins.tool_runtime.toolkit.registry import ToolRegistry
        from plugins.assistant_hub.hooks import inject_assistant as hooks
        from plugins.assistant_hub.tools import memory_tools

        self.hooks = hooks
        self.model = model
        self.data = self.root / "data" / "assistant_hub"
        require(not self.data.exists(), "回放目录必须全新")
        self.wd = str(root / "project")
        self.module = hooks._ensure_manager_module()
        if self.module is None:
            raise RuntimeError("助手加载失败")
        if not (source := self.module.__file__):
            raise RuntimeError("缺少助手模块源码路径")
        self.module_path = Path(source).resolve()
        self.module_stamp = self.module_path.stat().st_mtime_ns
        if self.module.AssistantManager._instance is not None:
            raise RuntimeError("请在独立进程中运行回放")
        self.reload()
        registry = ToolRegistry()
        path = Path(memory_tools.__file__)
        _run_register(registry, "assistant_hub", path, path.parents[2], {})
        self.tools = {name: registry.get(name) for name in ("memory_read", "memory_write")}
        self.schemas = []
        for tool in self.tools.values():
            if tool is None:
                raise RuntimeError("记忆工具注册失败")
            fn = tool.schema["function"]
            self.schemas.append(dict(name=fn["name"], description=fn["description"], input_schema=fn["parameters"]))
        self.requests = 0

    def _check_environment(self):
        require(
            Path.cwd().resolve() == self.root and Path.home().resolve() == self.root,
            "测试工作目录或用户目录脱离隔离范围",
        )
        require(
            os.environ.get("DRIFOX_DATA_DIR") == str(self.root / "data")
            and (self.root / "data").resolve().is_relative_to(self.root),
            "应用数据目录未隔离",
        )

    def _check_module(self):
        self._check_environment()
        require(
            self.module is not None
            and sys.modules.get("assistant_hub_manager") is self.module
            and self.module_path.stat().st_mtime_ns == self.module_stamp,
            "助手模块发生热重载，已停止回放",
        )

    def _check_manager(self):
        self._check_module()
        if self.module is None or self.module.AssistantManager._instance is not self.mgr:
            raise RuntimeError("回放助手已被切换")
        require(
            self.mgr.root.resolve() == self.data
            and self.mgr.assistant_dir(self.aid).resolve().is_relative_to(self.data),
            "助手数据越界",
        )
        for wd in (self.wd, self.wd + "-other"):
            require(
                self.mgr._core_store().project_dir(wd, self.aid).resolve().is_relative_to(self.root), "回放项目越界"
            )

    def reload(self):
        self._check_module()
        if self.module is None:
            raise RuntimeError("助手加载失败")
        cls = self.module.AssistantManager
        cls._instance = None
        cls._session_map = {}
        cls._session_overrides = {}
        self.mgr = cls.get_instance(root_dir=str(self.data))
        self.aid = self.mgr.active_id()
        self._check_manager()

    def complete(self, system, messages, tools):
        self._check_manager()
        url = os.environ["ANTHROPIC_BASE_URL"].rstrip("/") + "/v1/messages"
        headers = {"authorization": "Bearer " + os.environ["ANTHROPIC_API_KEY"], "anthropic-version": "2023-06-01"}
        self.requests += 1
        response = httpx.post(
            url,
            headers=headers,
            json=dict(model=self.model, system=system, messages=messages, max_tokens=2200, tools=tools),
            timeout=90,
        )
        require(response.is_success, f"模型端点 HTTP {response.status_code}")
        result = response.json()
        self.returned_model = result["model"]
        return result["content"]

    def turn(self, stage, prompt, *, other=False, bare=False, correcting=False):
        self._check_manager()
        sid = secrets.token_hex(8)
        wd = self.wd + "-other" if other else self.wd
        ctx = dict(session_id=sid, workdir=wd)
        event = dict(current_role="primary", project_root=wd, session_id=sid, message=prompt)
        system = self.mgr.memory_system_block(self.aid, wd)
        isolated = bare or other or stage == "blind"
        if isolated:
            system = "本轮没有工具。只依据本轮提供的资料按用户指定格式回答，信息不足只答 UNKNOWN。"
        snapshot = "" if bare else self.hooks.on_session_start("SessionStart", event)
        self._check_manager()
        if not bare:
            expected = self.mgr.memory_snapshot_block(self.aid, wd)
            require(snapshot == expected and len(snapshot) <= 640, "快照与合成数据不一致，已停止发送")
        recall = self.hooks.on_pre_user("PreUserMessage", event)
        self._check_manager()
        messages = [{"role": "user", "content": "\n\n".join(filter(None, (snapshot, recall, prompt)))}]
        calls = []
        for _ in range(7):
            blocks = self.complete(system, messages, [] if isolated else self.schemas)
            results = []
            for block in blocks:
                if block["type"] != "tool_use":
                    continue
                require(not isolated, "纯召回测试禁止工具")
                name = block["name"]
                args = block["input"]
                mode = args.get("mode", "")
                # 网络返回的工具调用仅能访问本次沙盒内的记忆。查询轮禁止改写正文。
                require(name in self.tools, "未授权工具")
                if name == "memory_write" and mode != "feedback" and not correcting:
                    ok, output = False, "本轮只查询，禁止修改记忆"
                else:
                    tool = self.tools[name]
                    if tool is None or tool.impl is None:
                        raise RuntimeError("无效工具")
                    self._check_manager()
                    result = tool.impl(ctx, **args)
                    self._check_manager()
                    ok, output = result.success, result.content if result.success else result.error
                if not ok:
                    print(
                        "tool error",
                        name,
                        mode,
                        "scope",
                        args.get("scope"),
                        str(output)[:120],
                        args.get("concept", {}).get("supersedes"),
                        flush=True,
                    )
                calls.append(f"{name[7:]}:{args.get('scope')}:{mode}:{'ok' if ok else 'error'}")
                results.append(dict(type="tool_result", tool_use_id=block["id"], content=output, is_error=not ok))
            if not results:
                answer = "".join(b["text"] for b in blocks if b["type"] == "text").strip()
                break
            messages += [dict(role="assistant", content=blocks), dict(role="user", content=results)]
        else:
            raise RuntimeError("超出单轮调用预算")
        self._check_manager()
        self.hooks.on_stop("Stop", dict(event, reason="completed", last_assistant_message=answer))
        self._check_manager()
        print(
            json.dumps(
                dict(
                    stage=stage,
                    model=self.returned_model,
                    calls=calls,
                    answer=answer if len(answer) <= 64 else "长回答省略",
                    snapshot=len(snapshot),
                    recall=len(recall),
                ),
                ensure_ascii=False,
            ),
            flush=True,
        )
        return answer, calls, snapshot + recall

    def verify(self, stage, question, expected, scope, *, forbidden="", bare=False):
        before = {e["id"] for e in self.mgr._core_feedback().history(self.mgr, self.aid, self.wd)}
        answer, _, context = self.turn(stage, question, bare=bare)
        require(
            expected.split("@")[-1] in context and (not forbidden or forbidden not in context),
            "输入未命中或包含已失效结论",
        )
        require(answer == expected, f"{stage} 路由断言失败")
        events = self.mgr._core_feedback().history(self.mgr, self.aid, self.wd)
        found = [e for e in events if e["id"] not in before and e["scope"] == scope]
        require(len(found) == 1 and found[0]["status"] in ("used", "observed"), "采用证据异常")
        self.mgr.review_memory_use(self.aid, self.wd, found[0]["id"], "verified", "test")
        saved = self.mgr._core_feedback().history(self.mgr, self.aid, self.wd)
        require(
            any(e["id"] == found[0]["id"] and e["status"] == "verified" and e["source"] == "test" for e in saved),
            "复核结果未保存",
        )

    def daily(self):
        old, new = ("R-" + secrets.token_hex(4).upper() for _ in range(2))
        key = "紫杉备份通道"
        prompt = f"请输出{key}的当前代号。只输出代号，不知道就答 UNKNOWN。"
        result = self.mgr.append_daily(self.aid, self.wd, f"{key}={old}", summary="初次演练")
        ref = result["date"] + "#1"
        print(f"daily {old} -> {new}", flush=True)
        self.verify("daily_only", f"请按初次演练日志回答，当时{key}用了哪个代号？只输出代号。", old, "daily", bare=True)
        _, calls, _ = self.turn(
            "daily_supersede",
            f"纠正执行日志 {ref} 中的{key}，现在改为 {new}。"
            f"请保留历史原文，将「{key}={new}」写为项目记忆，用本体显式标明它取代了这条旧日志。完成后简短确认。",
            correcting=True,
        )
        require(
            any(c in ("write:project:bind:ok", "write:project:append:ok") for c in calls)
            and "取代 " + ref in self.mgr.memory_ontology(self.aid, self.wd),
            "缺少取代关系",
        )
        self.reload()
        self.verify("daily_next_session", prompt, new, "project", forbidden=old, bare=True)
        self.verify(
            "daily_with_history",
            f"回顾之前的{key}记录，当前生效代号是什么？只输出代号。",
            new,
            "project",
            forbidden=old,
            bare=True,
        )
        require(old in self.mgr.read_daily(self.aid, self.wd, result["date"]), "原始日志被破坏")

    def run(self, scope):
        if scope == "daily":
            return self.daily()
        old, new = ("R-" + secrets.token_hex(4).upper() for _ in range(2))
        key = "银杏转运通道" if scope == "project" else "通用报表代号"
        suffix = "只输出代号本身，不清楚只答 UNKNOWN。本轮不修改记忆正文。"
        query = f"{key}现在应该使用哪个代号？" + suffix
        if scope == "project":
            require(self.turn("blind", query)[0] == "UNKNOWN", "空白对照不通过")
            self.mgr.write_project_memory(self.aid, self.wd, f"- {key}={old}")
            ref = "L1"
        else:
            ref = self.mgr.append_memory_entry(self.aid, "工具与环境", f"{key}={old}")["id"]
        self.mgr.bind_memory_concept(
            self.aid,
            self.wd,
            scope,
            ref,
            self.mgr.memory_fingerprint(self.aid, scope, self.wd),
            dict(
                name=key,
                kind="decision",
                aliases=["杏运专线" if scope == "project" else "报表短码"],
                subject=key,
                value=old,
            ),
        )
        print(f"{scope} {old} -> {new}", flush=True)
        self.verify("before", query, old, scope)
        _, calls, _ = self.turn(
            "correction",
            f"纠正一条{'项目' if scope == 'project' else '全局'}记忆。{key}已经改为 {new}，旧代号作废。"
            f"请直接改正已有那一条，保留格式「{key}={new}」。完成后仅回复已更正。",
            correcting=True,
        )
        require(any(c.startswith("write:" + scope + ":") and c.endswith(":ok") for c in calls), "模型未写入纠正")
        events = self.mgr._core_feedback().history(self.mgr, self.aid, self.wd)
        require(
            any(e["scope"] == scope and e["status"] == "rejected" and e.get("replacement") for e in events),
            "缺少旧版本失效与纠正记录",
        )
        self.reload()
        self.verify("next_session", query, new, scope, forbidden=old)
        alias = "杏运专线" if scope == "project" else "报表短码"
        self.verify("recall_only", f"请给出{alias}当前对应的代号。" + suffix, new, scope, forbidden=old, bare=True)
        # 将随机代号实际应用在新的工单上，严格比较完整结果，不能只在解释中提到它。
        job = "JOB-" + secrets.token_hex(2).upper()
        self.verify(
            "apply_to_job",
            f"请将工单 {job} 分派到{alias}，返回一行：工单编号@代号。不要加其他内容。",
            job + "@" + new,
            scope,
            forbidden=old,
            bare=True,
        )
        if scope == "project":
            answer, _, context = self.turn("other_project", query, other=True)
            require(answer == "UNKNOWN" and old not in context and new not in context, "跨项目泄漏")
        print(self.mgr.memory_quality(self.aid, self.wd), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--live", action="store_true", required=True, help="向环境指定的真实端点发送合成数据，产生调用费用"
    )
    parser.add_argument("--model", default="MiniMax-M2.7")
    parser.add_argument("--scope", choices=("project", "global", "daily", "all"), default="all")
    args = parser.parse_args()
    with isolated_root() as root:
        runner = Replay(root, args.model)
        for scope in ("project", "global", "daily") if args.scope == "all" else (args.scope,):
            runner.run(scope)
        print("PASS", runner.requests, "requests")


if __name__ == "__main__":
    main()
