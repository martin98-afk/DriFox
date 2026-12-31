# -*- coding: utf-8 -*-
"""
DriFox CLI — 无头模式入口

提供命令行界面调用 DriFox 核心引擎：
    drifox chat [-z "prompt"] [-w WORKDIR] [--json]     # 聊天（默认）
    drifox doctor                                         # 环境诊断
    drifox status                                         # 状态查看
    drifox --version                                      # 版本号

命令、状态和流式事件由会话服务提供，CLI 在主线程驱动任务队列。
"""
import argparse
import json as stdjson
import os
import sys
from typing import Optional

from loguru import logger
from .dependencies import dispatch

# CLI 独立版本号（与主应用版本解耦，可按需独立递增）
CLI_VERSION = "0.2.12"

# ANSI 颜色码
_CYAN = "\033[36m"
_YELLOW = "\033[33m"
_ORANGE = "\033[38;5;214m"
_GRAY = "\033[90m"
_BOLD = "\033[1m"
_DIM = "\033[2m"
_RESET = "\033[0m"


def _build_banner(model_info: str = "") -> str:
    """构造 DriFox ASCII banner（Claude Code 风格 + 飘狐元素）

    Args:
        model_info: 当前模型描述，如 "DeepSeek · deepseek-chat"
                    为空则不显示该行
    """
    fox_lines = [
        "    /\\_/\\\\  ",
        "   ( o.o ) ",
        "    > ^ <  ",
    ]
    if model_info:
        right_lines = [
            (f"{_BOLD}飘狐 · 轻量化 AI 桌面对话助手{_RESET}", fox_lines[0]),
            (f"{_CYAN}v{CLI_VERSION} · {model_info}{_RESET}", fox_lines[1]),
            ("", fox_lines[2]),
        ]
    else:
        right_lines = [
            (f"{_BOLD}飘狐 · 轻量化 AI 桌面对话助手{_RESET}", fox_lines[0]),
            (f"{_CYAN}v{CLI_VERSION}{_RESET}", fox_lines[1]),
            ("", fox_lines[2]),
        ]

    ascii_art = f"""{_ORANGE}
   ██████╗ ██████╗ ██╗███████╗ ██████╗ ██╗  ██╗{_RESET}
{_ORANGE}   ██╔══██╗██╔══██╗██║██╔════╝██╔═══██╗╚██╗██╔╝{_RESET}
{_ORANGE}   ██║  ██║██████╔╝██║█████╗  ██║   ██║ ╚███╔╝{_RESET}
{_ORANGE}   ██║  ██║██╔══██╗██║██╔══╝  ██║   ██║ ██╔██╗{_RESET}
{_ORANGE}   ██████╔╝██║  ██║██║██║     ╚██████╔╝██╔╝ ██╗{_RESET}
{_ORANGE}   ╚═════╝ ╚═╝  ╚═╝╚═╝╚═╝      ╚═════╝ ╚═╝  ╚═╝{_RESET}"""

    fox_block_lines = []
    for right, left in right_lines:
        fox_block_lines.append(f"  {_GRAY}{left}{_RESET}  {right}")

    fox_block = "\n".join(fox_block_lines)

    return (
        ascii_art
        + "\n\n"
        + fox_block
        + f"\n{_GRAY}────────────────────────────────────────────────{_RESET}\n"
        + f"  {_YELLOW}/help{_RESET}  ·  {_YELLOW}/clear{_RESET}  ·  {_YELLOW}/quit{_RESET}                          "
        + f"{_DIM}输入问题直接开始对话{_RESET}\n"
    )


def _print_banner(model_info: str = "") -> None:
    """打印 DriFox banner 到 stdout"""
    print(_build_banner(model_info))


def _resolve_model_info() -> str:
    """从 Settings 读取当前模型描述，用于 banner 显示。

    返回 "Provider · Model" 格式的字符串；配置缺失时返回空串。
    """
    try:
        from .dependencies import base_settings
        settings = base_settings()
        saved = dict(settings.llm_saved_providers.value or {})
        selected = settings.llm_selected_model.value or ""
        if selected and selected in saved:
            cfg = saved[selected]
            pname = cfg.get("provider_name", "") or "unknown"
            mname = cfg.get("模型名称", "") or "?"
            return f"{pname} · {mname}"
    except Exception:
        pass
    return ""



