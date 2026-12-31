/* 只在上一批输出完成渲染后拉取下一批，避免长日志淹没渲染进程。 */
// 滚动条放在 xterm 选区事件范围外，按历史行数定位。
function attachScrollbar(term) {
    const rail = document.getElementById("history");
    const thumb = document.getElementById("thumb");
    let travel = 0;
    let grip = 0;
    let scrollTimer;
    let scrollFrame = null;
    let lastBase = -1, lastY = -1, lastRows = -1;

    function sync() {
        if (scrollFrame !== null) {
            cancelAnimationFrame(scrollFrame);
            scrollFrame = null;
            rail.classList.add("scrolling");
            clearTimeout(scrollTimer);
            scrollTimer = setTimeout(() => rail.classList.remove("scrolling"), 700);
        }
        // 光标和选区重绘不影响历史范围。尺寸变化由 ResizeObserver 单独通知。
        const { baseY, viewportY } = term.buffer.active;
        if (baseY === lastBase && viewportY === lastY && term.rows === lastRows) return;
        lastBase = baseY;
        lastY = viewportY;
        lastRows = term.rows;
        rail.hidden = baseY === 0;
        if (!baseY) {
            travel = 0;
            return;
        }
        const height = rail.clientHeight;
        const size = Math.min(height, Math.max(24, height * term.rows / (baseY + term.rows)));
        travel = height - size;
        thumb.style.height = size + "px";
        thumb.style.top = travel * viewportY / baseY + "px";
        rail.setAttribute("aria-valuemax", baseY);
        rail.setAttribute("aria-valuenow", viewportY);
    }
    function seek(event) {
        if (!travel) return;
        const top = event.clientY - rail.getBoundingClientRect().top - grip;
        term.scrollToLine(Math.round(top / travel * term.buffer.active.baseY));
    }
    rail.onpointerdown = event => {
        if (event.button !== 0) return;
        event.preventDefault();
        sync();
        const rect = thumb.getBoundingClientRect();
        const offset = event.clientY - rect.top;
        grip = offset >= 0 && offset <= rect.height ? offset : rect.height / 2;
        term.focus();
        rail.setPointerCapture(event.pointerId);
        rail.classList.add("dragging");
        seek(event);
    };
    rail.onpointermove = event => {
        if (rail.hasPointerCapture(event.pointerId)) seek(event);
    };
    rail.onlostpointercapture = () => rail.classList.remove("dragging");
    rail.addEventListener("wheel", event => {
        event.preventDefault();
        const lineHeight = rail.clientHeight / term.rows;
        const lines = event.deltaMode === 1 ? event.deltaY :
            event.deltaMode === 2 ? event.deltaY * term.rows : event.deltaY / lineHeight;
        term.scrollLines(Math.sign(lines) * Math.ceil(Math.abs(lines)));
    }, { passive: false });
    rail.onkeydown = event => {
        const delta = { ArrowUp: -1, ArrowDown: 1, PageUp: -term.rows, PageDown: term.rows,
                        Home: -term.buffer.active.baseY, End: term.buffer.active.baseY }[event.key];
        if (delta === undefined) return;
        event.preventDefault();
        term.scrollLines(delta);
    };
    // 同一批输出可能触发多次滚动。优先随 xterm 绘制提交，单独滚动则在下一帧兜底。
    term.onScroll(() => {
        if (scrollFrame === null) scrollFrame = requestAnimationFrame(sync);
    });
    term.onRender(sync);
    term.onResize(sync);
    new ResizeObserver(() => {
        lastRows = -1;
        sync();
    }).observe(rail);
}

