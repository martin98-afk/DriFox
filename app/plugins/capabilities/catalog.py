# -*- coding: utf-8 -*-
"""能力目录 —— 插件能力池的唯一真相。

新增能力必须在此登记；未登记的能力只能在注册时传 experimental=True
（见 registry.register），并会在每次构建池时记 warning。

约束：
- ID 形如 ``<group>.<name>``，group 必须等于首段
- level 是审核语义，不参与运行时裁剪
- surfaces 声明该能力在哪些上下文可用（ui = 浮动卡/工作台页，tool = 工具插件）
- 新增能力必须显式核对 value_style；value 形态（pool 值即终值）若漏标，调用侧 `x()` 会在运行时炸 'dict' object is not callable（不会静默，tests/plugins/test_capability_value_style_ast.py 兜静态检查）
"""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Dict, FrozenSet, Iterable, List, Optional, Set

from app.plugins.contracts.capabilities import CapabilityLevel, CapabilitySpec

_L, _M, _H, _N = (
    CapabilityLevel.LOW,
    CapabilityLevel.MEDIUM,
    CapabilityLevel.HIGH,
    CapabilityLevel.NONE,
)
_UI: FrozenSet[str] = frozenset({"ui"})
_TOOL: FrozenSet[str] = frozenset({"tool"})
_BOTH: FrozenSet[str] = frozenset({"ui", "tool"})


def _spec(
    cid: str,
    level: CapabilityLevel,
    summary: str,
    surfaces: FrozenSet[str],
    legacy: Iterable[str] = (),
    value_style: str = "factory",
) -> CapabilitySpec:
    return CapabilitySpec(
        id=cid,
        group=cid.split(".")[0],
        level=level,
        summary=summary,
        surfaces=surfaces,
        legacy_keys=tuple(legacy),
        value_style=value_style,
    )


