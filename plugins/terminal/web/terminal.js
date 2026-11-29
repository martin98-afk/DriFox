/* 只在上一批输出完成渲染后拉取下一批，避免长日志淹没渲染进程。 */
// Qt 5.15.2 的 Chromium 83 尚未提供 xterm DOM 渲染器使用的 replaceChildren。
if (!Element.prototype.replaceChildren) {
    Element.prototype.replaceChildren = function (...nodes) {
        this.textContent = "";
        this.append(...nodes);
    };
}

new QWebChannel(qt.webChannelTransport, function (channel) {
    const bridge = channel.objects.terminal;
    const host = document.getElementById("terminal");
    const term = new Terminal({
        cursorBlink: true,
        scrollback: 5000
    });
    const fit = new FitAddon.FitAddon();
    term.loadAddon(fit);
    function applyAppearance() {
        const style = bridge.appearance;
        term.options.fontFamily = JSON.stringify(style.family);
        term.options.fontSize = style.size;
        term.options.theme = { background: style.background, foreground: style.foreground, cursor: style.foreground };
        document.body.classList.toggle("light", !style.dark);
        document.body.style.background = style.background;
    }
    applyAppearance();
    bridge.appearanceChanged.connect(() => {
        applyAppearance();
        fit.fit();
    });
    term.open(host);
    let scrollTimer;
    host.addEventListener("scroll", () => {
        host.classList.add("scrolling");
        clearTimeout(scrollTimer);
        scrollTimer = setTimeout(() => host.classList.remove("scrolling"), 700);
    }, true);
    fit.fit();
    term.onData(text => bridge.input(text));
    term.onResize(size => bridge.resize(size.cols, size.rows));
    bridge.resize(term.cols, term.rows);
    new ResizeObserver(() => {
        if (host.clientWidth && host.clientHeight) fit.fit();
    }).observe(host);
    term.focus();

    let reading = false;
    let pending = false;
    function read() {
        if (reading) {
            pending = true;
            return;
        }
        pending = false;
        reading = true;
        bridge.takeOutput(function (batch) {
            if (batch.finished) {
                term.options.disableStdin = true;
                term.options.cursorBlink = false;
                term.write(batch.text);
            } else if (batch.text) {
                term.write(batch.text, () => {
                    reading = false;
                    read();
                });
            } else {
                reading = false;
                if (pending) read();
            }
        });
    }
    bridge.outputReady.connect(read);
    read();
});
