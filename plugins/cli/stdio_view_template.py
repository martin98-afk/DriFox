"""原生视图脚手架。插件目录中仅包含开发者所选语言和清单。"""

from .stdio_template import _MAIN

TEMPLATES = ("typescript-ui", "node-ui", "swift-ui")


def view_template(name, template, title=None):
    swift = template == "swift-ui"
    manifest = {
        "name": name,
        "version": "0.1.0",
        "type": "user",
        "api_version": 2,
        "components": {"ui": True},
        "capabilities": [],
        "ui_worker": {
            "view": "appkit" if swift else "controls",
            "title": title or name,
            "stdio": {"runtime": "swift" if swift else "node", "entry": "main.swift" if swift else "main.mjs"},
            "timeout_ms": 15000 if swift else 5000,
        },
    }
    if swift:
        return manifest, {"ui/main.swift": _SWIFT, "ui/View.swift": _APPKIT}, "ui/View.swift"
    ts = template == "typescript-ui"
    module = "view.mts" if ts else "view.mjs"
    body = _TYPES + _VIEW.replace("ui(message)", "ui(message: Message)") if ts else _VIEW
    return manifest, {"ui/main.mjs": _MAIN.replace("actions.mjs", module), "ui/" + module: body}, "ui/" + module


_TYPES = """type Message = {
  type: "mount" | "event"
  id?: string
  event?: "change" | "submit" | "click"
  state: { name?: string; count?: number }
}

"""

_VIEW = """// 保存此文件即可更新已打开的卡片。相同 ID 和类型的控件会继续使用。
export function ui(message) {
  const { name = "", count = 0 } = message.state
  const total = message.event === "click" || message.event === "submit" ? count + 1 : count
  const patch = {
    greeting: name ? "你好，" + name : "请输入名字",
    count: total,
    result: "已确认 " + total + " 次"
  }
  if (message.type !== "mount") return { patch }
  return {
    defaults: { name: "", count: 0 },
    controls: [
      { id: "title", type: "label", text: "原生界面示例" },
      { id: "name", type: "input", bind: "name", placeholder: "你的名字" },
      { id: "hello", type: "label", bind: "greeting" },
      { id: "confirm", type: "button", text: "确认" },
      { id: "result", type: "label", bind: "result" }
    ],
    patch
  }
}
"""

_SWIFT = r"""import Foundation

// 仅处理业务。保存此文件会试载新进程，现有 AppKit 控件保持原位。
func ui(_ event: [String: Any]) -> [String: Any] {
    let state = event["state"] as? [String: Any] ?? [:]
    let name = state["name"] as? String ?? ""
    let action = event["event"] as? String ?? ""
    let count = (state["count"] as? Int ?? 0) + (["click", "submit"].contains(action) ? 1 : 0)
    return ["patch": [
        "title": "原生界面示例", "button": "确认", "spacing": 12,
        "greeting": name.isEmpty ? "请输入名字" : "你好，" + name,
        "count": count, "result": "已确认 \(count) 次"
    ]]
}

func reply(_ id: Int, _ ok: Bool, _ value: Any) {
    guard var data = try? JSONSerialization.data(withJSONObject: [id, ok, value]) else { exit(1) }
    data.append(10)
    FileHandle.standardOutput.write(data)
}

reply(0, true, ["ui"])
while let line = readLine() {
    guard line.utf8.count <= 4 * 1024 * 1024,
          let parts = try? JSONSerialization.jsonObject(with: Data(line.utf8)) as? [Any],
          parts.count == 4, let seq = parts[0] as? Int, seq > 0,
          let op = parts[1] as? String, let args = parts[2] as? [Any],
          let named = parts[3] as? [String: Any], named.isEmpty else { exit(1) }
    if op == "@health" && args.isEmpty {
        reply(seq, true, true)
    } else if op == "ui", args.count == 1, let message = args.first as? [String: Any] {
        reply(seq, true, ui(message))
    } else {
        reply(seq, false, "InvalidAction")
    }
}
"""

