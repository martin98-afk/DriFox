import Foundation

struct Event: Decodable {
    let at, ms, status: Int
    let route: String
}

func metrics(_ events: [Event]) -> [String: Int] {
    let times = events.map(\.ms).sorted()
    func rank(_ p: Int) -> Int { times[(times.count * p - 1) / 100] }
    let errors = events.filter { $0.status >= 500 || $0.status == 429 }.count
    return ["count": times.count, "errors": errors, "p50": rank(50), "p95": rank(95), "p99": rank(99)]
}

func aggregate(_ events: [Event]) -> [String: Any]? {
    guard !events.isEmpty, events.count <= 10000,
          events.allSatisfy({ (0...4102444799).contains($0.at) && (0...3600000).contains($0.ms)
              && (100...599).contains($0.status) && (1...64).contains($0.route.utf8.count) }),
          let first = events.map(\.at).min(), let last = events.map(\.at).max() else { return nil }
    let routes = Dictionary(grouping: events, by: \.route)
    guard routes.count <= 24 else { return nil }
    let start = first / 60 * 60
    // 每窗为整分钟，一次最多 60 窗。缺测窗口不填零。
    let width = ((last - start) / 3600 + 1) * 60
    func series(_ name: String, _ rows: [Event]) -> [String: Any] {
        let groups = Dictionary(grouping: rows) { ($0.at - start) / width }
        let points = groups.keys.sorted().map { index in
            var point = metrics(groups[index]!)
            point["index"] = index
            return point
        }
        return ["route": name, "total": metrics(rows), "points": points]
    }
    let result = [series("", events)] + routes.keys.sorted().map { series($0, routes[$0]!) }
    return ["start": start, "width": width, "windows": (last - start) / width + 1, "series": result]
}

func handle(_ args: [Any]) -> Any? {
    guard args.count == 1, args[0] is [Any],
          let raw = try? JSONSerialization.data(withJSONObject: args[0]),
          let events = try? JSONDecoder().decode([Event].self, from: raw) else { return nil }
    return aggregate(events)
}

func send(_ id: Int, _ ok: Bool, _ result: Any) {
    guard var data = try? JSONSerialization.data(withJSONObject: [id, ok, result]),
          data.count <= 4 * 1024 * 1024 else { exit(1) }
    data.append(10)
    FileHandle.standardOutput.write(data)
}

send(0, true, ["aggregate"])
while let line = readLine() {
    guard line.utf8.count <= 4 * 1024 * 1024,
          let parts = try? JSONSerialization.jsonObject(with: Data(line.utf8)) as? [Any],
          parts.count == 4, let id = parts[0] as? Int, let op = parts[1] as? String,
          let args = parts[2] as? [Any], let kwargs = parts[3] as? [String: Any] else { exit(1) }
    if !kwargs.isEmpty {
        send(id, false, "InvalidArguments")
    } else if op == "@health" && args.isEmpty {
        send(id, true, true)
    } else if op == "aggregate", let result = handle(args) {
        send(id, true, result)
    } else {
        send(id, false, "InvalidArguments")
    }
}
