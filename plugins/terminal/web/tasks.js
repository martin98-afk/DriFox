/* 后台任务卡片中心：每秒拉一次快照，按 id 复用卡片，避免整表重建闪烁。 */
let bridge = null;
let timer = 0;
let filter = "all";
let pendingStagger = false;
const cards = new Map();

function fmt(seconds) {
    const total = Math.max(0, Math.floor(seconds || 0));
    if (total < 60) return total + "s";
    const m = Math.floor(total / 60);
    const s = total % 60;
    if (m < 60) return m + "m " + (s < 10 ? "0" : "") + s + "s";
    const h = Math.floor(m / 60);
    return h + "h " + (m % 60 < 10 ? "0" : "") + (m % 60) + "m";
}

function createCard() {
    const el = document.createElement("div");
    el.className = "card";

    const row = document.createElement("div");
    row.className = "row";
    const cmd = document.createElement("span");
    cmd.className = "cmd";
    const badge = document.createElement("span");
    badge.className = "badge";
    const time = document.createElement("span");
    time.className = "time";
    row.appendChild(cmd);
    row.appendChild(badge);
    row.appendChild(time);

    const meta = document.createElement("div");
    meta.className = "meta";

    const tail = document.createElement("div");
    tail.className = "tail";

    const ops = document.createElement("div");
    ops.className = "ops";
    const replay = document.createElement("button");
    replay.dataset.op = "replay";
    replay.textContent = "回放";
    const action = document.createElement("button");
    action.dataset.op = "stop";
    ops.appendChild(replay);
    ops.appendChild(action);

    el.appendChild(row);
    el.appendChild(meta);
    el.appendChild(tail);
    el.appendChild(ops);
    return { el: el, cmd: cmd, badge: badge, time: time, meta: meta, tail: tail, action: action, data: null };
}

function updateCard(entry, task) {
    entry.data = task;
    const el = entry.el;
    el.dataset.id = task.id;
    el.className = "card" + (task.status === "running" ? " running" : task.failed ? " failed" : task.status === "stopped" ? " stopped" : "");
    entry.cmd.textContent = task.command;
    entry.cmd.title = task.command;
    entry.badge.textContent = task.status === "running" ? "运行中" : task.failed ? "失败" : task.status === "stopped" ? "已停止" : "已退出";
    if (task.status === "running" || task.status === "stopped") {
        entry.time.textContent = fmt(task.elapsed);
        entry.time.className = "time";
    } else {
        entry.time.textContent = "退出码 " + (task.returncode == null ? "?" : task.returncode);
        entry.time.className = "time" + (task.failed ? " danger" : "");
    }
        entry.time.textContent = "退出码 " + (task.returncode == null ? "?" : task.returncode);
    if (task.status !== "running") parts.push(fmt(task.elapsed));
    entry.meta.textContent = parts.join(" · ");
    entry.meta.title = task.cwd;
    entry.tail.textContent = task.tail || "";
    entry.tail.hidden = !task.tail;
    const running = task.status === "running";
    entry.action.dataset.op = running ? "stop" : "forget";
    entry.action.textContent = running ? "终止" : "清理";
    entry.action.className = running ? "danger" : "";
}

function applyFilter() {
    cards.forEach(function (entry) {
        const kind = entry.data && entry.data.status === "running" ? "running" : "done";
        entry.el.hidden = filter !== "all" && filter !== kind;
    });
    document.getElementById("empty").hidden = cards.size > 0;
}

function setFilterCount(name, count) {
    const btn = document.querySelector('#filters button[data-filter="' + name + '"]');
    if (!btn) return;
    const label = { all: "全部", running: "运行中", done: "已结束" }[name];
    btn.textContent = label + " " + count;
}

function render(data) {
    const grid = document.getElementById("grid");
    const tasks = data.tasks || [];
    const seen = new Set();
    let running = 0;
    tasks.forEach(function (task, index) {
        seen.add(task.id);
        if (task.status === "running") running += 1;
        let entry = cards.get(task.id);
        if (!entry) {
            entry = createCard();
            cards.set(task.id, entry);
        }
        updateCard(entry, task);
        const current = grid.children[index];
        if (current !== entry.el) grid.insertBefore(entry.el, current || null);
    });
    cards.forEach(function (entry, id) {
        if (!seen.has(id)) {
            entry.el.remove();
            cards.delete(id);
        }
    });
    setFilterCount("all", tasks.length);
    setFilterCount("running", running);
    setFilterCount("done", tasks.length - running);
    applyFilter();
    if (pendingStagger && tasks.length) {
        pendingStagger = false;
        stagger();
    }
}