CATALOG: Dict[str, CapabilitySpec] = {
    s.id: s
    for s in (
        # ── 模型 ──
        _spec("model.metadata", _L, "当前模型的 provider/名称/上下文长度/能力元数据", _BOTH),
        _spec("model.schema", _L, "指定 agent 视角的工具 schema", _BOTH),
        _spec(
            "model.config",
            _H,
            "完整模型配置（含已解密明文 API key）",
            _BOTH,
        ),
        _spec(
            "model.config_for",
            _H,
            "按 query（模型名 / 供应商 / 供应商:模型名）解析出可执行的完整模型配置（含明文 key）",
            _BOTH,
        ),
        _spec(
            "model.set",
            _H,
            "设置窗口的供应商与模型（只改窗口实例态，不写全局默认；可按 window_id 定向指定窗口）",
            _UI,
        ),
        _spec(
            "provider.list",
            _L,
            "已配置供应商清单（id/名称/模型数，不含密钥与 URL）",
            _BOTH,
        ),
        _spec(
            "model.enumerate",
            _L,
            "指定供应商的可选模型列表（含视觉/思考能力标记）",
            _BOTH,
        ),
        _spec(
            "model.complete",
            _M,
            "用当前/指定模型做一次性补全（不带工具与历史上下文，消耗 token），返回完整文本",
            _BOTH,
        ),
        # ── 会话 ──
        _spec("session.read", _M, "当前 session_id 与消息列表（可按 window_id 定向到指定窗口）", _BOTH),
        _spec(
            "session.write",
            _M,
            "消息写回当前会话（入库 + 刷 UI + 发事件；可按 window_id 定向）",
            _BOTH,
            ["save_messages_to_session"],
        ),
        _spec("session.list", _M, "历史会话列表与元数据", _UI),
        _spec(
            "session.history",
            _M,
            "持久化历史只读面（会话列表、按 session_id 定位、有限消息窗口与压缩状态；经 HistoryManager）",
            _UI,
        ),
        _spec(
            "session.history.write",
            _H,
            "改写持久化历史（置顶/移动项目/归档/恢复/删除/导入，破坏性）",
            _UI,
        ),
        _spec(
            "session.manage",
            _H,
            "切换/新建当前会话（加载历史会话、清空开新会话；破坏性）",
            _UI,
        ),
        _spec(
            "session.invalidate",
            _M,
            "失效所有窗口的会话 system_prompt 缓存（跨窗口副作用）",
            _UI,
        ),
        _spec("session.interrupt", _M, "停止当前流式输出（入队，本轮结束后执行）", _BOTH),
        _spec("session.background", _H, "创建、恢复与驱动插件所属的后台会话（消耗 token）", _UI),
        _spec("session.lifecycle", _M, "按会话查询所属窗口与忙闲状态，订阅前后台会话事件和移除通知", _UI),
        _spec("session.handoff", _M, "将当前工具会话的文档和继续指令一次性交给新会话", _TOOL),
        _spec("session.new", _M, "新建会话（入队，停流后执行）", _BOTH),
        _spec(
            "session.thread",
            _H,
            "创建后台普通会话，读取本会话派发目标的状态与正文并订阅状态变化",
            _TOOL,
            value_style="value",
        ),
        _spec("session.send", _M, "发消息驱动一轮对话（入队；ephemeral 不写会话不渲染；可按 window_id 定向）", _BOTH),
        _spec("session.focus", _M, "激活指定聊天窗口并切换到指定会话", _UI, value_style="factory"),
        _spec("session.persist", _M, "把会话快照落库（不依赖窗口，headless 会话用）", _UI),
        _spec(
            "session.title.commit",
            _H,
            "带守卫地提交会话标题（落库 + 首存团队元数据 + 跨窗口 UI 刷新）",
            _UI,
        ),
        # ── 输入框 ──
        _spec("input.read", _M, "输入框文本与附件列表", _UI),
        _spec("input.subscribe", _M, "订阅输入框编辑和补全事件", _UI),
        _spec("input.write", _M, "写入输入框文本", _UI),
        # ── 智能体 ──
        _spec("agent.read", _L, "agent 列表/提示词/管理器", _BOTH, ["get_agent_manager", "get_agent_prompt"]),
        _spec("subagent.run", _H, "派生子代理（ui 面返 manager 实例，tool 面返工具侧 manager）", _BOTH, ["subagent"]),
        # ── 工作目录 ──
        _spec("workdir.read", _L, "当前工作目录", _BOTH, ["get_workdir"]),
        _spec(
            "workdir.write",
            _M,
            "切换工作目录（缓存 + executor + 团队广播 + 事件）",
            _UI,
            ["set_workdir", "sync_working_directory"],
        ),
        # ── 本地文件 ──
        # 注册型 + 调用型混合：既能登记接管项（宿主打开本地文件前按 priority
        # 询问），也能让插件把某个路径交给接管链（无人接管再降级系统程序）。
        # 定 medium 的理由：接管项位于宿主的打开路径上，能改变其他插件/用户
        # 点击文件的实际去向（priority 高 + can_open 恒真即可静默全接管），
        # 但不读写数据、不产生外发，够不上 high。
        _spec(
            "file.open",
            _M,
            "打开本地文件：注册接管项（priority 链）或把路径交接管链，无人接管降级系统程序",
            _UI,
            value_style="value",
        ),
        # ── 项目 ──
        _spec(
            "project.read",
            _L,
            "当前项目与项目清单/元数据（会话数、工作目录数、根目录，不含密钥）",
            _UI,
        ),
        _spec(
            "project.write",
            _H,
            "切换/新建/归档/导入导出项目与根目录绑定（破坏性，含团队广播）",
            _UI,
        ),
        _spec(
            "project.workdir",
            _M,
            "写库式持久化项目工作目录（project_workdir 表，与 workdir.write 的会话内切换互补）",
            _UI,
        ),
        _spec(
            "branch.refresh",
            _M,
            "失效分支检测缓存并刷新标题栏分支标签（git 分支名变更后调用）",
            _UI,
        ),
        # ── 外观 ──
        _spec("theme.read", _L, "主题 id/名称/配色/字体/字号", _UI),
        _spec("ui.icons", _L, "主题图标集（AppIcon 接口）", _UI),
        # ── 工具 ──
        _spec("tool.read", _L, "工具注册表元数据查询", _BOTH),
        _spec("capability.manage", _H, "按用户授权管理常用工具、技能和钩子", _TOOL),
        _spec(
            "tool.register",
            _H,
            "运行时注册插件工具（source 强制 plugin:<name>，插件卸载时按来源自动清理）",
            _BOTH,
        ),
        _spec(
            "tool.unregister",
            _M,
            "注销本插件注册的工具（仅限 source 为自己的工具）",
            _BOTH,
        ),
        _spec("tool.inject", _H, "为本插件注册工具 schema 过滤器（改变模型可见行为）", _BOTH),
        _spec("tool.execute", _H, "执行任意工具", _BOTH, ["get_tool_executor"], value_style="value"),
        # ── 对话引擎 ──
        _spec("engine.session", _H, "创建对话引擎会话（消耗 token）", _UI, ["create_engine_session"]),
        _spec(
            "engine.session.resume",
            _H,
            "按 session_id 恢复已有会话的对话引擎（IM 等 headless 会话续用）",
            _UI,
        ),
        _spec("engine.stack", _H, "对话执行栈工厂", _UI, ["conversation_stack"]),
        # ── 通讯平台 ──
        _spec("platform.send", _H, "向通讯平台发送消息（数据外发）", _UI, ["send_to_platform"]),
        _spec("platform.read", _M, "平台与会话列表", _UI, ["list_platform_sessions", "list_platforms"]),
        _spec(
            "platform.control",
            _H,
            "启停 IM 网关服务或单个平台连接（含重连、启用状态切换）",
            _UI,
        ),
        # ── 内部资源 ──
        _spec("mcp.call", _H, "MCP 工具调用", _TOOL, ["mcp"]),
        _spec("mcp.register", _M, "注册进程内 MCP server 工具处理器（工具调用在本机执行）", _UI),
        _spec("lsp.query", _M, "LSP 查询", _TOOL, ["lsp"]),
        _spec(
            "net.http",
            _H,
            "通用 HTTP(S) 请求（数据外发）：宿主统一超时/代理/证书/UA，仅 http(s) 协议，响应体限 10MB",
            _BOTH,
        ),
        # ── 界面 ──
        _spec("ui.notify", _L, "弹 InfoBar 通知（kind=success/warning/error/info，duration 毫秒）", _UI, ["notify"]),
        _spec("ui.clipboard.write", _M, "写入系统剪贴板文本", _UI),
        _spec("ui.url.open", _M, "使用系统浏览器打开 HTTP 或 HTTPS 链接", _UI),
        _spec("ui.settings.open", _L, "打开本插件的独立设置页或插件设置详情页签", _UI),
        _spec("ui.settings.close", _L, "关闭当前显示本插件的设置页", _UI),
        _spec("ui.card.show", _L, "显示浮动卡", _UI),
        _spec("ui.card.hide", _L, "隐藏浮动卡", _UI, ["hide_card"]),
        _spec("ui.exclusive", _M, "独占 UI 模式", _UI, ["enter_exclusive_ui_mode", "exit_exclusive_ui_mode"]),
        _spec("ui.widgets.edge_navigator", _L, "在插件视口创建带预览和书签的刻度导航控件", _UI),
        _spec("ui.diff.review", _M, "在当前会话工作台复用差异审阅页（统一补丁）", _UI, value_style="factory"),
        _spec("ui.dialog", _L, "文件/目录选择、确认框、单行输入（跟随主题）", _UI),
        _spec("ui.events", _L, "订阅/发布 UI 事件总线（主题切换/欢迎页刷新/全局对话报错 conversation_error 等）", _UI),
        _spec(
            "conversation.activity",
            _M,
            "跨窗口对话活动通知栈（流开始/工具/提问/授权/完成/错误与会话切换）",
            _UI,
            value_style="value",
        ),
        _spec(
            "permission.control",
            _H,
            "读取并提交指定窗口当前工具授权决定",
            _UI,
            value_style="value",
        ),
        _spec(
            "question.control",
            _M,
            "提问卡控制：订阅提问生命周期、读取当前题目/已答、驱动倒计时、代用户提交答案",
            _UI,
            value_style="value",
        ),
        _spec(
            "ui.artifacts.show",
            _M,
            "向消息卡片成果栏推送成果条目（图片/视频/HTML/文本/文件，跨窗口副作用）",
            _BOTH,
        ),
        # ── 对话流 ──
        _spec("stream.subscribe", _M, "订阅对话流事件（工具/流/错误/上下文/会话切换）", _UI),
        _spec(
            "stream.errors",
            _M,
            "订阅窗口对话报错事件（结构化：窗口/供应商/模型/错误类型）",
            _UI,
        ),
        # ── 窗口 ──
        _spec("window.focus_main", _L, "恢复主程序窗口并请求前台焦点", _UI),
        _spec("window.active", _L, "当前活跃聊天窗口", _UI),
        _spec("window.current", _L, "当前窗口的语义快照（backend/session/project/workdir）", _UI),
        _spec("window.host", _L, "宿主顶层窗口（弹窗/InfoBar 的合适 parent）", _UI),
        _spec("window.list", _L, "存活窗口 id 集合", _UI),
        _spec("window.events", _M, "订阅 tab 切换等窗口级事件", _UI),
        _spec(
            "window.workbench",
            _M,
            "打开/刷新右侧工作台页、取页实例；open_tab/close_tab/update_tab 管理插件自己的动态工作台页签",
            _UI,
            value_style="value",
        ),
        # ── 插件管理 ──
        _spec("plugin.read", _L, "已安装插件列表/元数据", _UI),
        _spec(
            "plugin.entries",
            _L,
            "侧栏插件条目快照（已分组常驻/插件扩展弹窗）+ 激活 + 方位迁移 + 弹出独立窗口 + 固定标记读写",
            _UI,
        ),
        _spec(
            "plugin.config.read",
            _L,
            "读本插件自己的配置项，省略键名返回全部生效值",
            _BOTH,
        ),
        _spec(
            "plugin.config.write",
            _M,
            "写本插件自己的配置项（仅 config_schema 字段或 config_keys 声明的自管键）",
            _UI,
        ),
        _spec("plugin.trial", _H, "插件扩展专用的 UI 试制区和确认安装", _UI),
        _spec("plugin.control", _H, "重载/启停其他插件", _UI),
        _spec(
            "plugin.enable",
            _H,
            "启用/禁用其他插件（写配置 + 主线程全组件补载 + plugin_changed；拒绝对自身禁用）",
            _UI,
        ),
        _spec(
            "plugin.reload_components",
            _H,
            "插件启停后的全组件补载/补卸载（含 plugin_changed 广播，宿主侧封装）",
            _UI,
        ),
        _spec(
            "plugin.deps",
            _L,
            "查询本插件依赖安装状态（缺失清单/环境问题；安装由插件市场流程负责）",
            _BOTH,
        ),
        # ── 命令 ──
        _spec("command.read", _L, "命令列表", _UI),
        _spec("command.reload", _M, "命令热重载", _UI),
        # ── 同步 ──
        _spec(
            "sync.register",
            _H,
            "注册本地目录进入云同步监控（目录内容将打包备份到云端，数据外发）",
            _UI,
        ),
        # ── 团队 ──
        _spec("team.read", _L, "团队成员/角色/运行状态", _BOTH),
        _spec("team.send", _M, "向团队成员派发任务邮件（写对方邮箱）", _TOOL),
        _spec("team.manage", _H, "管理团队：建队/退出/加人/踢人/群发", _TOOL),
        _spec("team.spawn", _H, "为团队拉起成员窗口（UI 副作用）", _BOTH, value_style="value"),
        _spec("action.queue", _L, "窗口动作队列只读（peek 待执行动作）", _TOOL),
        _spec(
            "team.session",
            _H,
            "团队历史会话的恢复/归档/成员会话进入（跨窗口开标签页，破坏性）",
            _UI,
        ),
        # ── 存储 ──
        _spec("storage.data_dir", _L, "插件持久化数据根目录（插件自拼 plugin_data/<name>/）", _BOTH),
        _spec(
            "storage.db",
            _H,
            "通用数据库执行权限（受限代理：表名须 plugin_<name>_ 前缀，禁 ATTACH/PRAGMA 等库级语句）",
            _BOTH,
        ),
        _spec(
            "secret.read",
            _M,
            "读本插件自己的凭据（系统密钥库，account 自动带 plugin:<name>: 前缀）；可传 fallback_config_key 兼容旧明文配置并懒迁移",
            _BOTH,
        ),
        _spec(
            "secret.write",
            _M,
            "写本插件自己的凭据（系统密钥库；不可用时返回 False，不落明文磁盘）",
            _BOTH,
        ),
        # ── 基础（恒放行） ──
        _spec("plugin.log", _N, "带 plugin=<name> 前缀的 logger", _BOTH),
        _spec("state.kv", _N, "窗口级 KV 存储（无系统权限）", _BOTH, ["window_state"]),
        # ── 进程级 ──
        _spec("cache.purge", _L, "清理主程序进程内 LRU 缓存（内存释放）", _UI),
        _spec("task.compute", _M, "受信任的纯 Python 计算，收发字节串，源码版使用独立解释器，打包版使用线程", _BOTH),
        _spec(
            "task.background",
            _M,
            "在宿主线程池跑插件后台任务（返回 handle：cancelled/progress；完成回调回主线程）",
            _BOTH,
        ),
        _spec("process.policy", _M, "按宿主策略准备命令、沙箱和进程配额", _BOTH, value_style="value"),
        _spec("process.start", _H, "启动后台进程（argv 数组、无 shell；独立于宿主生命周期）", _BOTH),
        _spec(
            "app.restart",
            _H,
            "重启宿主程序（拉起新进程并退出当前实例；销毁性，会丢弃未保存的界面状态）",
            _UI,
        ),
        # ── 配置（按 key 读非敏感标量，不给整个 Settings 对象） ──
        _spec(
            "config.read",
            _M,
            "按 key 读主程序配置项（非敏感标量；不含密钥，密钥走 model.config）",
            _UI,
            ["get_setting"],
        ),
        _spec(
            "config.write",
            _M,
            "按 key 写主程序配置项（仅已声明项；密钥类字段一律拒绝）",
            _UI,
        ),
        # ── 逃生舱 ──
        _spec("host.raw", _H, "裸 main_widget / backend 对象引用", _UI),
    )
}