def build_arg_parser() -> argparse.ArgumentParser:
    """构建 CLI 参数解析器"""
    parser = argparse.ArgumentParser(
        prog="drifox-cli" if getattr(sys, "frozen", False) else "drifox",
        description="DriFox 飘狐 — 轻量化 AI 桌面对话助手（命令行模式）",
    )
    parser.add_argument(
        "--version",
        action="store_true",
        help="显示版本号并退出",
    )

    subparsers = parser.add_subparsers(dest="subcommand", help="子命令")

    # === chat 子命令（默认）===
    chat_parser = subparsers.add_parser("chat", help="启动聊天（默认）")
    chat_parser.add_argument(
        "-z", "--oneshot",
        type=str,
        default="",
        help="一次性查询模式：直接执行 prompt 并退出",
    )
    chat_parser.add_argument(
        "-w", "--workdir",
        type=str,
        default=None,
        help="工作目录（默认当前目录）",
    )
    output = chat_parser.add_mutually_exclusive_group()
    output.add_argument("--jsonl", action="store_true", help="逐行输出回合、工具和文本事件")
    history = chat_parser.add_mutually_exclusive_group()
    history.add_argument("--resume", metavar="ID", help="继续已有会话")
    history.add_argument("--fork", metavar="ID", help="从已有会话分叉")
    chat_parser.add_argument("--output-schema", metavar="FILE", help="用 JSON Schema 校验最终回复")
    output.add_argument(
        "--json",
        action="store_true",
        default=False,
        help="JSON 格式输出（仅 oneshot 模式）",
    )
    chat_parser.add_argument(
        "-p", "--provider",
        type=str,
        default=None,
        help="选择模型供应商（名称或关键词，如 'deepseek'、'硅基'），不指定则使用上次选择的",
    )
    chat_parser.add_argument(
        "-m", "--model",
        type=str,
        default=None,
        help="指定模型名称（如 'deepseek-chat'、'gpt-4o'），覆盖供应商默认模型",
    )
    chat_parser.add_argument(
        "--api-base",
        type=str,
        default=None,
        help="覆盖 API Base URL",
    )
    chat_parser.add_argument(
        "--api-key",
        type=str,
        default=None,
        help="覆盖 API Key",
    )
    chat_parser.add_argument(
        "--no-banner",
        action="store_true",
        default=False,
        help="不显示 ASCII banner（仅 REPL 模式）",
    )

    serve = subparsers.add_parser("serve", help="启动会话和已启用的 IM 服务，无需桌面")
    serve.add_argument("--port", type=int, help="额外在本机启动前端接口，0 表示随机端口")
    serve.add_argument("--stdio", action="store_true", help="从标准输入输出收发前端 JSON 消息")

    from .plugin_dev import add_commands

    add_commands(subparsers)

    # === doctor 子命令 ===
    subparsers.add_parser("doctor", help="环境诊断")

    # === status 子命令 ===
    subparsers.add_parser("status", help="查看系统状态")

    # === providers 子命令 ===
    providers_parser = subparsers.add_parser("providers", help="列出已配置的模型供应商")
    providers_parser.add_argument(
        "--json",
        action="store_true",
        default=False,
        help="JSON 格式输出",
    )

    turns = subparsers.add_parser("turns", help="按回合查看和恢复 Git 工作区修改")
    turns.add_argument("-w", "--workdir", default=".")
    actions = turns.add_subparsers(dest="action", required=True)
    for action in ("enable", "disable", "list"):
        actions.add_parser(action)
    for action in ("show", "restore"):
        command = actions.add_parser(action)
        command.add_argument("turn")
        command.add_argument("paths", nargs="+" if action == "restore" else "*")
    return parser


