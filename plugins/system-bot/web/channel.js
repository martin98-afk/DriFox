(function () {
  "use strict";
  // Servo 未实现 Web Animations API：设置弹窗 closeDialog 走
  // dialog.animate(...).finished.then(dialog.close)，没有 animate 会抛
  // TypeError 导致弹窗关不掉；getAnimations 缺失也会让列表 morph/抽屉报错。
  // 提供立即完成的动画桩：不播放动画，finished 立刻兑现收尾逻辑。
  (function patchWebAnimations() {
    if (typeof Element.prototype.animate !== "function") {
      Element.prototype.animate = function () {
        return {
          finished: Promise.resolve(),
          ready: Promise.resolve(),
          playState: "finished",
          currentTime: 0,
          id: "",
          cancel() {},
          finish() {},
          play() {},
          pause() {},
          persist() {},
          commitStyles() {},
          addEventListener() {},
          removeEventListener() {},
        };
      };
    }
    if (typeof Element.prototype.getAnimations !== "function") {
      Element.prototype.getAnimations = function () { return []; };
    }
  })();
  // Servo 的绘制缺陷：内联 SVG 若在隐藏祖先（visibility:hidden /
  // display:none）下首次布局并被序列化，缓存里内联着当时的 visibility 等
  // computed 值；祖先变可见后 Servo 不让该 SVG 的序列化缓存失效，图标就
  // 永久按隐藏版绘制。启动容器先 display:none 避开首帧隐藏布局；页面里
  // 任何 SVG 首次真正可见时给节点自身补一个无害的属性变更，触发 Servo 的
  // 序列化缓存失效并重新序列化（不克隆/替换节点，页面持有的 svg 引用、
  // 后续脚本对头像等节点的更新仍作用在同一个节点上）。
  (function patchServoInlineSvgIcons() {
    const nativeAttachShadow = Element.prototype.attachShadow;
    if (typeof nativeAttachShadow !== "function") return;
    Element.prototype.attachShadow = function (init) {
      const root = nativeAttachShadow.call(this, init);
      if (this.id !== "app") return root;
      // Servo may install its overlay before or after panel.js mounts.
      this.setAttribute("data-drifox-scroll-surface", "");
      this.dispatchEvent(new Event("drifox-scroll-surface", { bubbles: true }));
      const refreshed = new WeakSet();
      let pending = false;
      const refreshVisibleSvgs = () => {
        pending = false;
        for (const svg of root.querySelectorAll("svg")) {
          if (refreshed.has(svg)) continue;
          const box = svg.getBoundingClientRect();
          if (box.width <= 0 || box.height <= 0) continue;
          const style = getComputedStyle(svg);
          if (style.display === "none" || style.visibility === "hidden") continue;
          refreshed.add(svg);
          svg.setAttribute("data-drifox-svg-refresh", "1");
        }
      };
      const schedule = () => {
        if (pending) return;
        pending = true;
        Promise.resolve().then(refreshVisibleSvgs);
      };
      new MutationObserver(schedule).observe(root, {
        subtree: true,
        childList: true,
        attributes: true,
        attributeFilter: ["style", "class", "hidden"],
      });
      Promise.resolve().then(() => {
        for (const child of root.children) {
          if (child.tagName !== "DIV" || child.style.visibility !== "hidden") continue;
          child.style.display = "none";
          const observer = new MutationObserver(() => {
            if (child.style.visibility !== "hidden") {
              observer.disconnect();
              child.style.display = "";
              schedule();
            }
          });
          observer.observe(child, { attributes: true, attributeFilter: ["style"] });
        }
      });
      return root;
    };
  })();
  const listeners = new Map();
  let hostPromise = null;

  function emit(name, payload) {
    for (const callback of listeners.get(name) || []) {
      try { callback(payload); } catch (error) { console.error("[DriFox Bot] event callback failed", error); }
    }
  }

  function parse(value) {
    if (typeof value !== "string") return value;
    try { return JSON.parse(value); } catch (_) { return value; }
  }

  function host() {
    if (hostPromise) return hostPromise;
    hostPromise = new Promise((resolve, reject) => {
      if (!window.qt?.webChannelTransport || typeof QWebChannel !== "function") {
        reject(new Error("DriFox 插件桥尚未就绪。"));
        return;
      }
      new QWebChannel(window.qt.webChannelTransport, channel => {
        const bridge = channel.objects.piBot;
        if (!bridge) {
          reject(new Error("DriFox Bot 宿主桥未注册。"));
          return;
        }
        resolve(bridge);
      });
    });
    return hostPromise;
  }

  window.pluginBridge = {
    invoke(name, payload = {}) {
      return host().then(bridge => new Promise((resolve, reject) => {
        const timer = setTimeout(() => reject(new Error("DriFox Bot 宿主请求超时。")), 120000);
        bridge.invoke(JSON.stringify({
          channel: String(name || ""),
          payload: payload && typeof payload === "object" ? payload : {},
        }), raw => {
          clearTimeout(timer);
          const result = parse(raw);
          if (result?.ok) resolve(result.data);
          else reject(new Error(result?.error || "DriFox Bot 请求失败。"));
        });
      }));
    },
    on(name, callback) {
      if (typeof callback !== "function") return;
      if (!listeners.has(name)) listeners.set(name, []);
      listeners.get(name).push(callback);
    },
    off(name, callback) {
      const list = listeners.get(name);
      if (!list) return;
      const index = list.indexOf(callback);
      if (index >= 0) list.splice(index, 1);
    },
  };
  window.__drifoxEmit = emit;
})();