# 旧键 → 能力 ID（ctx["services"] / tool_ctx["services"] 的投影依据）
LEGACY_MAP: Dict[str, str] = {}
for _sid, _s in CATALOG.items():
    for _legacy in _s.legacy_keys:
        LEGACY_MAP[_legacy] = _sid

# 服务使用冒号隔开插件名与操作名，避免 a 与 a.b 相互占用命名空间。
_SERVICE = re.compile(r"service\.([A-Za-z0-9][A-Za-z0-9_.-]{0,63}):([a-z][a-z0-9_]{0,63})")


def service_owner(cap_id: str) -> str:
    match = _SERVICE.fullmatch(cap_id)
    return match[1] if match else ""


@lru_cache(maxsize=256)
def _service_spec(cap_id: str) -> Optional[CapabilitySpec]:
    owner = service_owner(cap_id)
    if not owner:
        return None
    return _spec(cap_id, _H, f"插件 {owner} 的服务操作，参数和返回值由插件约定", _BOTH)


def get(cap_id: str) -> Optional[CapabilitySpec]:
    """服务按精确 ID 审查，始终不进入宿主目录和通配集合。"""
    if cap_id.startswith("service."):
        return _service_spec(cap_id)
    return CATALOG.get(cap_id)


def groups() -> Set[str]:
    return {s.group for s in CATALOG.values()}


