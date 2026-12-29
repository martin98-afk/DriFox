"""原生视图脚手架。插件目录中仅包含开发者所选语言和清单。"""

from .stdio_template import _MAIN

TEMPLATES = ("typescript-ui", "node-ui", "swift-ui")


def view_template(name, template, title=None):
    swift = template == "swift-ui"
    manifest = {
        "name": name, "version": "0.1.0", "type": "user", "api_version": 2,
        "components": {"ui": True}, "capabilities": [],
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

_SWIFT = r'''import Foundation

// 仅处理业务。保存此文件会试载新进程，现有 AppKit 控件保持原位。
func ui(_ event: [String: Any]) -> [String: Any] {
    let state = event["state"] as? [String: Any] ?? [:]
    let name = state["name"] as? String ?? ""
    let action = event["event"] as? String ?? ""
    let count = (state["count"] as? Int ?? 0) + (["click", "submit"].contains(action) ? 1 : 0)
    return ["patch": [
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
'''

_APPKIT = r'''import AppKit

// AppKit 直接创建视图。所有入口都在主线程执行，业务通过 stdio 异步返回。
public typealias Emit = @convention(c) (UnsafeRawPointer?, Int) -> Void

final class Panel: NSView, NSTextFieldDelegate {
    var emit: Emit?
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
        confirm.target = self
        confirm.action = #selector(click)
        let title = NSTextField(labelWithString: "原生界面示例")
        title.font = .boldSystemFont(ofSize: 18)
        let stack = NSStackView(views: [title, input, hello, confirm, result])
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
        let message: [String: Any] = ["id": id, "event": event, "patch": ["name": input.stringValue]]
        guard let data = try? JSONSerialization.data(withJSONObject: message) else { return }
        data.withUnsafeBytes { emit?($0.baseAddress, data.count) }
    }

    func controlTextDidChange(_ note: Notification) { send("name", "change") }
    @objc func submit() { send("name", "submit") }
    @objc func click() { send("confirm", "click") }

    func apply(_ patch: [String: Any]) {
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
}
'''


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
    return {"ok": True, "card": path.name, "process": {"runtime": spec.stdio.runtime, "view": spec.view, "generation": 2}}
