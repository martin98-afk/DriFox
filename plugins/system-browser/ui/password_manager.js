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
  const sendLookup = password => {
    if (!visible(password) || !location.origin || location.origin === "null") return;
    const username = usernameField(formFor(password), password)?.value || "";
    window.__drifoxPasswordLookup = {
      type:"lookup", origin:location.origin, username:String(username).slice(0,512)
    };
  };
  document.addEventListener("focusin", event => {
    if (event.target?.type === "password") sendLookup(event.target);
  }, true);

  const sent = new WeakMap();
  const capture = form => {
    const passwords = passwordFields(form);
    const password = passwords.find(input => input.value) || passwords[0];
    if (!password?.value || !location.origin || location.origin === "null") return;
    if (passwords.length > 1) {
      const values = passwords.map(input => input.value).filter(Boolean);
      if (values.length > 1 && values.some(value => value !== values[0])) return;
    }
    const username = usernameField(form, password)?.value || "";
    if (username.length > 512 || password.value.length > 4096) return;
    const key = username + "\u0000" + password.value;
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
    const target = fieldsWithPassword[0];
    if (!target) return false;
    const root = formFor(target);
    const user = usernameField(root, target);
    const set = (input, value) => {
      const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set;
      if (setter) setter.call(input, value);
      else input.value = value;
      input.dispatchEvent(new Event("input", {bubbles:true}));
      input.dispatchEvent(new Event("change", {bubbles:true}));
    };
    if (user && username) set(user, String(username));
    set(target, String(password));
    return true;
  };
})();
