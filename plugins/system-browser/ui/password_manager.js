(() => {
  "use strict";
  const visible = input => input && !input.disabled && input.type === "password"
    ? input.getClientRects().length > 0
    : false;
  const fields = root => [...(root || document).querySelectorAll("input")];
  const passwordFields = root => fields(root).filter(visible);
  const usernameField = (root, password) => {
    const inputs = fields(root);
    return inputs.find(input => input !== password && String(input.autocomplete || "").toLowerCase() === "username")
      || inputs.find(input => input !== password && /^(email|text|tel)$/i.test(input.type)
        && !input.disabled && input.getClientRects().length);
  };
  const formFor = element => element?.form || element?.closest?.("form") || document;
  const usernameLike = input => input && !input.disabled && input.getClientRects().length > 0
    && (/^(email|text|tel)$/i.test(input.type)
      || String(input.autocomplete || "").toLowerCase() === "username");
  const sendLookup = (password, usernameInput) => {
    if (!visible(password) || !location.origin || location.origin === "null") return;
    const username = (usernameInput || usernameField(formFor(password), password))?.value || "";
    window.__drifoxPasswordLookup = {
      type:"lookup", origin:location.origin, username:String(username).slice(0,512)
    };
  };
  document.addEventListener("focusin", event => {
    const target = event.target;
    if (target?.type === "password") {
      sendLookup(target);
      return;
    }
    if (!usernameLike(target) || !location.origin || location.origin === "null") return;
    const root = formFor(target);
    const passwords = passwordFields(root);
    const password = passwords.find(p => usernameField(root, p) === target) || passwords[0];
    if (password) {
      sendLookup(password, target);
      return;
    }
    // 分步登录：页面暂无可见密码框，但输入框本身像用户名。
    const hint = String(target.autocomplete || "") + " " + String(target.name || "")
      + " " + String(target.id || "") + " " + String(target.placeholder || "");
    if (String(target.autocomplete || "").toLowerCase() === "username"
      || /username|email|account|login|user/i.test(hint)) {
      window.__drifoxPasswordLookup = {
        type:"lookup", origin:location.origin, username:String(target.value || "").slice(0,512)
      };
    }
  }, true);

  const sent = new WeakMap();
  const filled = new Set();
  const looksLikeOtp = (form, password) => {
    const hint = [password.name, password.id, password.placeholder, password.autocomplete]
      .map(value => String(value || "")).join(" ");
    if (/one-time-code|\botp\b|\b2fa\b|captcha|sms.?code|auth.?code|验证码/i.test(hint)) return true;
    const inputs = fields(form).filter(input => input.type !== "hidden"
      && !input.disabled && input.getClientRects().length);
    if (inputs.some(input => /one-time-code/i.test(String(input.autocomplete || "")))) return true;
    if (inputs.filter(input => Number(input.maxLength) === 1).length >= 4) return true;
    return /^\d{4,8}$/.test(password.value) && inputs.length >= 4;
  };
  const capture = form => {
    const passwords = passwordFields(form);
    const password = passwords.find(input => input.value) || passwords[0];
    if (!password?.value || !location.origin || location.origin === "null") return;
    if (looksLikeOtp(form, password)) return;
    if (passwords.length > 1) {
      const values = passwords.map(input => input.value).filter(Boolean);
      if (values.length > 1 && values.some(value => value !== values[0])) return;
    }
    const username = usernameField(form, password)?.value || "";
    if (username.length > 512 || password.value.length > 4096) return;
    const key = username + "\u0000" + password.value;
    if (filled.has(key)) return;
    const previous = sent.get(form);
    if (previous?.key === key && Date.now() - previous.time < 30000) return;
    sent.set(form, {key, time:Date.now()});
    window.__drifoxPasswordCandidate = {
      type:"save", origin:location.origin, username, password:password.value
    };
  };
  document.addEventListener("submit", event => {
    const form = event.target;
    capture(form);
    if (event.defaultPrevented || form.__drifoxResumeSubmit) return;
    event.preventDefault();
    const submitter = event.submitter;
    setTimeout(() => {
      if (!form.isConnected) return;
      if (submitter?.name) {
        const hidden = document.createElement("input");
        hidden.type = "hidden";
        hidden.name = submitter.name;
        hidden.value = submitter.value;
        form.append(hidden);
      }
      HTMLFormElement.prototype.submit.call(form);
    }, 250);
  });
  document.addEventListener("click", event => {
    const button = event.target?.closest?.('button,input[type="submit"],input[type="image"]');
    if (button) {
      const form = formFor(button);
      if (passwordFields(form).length && (
        button.type === "submit" || button.type === "image"
        || /submit|login|log in|sign in|continue|登录|登錄|提交|下一步/i.test(
          (button.innerText || button.value || button.getAttribute("aria-label") || "").trim()
        )
      )) capture(form);
    }
  }, true);
  document.addEventListener("keydown", event => {
    if (event.key === "Enter" && event.target?.type === "password") {
      capture(formFor(event.target));
    }
  }, true);

  window.__drifoxFillCredentials = (username, password) => {
    const fieldsWithPassword = passwordFields(document);
    let target = fieldsWithPassword[0];
    let user;
    if (target) {
      user = usernameField(formFor(target), target);
    } else {
      const inputs = fields(document).filter(input => input.type !== "hidden"
        && !input.disabled && input.getClientRects().length);
      user = inputs.find(input => String(input.autocomplete || "").toLowerCase() === "username")
        || inputs.find(input => usernameLike(input)
          && /username|email|account|login|user/i.test(String(input.name || "") + " "
            + String(input.id || "") + " " + String(input.placeholder || "")));
      if (!user) return false;
    }
    const set = (input, value) => {
      const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set;
      if (setter) setter.call(input, value);
      else input.value = value;
      input.dispatchEvent(new Event("input", {bubbles:true}));
      input.dispatchEvent(new Event("change", {bubbles:true}));
    };
    if (user && username) set(user, String(username));
    if (target) set(target, String(password));
    const key = String(username || "") + "\u0000" + String(password || "");
    filled.add(key);
    return true;
  };
})();
