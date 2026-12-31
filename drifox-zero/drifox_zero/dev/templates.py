"""跨语言独立服务。业务只需实现操作函数，通信与错误处理由入口统一完成。"""

from __future__ import annotations

import json
from pathlib import Path

TYPESCRIPT_TEMPLATES = ("typescript", "typescript-data")
NODE_TEMPLATES = ("node", "data", *TYPESCRIPT_TEMPLATES)
DATA_TEMPLATES = ("data", "typescript-data")
SERVICE_TEMPLATES = ("frontend", "service", "process", "scoped", "wasi", "swift", *NODE_TEMPLATES)


_JS_RESERVED = frozenset(
    (
        "arguments await break case catch class const continue debugger default delete do else enum eval export "
        "extends false finally for function if implements import in instanceof interface let new null package "
        "private protected public return static super switch this throw true try typeof var void while with yield"
    ).split()
)

_PING = """export function {signature} {
  return "pong"
}
"""

_SUMMARIZE = """// 每次只处理一批数字。调用端可以逐批合并 count、sum、min、max。
export function {signature} {
  if (!Array.isArray(values)) throw new TypeError()
  let sum = 0, min = null, max = null
  for (const n of values) {
    if (!Number.isFinite(n)) throw new TypeError()
    sum += n
    if (!Number.isFinite(sum)) throw new RangeError()
    if (min === null || n < min) min = n
    if (max === null || n > max) max = n
  }
  return { count: values.length, sum, min, max }
}
"""

NODE_BRIDGE = r"""// 在 actions.mjs 导出业务函数。标准输出留给宿主协议，调试信息写入标准错误。
import { once } from "node:events"
import * as actions from "./actions.mjs"

const handlers = new Map(Object.entries(actions))
for (const handler of handlers.values()) {
  if (typeof handler !== "function") throw new TypeError("Only export service functions")
}
const limit = 4 * 1024 * 1024
const decoder = new TextDecoder("utf-8", { fatal: true })

async function send(id, ok, value) {
  const line = JSON.stringify([id, ok, value])
  if (Buffer.byteLength(line) > limit) throw new RangeError()
  if (!process.stdout.write(line + "\n")) await once(process.stdout, "drain")
}

async function dispatch(frame) {
  const message = JSON.parse(decoder.decode(frame))
  if (!Array.isArray(message) || message.length !== 4) throw new TypeError()
  const [id, op, args, kwargs] = message
  if (!Number.isSafeInteger(id) || id <= 0) throw new TypeError()
  try {
    // JavaScript 通过位置参数或单个对象接收输入，不静默丢弃关键字参数。
    if (!Array.isArray(args) || !kwargs || typeof kwargs !== "object" ||
        Array.isArray(kwargs) || Object.keys(kwargs).length) throw new TypeError()
    if (op === "@health") return send(id, true, true)
    const handler = handlers.get(op)
    if (typeof handler !== "function") throw new TypeError()
    await send(id, true, await handler(...args))
  } catch (error) {
    await send(id, false, error instanceof RangeError ? "RangeError" :
      error instanceof TypeError ? "TypeError" : "Error")
  }
}

await send(0, true, [...handlers.keys()])
// 在解析 JSON 之前限制帧长，串行等待每个请求完成，避免积压未完成的任务。
let chunks = [], size = 0
for await (const chunk of process.stdin) {
  let start = 0
  while (start < chunk.length) {
    const end = chunk.indexOf(10, start)
    const part = chunk.subarray(start, end === -1 ? chunk.length : end)
    size += part.length
    if (size > limit) throw new RangeError()
    chunks.push(part)
    if (end === -1) break
    await dispatch(Buffer.concat(chunks, size))
    chunks = []
    size = 0
    start = end + 1
  }
}
if (size) throw new SyntaxError()
"""


