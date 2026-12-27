// 此文件由制作工具加入，只连接当前插件的会话，不将宿主对象暴露给网页。
(() => {
  const box = document.getElementById("frontInput");
  const drafts = new Map();
  let current = "", pending = false, running = false;
  function warn(text) {
    let banner = document.getElementById("frontError");
    if (!banner) {
      banner = document.createElement("div");
      banner.style.cssText = "position:fixed;left:8px;top:8px;z-index:9999;background:#8b2426;color:white;padding:10px";
      document.body.appendChild(banner);
    }
    banner.textContent = text;
    banner.hidden = !text;
  }
  new QWebChannel(qt.webChannelTransport, channel => {
    const link = channel.objects.desktop;
    const action = (op, id = current, text = "") => link.action(op, id, text);
    link.changed.connect(raw => {
      const state = JSON.parse(raw);
      if (state.error) {
        pending = false;
        warn(state.error);
        return;
      }
      if (current !== state.id) {
        if (current) drafts.set(current, box.value);
        box.value = drafts.has(state.id) ? drafts.get(state.id) : state.draft;
        current = state.id;
      }
      if (state.sent) {
        if (box.value === state.sent) box.value = "";
        pending = false;
      }
      running = state.running;
      warn("");
      try {
        window.renderChat(state);
        document.documentElement.dataset.frontReady = "1";
      } catch (e) { warn(String(e)); }
    });
    function send() {
      if (!current || running || pending || !box.value.trim()) return;
      pending = true;
      action("send",current,box.value);
    }
    box.addEventListener("keydown", event => {
      if (event.key === "Enter" && !event.shiftKey && !event.isComposing && event.keyCode !== 229) {
        event.preventDefault();
        send();
      }
    });
    document.addEventListener("click", event => {
      const node = event.target.closest("#frontSend,#frontNew,#frontStop,#frontExit,[data-session]");
      if (!node) return;
      if (node.id === "frontExit") action("exit");
      else if (node.id === "frontStop") action("stop");
      else if (node.id === "frontSend") send();
      else if (!pending) action("open", node.dataset.session || "");
    });
    action("ready");
  });
})();