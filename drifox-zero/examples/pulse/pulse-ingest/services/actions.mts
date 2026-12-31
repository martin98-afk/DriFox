type Event = { id: string, route: string, at: number, ms: number, status: number }

function valid(row: unknown): row is Event {
  if (!row || typeof row !== "object") return false
  const { id, route, at, ms, status } = row as Event
  return typeof id === "string" && id.length <= 96 && !!id.trim() &&
    typeof route === "string" && /^[\w./:-]{1,64}$/.test(route) &&
    Number.isSafeInteger(at) && at >= 0 && at <= 4102444799 &&
    Number.isSafeInteger(ms) && ms >= 0 && ms <= 3600000 &&
    Number.isInteger(status) && status >= 100 && status <= 599
}

export function normalize(rows: readonly unknown[]) {
  if (!Array.isArray(rows) || rows.length > 10000) throw new RangeError()
  const seen = new Set<string>(), routes = new Set<string>()
  const events: Omit<Event, "id">[] = []
  let invalid = 0, duplicates = 0
  for (const row of rows) {
    if (!valid(row)) { invalid++; continue }
    if (seen.has(row.id)) { duplicates++; continue }
    seen.add(row.id)
    routes.add(row.route)
    if (routes.size > 24) throw new RangeError()
    // 只转发统计必需的字段。请求 ID、正文和附加信息均不进入下游。
    const { route, at, ms, status } = row
    events.push({ route, at, ms, status })
  }
  events.sort((a, b) => a.at - b.at)
  return { events, quality: { input: rows.length, accepted: events.length, invalid, duplicates } }
}