def main():
    """CLI 主入口"""
    # 禁用所有 loguru 输出，避免与大模型 stdout 混杂
    logger.remove()

    parser = build_arg_parser()
    args = parser.parse_args()

    if args.version:
        _show_version()
        return

    if not args.subcommand:
        args = parser.parse_args(["chat"])
    subcommand = args.subcommand

    if subcommand == "chat":
        from contextlib import redirect_stdout

        if args.oneshot == "-":
            args.oneshot = sys.stdin.read()
            if not args.oneshot.strip():
                parser.error("stdin 中的 prompt 为空")
        if not args.oneshot and (args.jsonl or args.output_schema or args.resume or args.fork):
            parser.error("批处理选项需要 -z PROMPT 或 -z -")
        args.output = sys.stdout
        if args.oneshot and (args.jsonl or args.json):
            with redirect_stdout(sys.stderr):
                _run_chat(args)
        else:
            _run_chat(args)
    elif subcommand == "plugin":
        from .plugin_dev import run

        if code := run(args):
            parser.exit(code)
    elif subcommand == "serve":
        from .dependencies import backend_serve

        if args.port is not None and (args.stdio or not 0 <= args.port <= 65535):
            parser.error("--port 需要 0 到 65535 之间的整数，不能与 --stdio 同用")
        try:
            backend_serve(port=args.port, stdio=args.stdio)
        except (RuntimeError, ValueError, OSError) as exc:
            parser.exit(1, f"{exc}\n")
    elif subcommand == "turns":
        from .dependencies import turn_snapshot
        from subprocess import SubprocessError

        try:
            store = turn_snapshot.TurnSnapshots(args.workdir)
            if args.action == "enable":
                store.marker.touch()
            elif args.action == "disable":
                store.marker.unlink(missing_ok=True)
            elif args.action == "list":
                for turn in store.list():
                    print(turn)
            else:
                patch = store.changes(args.turn, args.paths, restore=args.action == "restore")
                sys.stdout.buffer.write(patch)
        except (ValueError, OSError, SubprocessError) as exc:
            parser.exit(1, f"{exc}\n")
    elif subcommand == "doctor":
        _run_doctor()
    elif subcommand == "status":
        _run_status()
    elif subcommand == "providers":
        _run_providers(args)
    else:
        parser.print_help()


def _show_version():
    """显示版本号

    优先级：
    1. 单独安装的 drifox-cli
    2. 源码目录下 DriFox 项目的 pyproject.toml
    3. 已安装的 drifox 分发包
    4. CLI_VERSION 常量（独立脚本兜底）
    """
    from importlib.metadata import PackageNotFoundError, version

    try:
        v = version("drifox-cli")
        print(f"DriFox v{v}")
        return
    except PackageNotFoundError:
        pass
    # 开发模式：从 pyproject.toml 读取
    try:
        import tomllib
        from pathlib import Path
        pyproject = Path(__file__).resolve().parents[2] / "pyproject.toml"
        if pyproject.exists():
            with open(pyproject, "rb") as f:
                data = tomllib.load(f)
            project = data.get("project", {})
            v = project.get("version")
            if project.get("name") == "drifox" and v:
                print(f"DriFox v{v}")
                return
    except Exception:
        pass
    # wheel 安装目录不包含源码项目文件，读取分发包自己的版本。
    try:
        installed = version("drifox")
    except PackageNotFoundError:
        installed = CLI_VERSION
    print(f"DriFox v{installed}")


def _run_chat(args):
    """启动聊天模式"""
    # 初始化后端（支持 provider/model 覆盖）
    backend = _init_headless_backend(
        args.workdir,
        provider_override=args.provider,
        model_override=args.model,
        api_base_override=args.api_base,
        api_key_override=args.api_key,
        prepare_request=bool(args.oneshot),
    )
    if not backend:
        if args.jsonl:
            print(stdjson.dumps({"type": "turn.failed", "error": "后端初始化失败"}), file=args.output, flush=True)
        print("错误: 后端初始化失败", file=sys.stderr)
        sys.exit(1)

    try:
        if args.oneshot:
            from .cli_oneshot import run_oneshot

            try:
                status = run_oneshot(backend, args)
            except Exception as exc:
                if args.jsonl:
                    print(stdjson.dumps({"type": "turn.failed", "error": str(exc)}), file=args.output, flush=True)
                print(str(exc), file=sys.stderr)
                status = 1
            if status:
                raise SystemExit(status)
        else:
            _run_repl(backend, args)
    finally:
        backend.cleanup()


