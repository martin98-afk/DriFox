# -*- coding: utf-8 -*-
"""
LSP 客户端 — 基于 pygls 2.x JsonRPCClient 的单语言服务器连接

职责：
  1. 管理 LSP 服务器进程生命周期（启动/停止/重启）
  2. 提供核心 LSP 操作（goToDefinition/hover/findReferences/documentSymbol/diagnostics）
  3. 处理 didOpen/didChange 文件同步通知
  4. 自动接收 publishDiagnostics 推送

注意：
  - pygls 2.x send_request_async 返回原生 dict，非 lsprotocol 类型，需手动访问嵌套
  - pygls 2.x notify 不返回 Future，不能 await
  - Windows: asyncio 子进程需要完整路径或通过 cmd
"""
from __future__ import annotations

import asyncio
import os
import shutil
import sys
import time
from functools import cache
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from loguru import logger


@cache
def _protocol():
    """仅在首次启动或使用已连接客户端时加载协议，配置枚举不需要协议类型。"""
    try:
        from lsprotocol import types as lsp
        from pygls.client import JsonRPCClient
    except ImportError:
        return None, None
    return lsp, JsonRPCClient


# ─── Helper: 安全访问 dict/object 嵌套属性 ─────────────────────────
def _get(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    elif hasattr(obj, key):
        return getattr(obj, key)
    return default


def _resolve_placeholders(obj: Any, mapping: Dict[str, str]) -> Any:
    """递归替换 dict/list/str 中的 ``${key}`` 占位符。深拷贝，不修改原对象。"""
    if isinstance(obj, dict):
        return {k: _resolve_placeholders(v, mapping) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_resolve_placeholders(v, mapping) for v in obj]
    if isinstance(obj, str):
        out = obj
        for k, v in mapping.items():
            out = out.replace(f"${{{k}}}", v)
        return out
    return obj


class LspClient:
    """单个 LSP 服务器客户端"""

    def __init__(self, config, workspace_root: str):
        """
        Args:
            config: LspServerConfig
            workspace_root: 项目根目录
        """
        from .lsp_config import LspServerConfig as _Config

        self.config: _Config = config
        self.workspace_root = workspace_root
        self._client: Optional[Any] = None  # JsonRPCClient
        self._spawn_lock = asyncio.Lock()
        self._job = None
        self._started = False
        self._diag_callback: Optional[Callable[[str, list], None]] = None
        self._diag_future: Optional[asyncio.Future] = None
        self._diagnostics: List[Dict[str, Any]] = []
        self._last_diag_time: float = 0.0  # 最近一次 publishDiagnostics 推送时间（monotonic）
        # [E9] per-uri 推送时间戳：符号操作就绪信号（did_open 后该 uri 出现新推送
        # = server 已处理该文件）。全局 _last_diag_time 不分文件，跨文件推送会误判提前。
        self._diag_push_time: Dict[str, float] = {}
        # [E9] 文件保活引用计数：符号操作配对 acquire/release；归零后不立即
        # did_close，调度延时关闭（保活窗口）——窗口内同文件连续/并发查询免重复
        # open/close 协议往返，复用时取消延时任务。mtime 记录用于保活期间检测
        # 外部修改并补发 did_change（等价重新 open 的内容同步）。
        self._keepalive_refs: Dict[str, int] = {}
        self._keepalive_mtimes: Dict[str, float] = {}
        self._keepalive_closer_tasks: Dict[str, "asyncio.Task"] = {}
        self._keepalive_ttl: float = 5.0  # 保活窗口（秒）；测试可调小
        self._restart_count = 0

    # ── 生命周期 ──────────────────────────────────────────────────

    @property
    def is_running(self) -> bool:
        return self._started and self._client is not None

    async def start(self) -> bool:
        """启动 LSP 服务器进程并完成 initialize 握手"""
        if self.is_running:
            return True

        lsp, JsonRPCClient = _protocol()
        if JsonRPCClient is None:
            logger.error(f"[LspClient:{self.config.name}] pygls 未安装")
            return False

        # 查找可执行文件
        exe = self._resolve_command()
        if not exe:
            hint = f", install_hint={self.config.install_hint}" if self.config.install_hint else ""
            logger.warning(
                f"[LspClient:{self.config.name}] 未找到可执行文件: {self.config.command}{hint}"
            )
            return False

        # P1-3：启动门禁（审计 + shell 元字符拒启 + 非内置源确认流）
        from ..execution.mcp_lsp_safety import gate_server_launch

        verdict = gate_server_launch(
            "lsp",
            self.config.plugin_name,
            self.config.name,
            [self.config.command] + list(self.config.args or []),
            source=self.config.source_path,
            command=self.config.command,
        )
        if verdict != "proceed":
            logger.warning(
                f"[LspClient:{self.config.name}] 启动被安全门禁拦截（{verdict}）"
            )
            return False

        client = None
        try:
            # 覆盖前先回收旧 client（部分启动态：_client 存在但 _started=False），
            # 否则旧 transport / 子进程泄漏。
            if self._client is not None:
                await self.stop()
            client = self._client = JsonRPCClient()

            # 注册诊断回调
            if lsp:
                @self._client.feature(lsp.TEXT_DOCUMENT_PUBLISH_DIAGNOSTICS)
                def _on_diag(ls, params):
                    diags = []
                    items = _get(params, "diagnostics", [])
                    file_uri = _get(params, "uri", "")
                    for item in items:
                        rng = _get(item, "range", {})
                        st = _get(rng, "start", {})
                        diags.append({
                            "line": _get(st, "line", 0) + 1,
                            "column": _get(st, "character", 0) + 1,
                            "severity": str(_get(item, "severity", "?")).split(".")[-1],
                            "message": _get(item, "message", ""),
                            "code": _get(item, "code", ""),
                            "uri": file_uri,
                        })
                    self._diagnostics = diags
                    self._last_diag_time = time.monotonic()
                    if file_uri:
                        self._diag_push_time[file_uri] = self._last_diag_time
                    if self._diag_future and not self._diag_future.done():
                        self._diag_future.set_result(diags)
                    logger.debug(
                        f"[LspClient:{self.config.name}] publishDiagnostics: "
                        f"{os.path.basename(file_uri) if file_uri else '?'} "
                        f"→ {len(diags)} issues"
                    )
                    if self._diag_callback:
                        self._diag_callback(file_uri, diags)

                @self._client.feature("window/logMessage")
                def _on_log(ls, params):
                    msg = _get(params, "message", str(params))
                    logger.debug(f"[LspClient:{self.config.name}] LSP server: {msg[:200]}")

            # 启动子进程
            args = [exe, *self.config.args]
            logger.debug(f"[LspClient:{self.config.name}] 启动: {' '.join(args)}")
            from ..toolkit.child_process import attach_job, launch_options

            # 只保护创建进程和登记句柄，不持锁等待远端 initialize。
            async with self._spawn_lock:
                if client is not self._client:
                    return False
                await client.start_io(*args, **launch_options())
                self._job = attach_job(client._server.pid)

            # initialize 握手
            root = Path(self.workspace_root)
            result = await self._client.protocol.send_request_async(
                lsp.INITIALIZE,
                lsp.InitializeParams(
                    capabilities=lsp.ClientCapabilities(),
                    root_uri=root.as_uri(),
                    root_path=str(root),
                    workspace_folders=None,
                ),
            )
            caps = _get(result, "capabilities", {})
            si = _get(caps, "server_info", None)
            server_name = _get(si, "name", self.config.name) if si else self.config.name
            server_version = _get(si, "version", "?") if si else "?"

            if client is not self._client:
                return False
            # 发送 initialized
            self._client.protocol.notify(lsp.INITIALIZED, lsp.InitializedParams())

            self._started = True
            self._restart_count = 0
            logger.info(f"[LspClient:{self.config.name}] ✅ 已连接 {server_name} v{server_version}")
            return True

        except asyncio.CancelledError:
            if client is self._client:
                await self.stop()
            raise
        except Exception as e:
            if client is self._client:
                logger.error(f"[LspClient:{self.config.name}] 启动失败: {e}")
                await self.stop()
            return False

    async def stop(self) -> None:
        """停止 LSP 服务器进程（含部分启动态：_client 存在但 _started=False 也要回收）"""
        async with self._spawn_lock:
            client = self._client
            was_started = self._started
            job, self._job = self._job, None
            self._started = False
            self._client = None
        if client is None:
            return

        graceful = False
        try:
            if was_started and (lsp := _protocol()[0]):
                await asyncio.wait_for(client.protocol.send_request_async(lsp.SHUTDOWN, None), timeout=0.25)
                client.protocol.notify(lsp.EXIT, None)
                graceful = True
        except Exception as exc:
            logger.debug(f"[LspClient:{self.config.name}] 未收到正常退出确认: {exc}")
        finally:
            client._stop_event.set()
            server = getattr(client, "_server", None)
            if server is not None:
                from ..toolkit.child_process import reap_server

                await reap_server(server, job, graceful=graceful)
            # [E9] server 已停：打开文件集合与保活计数/延时任务全量清空（重启后重 open）
            for t in self._keepalive_closer_tasks.values():
                t.cancel()
            self._keepalive_closer_tasks.clear()
            self._keepalive_refs.clear()
            self._keepalive_mtimes.clear()
            logger.debug(f"[LspClient:{self.config.name}] 已停止")

    async def restart(self) -> bool:
        """重启 LSP 服务器（用于崩溃恢复或热加载）"""
        if self._restart_count >= self.config.max_restarts:
            logger.warning(f"[LspClient:{self.config.name}] 达到最大重启次数 {self.config.max_restarts}，不再重启")
            return False

        self._restart_count += 1
        logger.info(f"[LspClient:{self.config.name}] 第 {self._restart_count} 次重启...")
        await self.stop()
        return await self.start()

    # ── 核心 LSP 操作 ──────────────────────────────────────────────

    async def go_to_definition(self, file_path: str, line: int, column: int) -> Optional[list]:
        """跳转到定义位置"""
        if not self.is_running or not (lsp := _protocol()[0]):
            return None
        try:
            uri = Path(file_path).resolve().as_uri()
            result = await self._client.protocol.send_request_async(
                lsp.TEXT_DOCUMENT_DEFINITION,
                lsp.DefinitionParams(
                    text_document=lsp.TextDocumentIdentifier(uri=uri),
                    position=lsp.Position(line=line - 1, character=column - 1),
                ),
            )
            return self._normalize_locations(result)
        except Exception as e:
            logger.error(f"[LspClient:{self.config.name}] goToDefinition 失败: {e}")
            return None

    async def find_references(self, file_path: str, line: int, column: int) -> Optional[list]:
        """查找所有引用"""
        if not self.is_running or not (lsp := _protocol()[0]):
            return None
        try:
            uri = Path(file_path).resolve().as_uri()
            result = await self._client.protocol.send_request_async(
                lsp.TEXT_DOCUMENT_REFERENCES,
                lsp.ReferenceParams(
                    text_document=lsp.TextDocumentIdentifier(uri=uri),
                    position=lsp.Position(line=line - 1, character=column - 1),
                    context=lsp.ReferenceContext(include_declaration=True),
                ),
            )
            return self._normalize_locations(result)
        except Exception as e:
            logger.error(f"[LspClient:{self.config.name}] findReferences 失败: {e}")
            return None

    async def hover(self, file_path: str, line: int, column: int) -> Optional[str]:
        """获取悬停文档信息"""
        if not self.is_running or not (lsp := _protocol()[0]):
            return None
        try:
            uri = Path(file_path).resolve().as_uri()
            result = await self._client.protocol.send_request_async(
                lsp.TEXT_DOCUMENT_HOVER,
                lsp.HoverParams(
                    text_document=lsp.TextDocumentIdentifier(uri=uri),
                    position=lsp.Position(line=line - 1, character=column - 1),
                ),
            )
            contents = _get(result, "contents")
            if contents:
                # pygls 也可能返回带 value 属性的对象，避免把协议对象的 repr 显示给用户。
                parts = contents if isinstance(contents, list) else [contents]
                return "\n\n".join(str(_get(part, "value", part)) for part in parts)
            return None
        except Exception as e:
            logger.error(f"[LspClient:{self.config.name}] hover 失败: {e}")
            return None

    async def document_symbols(self, file_path: str) -> Optional[list]:
        """获取文件符号列表"""
        if not self.is_running or not (lsp := _protocol()[0]):
            return None
        try:
            uri = Path(file_path).resolve().as_uri()
            result = await self._client.protocol.send_request_async(
                lsp.TEXT_DOCUMENT_DOCUMENT_SYMBOL,
                lsp.DocumentSymbolParams(text_document=lsp.TextDocumentIdentifier(uri=uri)),
            )
            if result and isinstance(result, list):
                symbols = []
                for s in result:
                    # LSP 服务端可能返回 DocumentSymbol（有 range）或 SymbolInformation（有 location），
                    # 这里兼容两种形态（pyright 默认返回 SymbolInformation）
                    rng = _get(s, "range") or _get(_get(s, "location"), "range", {})
                    st = _get(rng, "start", {})
                    kind_num = _get(s, "kind", 0)
                    # 符号类型映射
                    kind_names = {
                        1: "File", 2: "Module", 3: "Namespace", 4: "Package",
                        5: "Class", 6: "Method", 7: "Property", 8: "Field",
                        9: "Constructor", 10: "Enum", 11: "Interface", 12: "Function",
                        13: "Variable", 14: "Constant", 15: "String", 16: "Number",
                        17: "Boolean", 18: "Array",
                    }
                    symbols.append({
                        "name": _get(s, "name", "?"),
                        "kind": kind_names.get(kind_num, f"Kind{kind_num}"),
                        "line": _get(st, "line", 0) + 1,
                        "column": _get(st, "character", 0) + 1,
                    })
                return symbols
            return None
        except Exception as e:
            logger.error(f"[LspClient:{self.config.name}] documentSymbol 失败: {e}")
            return None

    # get_diagnostics 已删除：URI 路径格式 vs 本地路径格式不兼容，且无人调用。
    # 诊断统一走 LspManager.get_diagnostics_for_file() (did_open + wait / CLI fallback)。

    # ── 文件同步 ─────────────────────────────────────────────────

    async def did_open(self, file_path: str, language: Optional[str] = None) -> None:
        """通知 LSP 服务器文件已打开"""
        if not self.is_running or not (lsp := _protocol()[0]):
            return

        try:
            uri = Path(file_path).resolve().as_uri()
            content = Path(file_path).read_text(encoding="utf-8")
            lang = language or self._guess_lang(file_path)

            self._diagnostics.clear()
            self._diag_future = None
            self._diag_push_time.pop(uri, None)  # [E9] 重置就绪信号：open 后须有新推送

            self._client.protocol.notify(
                lsp.TEXT_DOCUMENT_DID_OPEN,
                {
                    "textDocument": {
                        "uri": uri,
                        "languageId": lang,
                        "version": 1,
                        "text": content,
                    }
                },
            )
            logger.debug(f"[LspClient:{self.config.name}] didOpen: {file_path} ({lang})")
        except Exception as e:
            logger.error(f"[LspClient:{self.config.name}] didOpen 失败: {e}")

    async def did_change(self, file_path: str) -> None:
        """通知 LSP 服务器文件已变更"""
        if not self.is_running or not (lsp := _protocol()[0]):
            return

        try:
            uri = Path(file_path).resolve().as_uri()
            content = Path(file_path).read_text(encoding="utf-8")
            self._diagnostics.clear()
            self._diag_future = None

            self._client.protocol.notify(
                lsp.TEXT_DOCUMENT_DID_CHANGE,
                {
                    "textDocument": {"uri": uri, "version": 1},
                    "contentChanges": [{"text": content}],
                },
            )
            logger.debug(
                f"[LspClient:{self.config.name}] didChange: {os.path.basename(file_path)}"
            )
        except Exception as e:
            logger.error(f"[LspClient:{self.config.name}] didChange 失败: {e}")

    async def did_close(self, file_path: str) -> None:
        """通知 LSP 服务器文件已关闭"""
        if not self.is_running or not (lsp := _protocol()[0]):
            return
        try:
            uri = Path(file_path).resolve().as_uri()
            self._client.protocol.notify(
                lsp.TEXT_DOCUMENT_DID_CLOSE,
                {"textDocument": {"uri": uri}},
            )
            logger.debug(
                f"[LspClient:{self.config.name}] didClose: {os.path.basename(file_path)}"
            )
        except Exception as e:
            logger.error(f"[LspClient:{self.config.name}] didClose 失败: {e}")

    # ── [E9] 符号操作文件保活（引用计数 + 延时关闭窗口） ─────────

    async def acquire_file(self, file_path: str) -> None:
        """符号操作保活入口；冷路径首次 did_open，窗口内复用取消延时关闭。

        保活窗口内复用（免重复 open/close 协议往返）；保活期间文件被外部修改
        （mtime 变化）时补发 did_change（全量推新内容，与重新 did_open 的内容
        同步效果等价）。
        """
        key = str(Path(file_path).resolve())
        pending = self._keepalive_closer_tasks.pop(key, None)
        reused = pending is not None and not pending.done()
        if reused:
            pending.cancel()
        n = self._keepalive_refs.get(key, 0) + 1
        self._keepalive_refs[key] = n
        if reused:
            # 窗口内复用：server 端文件仍打开，仅需检查外部修改补偿
            try:
                mtime = os.path.getmtime(file_path)
            except OSError:
                return
            if mtime != self._keepalive_mtimes.get(key):
                self._keepalive_mtimes[key] = mtime
                await self.did_change(file_path)
            return
        await self.did_open(file_path)
        try:
            self._keepalive_mtimes[key] = os.path.getmtime(file_path)
        except OSError:
            self._keepalive_mtimes.pop(key, None)

    async def release_file(self, file_path: str) -> None:
        """保活出口：引用计数 -1；归零不立即 close，调度延时关闭（保活窗口）。"""
        key = str(Path(file_path).resolve())
        n = self._keepalive_refs.get(key, 0) - 1
        if n > 0:
            self._keepalive_refs[key] = n
            return
        self._keepalive_refs[key] = 0  # 保留基引用位：窗口内复用时直接 +1
        old = self._keepalive_closer_tasks.pop(key, None)
        if old is not None and not old.done():
            old.cancel()
        loop = asyncio.get_running_loop()
        self._keepalive_closer_tasks[key] = loop.create_task(self._delayed_close(key, file_path))

    async def _delayed_close(self, key: str, file_path: str) -> None:
        """保活窗口到期后真正 did_close（取消时不动 refs）。"""
        try:
            await asyncio.sleep(self._keepalive_ttl)
        except asyncio.CancelledError:
            return
        self._keepalive_refs.pop(key, None)
        self._keepalive_mtimes.pop(key, None)
        self._keepalive_closer_tasks.pop(key, None)
        await self.did_close(file_path)

    async def request_full_diagnostics(self, file_path: str) -> None:
        """主动触发服务器对文件做完整语义分析。

        行为由插件 ``.lsp.json`` 的 ``triggerDiagnostics`` 字段声明——
        核心客户端**不**内置任何 server 特定协议（如 typescript 的
        ``typescript.tsserverRequest/geterr``、deno 的 ``deno.cache`` 等
        都应在插件 .lsp.json 中声明）。

        配置示例（typescript 插件的 .lsp.json）::

            "triggerDiagnostics": {
                "method": "workspace/executeCommand",
                "command": "typescript.tsserverRequest",
                "arguments": {
                    "type": "geterr",
                    "arguments": {
                        "delay": 0,
                        "files": ["${file}"]
                    }
                }
            }

        ``"${file}"`` 占位符会被替换为 ``file_path`` 绝对路径。
        未配置 ``triggerDiagnostics`` 的 server 直接 no-op。
        """
        if not self.is_running or not (lsp := _protocol()[0]):
            return
        trigger = getattr(self.config, "trigger_diagnostics", None)
        if not trigger:
            return
        method = trigger.get("method", "workspace/executeCommand")
        try:
            raw_args = trigger.get("arguments", {})
            resolved_args = _resolve_placeholders(raw_args, {"file": file_path})
            if method == "workspace/executeCommand":
                args = resolved_args if isinstance(resolved_args, list) else [resolved_args]
                await self._client.protocol.send_request_async(
                    lsp.WORKSPACE_EXECUTE_COMMAND,
                    lsp.ExecuteCommandParams(
                        command=trigger.get("command", ""),
                        arguments=args,
                    ),
                )
            else:
                logger.debug(
                    f"[LspClient:{self.config.name}] 未知 trigger method: {method}"
                )
                return
            logger.debug(
                f"[LspClient:{self.config.name}] 已触发诊断: "
                f"method={method}, file={os.path.basename(file_path)}"
            )
        except Exception as e:
            logger.debug(
                f"[LspClient:{self.config.name}] request_full_diagnostics 失败: {e}"
            )

    async def wait_diagnostics(self, timeout: float = 10.0) -> list:
        """等待诊断结果（使用 loop-bound Future 确保多线程安全）

        快路径优化：如果 server 在最近 5s 内已推过 publishDiagnostics，
        直接返回缓存，避免无谓等待 30s（典型场景：被动监听 didChange
        后再调 sync_get_diagnostics，server 已经推过了）。
        """
        if (
            self._diagnostics
            and getattr(self, "_last_diag_time", 0.0) > 0
            and (time.monotonic() - self._last_diag_time) < 5.0
        ):
            return list(self._diagnostics)
        loop = asyncio.get_running_loop()
        self._diag_future = loop.create_future()
        try:
            return await asyncio.wait_for(self._diag_future, timeout=timeout)
        except asyncio.TimeoutError:
            logger.debug(f"[LspClient:{self.config.name}] wait_diagnostics 超时 ({timeout}s)")
            return list(self._diagnostics)
        except Exception:
            return list(self._diagnostics)


    def is_command_available(self) -> bool:
        """检查 LSP 服务器可执行文件是否在 PATH 中

        注意：缓存未命中时会执行同步磁盘 I/O（PATH 扫描），
        UI 主线程请改用 is_command_available_cached() + 后台线程预热。
        """
        return self._resolve_command() is not None

    def is_command_available_cached(self) -> Optional[bool]:
        """非阻塞版本：仅读缓存，绝不做磁盘 I/O。

        Returns:
            True/False = 缓存中的可用性结论（可能超过 TTL，属可接受的陈旧值）；
            None = 从未解析过（调用方应视为"未知"，勿据此显示安装提示）。
        """
        if getattr(self, "_cmd_cache_time", 0.0) <= 0.0:
            return None
        return self._cmd_cache_result is not None


    # ── 内部 ─────────────────────────────────────────────────────

    # 命令解析缓存 TTL（秒）。shutil.which + venv 目录探测是同步磁盘 I/O，
    # 曾被设置卡片的 3s 定时器在主线程反复触发，单次最高阻塞 793ms（拖拽掉帧元凶）。
    # 命令可用性极少变化，60s 缓存足够新鲜。
    _CMD_CACHE_TTL = 60.0

    def _resolve_command(self) -> Optional[str]:
        """解析 LSP 服务器可执行文件路径（带 TTL 缓存，避免主线程反复扫盘）"""
        now = time.monotonic()
        cache_time = getattr(self, "_cmd_cache_time", 0.0)
        if now - cache_time < self._CMD_CACHE_TTL:
            return self._cmd_cache_result
        result = self._resolve_command_uncached()
        self._cmd_cache_result = result
        self._cmd_cache_time = now
        return result

    def _resolve_command_uncached(self) -> Optional[str]:
        """实际执行命令解析（PATH 扫描 + venv 目录探测，含磁盘 I/O）"""
        cmd = self.config.command
        # 如果是绝对路径，直接使用
        if Path(cmd).is_absolute():
            return cmd
        candidates = [cmd]
        if sys.platform == "win32" and not cmd.lower().endswith(".exe"):
            candidates.append(f"{cmd}.exe")

        repo_root = Path(__file__).resolve().parents[3]
        venv_roots = {
            Path(sys.executable).resolve().parent,
            Path.cwd() / ".venv" / "Scripts",
            repo_root / ".venv" / "Scripts",
        }
        if sys.platform != "win32":
            venv_roots.update(
                {
                    Path(sys.executable).resolve().parent,
                    Path.cwd() / ".venv" / "bin",
                    repo_root / ".venv" / "bin",
                }
            )

        for name in candidates:
            found = shutil.which(name)
            if found:
                return found
            for root in venv_roots:
                candidate = root / name
                if candidate.exists():
                    return str(candidate)
        return None

    def _guess_lang(self, file_path: str) -> str:
        ext = Path(file_path).suffix.lower()
        for ext_key, lang in self.config.extension_to_language.items():
            if ext == ext_key.lower():
                return lang
        return "plaintext"

    @staticmethod
    def _normalize_locations(result: Any) -> Optional[list]:
        """统一位置格式"""
        if not result:
            return None
        items = result if isinstance(result, list) else [result]
        locs = []
        for item in items:
            rng = _get(item, "range", {})
            st = _get(rng, "start", {})
            locs.append({
                "uri": _get(item, "uri", ""),
                "line": _get(st, "line", 0) + 1,
                "column": _get(st, "character", 0) + 1,
            })
        return locs