def node_template(
    name: str, *, data: bool = False, action: str | None = None, typescript: bool = False
) -> tuple[dict, dict[str, str], str]:
    """生成无 npm 依赖的服务，操作名、能力和契约来自同一项定义。"""
    default = "summarize" if data else "ping"
    action = action or default
    if action in _JS_RESERVED:
        raise ValueError("请换用不与 JavaScript 关键字冲突的操作名")
    cid = f"service.{name}:{action}"
    contract = {
        "summary": "汇总一批有限数字的数量、总和、最小值和最大值" if data else "检查服务是否可用",
        "version": 1,
        "signature": "(values)" if data else "()",
    }
    manifest = {
        "name": name,
        "version": "0.1.0",
        "type": "user",
        "api_version": 2,
        "components": {"services": True},
        "capabilities": [cid],
        "service_contracts": {cid: contract},
        "service_process": {
            "actions": [action],
            "stdio": {"runtime": "node", "entry": "main.mjs"},
            "idle_timeout_ms": 30000,
            "restart_limit": 2,
        },
    }
    # 同一个通信入口负责分帧、背压与健康检查。只有业务模块和签名随语言切换。
    module = "actions.mts" if typescript else "actions.mjs"
    if data:
        signature = "(values: readonly number[])" if typescript else "(values)"
    else:
        signature = "(): string" if typescript else "()"
    source = (_SUMMARIZE if data else _PING).replace("{signature}", action + signature, 1)
    files = {"services/main.mjs": NODE_BRIDGE.replace("actions.mjs", module), f"services/{module}": source}
    return manifest, files, cid


_SWIFT = """import Foundation

// args 为位置参数，返回 JSON 兼容值，nil 表示拒绝本次调用。
func handle(_ args: [Any]) -> Any? {
    guard args.isEmpty else { return nil }
    return "pong"
}

func send(_ id: Int, _ ok: Bool, _ result: Any) {
    guard var data = try? JSONSerialization.data(withJSONObject: [id, ok, result]),
          data.count <= 4 * 1024 * 1024 else { exit(1) }
    data.append(10)
    FileHandle.standardOutput.write(data)
}

send(0, true, ["__ACTION__"])
while let line = readLine() {
    guard line.utf8.count <= 4 * 1024 * 1024,
          let parts = try? JSONSerialization.jsonObject(with: Data(line.utf8)) as? [Any],
          parts.count == 4, let id = parts[0] as? Int, let op = parts[1] as? String,
          let args = parts[2] as? [Any], let kwargs = parts[3] as? [String: Any] else { exit(1) }
    if !kwargs.isEmpty {
        send(id, false, "InvalidArguments")
    } else if op == "@health" && args.isEmpty {
        send(id, true, true)
    } else if op == "__ACTION__", let result = handle(args) {
        send(id, true, result)
    } else {
        send(id, false, "InvalidArguments")
    }
}
"""


def swift_template(name, action):
    from drifox_zero.capabilities.catalog import service_owner

    cid = f"service.{name}:{action}"
    if service_owner(cid) != name:
        raise ValueError("无效的 Swift 服务操作名")
    manifest = {
        "name": name,
        "version": "0.1.0",
        "type": "user",
        "api_version": 2,
        "components": {"services": True},
        "capabilities": [cid],
        "service_contracts": {cid: {"summary": "检查服务是否可用", "version": 1, "signature": "()"}},
        "service_process": {
            "actions": [action],
            "stdio": {"runtime": "swift", "entry": "main.swift"},
            "timeout_ms": 15000,
            "idle_timeout_ms": 30000,
            "restart_limit": 2,
        },
    }
    return manifest, {"services/main.swift": _SWIFT.replace("__ACTION__", action)}, cid