class _PreloadOpenAI:
    """只加载模块，客户端仍由请求线程按最终模型、代理和凭据创建。"""

    def run(self) -> None:
        try:
            from .dependencies import http_client

            http_client.preload_openai_resources()
        except Exception:
            logger.debug("[CLI] 模型 SDK 预加载失败，首次请求时重试")


def _init_headless_backend(
    workdir: Optional[str] = None,
    provider_override: Optional[str] = None,
    model_override: Optional[str] = None,
    api_base_override: Optional[str] = None,
    api_key_override: Optional[str] = None,
    *,
    prepare_request: bool = False,
):
    """初始化无头后端

    复用 ChatBackend 的所有核心组件，只是不连接 UI 信号。
    
    provider_override: 按名称/关键词匹配服务商（如 'deepseek'、'硅基'），None=使用已选
    model_override: 覆盖模型名称（如 'deepseek-chat'），None=使用服务商默认
    api_base_override: 覆盖 API Base URL
    api_key_override: 覆盖 API Key
    """
    try:
        from .session_client import SessionClient
        from .dependencies import base_settings

        from .dependencies import extensions_manager
        from .dependencies import extensions_components
        from .dependencies import base_paths

        settings = base_settings()
        pm = extensions_manager()
        if not pm.is_initialized():
            pm.initialize(base_paths.get_app_data_dir())
        cwd = os.path.abspath(workdir or os.getcwd())

        def get_model_config():
            """从配置构建模型配置"""
            saved = dict(settings.llm_saved_providers.value or {})
            selected = settings.llm_selected_model.value or ""

            config_id = selected

            # ---- provider 覆盖：按名称/关键词匹配 ----
            if provider_override:
                matched = _match_provider(provider_override, saved, selected)
                if matched:
                    config_id = matched
                else:
                    print(f"\033[33m警告: 未找到匹配的供应商「{provider_override}」，使用当前配置\033[0m",
                          file=sys.stderr)

            # ---- 根据 config_id 获取配置 ----
            if config_id and config_id in saved:
                cfg = dict(saved[config_id])
            else:
                cfg = {}

            # ---- model 覆盖 ----
            final_model = model_override or cfg.get("模型名称", cfg.get("model", "gpt-4"))

            # ---- api_base 覆盖 ----
            base_url = (
                api_base_override
                or cfg.get("API_URL")
                or cfg.get("base_url")
                or ""
            )

            # ---- api_key 覆盖 ----
            api_key = (
                api_key_override
                or cfg.get("API_KEY")
                or cfg.get("api_key")
                or ""
            )

            return {
                "provider": cfg.get("provider", cfg.get("provider_name", "openai")),
                "provider_name": cfg.get("provider_name", "openai"),
                "模型名称": final_model,
                "API_KEY": api_key,
                # NOTE: 运行时 读取的是 "API_URL" 而非 "APIBase"
                "API_URL": base_url,
                # 窗口缺省时交由模型能力解析器决定，max_tokens 只约束输出。
                **{key: cfg[key] for key in (
                    "声明_上下文长度", "最大Token", "context_limit", "上下文长度", "max_context_tokens",
                    "最大输出", "最大新Token", "max_tokens", "max_output_tokens", "最大循环轮数",
                ) if key in cfg},
                "温度": cfg.get("温度", cfg.get("temperature", 0.7)),
                "认证方式": cfg.get("认证方式", "bearer"),
                "思考模式": cfg.get("思考模式"),
                "思考预算": cfg.get("思考预算"),
                "思考等级": cfg.get("思考等级"),
            }

        # 单次聊天已有输入，允许 SDK 冷导入与组件发现重叠。交互待机和自选服务商保持惰性加载。
        if prepare_request and not provider_override:
            try:
                # 供应商显示名可由用户自定。原生协议和未识别的认证方式不做推测。
                auth = str(get_model_config()["认证方式"] or "bearer").strip().lower()
                if auth in {"bearer", "bce", "none"}:
                    dispatch.tasks.start(_PreloadOpenAI())
            except Exception:
                logger.debug("[CLI] 跳过模型 SDK 预加载，首次请求按原路径初始化")
        extensions_components.warmup_runtime_components()
        return SessionClient(cwd, get_model_config)
    except Exception as e:
        print(f"后端初始化失败: {e}", file=sys.stderr)
        import traceback
        traceback.print_exc()
        return None