function attachTerminal(bridge) {
    const host = document.getElementById("terminal");
    const scrollport = document.getElementById("terminal-scroll");
    const term = new Terminal({
        cursorBlink: true,
        cursorStyle: "bar",
        // 失焦后保持竖线，默认的 outline 会画成空心方块。
        cursorInactiveStyle: "bar",
        scrollback: 5000
    });
    const fit = new FitAddon.FitAddon();
    term.loadAddon(fit);
    // fit 只读父元素的 border-box 宽，会把 #terminal 的左右 padding 算进可用宽，
    // 每次推算多出半列，右端字符被 .xterm 裁掉；这里按内容区实际宽重算。
    function fitToHost() {
        const cell = term._core && term._core._renderService
            ? term._core._renderService.dimensions.css.cell : null;
        if (!cell || !cell.width || !cell.height) {
            fit.fit();
            return;
        }
        const style = getComputedStyle(host);
        // uv 等 CLI 在过窄的 PTY 中会把说明列排成每行一个词。让画布和 PTY 一同保留 60 列。
        const padding = parseFloat(style.paddingLeft) + parseFloat(style.paddingRight);
        host.style.minWidth = Math.ceil(60 * cell.width + padding) + "px";
        const width = host.clientWidth - padding;
        const height = host.clientHeight - parseFloat(style.paddingTop) - parseFloat(style.paddingBottom);
        const cols = Math.max(2, Math.floor(width / cell.width));
        const rows = Math.max(1, Math.floor(height / cell.height));
        if (cols === term.cols && rows === term.rows) return;
        term._core._renderService.clear();
        term.resize(cols, rows);
    }
    function applyAppearance() {
        const style = bridge.appearance;
        // 宿主字体可能是比例字体（macOS 系统 UI 字体），xterm 需要等宽字格。
        const names = style.monospace && style.monospace.length ? style.monospace : [style.family];
        term.options.fontFamily = names.map(name => JSON.stringify(name)).concat("monospace").join(", ");
        // 终端正文比宿主字号收一档，命令行密度更高；下限 10px 保证可读。
        term.options.fontSize = style.terminalFontSize;
        const theme = { background: style.background, foreground: style.foreground, cursor: style.foreground };
        if (!style.dark) {
            // PowerShell 的命令高亮使用 ANSI 亮黄，白底下改用深琥珀色。
            theme.yellow = "#715000";
            theme.brightYellow = "#805a00";
            // xterm 默认选中色是 30% 白，白底上几乎看不出选区；换成半透明蓝。
            theme.selectionBackground = "rgba(0, 122, 255, 0.28)";
            theme.selectionInactiveBackground = "rgba(0, 122, 255, 0.18)";
        }
        term.options.theme = theme;
        // PSReadLine 会分别为命令、参数、数字等指定颜色，按实际背景统一保证可读性。
        term.options.minimumContrastRatio = style.dark ? 1 : 7;
        document.documentElement.style.background = style.background;
        document.body.style.background = style.background;
        document.body.classList.toggle("light", !style.dark);
    }
    applyAppearance();
    bridge.appearanceChanged.connect(() => {
        applyAppearance();
        fitToHost();
    });
    // xterm 的 keypress 路径读取旧式 charCode。Servo 0.8 提供 key，但 charCode 为零。
    host.addEventListener("keypress", event => {
        if (!event.isComposing && event.charCode === 0 && event.key.length === 1) {
            Object.defineProperty(event, "charCode", {value: event.key.charCodeAt(0)});
            // xterm 从 keypress 发送字符，阻止同一字符继续写入隐藏输入框。
            if (!event.ctrlKey && !event.metaKey && !event.altKey) event.preventDefault();
        }
    }, true);
    term.open(host);
    attachScrollbar(term);
    fitToHost();
    bridge.copyRequested.connect(() => bridge.copySelection(term.getSelection()));
    bridge.pasteRequested.connect(text => term.paste(text));
    term.onData(text => bridge.input(text));
    term.onResize(size => bridge.resize(size.cols, size.rows));
    bridge.resize(term.cols, term.rows);
    let fitTimer = 0;
    new ResizeObserver(() => {
        if (!host.clientWidth || !host.clientHeight) return;
        // 拖动分隔条时尺寸连续变化，逐帧 resize 会让 shell 反复中断重排，
        // 正在输出的行会按旧宽度排好后被硬折；合并成一次变更可以避开。
        clearTimeout(fitTimer);
        fitTimer = setTimeout(fitToHost, 120);
    }).observe(scrollport);
    // 输入长命令时跟随光标；翻看历史时让用户自由横向滚动。
    let followInput = false;
    term.onKey(() => { followInput = true; });
    term.onWriteParsed(() => {
        if (!followInput) return;
        followInput = false;
        if (scrollport.scrollWidth <= scrollport.clientWidth) return;
        const cursor = host.querySelector(".xterm-cursor");
        if (cursor) cursor.scrollIntoView({ block: "nearest", inline: "nearest" });
    });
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
}

// 原生宿主可在本地终端文档加载完成后提供传输对象。
let terminalChannel;
function connectTerminal(transport) {
    if (!terminalChannel) {
        terminalChannel = new QWebChannel(transport, channel => attachTerminal(channel.objects.terminal));
    }
}
if (window.qt && qt.webChannelTransport) connectTerminal(qt.webChannelTransport);