def in_group(group: str) -> Set[str]:
    return {cid for cid, s in CATALOG.items() if s.group == group}


def expand(ids: Iterable[str]) -> FrozenSet[str]:
    """把 manifest 声明展开为能力 ID 集合（处理通配）。

    未知 ID 原样保留（注册表里没有对应 provider，构建池时自然不可用）。
    """
    out: Set[str] = set()
    for raw in ids:
        token = str(raw).strip()
        if not token:
            continue
        if token == "*":
            out.update(CATALOG)
        elif token.endswith(".*"):
            out.update(in_group(token[:-2]))
        else:
            out.add(token)
    return frozenset(out)


def unknown_declared(raw: object) -> List[str]:
    """manifest capabilities 声明里的未知项（加载期语义校验用）。

    expand 对未知 ID 静默保留、池构建时不匹配任何 provider，插件侧表现为
    拿不到能力却看不到原因（typo 如 ``session.Read`` 最典型）。本函数把
    这类声明在加载期挑出来，由 PluginManager 记入 manifest_warnings。

    判定口径与 expand 严格一致：``*`` 合法；``group.*`` 检查 group 存在；
    其余 token 必须命中 CATALOG 或符合跨插件服务的精确 ID 格式。
    """
    if not isinstance(raw, list):
        return []
    out: List[str] = []
    for item in raw:
        token = str(item).strip()
        if not token or token == "*":
            continue
        if token.endswith(".*"):
            if token[:-2] not in groups():
                out.append(token)
        elif get(token) is None:
            out.append(token)
    return out