def _match_provider(keyword: str, saved: dict, current: str) -> Optional[str]:
    """按关键词匹配服务商 config_id。

    匹配优先级：
    1. config_id 精确匹配
    2. provider_name 精确/部分匹配（大小写不敏感）
    3. 模型名称部分匹配
    """
    kw = keyword.lower()

    # 精确匹配 config_id
    if kw in saved:
        return kw

    candidates = []
    for cid, info in saved.items():
        pname = (info.get("provider_name", "") or "").lower()
        mname = (info.get("模型名称", "") or "").lower()
        display = (info.get("name", "") or "").lower()

        if kw == pname or kw == display:
            return cid
        if kw in pname or kw in display or kw in mname:
            candidates.append(cid)

    if candidates:
        return candidates[0]
    return None


def _run_repl(backend, args):
    """交互式 REPL 模式"""

    _streaming = [False]
    _pending_exit = [False]

    def on_stream_chunk(chunk: str):
        print(chunk, end="", flush=True)

    def on_stream_started():
        _streaming[0] = True

    def on_stream_finished(response):
        _streaming[0] = False
        print()  # 换行

    def on_error(error: str):
        _streaming[0] = False
        print(f"\n\033[31m错误: {error}\033[0m", file=sys.stderr)

    def on_tool_call(id_, name, arguments, round_id=None):
        args_summary = _summarize_args(name, arguments)
        print(f"\n\033[33m┊ 🛠  {name}{args_summary}\033[0m", flush=True)

    def on_question_asked(id_, questions, extra):
        backend.provide_question_answer("N/A")

    # 注册回调到 ChatEngine
    callbacks = {
        "content_received": on_stream_chunk,
        "tool_call_started": on_tool_call,
        "stream_started": on_stream_started,
        "stream_finished": on_stream_finished,
        "error": on_error,
        "question_asked": on_question_asked,
    }
    backend.set_all_callbacks(callbacks)

    # 展示 ASCII banner（除非 --no-banner）
    if not args.no_banner:
        _print_banner(model_info=_resolve_model_info())

    try:
        while not _pending_exit[0]:
            try:
                user_input = input("\033[32m❯ \033[0m")
            except (EOFError, KeyboardInterrupt):
                print()
                break

            if not user_input.strip():
                continue

            if user_input.strip() in ("/quit", "/exit"):
                if _streaming[0]:
                    _pending_exit[0] = True
                    backend.stop_streaming()
                break

            if user_input.strip() == "/help":
                _show_repl_help()
                continue

            if user_input.strip() == "/clear":
                backend.create_session()
                print("\033[90m--- 会话已重置 ---\033[0m")
                continue

            _streaming[0] = True
            try:
                if backend.send_message_to_engine(user_input):
                    dispatch.wait_for(lambda: not _streaming[0])
            except KeyboardInterrupt:
                backend.stop_streaming()
            finally:
                _streaming[0] = False
    finally:
        print("\n\033[90m再见！\033[0m")


def _show_repl_help():
    """显示 REPL 帮助"""
    print("""\033[36m
可用命令:
  /help      显示此帮助
  /clear     重置当前会话
  /quit      退出 CLI（也可用 /exit）
\033[0m""")


def _summarize_args(tool_name: str, arguments: dict) -> str:
    """简化工具参数显示（复用插件 preview 闭包，不写死工具名）"""
    try:
        from .dependencies import tools_registry

        preview_fn = tools_registry().get_preview(tool_name)
        if preview_fn is not None:
            desc = preview_fn(arguments or {})
            if desc:
                return f" \033[90m{desc[:80]}\033[0m"
    except Exception:
        pass
    return ""