_APPKIT = r"""import AppKit

// AppKit 直接创建视图。所有入口都在主线程执行，业务通过 stdio 异步返回。
public typealias Emit = @convention(c) (UnsafeRawPointer?, Int) -> Void

final class Panel: NSView, NSTextFieldDelegate {
    var emit: Emit?
    let title = NSTextField(labelWithString: "")
    let stack = NSStackView()
    let input = NSTextField(string: "")
    let hello = NSTextField(labelWithString: "")
    let result = NSTextField(labelWithString: "")
    let confirm = NSButton(title: "确认", target: nil, action: nil)

    init(_ send: @escaping Emit) {
        super.init(frame: NSRect(x: 0, y: 0, width: 320, height: 360))
        emit = send
        input.identifier = .init("name")
        input.placeholderString = "你的名字"
        input.delegate = self
        input.target = self
        input.action = #selector(submit)
        for notification in [Notification.Name.NSUndoManagerDidUndoChange, .NSUndoManagerDidRedoChange] {
            NotificationCenter.default.addObserver(self, selector: #selector(historyChanged(_:)), name: notification, object: nil)
        }
        confirm.target = self
        confirm.action = #selector(click)
        title.font = .boldSystemFont(ofSize: 18)
        for view in [title, input, hello, confirm, result] { stack.addArrangedSubview(view) }
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 12
        stack.translatesAutoresizingMaskIntoConstraints = false
        addSubview(stack)
        NSLayoutConstraint.activate([
            stack.leadingAnchor.constraint(equalTo: leadingAnchor, constant: 12),
            stack.trailingAnchor.constraint(equalTo: trailingAnchor, constant: -12),
            stack.topAnchor.constraint(equalTo: topAnchor, constant: 16),
            input.widthAnchor.constraint(equalTo: stack.widthAnchor)
        ])
    }

    required init?(coder: NSCoder) { return nil }

    func send(_ id: String, _ event: String) {
        let name = input.currentEditor()?.string ?? input.stringValue
        let message: [String: Any] = ["id": id, "event": event, "patch": ["name": name]]
        guard let data = try? JSONSerialization.data(withJSONObject: message) else { return }
        data.withUnsafeBytes { emit?($0.baseAddress, data.count) }
    }

    @objc func historyChanged(_ note: Notification) {
        guard let editor = input.currentEditor(), let manager = note.object as? UndoManager,
              editor.undoManager === manager else { return }
        send("name", "change")
    }

    func controlTextDidBeginEditing(_ note: Notification) {
        (input.currentEditor() as? NSTextView)?.allowsUndo = true
    }
    func controlTextDidChange(_ note: Notification) { send("name", "change") }
    @objc func submit() { send("name", "submit") }
    @objc func click() { send("confirm", "click") }

    func apply(_ patch: [String: Any]) {
        if let text = patch["title"] as? String { title.stringValue = text }
        if let text = patch["button"] as? String { confirm.title = text }
        if let gap = patch["spacing"] as? Int { stack.spacing = CGFloat(min(64, max(0, gap))) }
        if let name = patch["name"] as? String, input.stringValue != name { input.stringValue = name }
        if let text = patch["greeting"] as? String { hello.stringValue = text }
        if let text = patch["result"] as? String { result.stringValue = text }
    }
}

@_cdecl("drifox_create_v1")
public func create(_ send: @escaping Emit) -> UnsafeMutableRawPointer {
    return Unmanaged.passRetained(Panel(send)).toOpaque()
}

@_cdecl("drifox_patch_v1")
public func patch(_ pointer: UnsafeMutableRawPointer, _ bytes: UnsafeRawPointer, _ length: Int) -> Int32 {
    guard let values = try? JSONSerialization.jsonObject(with: Data(bytes: bytes, count: length))
        as? [String: Any] else { return 0 }
    Unmanaged<Panel>.fromOpaque(pointer).takeUnretainedValue().apply(values)
    return 1
}

@_cdecl("drifox_release_v1")
public func releaseView(_ pointer: UnsafeMutableRawPointer) {
    let panel = Unmanaged<Panel>.fromOpaque(pointer).takeRetainedValue()
    panel.emit = nil
    panel.input.delegate = nil
    NotificationCenter.default.removeObserver(panel)
}
"""


