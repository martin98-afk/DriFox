"""内置工作组。预览和执行共用同一份分工，创建本身不发送消息或授权。"""

from typing import TypedDict

from .store import new_bot, now, uid

READ = ["list", "read", "glob", "grep", "scan_repo"]
WEB = ["websearch", "webfetch"]


class Role(TypedDict):
    name: str
    task: str
    tools: list[str]


class Preset(TypedDict):
    name: str
    flow: str
    example: str
    roles: list[Role]


def role(name, task, tools=()) -> Role:
    return Role(name=name, task=task, tools=list(tools))


PRESETS: dict[str, Preset] = {
    "review": Preset(
        name="方案评审",
        flow="两人独立评审，主持人汇总分歧与决策条件。",
        example="请评估下面的方案，给出优先级和验收标准。\n",
        roles=[
            role("评审主持", "比较收益与风险，给出建议、成立条件和最低成本的验证步骤。"),
            role("可行性分析", "从用户目标出发，列出收益、资源需求、关键假设和可衡量的验收标准。"),
            role("风险审查", "独立寻找反例、边界条件和隐性成本，按影响排序并给出缓解办法。"),
        ],
    ),
    "research": Preset(
        name="资料调研",
        flow="先查一手资料，再交叉核对，最后整理带出处的结论。",
        example="请调研以下问题，核对时效性并附上可查来源。\n",
        roles=[
            role("调研主编", "只采纳有出处的结论。给出可打开的原始链接、日期、相互矛盾的说法和证据缺口。"),
            role(
                "资料检索", "查找与问题直接相关的原始资料，给出标题、日期、链接和支持的具体说法。无法联网须说明。", WEB
            ),
            role("来源核查", "核查前一步的来源是否直接支持结论，检查日期、样本和适用范围。标明哪些资料未能核实。", WEB),
        ],
    ),
    "project": Preset(
        name="项目巡检",
        flow="先定位代码，再复核影响，最后按严重程度给出修复建议。",
        example="请只读检查当前项目，列出关键问题、文件位置与验证办法。\n",
        roles=[
            role("巡检负责人", "只汇总有证据的问题，按影响排序，给出代码位置、修改建议和回归验证方法。"),
            role("代码走查", "用只读工具定位用户关心的入口、调用链和异常分支，保留文件位置与关键证据。", READ),
            role("回归复核", "逐条检查前一步的发现，找反例、已有防护和遗漏的测试路径。区分静态推断和实际运行。", READ),
        ],
    ),
}


REVIEW_PROMPT = "@all 请各自指出一个最重要的风险，并给出改进建议。方案如下"
MATERIAL_PROMPTS = {
    REVIEW_PROMPT: "方案",
    "/team " + PRESETS["review"]["example"].strip(): "方案",
    "/team " + PRESETS["research"]["example"].strip(): "调研问题",
}


def missing_material(text, files, references):
    if files or any(str(ref.get("text") or "").strip() for ref in references or ()):
        return None
    return MATERIAL_PROMPTS.get(text.strip().rstrip("：:").strip())


def create_group(store, key):
    spec = PRESETS[key]
    occupied = {t["name"].casefold() for t in store.targets}

    def unique(name):
        candidate = name
        i = 1
        while candidate.casefold() in occupied:
            i += 1
            candidate = f"{name} {i}"
        occupied.add(candidate.casefold())
        return candidate

    bots = []
    for i, profile in enumerate(spec["roles"]):
        bot = new_bot(unique(profile["name"]))
        bot.update(
            agentMode="planner" if not i else "agent",
            roleLabel=profile["name"],
            instructions=profile["task"],
            color=["#5267d5", "#148475", "#a55837"][i],
            hostTools=list(profile["tools"]),
        )
        bots.append(bot)
    ids = [b["id"] for b in bots]
    room = dict(
        id=uid(),
        kind="room",
        name=unique(spec["name"]),
        createdAt=now(),
        adminId=ids[0],
        members=ids,
        replyMode="admin",
        executionMode="parallel",
        log=[],
        workDir="",
        preset=key,
        presetMembers=ids.copy(),
    )
    store.data["bots"].extend(bots)
    store.data["rooms"].append(room)
    return room


def fixed_steps(room, members):
    spec = PRESETS.get(room.get("preset"))
    ids = room.get("presetMembers")
    if not spec or not ids or len(ids) != 3 or room.get("adminId") != ids[0] or ids != [b["id"] for b in members]:
        raise ValueError("此群没有可用的预设分工或成员已变化，请去掉 /team 后发送。")
    return [
        dict(
            botId=bot["id"],
            name=bot["name"],
            task=spec["roles"][i]["task"],
            status="queued",
            dependsOn=[ids[1]] if i == 2 and room["preset"] != "review" else [],
        )
        for i, bot in enumerate(members)
        if i
    ]
