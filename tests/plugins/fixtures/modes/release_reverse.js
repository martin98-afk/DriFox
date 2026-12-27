// 独立见证程序。逆向求最小峰值及峰值以内的最短距离，最后按动作 ID 正向恢复一条路径。
// 每个状态仅存距离，避免长路径在每个前缀都复制完整的动作列表。
function solve(x) {
    const mask = list => list.reduce((s, j) => s | (1 << j), 0);
    const start = mask(x.initial), goal = mask(x.target), n = 1 << x.modules.length;
    const ram = new Int32Array(n).fill(-1);
    for (let s = 0; s < n; s++) {
        const on = x.modules.filter((m, j) => s & (1 << j));
        const count = v => on.reduce((c, m) => c + Number(m.gives.includes(v)), 0);
        if (x.mutex.some(([i, j]) => s & (1 << i) && s & (1 << j))) continue;
        if (x.keep.some(([v, minimum]) => count(v) < minimum)) continue;
        if (on.some(m => m.needs.some(group => !group.some(v => count(v) > Number(m.gives.includes(v)))))) continue;
        ram[s] = on.reduce((sum, m) => sum + m.mb, 0);
    }
    if (ram[start] < 0 || ram[goal] < 0) return null;
    const actions = x.actions.map(a => ({
        id: a.id, guard: mask(a.guard), rem: mask(a.drop), add: mask(a.add),
        weight: a.ms * (n + 1) + 1,
        extra: a.add.reduce((z, j) => z + x.modules[j].mb, a.extra - a.reuse)
    })).sort((a, b) => a.id - b.id);

    function distances(limit) {
        const costs = new Float64Array(n).fill(Infinity);
        const queue = [];
        function push(s, c) {
            costs[s] = c;
            let i = queue.length;
            while (i > 0) {
                let p = (i - 1) >> 1;
                if (queue[p][1] <= c) break;
                queue[i] = queue[p];
                i = p;
            }
            queue[i] = [s, c];
        }
        push(goal, limit == null ? ram[goal] : 0);
        while (queue.length) {
            const [after, base] = queue[0], tail = queue.pop();
            if (queue.length) {
                let i = 0;
                for (;;) {
                    let k = 2 * i + 1;
                    if (k >= queue.length) break;
                    if (k + 1 < queue.length && queue[k + 1][1] < queue[k][1]) k++;
                    if (queue[k][1] >= tail[1]) break;
                    queue[i] = queue[k]; i = k;
                }
                queue[i] = tail;
            }
            if (base !== costs[after]) continue;
            if (after === start) break;
            for (const a of actions) {
                if ((after & a.add) !== a.add || after & a.rem) continue;
                const prev = after ^ a.add ^ a.rem;
                if (ram[prev] < 0 || (prev & a.guard) !== a.guard) continue;
                const peak = Math.max(ram[prev], ram[after], ram[prev] + a.extra);
                if (limit != null && peak > limit) continue;
                const value = limit == null ? Math.max(base, peak) : base + a.weight;
                if (value < costs[prev]) push(prev, value);
            }
        }
        return costs;
    }
    const peak = distances(null)[start];
    if (!Number.isFinite(peak)) return null;
    // 正耗时意味着最优路径无环，步数小于状态数，使用 n + 1 进制编码 (ms, 步数)。
    const d = distances(peak), steps = [];
    let state = start;
    while (state !== goal) {
        let changed = false;
        for (const a of actions) {
            if ((state & a.rem) !== a.rem || (state & a.guard) !== a.guard || state & a.add) continue;
            const next = state ^ a.add ^ a.rem;
            if (ram[next] < 0 || Math.max(ram[next], ram[state] + a.extra) > peak) continue;
            if (d[next] + a.weight !== d[state]) continue;
            steps.push(a.id); state = next; changed = true; break;
        }
        if (!changed) throw Error("cannot restore path");
    }
    return [peak, Math.floor(d[start] / (n + 1)), steps];
}