def _run_doctor():
    """环境诊断"""
    import platform

    print("\033[36m=== DriFox 环境诊断 ===\033[0m")
    print()

    # Python 版本
    print(f"Python:   {sys.version.split()[0]}")
    print(f"平台:     {platform.system()} {platform.release()}")
    print(f"架构:     {platform.machine()}")

    from importlib.metadata import PackageNotFoundError, version

    try:
        print(f"Qt 桌面前端: PyQt5 {version('PyQt5')}")
    except PackageNotFoundError:
        print("Qt 桌面前端: 未安装（可选）")

    # 检查关键依赖
    deps = [
        ("openai", "OpenAI SDK"),
        ("loguru", "Loguru"),
        ("orjson", "orjson"),
        ("httpx", "HTTPX"),
    ]
    for mod_name, display_name in deps:
        try:
            __import__(mod_name)
            print(f"{display_name}: ✓")
        except ImportError:
            print(f"{display_name}: ✗ 未安装")

    print()
    print("\033[36m=== 诊断完成 ===\033[0m")


def _run_status():
    """显示系统状态"""
    print("\033[36m=== DriFox 状态 ===\033[0m")
    print()

    try:
        from .dependencies import base_settings
        settings = base_settings()
        saved = dict(settings.llm_saved_providers.value or {})
        selected = settings.llm_selected_model.value or ""
        if selected and selected in saved:
            cfg = saved[selected]
            print(f"当前模型:  {cfg.get('模型名称', '未设置')}")
            print(f"Provider:  {cfg.get('provider_name', '未设置')}")
            print(f"Base URL:  {cfg.get('API_URL', '未设置')}")
            print(f"API Key:   {'已设置' if cfg.get('API_KEY') else '未设置'}")
        else:
            print(f"当前模型:  {selected or '未设置'}")
            print("Base URL:  未设置")
            print("API Key:   未设置")
    except Exception as e:
        print(f"配置读取失败: {e}")

    print()


def _run_providers(args):
    """列出已配置的模型供应商"""
    try:
        from .dependencies import provider_catalog
        from .dependencies import base_settings

        settings = base_settings()
        saved = dict(settings.llm_saved_providers.value or {})
        selected = settings.llm_selected_model.value or ""

        if args.json:
            output = []
            for cid, info in saved.items():
                entry = {
                    "config_id": cid,
                    "provider_name": info.get("provider_name", ""),
                    "model": info.get("模型名称", ""),
                    "api_url": info.get("API_URL", ""),
                    "api_key_set": bool(info.get("API_KEY", "")),
                    "is_active": cid == selected,
                }
                output.append(entry)
            print(stdjson.dumps(output, ensure_ascii=False, indent=2))
            return

        print("\033[36m=== 已配置的模型供应商 ===\033[0m")
        print()

        if not saved:
            print("  (暂无已保存的供应商配置)")
            print()
            print("  可用内置供应商:")
            # 一次快照，避免逐项跨服务查询时遇到服务商热卸载。
            for provider in sorted(provider_catalog.all(), key=lambda item: item.name):
                default_model = (provider.default_model or "").strip() or "未设默认模型"
                print(f"    \033[33m{provider.name}\033[0m  \033[90m({default_model})\033[0m")
            print()
            print("  使用方式: drifox chat -p \"供应商名称\" -z \"你好\"")
            print()
            return

        for cid, info in sorted(saved.items()):
            pname = info.get("provider_name", cid)
            mname = info.get("模型名称", info.get("model", ""))
            url = info.get("API_URL", "")
            has_key = bool(info.get("API_KEY", ""))
            display_name = info.get("name", "") or pname

            indicator = "\033[32m▶\033[0m" if cid == selected else " "
            key_status = "\033[32m✓\033[0m" if has_key else "\033[31m未设置\033[0m"

            print(f"  {indicator} \033[1m{display_name}\033[0m")
            print(f"        模型: {mname}")
            print(f"        URL:  {url}")
            print(f"        Key:  {key_status}")
            if cid == selected:
                print("        (\033[32m当前选中\033[0m)")
            print()

        print(f"共 {len(saved)} 个供应商配置")
        print()
        print("使用方式:")
        print("  drifox chat -p \"供应商名关键词\" -z \"你好\"    # 指定供应商")
        print("  drifox chat -m \"模型名\" -z \"你好\"            # 指定模型")
        print("  drifox chat -p deepseek -m deepseek-chat -z \"你好\"")
        print()

    except Exception as e:
        print(f"获取供应商列表失败: {e}", file=sys.stderr)


if __name__ == "__main__":
    main()