function stagger() {
    const list = Array.prototype.slice.call(document.getElementById("grid").children);
    const start = performance.now();
    list.forEach(function (el) {
        el.style.opacity = "0";
        el.style.transform = "translateY(10px)";
    });
    function frame(now) {
        let done = true;
        list.forEach(function (el, i) {
            const t = Math.max(0, Math.min(1, (now - start - i * 60) / 220));
            el.style.opacity = String(t);
            el.style.transform = "translateY(" + (10 * (1 - t)) + "px)";
            if (t < 1) done = false;
        });
        if (done) {
            list.forEach(function (el) {
                el.style.opacity = "";
                el.style.transform = "";
            });
        } else {
            requestAnimationFrame(frame);
        }
    }
    requestAnimationFrame(frame);
}

function refresh() {
    if (!bridge) return;
    bridge.snapshot(function (data) {
        render(data);
    });
}

function setActive(active) {
    if (active) {
        pendingStagger = true;
        refresh();
        if (!timer) timer = setInterval(refresh, 1000);
    } else if (timer) {
        clearInterval(timer);
        timer = 0;
    }
}

function closestCard(node) {
    const grid = document.getElementById("grid");
    while (node && node !== grid) {
        if (node.classList && node.classList.contains("card")) return node;
        node = node.parentElement;
    }
    return null;
}

function attach() {
    const grid = document.getElementById("grid");
    grid.addEventListener("click", function (event) {
        let node = event.target;
        while (node && node !== grid && !(node.tagName === "BUTTON" && node.dataset.op)) {
            node = node.parentElement;
        }
        if (!node || node === grid) return;
        const card = closestCard(node);
        if (!card) return;
        const id = card.dataset.id;
        const op = node.dataset.op;
        if (op === "replay") bridge.replay(id);
        else if (op === "stop") bridge.stop_task(id);
        else if (op === "forget") bridge.forget_task(id);
    });
    document.getElementById("filters").addEventListener("click", function (event) {
        const btn = event.target;
        if (btn.tagName !== "BUTTON") return;
        filter = btn.dataset.filter;
        Array.prototype.forEach.call(btn.parentElement.children, function (other) {
            other.classList.toggle("active", other === btn);
        });
        applyFilter();
    });
    document.getElementById("clear").addEventListener("click", function () {
        bridge.clear_finished();
    });
    document.getElementById("collapse").addEventListener("click", function () {
        bridge.close();
    });
    document.addEventListener("keydown", function (event) {
        if (event.key === "Escape") bridge.close();
    });
}

function applyAppearance() {
    const style = bridge.appearance;
    if (!style) return;
    document.body.classList.toggle("light", !style.dark);
    document.documentElement.style.background = style.background;
    document.body.style.background = style.background;
    const family = style.family || "sans-serif";
    document.body.style.fontFamily = JSON.stringify(family) + ", sans-serif";
    document.body.style.fontSize = (style.size || 13) + "px";
    const names = style.monospace && style.monospace.length ? style.monospace : [family];
    const mono = names.map(function (name) {
        return JSON.stringify(name);
    }).concat("monospace").join(", ");
    document.documentElement.style.setProperty("--mono", mono);
}

let tasksChannel = null;
function connectTasks(transport) {
    if (tasksChannel) return;
    tasksChannel = new QWebChannel(transport, function (channel) {
        bridge = channel.objects.tasks;
        bridge.appearanceChanged.connect(applyAppearance);
        bridge.activeChanged.connect(setActive);
        bridge.stopDone.connect(refresh);
        applyAppearance();
        applyAppearance();
        attach();
        bridge.active(function (on) {
            if (on) setActive(true);
        });
    });
}
if (window.qt && qt.webChannelTransport) connectTasks(qt.webChannelTransport);