def _service_template(name, template, action="ping"):
    import keyword

    if keyword.iskeyword(action) or action in {"pool", "register_services", "callable"}:
        raise ValueError("请换用不与 Python 关键字或注册入口冲突的操作名")
    cid = f"service.{name}:{action}"
    manifest = {
        "name": name,
        "version": "0.1.0",
        "type": "user",
        "api_version": 2,
        "components": {"services": True},
        "capabilities": [cid],
        "service_contracts": {cid: {"summary": "检查服务是否可用", "version": 1, "signature": "()"}},
    }
    source = (
        f'def {action}():\n    return "pong"\n\n\n'
        f'def register_services(pool):\n    pool.provide("{cid}", {action})\n\n\n'
        f"def __drifox_health__():\n    return callable({action})\n"
    )
    files = {"services/__init__.py": source}
    if template in ("process", "scoped", "wasi"):
        process = {"actions": [action], "lazy": True, "idle_timeout_ms": 30000, "restart_limit": 2}
        if template in ("scoped", "wasi"):
            process["sandbox"] = template
        manifest["service_process"] = process
    return manifest, files, cid


def show_first_call(args, report, prefix):
    """仅显示调用示例，不查找或执行解释器，也不授予持久权限。"""
    import shlex
    import sys

    action = report["service"].rsplit(":", 1)[1]
    command = [*prefix, "run", str(report["path"]), action]
    if getattr(args, "use", None):
        command.extend(("--with-deps", "--use-path"))
    if args.template in DATA_TEMPLATES:
        command.extend(("--args", "[[1,2,3]]"))
    if sys.platform == "win32":
        line = "& " + " ".join("'" + part.replace("'", "''") + "'" for part in command)
        node = "(Get-Command node.exe).Source"
    else:
        line = shlex.join(command)
        node = '"$(command -v node)"'
    if args.template in NODE_TEMPLATES:
        if args.template in TYPESCRIPT_TEMPLATES:
            print("TypeScript 通过 Zero stdio 直接调用，请使用支持 .mts 类型擦除的可信 Node.js（建议 24+）")
        else:
            print("确认本机 Node.js 可信后，可用以下命令调用一次")
        line += " --runtime " + node
    elif args.template == "swift":
        print("确认本机 Swift 解释器可信后，可用以下命令调用一次")
        line += " --runtime " + (
            "(Get-Command swift.exe).Source" if sys.platform == "win32" else '"$(command -v swift)"'
        )
    else:
        print("试运行")
    print(line)


LANGUAGES = {"python": "service", "javascript": "node", "typescript": "typescript", "swift": "swift"}


def add_template_options(parser, *, extra=()):
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--template", choices=(*SERVICE_TEMPLATES, *extra), default="service")
    group.add_argument("--lang", choices=LANGUAGES, help="指定服务语言，默认 Python")
    parser.add_argument("--action", dest="service_action", help="服务操作名，例如 read_weather")
    parser.add_argument(
        "--use",
        action="append",
        default=[],
        metavar="PLUGIN:ACTION",
        help="生成 Python 组合服务，按顺序调用指定服务。frontend 模板只绑定一个入口",
    )


def _compose(manifest, files, cid, steps):
    from ..capabilities.catalog import service_owner

    calls = []
    owners = {}
    for step in steps:
        key = f"service.{step}"
        owner = service_owner(key)
        if not owner or owner == manifest["name"]:
            raise ValueError("--use 需要其他插件的 PLUGIN:ACTION，例如 parser:parse")
        calls.append(key)
        owners[owner] = "*"
    inputs = list(dict.fromkeys(calls))
    manifest["dependencies"] = {"plugins": owners}
    manifest["capabilities"].extend(inputs)
    manifest["service_contracts"][cid].update(summary="按顺序组合多个服务", signature="(*args)")
    action = cid.partition(":")[2]
    files["services/__init__.py"] = f'''import inspect

inject = {json.dumps(inputs)}


def apply(ctx):
    steps = [ctx[key] for key in {json.dumps(calls)}]

    async def invoke(*args):
        for step in steps:
            result = step(*args)
            if inspect.isawaitable(result):
                result = await result
            args = (result,)
        return args[0]

    ctx.provide("{action}", invoke)
'''