def probe(path, manifest):
    """开发者命令只执行进程协议，不加载第三方二进制到 CLI。"""
    from drifox_zero.loaders._stdio_service import StdioLifetime
    from drifox_zero.loaders.stdio_ui import ViewProcess, ViewSpec, bindings

    spec = ViewSpec.parse(manifest)
    lifetime = StdioLifetime()
    try:
        state = {}
        for _ in range(2):
            process = ViewProcess(path, path.name, spec, lifetime)
            try:
                reply = process.send({"type": "mount", "state": state})
                state = bindings(reply.get("defaults", {}) | state | reply.get("patch", {}))
            finally:
                process.close()
    except Exception as exc:
        return {"ok": False, "stage": "ui", "error": type(exc).__name__}
    finally:
        lifetime.close()
    return {
        "ok": True,
        "card": path.name,
        "process": {"runtime": spec.stdio.runtime, "view": spec.view, "generation": 2},
    }


def build_view(path, output):
    """显式编译开发者自己的单文件 Swift 视图。仅返回授权材料，不导入动态库或更改桌面权限。"""
    import hashlib
    import json
    import subprocess
    import sys
    import tempfile
    from pathlib import Path

    from drifox_zero.loaders._source_file import read_manifest_bytes, read_source
    from drifox_zero.loaders.stdio_ui import ViewSpec

    if sys.platform != "darwin":
        raise ValueError("编译 AppKit 视图需要 macOS")
    path = path.resolve(strict=True)
    output = output.expanduser()
    if output.is_symlink():
        raise ValueError("输出文件不能是链接")
    output = output.resolve()
    if output.suffix != ".dylib" or output.is_relative_to(path) or output.exists():
        raise ValueError("请指定插件目录之外的新 .dylib 路径")
    manifest = json.loads(read_manifest_bytes(path / ".drifox-plugin/plugin.json"))
    if ViewSpec.parse(manifest).view != "appkit" or manifest["name"] != path.name:
        raise ValueError("仅支持具备 ui/View.swift 的 AppKit 界面插件")
    source = path / "ui/View.swift"
    content = read_source(source, 2**20 + 1, confined=True, private=True)
    if len(content) > 2**20:
        raise ValueError("模板单文件视图上限为 1 MiB")
    module = "Panel_" + hashlib.sha256(bytes(path) + b"\0" + content).hexdigest()[:20]
    with tempfile.TemporaryDirectory(prefix="drifox-appkit-") as directory:
        lib = Path(directory) / "Panel.dylib"
        try:
            build = subprocess.run(
                ["/usr/bin/swiftc", "-module-name", module, "-emit-library", str(source), "-o", str(lib)],
                cwd=directory,
                capture_output=True,
                timeout=90,
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError("Swift 编译超时") from exc
        if build.returncode:
            raise ValueError(build.stderr.decode("utf-8", "replace")[-1600:] or "Swift 编译失败")
        if read_source(source, 2**20 + 1, confined=True, private=True) != content:
            raise ValueError("编译过程中视图源码已变更，请重试")
        image = read_source(lib, 32 * 1024**2 + 1, private=True)
        if len(image) > 32 * 1024**2:
            raise ValueError("原生视图库最大 32 MiB")
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("xb") as target:
        target.write(image)
    grant = {str(path): {"path": str(output), "sha256": hashlib.sha256(image).hexdigest()}}
    return {"ok": True, "DRIFOX_NATIVE_VIEWS": grant}
