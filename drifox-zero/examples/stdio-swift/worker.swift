import Foundation

// 可执行文件由宿主指定。唯一参数是本代快照里的配置文件路径。
struct Config: Decodable {
    let message: String
}

guard CommandLine.arguments.count == 2,
      let file = FileHandle(forReadingAtPath: CommandLine.arguments[1]),
      let data = try? file.read(upToCount: 65537), data.count <= 65536,
      let config = try? JSONDecoder().decode(Config.self, from: data),
      !config.message.isEmpty else { exit(1) }
try? file.close()

// 标准输出只写协议。每次直接写入管道，避免缓冲导致宿主等待。
func reply(_ id: Int, _ ok: Bool, _ result: Any) {
    guard var line = try? JSONSerialization.data(withJSONObject: [id, ok, result]) else { exit(1) }
    line.append(10)
    FileHandle.standardOutput.write(line)
}

reply(0, true, ["ping"])
while let line = readLine() {
    guard line.utf8.count <= 4 * 1024 * 1024,
          let fields = try? JSONSerialization.jsonObject(with: Data(line.utf8)) as? [Any],
          fields.count == 4, let id = fields[0] as? Int, id > 0,
          let action = fields[1] as? String else { exit(1) }
    guard let args = fields[2] as? [Any], args.isEmpty,
          let kwargs = fields[3] as? [String: Any], kwargs.isEmpty else {
        reply(id, false, "InvalidArguments")
        continue
    }
    switch action {
    case "@health": reply(id, true, true)
    case "ping": reply(id, true, config.message)
    default: reply(id, false, "UnknownAction")
    }
}