def write_plugin(path: Path, manifest: dict, files: dict[str, str], result: dict) -> dict:
    """只创建新目录，源码全部写入后再发布清单。"""
    from ..plugin_deps import PLUGIN_NAME_RE

    if not PLUGIN_NAME_RE.fullmatch(path.name) or ".." in path.name or manifest.get("name") != path.name:
        raise ValueError("请用字母或数字开头的插件名创建新目录")
    marker = ".drifox-plugin/plugin.json"
    if marker in files or any(Path(key).anchor or ".." in Path(key).parts for key in files):
        raise ValueError("模板文件必须位于新插件目录内，清单由生成器写入")
    path.mkdir(parents=True, exist_ok=False)
    for filename, content in {**files, marker: json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"}.items():
        target = path / filename
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as stream:
            stream.write(content.encode("utf-8"))
    return {"ok": True, "path": str(path), **result}


def create_service(directory: str | Path, template="service", *, action=None, use=()) -> dict:
    """生成普通服务或带精确依赖声明的组合入口。生成时不加载插件。"""
    from ..capabilities.catalog import service_owner

    path = Path(directory).expanduser().absolute()
    name = path.name
    if action is not None and not service_owner(f"service.{name}:{action}"):
        raise ValueError("--action 需以小写字母开头，限小写字母、数字和下划线，最长 64 位")
    if template == "frontend":
        if action not in (None, "request"):
            raise ValueError("前端使用固定的 request 操作")
        manifest, files, cid = _frontend_template(name, use)
        return write_plugin(path, manifest, files, {"service": cid, "entry": str(path / "frontend/index.html")})
    if use and template != "service":
        raise ValueError("--use 仅适用于进程内 Python 服务，其他语言可供它调用")
    if template == "swift":
        manifest, files, cid = swift_template(name, action or "ping")
        entry = "services/main.swift"
    elif template in NODE_TEMPLATES:
        manifest, files, cid = node_template(
            name, data=template in DATA_TEMPLATES, action=action, typescript=template in TYPESCRIPT_TEMPLATES
        )
        entry = next(key for key in files if key.startswith("services/actions."))
    elif template in SERVICE_TEMPLATES:
        manifest, files, cid = _service_template(name, template, action or ("run" if use else "ping"))
        entry = "services/__init__.py"
        if use:
            _compose(manifest, files, cid, use)
    else:
        raise ValueError(f"未知服务模板 {template}")
    return write_plugin(path, manifest, files, {"service": cid, "entry": str(path / entry)})


def _frontend_template(name, use):
    from ..capabilities.catalog import service_owner

    if len(use) > 1:
        raise ValueError("前端只绑定一个业务入口，多服务请先生成组合入口")
    manifest, _, cid = _service_template(name, "service", "request")
    manifest["service_contracts"][cid].update(summary="提供前端页面、声明资源和业务调用", signature="(*args)")
    manifest["frontend"] = {"entry": "index.html", "files": ["index.html", "style.css", "app.js"]}
    if use:
        service = "service." + use[0]
        owner = service_owner(service)
        if not owner or owner == name:
            raise ValueError("请用 --use PLUGIN:ACTION 指定其他插件的业务入口")
        manifest["dependencies"] = {"plugins": {owner: "*"}}
        manifest["capabilities"].append(service)
    files = {
        "services/__init__.py": f"""from drifox_zero.frontend import mount

inject = {json.dumps(manifest["capabilities"][1:])}


def apply(ctx):
    mount(ctx, __file__, *inject)
""",
        "frontend/index.html": f"""<!doctype html>
<html lang="zh-CN">
<meta charset="utf-8">
<title>{name}</title>
<link rel="stylesheet" href="style.css">
<h1>{name}</h1>
<p id="status"></p>
<script src="app.js"></script>
</html>
""",
        "frontend/style.css": "body { color-scheme: light dark; margin: 3rem; font: 16px system-ui; }\n",
        "frontend/app.js": 'document.getElementById("status").textContent = "Zero 前端插件已就绪"\n',
    }
    return manifest, files, cid
