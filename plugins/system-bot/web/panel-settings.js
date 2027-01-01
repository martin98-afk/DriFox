// PI Bot 0.3.110 renderer, Apache-2.0. DriFox split-pane adaptation. See NOTICE.txt.
// 管理设置、能力、用量、备份、团队模板和任务恢复。
const DriBotSettings = (() => {
  const {
    el, icon, morphHeight, INKS, ACCENT_INKS, isHex, luminance, MAIN_LOOK, avatarImage, download, base64Of
  } = DriBotControls;

  // work-settings.mjs
  var label = (text, control) => {
    const node = el("label", text);
    node.append(control);
    return node;
  };
  var field = (name, type = "text") => {
    const node = el("input");
    node.type = type;
    node.setAttribute("aria-label", name);
    return node;
  };
  function button(text, run2, notice) {
    const b = el("button", text, "soft-button");
    b.type = "button";
    b.onclick = async () => {
      if (b.disabled) return;
      b.disabled = true;
      const prior = b.textContent;
      b.textContent = "正在处理…";
      try {
        await run2();
      } catch (error) {
        notice(error.message || "操作失败，请重试。");
      } finally {
        if (b.isConnected) {
          b.disabled = false;
          b.textContent = prior;
        }
      }
    };
    return b;
  }
  var RUN_LABELS = { admitting: "准备派发", dispatching: "派发中", planning: "管理员规划中", running: "执行中", queued: "排队中", waiting_user: "等待你回答", waiting_approval: "等待审批或交互回答", waiting_teammates: "等待队友", completed: "回合结束，尚未独立验收", failed: "执行失败", error: "发生错误", needs_review: "需要核对", cancelled: "已停止", skipped: "上一轮未结束，已跳过", unknown: "旧记录，结果未知", dispatched: "已派发，结果未知", paused: "已暂停", scheduled: "已安排" };
  async function mountFileWaits({ body, call, getState, notice, isCurrent, refresh, selectChat, editBot, preferredId }) {
    const section2 = el("section", "", "feature-card");
    section2.append(el("h3", "文件条件等待"), el("p", "文件出现，或大小／修改时间改变后，再交给 Bot 执行。等待期间不调用模型；需要 DriFox 保持运行。", "feature-note"));
    body.append(section2);
    const view = await call("team.fileWaits", { action: "list" });
    if (!isCurrent()) return;
    const bots = getState().bots;
    for (const wait of view.waits) {
      const row3 = el("section", "", "feature-card");
      row3.append(el("strong", wait.relative), el("p", { waiting: "正在等待", triggered: "已触发", expired: "已到期", cancelled: "已取消", error: "需要核对" }[wait.status] || wait.status), el("p", wait.task), el("small", "到期：" + new Date(wait.expiresAt).toLocaleString()));
      const owner = bots.find(b => b.id === wait.botId);
      row3.append(el("p", "执行 Bot · " + (owner?.name || "已移除"), "feature-note"));
      if (wait.error) row3.append(el("p", wait.error, "message-error"));
      if (wait.status === "waiting") row3.append(button("取消等待", async () => {
        await call("team.fileWaits", { action: "cancel", id: wait.id });
        notice("等待已取消。");
        await refresh();
      }, notice));
      if (wait.jobId && selectChat) row3.append(button("打开已派发任务", () => selectChat("bot", wait.botId), notice));
      section2.append(row3);
    }
    const form = el("form", "", "feature-form"), target = el("select");
    target.setAttribute("aria-label", "执行条件任务的 Bot");
    for (const bot of bots.filter((b) => b.role !== "Administrator" || b.agentMode === "agent")) {
      const option = el("option", bot.name);
      option.value = bot.id;
      option.selected = bot.id === preferredId;
      target.append(option);
    }
    if (!target.options.length) {
      section2.append(
        el("p", "请新建执行 Bot，或把主机器人的「私聊执行方式」改为「直接执行，不分派」。", "feature-note"),
        button("新建执行 Bot", () => editBot(), notice)
      );
      return;
    }
    const relative = field("工作目录内的相对文件路径");
    relative.placeholder = "例如 outputs/report.txt";
    relative.required = true;
    const kind = el("select");
    kind.setAttribute("aria-label", "文件触发条件");
    for (const [id, name] of [["exists", "文件出现（已存在则下一次检查触发）"], ["changed", "文件大小或修改时间发生变化"]]) {
      const option = el("option", name);
      option.value = id;
      kind.append(option);
    }
    const task = el("textarea");
    task.rows = 3;
    task.required = true;
    task.setAttribute("aria-label", "条件满足后执行的任务");
    const hours = field("多少小时后到期", "number");
    hours.min = 1 / 60;
    hours.max = 720;
    hours.step = "any";
    hours.value = "24";
    const save = el("button", "创建文件等待", "soft-button");
    save.type = "submit";
    const controls = el("div", "", "feature-form");
    const folder = el("p", "", "feature-note");
    folder.style.overflowWrap = "anywhere";
    const fields = [label("相对文件路径", relative), label("触发条件", kind), label("后续任务", task), label("多少小时后到期", hours), save];
    form.append(label("执行 Bot", target), folder, controls);
    function showWorkspace() {
      const bot = bots.find(b => b.id === target.value);
      if (!bot?.workDir) {
        folder.textContent = "文件等待需要固定目录。请先在这个 Bot 的设置中指定工作文件夹。";
        controls.replaceChildren(button("打开 Bot 设置", () => editBot(bot), notice));
      } else {
        folder.textContent = "工作文件夹 · " + bot.workDir;
        controls.replaceChildren(...fields);
      }
    }
    target.onchange = showWorkspace;
    showWorkspace();
    const create = el("details");
    create.append(el("summary", "新建文件等待"), form);
    section2.append(create);
    form.onsubmit = async (event) => {
      event.preventDefault();
      if (save.disabled) return;
      save.disabled = true;
      save.textContent = "正在保存…";
      try {
        await call("team.fileWaits", { action: "create", botId: target.value, relative: relative.value, kind: kind.value, task: task.value, hours: Number(hours.value) });
        notice("文件等待已保存。");
        await refresh();
      } catch (error) {
        notice(error.message || "保存失败。");
      } finally {
        if (save.isConnected) {
          save.disabled = false;
          save.textContent = "创建文件等待";
        }
      }
    };
  }
  function mountTeamTemplates({ body, call, notice, isCurrent, download: download3, update, getState }) {
    const section2 = el("section", "", "feature-card");
    section2.append(el("h3", "团队配置模板"), el("p", "分享角色分工和群结构。此模板与完整个人备份分开；不携带聊天、记忆、密钥或授权。请检查提示词中是否含个人资料。", "feature-note"));
    body.append(section2);
    const preview = el("div", "", "work-template-content");
    preview.setAttribute("aria-live", "polite");
    const render = (value, note) => {
      preview.replaceChildren(el("p", note));
      for (const bot of value.bots || []) preview.append(el("p", bot.name + " · " + (bot.roleLabel || (bot.role === "Administrator" ? "管理员" : "执行成员")) + (bot.skillReferences?.length ? " · 技能参考：" + bot.skillReferences.join("、") : "")));
      const text = el("textarea", "", "work-template-preview");
      text.readOnly = true;
      text.rows = 9;
      text.setAttribute("aria-label", "检查团队模板配置");
      text.value = JSON.stringify(value, null, 2);
      preview.append(text);
    };
    section2.append(button("预览导出团队模板", async () => {
      const result = await call("team.template", { action: "export" });
      if (!isCurrent()) return;
      render(JSON.parse(result.text), result.note);
      preview.append(button("下载已检查的模板", () => download3("DriFox-Bot-团队配置.json", result.text, "application/json"), notice));
    }, notice));
    const file = field("选择团队模板文件", "file");
    file.accept = ".json,application/json";
    section2.append(label("导入模板文件", file), button("读取并预览模板", async () => {
      const selected2 = file.files?.[0];
      if (!selected2) throw Error("请先选择模板 JSON 文件。");
      if (selected2.size > 1024 * 1024) throw Error("团队模板最多 1 MB。");
      const result = await call("team.template", { action: "preview", text: await selected2.text() });
      if (!isCurrent()) return;
      render(result.preview, result.note);
      preview.append(button("确认创建这套团队配置", async () => {
        const saved = await call("team.template", { action: "commit", id: result.id, confirm: true });
        if (!isCurrent()) return;
        preview.replaceChildren(el("p", "已创建 " + saved.bots + " 个 Bot、" + saved.groups + " 个群聊。自动化保持暂停，技能需要在能力库中自行分配。"));
        update?.(await call("team.state"));
        notice("团队配置已导入。");
      }, notice));
    }, notice), preview);
  }

  // settings-ui.mjs
  function soft(text, run2, glyph) {
    const b = el("button", text, "bt-soft bt-soft-sm");
    b.type = "button";
    if (glyph) {
      b.classList.add("bt-with-icon");
      b.prepend(icon(glyph));
    }
    b.onclick = async () => {
      if (b.disabled) return;
      b.disabled = true;
      try {
        await run2?.();
      } catch (error) {
        b.dispatchEvent(new CustomEvent("settings-error", { bubbles: true, detail: error }));
      } finally {
        b.disabled = false;
      }
    };
    return b;
  }
  function row(label5, hint, ...controls) {
    const r = el("div", "", "bt-set-row"), copy2 = el("div", "", "bt-set-copy");
    copy2.append(el("span", label5));
    if (hint) copy2.append(el("span", hint, "bt-set-hint"));
    r.append(copy2);
    if (controls.length) {
      const group = el("div", "", "bt-set-control");
      group.append(...controls);
      r.append(group);
    }
    return r;
  }
  function section(title, ...rows) {
    const s = el("section", "", "bt-set-section"), card2 = el("div", "", "bt-set-card");
    if (title) s.append(el("h3", title));
    card2.append(...rows);
    s.append(card2);
    return s;
  }
  function choose(label5, options, value, change) {
    const s = el("select", "", "bt-select");
    s.setAttribute("aria-label", label5);
    for (const [id, text] of options) {
      const o = el("option", text);
      o.value = id;
      s.append(o);
    }
    s.value = value ?? "";
    if (change) s.onchange = () => change(s.value);
    return s;
  }
  function segments(label5, choices, value, change) {
    const box2 = el("div", "", "pi-settings-segments");
    box2.setAttribute("role", "group");
    box2.setAttribute("aria-label", label5);
    const track = el("span", "", "pi-segment-thumb");
    track.setAttribute("aria-hidden", "true");
    box2.append(track);
    const buttons = [];
    const update = (next) => {
      for (const b of buttons) b.setAttribute("aria-pressed", String(b.dataset.value === next));
    };
    for (const [id, text] of choices) {
      const b = soft(text, async () => {
        await change(id);
        update(id);
      });
      b.dataset.value = id;
      buttons.push(b);
      box2.append(b);
    }
    update(value);
    return box2;
  }
  function href(text, url, glyph) {
    const a = el("a", text, "bt-soft bt-soft-sm bt-about-link");
    a.href = url;
    a.target = "_blank";
    a.rel = "noopener noreferrer";
    if (glyph) a.prepend(icon(glyph));
    return a;
  }
  function textInput(label5, placeholder = "", type = "text") {
    const i = el("input", "", "bt-input");
    i.type = type;
    i.setAttribute("aria-label", label5);
    i.placeholder = placeholder;
    return i;
  }

  // capability-assignment.mjs
  function mountCapabilityAssignment({ body, items, getState, botId, save, isCurrent }) {
    const section2 = el("section", "", "bt-set-section pi-capability-assignment"), card2 = el("div", "", "bt-set-card pi-assignment-card");
    const heading = el("h3", "批量分配能力"), intro = el("p", "勾选多位 Bot 和多项能力，一次保存即可。默认仅添加，不影响它们原有的能力。", "feature-note");
    const grid = el("div", "", "pi-assignment-grid"), botBox = el("fieldset", "", "pi-assignment-options"), skillBox = el("fieldset", "", "pi-assignment-options");
    const selectedBots = new Set(botId ? [botId] : []), selectedSkills = /* @__PURE__ */ new Set(), botInputs = [], skillInputs = [], counts = /* @__PURE__ */ new Map();
    let busy = false, disposed = false;
    function choices(box2, title, allLabel, clearLabel, selectAll, clear) {
      const legend = el("legend", title), tools2 = el("div", "", "pi-selection-tools");
      tools2.append(soft(allLabel, selectAll), soft(clearLabel, clear));
      box2.append(legend, tools2);
    }
    choices(botBox, "选择 Bot", "全选 Bot", "清空 Bot", () => {
      for (const b of botInputs) {
        b.checked = true;
        selectedBots.add(b.value);
      }
      changed();
    }, () => {
      selectedBots.clear();
      for (const b of botInputs) b.checked = false;
      changed();
    });
    choices(skillBox, "选择能力", "全选能力", "清空能力", () => {
      for (const b of skillInputs) {
        b.checked = true;
        selectedSkills.add(b.value);
      }
      changed();
    }, () => {
      selectedSkills.clear();
      for (const b of skillInputs) b.checked = false;
      changed();
    });
    for (const bot of getState().bots) {
      const check = el("input"), row3 = el("label", "", "pi-assignment-option");
      check.type = "checkbox";
      check.value = bot.id;
      check.checked = selectedBots.has(bot.id);
      check.setAttribute("aria-label", "分配给 " + bot.name);
      check.onchange = () => {
        check.checked ? selectedBots.add(bot.id) : selectedBots.delete(bot.id);
        changed();
      };
      row3.append(check, el("span", bot.name));
      if (bot.templateSkillReferences?.length) row3.append(el("small", "模板建议（需自行导入并分配）：" + bot.templateSkillReferences.join("、")));
      botBox.append(row3);
      botInputs.push(check);
    }
    for (const item of items) {
      const check = el("input"), row3 = el("label", "", "pi-assignment-option"), copy2 = el("span", "", "pi-assignment-copy"), count = el("small", "", "pi-assignment-count");
      check.type = "checkbox";
      check.value = item.name;
      check.setAttribute("aria-label", "分配能力 " + (item.label || item.name));
      check.onchange = () => {
        check.checked ? selectedSkills.add(item.name) : selectedSkills.delete(item.name);
        changed();
      };
      copy2.append(el("span", item.label ? item.label + " · " + item.source : item.name), count);
      row3.append(check, copy2);
      skillBox.append(row3);
      skillInputs.push(check);
      counts.set(item.name, count);
    }
    if (!items.length) skillBox.append(el("p", "先添加能力或完成 Skill 导入，再进行分配。", "feature-note"));
    if (!botInputs.length) botBox.append(el("p", "请先创建 Bot。", "feature-note"));
    const mode = choose("能力分配方式", [["add", "添加选中能力"], ["remove", "移除选中能力"]], "add", changed), modeLabel = el("label", "分配方式", "pi-assignment-mode"), summary = el("p", "", "pi-assignment-summary"), actions = el("div", "", "pi-assignment-actions"), status = el("div", "", "pi-inline-status");
    modeLabel.append(mode);
    status.setAttribute("role", "status");
    status.setAttribute("aria-live", "polite");
    status.hidden = true;
    const commit = soft("保存分配", async () => {
      if (busy || !selectedBots.size || !selectedSkills.size) return;
      busy = true;
      lock();
      section2.setAttribute("aria-busy", "true");
      commit.textContent = "正在保存…";
      message("正在保存能力分配，请稍候。", "pending");
      const ids = [...selectedBots], names2 = [...selectedSkills], operation = mode.value;
      try {
        await save({ botIds: ids, names: names2, mode: operation, compact: true });
        if (disposed || !isCurrent()) return;
        refreshCounts();
        commit.textContent = "已保存";
        message("✓ 已保存：" + ids.length + " 位 Bot " + (operation === "remove" ? "移除" : "添加") + "了 " + names2.length + " 项能力，将在下一次任务中使用。", "success");
      } catch (error) {
        if (!disposed && isCurrent()) {
          commit.textContent = "重新保存";
          message("保存失败：" + (error.message || "请重试。"), "error");
        }
      } finally {
        busy = false;
        if (!disposed) {
          section2.removeAttribute("aria-busy");
          lock();
        }
      }
    });
    commit.classList.add("pi-action-primary");
    actions.append(commit, status);
    grid.append(botBox, skillBox);
    card2.append(intro, grid, modeLabel, summary, actions);
    section2.append(heading, card2);
    body.append(section2);
    function message(text, kind) {
      status.hidden = false;
      status.textContent = text;
      status.dataset.kind = kind;
      status.setAttribute("role", kind === "error" ? "alert" : "status");
    }
    function refreshCounts() {
      const bots = getState().bots.filter((b) => selectedBots.has(b.id));
      for (const [name, count] of counts) {
        const assigned = bots.filter((b) => (b.capabilities || []).includes(name)).length;
        count.textContent = bots.length ? "已分配给所选 " + assigned + " / " + bots.length + " 位 Bot" : "选择 Bot 后查看分配情况";
      }
    }
    function lock() {
      botBox.disabled = skillBox.disabled = mode.disabled = busy;
      commit.disabled = busy || !selectedBots.size || !selectedSkills.size;
    }
    function changed() {
      if (busy) return;
      status.hidden = true;
      commit.textContent = "保存分配";
      summary.textContent = "已选 " + selectedBots.size + " 位 Bot · " + selectedSkills.size + " 项能力";
      refreshCounts();
      lock();
    }
    changed();
    return { section: section2, refreshCounts, dispose() {
      disposed = true;
    } };
  }

  // speech-conversation-settings.mjs
  function conversationSettings({ section: section2, config, call, onSave }) {
    const panel = el("section", "", "pi-voice-services");
    panel.append(el("h3", "语音对话"), el("p", "语音输入：录完后转写到输入框。语音对话：边录边转写，停顿约 0.8 秒后交给 Bot 回答；朗读时也能直接说话打断，接着聊。所有 Bot 和群聊共用。", "feature-note"));
    const input3 = (label5, value = "", type = "text") => {
      const wrap2 = el("label", label5, "pi-form-field"), n = el("input", "", "bt-input");
      n.type = type;
      n.value = value;
      n.setAttribute("aria-label", label5);
      wrap2.append(n);
      panel.append(wrap2);
      return n;
    };
    const select2 = (label5, options, value) => {
      const n = el("select", "", "bt-input"), wrap2 = el("label", label5, "pi-form-field");
      n.setAttribute("aria-label", label5);
      for (const [id, name] of options) {
        const o = el("option", name);
        o.value = id;
        n.append(o);
      }
      n.value = value;
      wrap2.append(n);
      panel.append(wrap2);
      return n;
    };
    const provider = select2("实时转写服务", [["auto", "自动沿用已保存的实时服务"], ["qwen", "阿里云 · 千问 / Fun-ASR"], ["volcengine", "火山引擎 · 豆包 2.0"]], config.callProvider || "auto");
    const interruption = select2("说话打断", [["speaker", "开启 · 外放时过滤朗读回声"], ["headphones", "开启 · 戴耳机，快速打断"], ["off", "关闭 · 朗读结束后再听"]], config.interruption || "speaker");
    panel.append(el("p", "通话朗读期间会保持麦克风与实时转写连接，云端可能按时长计费。外放模式结合识别内容过滤回声，不等于声学回声消除；音量过大或环境嘈杂时建议戴耳机。暂停或结束通话会停止收音。", "feature-note"));
    const model = select2("阿里云对话实时模型", [["fun-asr-realtime", "Fun-ASR 实时转写（推荐）"], ["qwen3-asr-flash-realtime", "千问实时转写"]], config.callModel || "fun-asr-realtime");
    panel.append(el("p", "先在上方保存对应服务的密钥；语音对话单独使用实时模型，语音输入仍用你选定的默认模型。云端转写一般按音频时长收费。", "feature-note"));
    panel.append(el("h3", "回复朗读"));
    const tts = config.tts || {}, output = select2("朗读服务", [["system", "电脑系统语音（插件不收朗读费用）"], ["custom", "自定义语音合成 API（兼容 OpenAI）"]], tts.provider || "system");
    const voices = select2("系统朗读音色", [["", "自动选择中文 / 英文音色"], ...(window.speechSynthesis?.getVoices?.() || []).map((v) => [v.voiceURI, v.name + " · " + v.lang])], tts.provider === "system" ? tts.voice || "" : "");
    const url = input3("语音合成完整接口", tts.url || "", "url"), ttsModel = input3("朗读模型", tts.model || ""), voice = input3("音色名称", tts.provider === "custom" ? tts.voice || "" : ""), secret = input3("朗读 API Key", "", "password"), ref = input3("朗读密钥名称", tts.keyRef || "STT_TTS");
    url.placeholder = "https://你的服务商/v1/audio/speech";
    ttsModel.placeholder = "填写服务商提供的模型 ID";
    voice.placeholder = "填写服务商提供的音色 ID";
    secret.placeholder = "留空保留已加密保存的密钥";
    const tools2 = el("span", "", "pi-secret-input"), eye = el("button", "", "pi-secret-toggle");
    eye.type = "button";
    eye.setAttribute("aria-label", "显示或隐藏朗读 API Key");
    eye.append(icon("EyeIcon"));
    const wrap = secret.parentElement;
    wrap.classList.add("pi-secret-field");
    secret.before(tools2);
    tools2.append(secret, eye);
    eye.onclick = async () => {
      eye.disabled = true;
      try {
        if (secret.type === "password") {
          if (!secret.value) {
            const r = await call("team.extensions", { action: "speechSecretGet", name: ref.value.trim() });
            secret.value = r.value || "";
          }
          secret.type = "text";
          eye.replaceChildren(icon("EyeOffIcon"));
        } else {
          secret.type = "password";
          eye.replaceChildren(icon("EyeIcon"));
        }
      } catch (e) {
        note.hidden = false;
        note.textContent = "读取朗读密钥失败：" + e.message;
      } finally {
        eye.disabled = false;
      }
    };
    const note = el("p", "兼容 POST /v1/audio/speech，返回 MP3 音频。密钥加密保存在本机。云端更自然的音色通常按文字量计费，并非免费；也可填写本机兼容服务。可用的系统音色取决于本机安装的语音。", "feature-note");
    panel.append(note);
    const sync = () => {
      for (const n of [url, ttsModel, voice, secret, ref]) n.parentElement.hidden = output.value !== "custom";
      tools2.parentElement.hidden = output.value !== "custom";
      note.hidden = output.value !== "custom";
      voices.parentElement.hidden = output.value !== "system";
      model.parentElement.hidden = provider.value === "volcengine";
    };
    output.onchange = provider.onchange = sync;
    sync();
    section2.append(panel);
    const save = el("button", "保存语音对话设置", "soft-button"), status = el("span", "", "feature-note");
    status.setAttribute("role", "status");
    save.type = "button";
    save.onclick = async () => {
      const controls = [...section2.querySelectorAll("input,button,select")];
      controls.forEach((n) => n.disabled = true);
      status.textContent = "正在保存…";
      try {
        await onSave();
        status.textContent = "语音对话与朗读设置已保存；默认语音输入服务保持你的选择。";
      } catch (e) {
        status.textContent = "保存失败：" + e.message;
      } finally {
        controls.forEach((n) => n.disabled = false);
      }
    };
    panel.append(save, status);
    return { async collect() {
      if (output.value === "custom" && secret.value) {
        await call("team.extensions", { action: "speechSecretSet", name: ref.value.trim(), value: secret.value });
        secret.value = "";
        secret.type = "password";
        eye.replaceChildren(icon("EyeIcon"));
      }
      return { interruption: interruption.value, callProvider: provider.value, callModel: model.value, tts: output.value === "custom" ? { provider: "custom", url: url.value.trim(), model: ttsModel.value.trim(), voice: voice.value.trim(), keyRef: ref.value.trim() } : { provider: "system", voice: voices.value } };
    } };
  }

  // speech-settings.mjs
  var services = [
    { id: "qwen", name: "阿里云 · 千问", icon: "QwenIcon", hint: "Fun-ASR 实时转写 · API Key", url: "wss://dashscope.aliyuncs.com/api-ws/v1/inference", model: "fun-asr-realtime" },
    { id: "volcengine", name: "火山引擎", icon: "VolcengineIcon", hint: "豆包流式语音识别模型 2.0", url: "wss://openspeech.bytedance.com/api/v3/sauc/bigmodel_async", model: "豆包流式语音识别模型 2.0" },
    { id: "openai", name: "OpenAI", icon: "OpenAIIcon", hint: "Whisper / 转写模型", url: "https://api.openai.com/v1/audio/transcriptions", model: "whisper-1" },
    { id: "whisper", name: "本地 Whisper", icon: "WhisperIcon", hint: "本机服务 · 可免密", url: "http://127.0.0.1:8000/v1/audio/transcriptions", model: "whisper-1" },
    { id: "custom", name: "自定义服务", icon: "CustomApiIcon", hint: "兼容 OpenAI 转写协议", url: "", model: "whisper-1" }
  ];
  var aliyunModels = [["fun-asr-realtime", "Fun-ASR 实时转写"], ["qwen3-asr-flash-realtime", "千问实时转写"], ["fun-asr-flash-2026-06-15", "Fun-ASR Flash 录音转写"]];
  var keyLinks = { qwen: "https://bailian.console.aliyun.com/model/settings/api-key", volcengine: "https://console.volcengine.com/speech/new/setting/apikeys?projectName=default", openai: "https://platform.openai.com/api-keys" };
  function modelUrl(value, model) {
    const flash = model.startsWith("fun-asr-flash-") && !model.includes("realtime");
    try {
      const u = new URL(value);
      if (u.hostname === "dashscope.aliyuncs.com" || u.hostname === "dashscope-intl.aliyuncs.com" || u.hostname.endsWith(".maas.aliyuncs.com")) {
        u.protocol = flash ? "https:" : "wss:";
        u.pathname = flash ? "/api/v1/services/aigc/multimodal-generation/generation" : model.startsWith("fun-asr") ? "/api-ws/v1/inference" : "/api-ws/v1/realtime";
        u.searchParams.delete("model");
        return u.href;
      }
    } catch {
    }
    return value;
  }
  var field2 = (editor, label5, value = "", placeholder = "", type = "text") => {
    const wrap = el("label", label5, "pi-form-field"), node = el("input", "", "bt-input");
    node.type = type;
    node.value = value;
    node.placeholder = placeholder;
    node.setAttribute("aria-label", label5);
    if (type === "password") node.autocomplete = "new-password";
    wrap.append(node);
    editor.append(wrap);
    return node;
  };
  var labeled = (name, node) => {
    const wrap = el("label", name, "pi-speech-check");
    wrap.append(node);
    return wrap;
  };
  function speechSettings({ body, config = {}, botId, scope, call, onSave }) {
    const section2 = el("section", "", "pi-speech-section"), heading = el("div", "", "pi-section-heading"), grid = el("div", "", "pi-provider-grid"), editor = el("section", "", "pi-provider-editor");
    heading.append(el("h3", "语音转文字"), el("span", "所有 Bot 和群聊共用", "feature-note"));
    section2.append(heading, grid, editor);
    body.append(section2);
    const profiles = structuredClone(config.profiles || {}), draftKeys = /* @__PURE__ */ new Map();
    let selected2 = config.defaultProvider || config.provider || "qwen", defaultChoice = config.defaultProvider || config.provider || selected2, fields = null;
    if (config.url) profiles[config.provider || selected2] = { ...config, profiles: void 0 };
    const value = () => ({ provider: selected2, url: fields.url.value.trim(), model: fields.model.value.trim(), keyRef: fields.keyRef.value.trim(), language: fields.language.value.trim(), enabled: fields.enabled.checked, defaultProvider: defaultChoice, ...selected2 === "volcengine" ? { authMode: fields.authMode.value, appId: fields.appId.value.trim(), resourceId: fields.resourceId.value.trim() } : {} });
    function remember() {
      if (!fields) return;
      profiles[selected2] = value();
      draftKeys.set(selected2, fields.secret.value);
    }
    function show2(id) {
      remember();
      selected2 = id;
      const service = services.find((s) => s.id === id), c = profiles[id] || {};
      editor.replaceChildren();
      editor.append(el("h4", service.name), el("p", id === "volcengine" ? "使用豆包 2.0 流式识别。新版控制台使用 API Key；旧版使用 App ID + Access Token，需开通对应小时版或并发版服务。" : id === "qwen" ? "选择模型后自动匹配实时或录音接口。API Key 需与服务地域一致；测试接口只检测连接与转写流程。" : "使用 audio/transcriptions 接口。录音只在你点击麦克风后开始，每段最多 60 秒。", "feature-note"));
      const migratedUrl = id === "volcengine" && (!c.url || c.url.includes("/api/v3/auc/bigmodel")) ? service.url : id === "qwen" && (!c.url || c.url === "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions") ? service.url : c.url ?? service.url, migratedModel = id === "qwen" && (!c.model || c.model === "qwen3-asr-flash") ? service.model : id === "volcengine" && (!c.model || c.model === "bigmodel") ? service.model : c.model || service.model;
      fields = { url: field2(editor, "完整接口地址", id === "qwen" ? modelUrl(migratedUrl, migratedModel) : migratedUrl), model: field2(editor, "转写模型", migratedModel), secret: field2(editor, id === "volcengine" && c.authMode !== "apiKey" && c.appId ? "Access Token" : "API Key", draftKeys.get(id) || "", "留空保留已加密保存的密钥", "password") };
      if (id === "qwen") {
        const choices = el("div", "", "pi-speech-models");
        choices.setAttribute("aria-label", "阿里云转写模型");
        const refresh = () => {
          for (const button4 of choices.children) {
            const active2 = button4.dataset.model === fields.model.value;
            button4.setAttribute("aria-pressed", String(active2));
            button4.querySelector("small").textContent = active2 ? "当前使用" : "使用此模型";
          }
        };
        for (const [model, title] of aliyunModels) {
          const button4 = el("button", "", "pi-speech-model");
          button4.type = "button";
          button4.dataset.model = model;
          const copy2 = el("span");
          copy2.append(el("strong", title), el("span", model));
          button4.append(copy2, el("small"));
          button4.onclick = () => {
            fields.model.value = model;
            fields.url.value = modelUrl(fields.url.value, model);
            refresh();
          };
          choices.append(button4);
        }
        fields.model.parentElement.before(choices);
        fields.model.oninput = () => {
          fields.url.value = modelUrl(fields.url.value, fields.model.value.trim());
          refresh();
        };
        refresh();
      }
      const secret = fields.secret, secretField = secret.parentElement, labelText = secretField.firstChild, header = el("span", "", "pi-secret-heading"), inputWrap = el("span", "", "pi-secret-input");
      header.append(labelText);
      secretField.prepend(header);
      inputWrap.append(secret);
      secretField.append(inputWrap);
      secretField.classList.add("pi-secret-field");
      if (keyLinks[id]) {
        const link3 = el("a", "点击这里获取密钥", "pi-key-link");
        link3.href = keyLinks[id];
        link3.target = "_blank";
        link3.rel = "noopener noreferrer";
        header.append(link3);
      }
      const tools2 = el("span", "", "pi-secret-tools"), eye = el("button", "", "pi-secret-toggle");
      eye.type = "button";
      eye.setAttribute("aria-label", "显示或隐藏 API Key");
      eye.title = "显示或隐藏已保存密钥";
      eye.append(icon("EyeIcon"));
      const currentFields = fields;
      eye.onclick = async () => {
        eye.disabled = true;
        try {
          if (secret.type === "password") {
            if (!secret.value && currentFields.keyRef?.value) {
              const result = await call(scope === "global" ? "team.extensions" : "team.secret.get", { ...scope === "global" ? { action: "speechSecretGet" } : { botId }, name: currentFields.keyRef.value });
              if (!secret.isConnected) return;
              secret.value = result.value || "";
            }
            secret.type = "text";
            eye.replaceChildren(icon("EyeOffIcon"));
          } else {
            secret.type = "password";
            eye.replaceChildren(icon("EyeIcon"));
          }
        } catch (e) {
          eye.title = "读取密钥失败：" + e.message;
        } finally {
          eye.disabled = false;
        }
      };
      tools2.append(eye);
      inputWrap.append(tools2);
      if (id === "volcengine") {
        const auth = el("select", "", "bt-input"), wrap = el("label", "鉴权方式", "pi-form-field");
        auth.setAttribute("aria-label", "火山鉴权方式");
        for (const [value2, label5] of [["apiKey", "新版控制台 · API Key"], ["legacy", "旧版控制台 · App ID + Access Token"]]) {
          const o = el("option", label5);
          o.value = value2;
          auth.append(o);
        }
        auth.value = c.authMode || (c.appId ? "legacy" : "apiKey");
        wrap.append(auth);
        secretField.before(wrap);
        fields.authMode = auth;
        fields.appId = field2(editor, "App ID", c.appId || "");
        fields.resourceId = field2(editor, "Resource ID", !c.resourceId || c.resourceId === "volc.bigasr.auc_turbo" ? "volc.seedasr.sauc.duration" : c.resourceId);
        const resources = el("div", "", "pi-speech-models");
        resources.setAttribute("aria-label", "火山 2.0 计费方式");
        for (const [resource, label5] of [["volc.seedasr.sauc.duration", "小时版"], ["volc.seedasr.sauc.concurrent", "并发版"]]) {
          const b = el("button", label5, "soft-button");
          b.type = "button";
          b.onclick = () => {
            fields.resourceId.value = resource;
            for (const n of resources.children) n.setAttribute("aria-pressed", String(n === b));
          };
          b.setAttribute("aria-pressed", String(fields.resourceId.value === resource));
          resources.append(b);
        }
        fields.resourceId.parentElement.after(resources);
        const sync = () => {
          fields.appId.parentElement.hidden = auth.value === "apiKey";
          header.firstChild.textContent = auth.value === "apiKey" ? "API Key" : "Access Token";
          secret.setAttribute("aria-label", auth.value === "apiKey" ? "API Key" : "Access Token");
          header.querySelector("a").href = auth.value === "apiKey" ? keyLinks.volcengine : "https://console.volcengine.com/speech/app";
        };
        auth.onchange = sync;
        sync();
      }
      const advanced = el("details"), summary = el("summary", "语言与密钥引用");
      advanced.append(summary);
      editor.append(advanced);
      fields.language = field2(editor, "识别语言", c.language ?? "zh", "留空自动识别");
      fields.keyRef = field2(editor, "密钥名称", c.keyRef || "STT_" + id.toUpperCase(), "加密密钥库中的名称");
      advanced.append(fields.language.parentElement, fields.keyRef.parentElement);
      const toggles = el("div", "", "pi-speech-toggles"), enabled = el("input");
      enabled.type = "checkbox";
      enabled.checked = c.enabled !== false;
      fields.enabled = enabled;
      const defaultBox = el("input");
      defaultBox.type = "radio";
      defaultBox.name = "speech-default";
      defaultBox.checked = defaultChoice === id;
      fields.default = defaultBox;
      defaultBox.onchange = () => {
        if (defaultBox.checked) defaultChoice = id;
      };
      toggles.append(labeled("启用此服务", enabled), labeled("设为默认服务", defaultBox));
      editor.append(toggles);
      const actions = el("div", "", "bt-actions pi-speech-actions"), test = el("button", "测试接口", "soft-button"), save = el("button", "保存并使用此服务", "soft-button pi-speech-save"), status = el("span", config.url ? "已保存配置；修改后请再次保存。" : "尚未保存语音服务。测试成功后，请保存并使用。", "feature-note");
      status.setAttribute("role", "status");
      test.type = save.type = "button";
      test.onclick = async () => {
        test.disabled = true;
        save.disabled = true;
        status.textContent = "正在测试…";
        try {
          const result = await call("team.extensions", { action: "speechTest", botId, scope, config: value(), secret: fields.secret.value });
          status.textContent = "连接成功 · " + result.latencyMs + " ms · " + (result.text || "转写流程已通过（静音测试）") + "。修改尚未保存，请点击“保存并使用此服务”。";
        } catch (e) {
          status.textContent = "测试失败：" + e.message;
        } finally {
          test.disabled = false;
          save.disabled = false;
        }
      };
      save.onclick = async () => {
        test.disabled = save.disabled = true;
        const controls = [...section2.querySelectorAll("input,button,select")];
        controls.forEach((n) => n.disabled = true);
        for (const b of grid.children) b.disabled = true;
        status.textContent = "正在保存…";
        try {
          const speech = await collect({ activate: true });
          await onSave(speech);
          config = structuredClone(speech);
          status.textContent = "已保存，所有 Bot 默认使用 " + service.name + " · " + speech.model + "。";
          secret.type = "password";
          secret.value = "";
          secret.placeholder = "密钥已加密保存，点击眼睛可查看";
          eye.replaceChildren(icon("EyeIcon"));
        } catch (e) {
          status.textContent = "保存失败：" + e.message;
        } finally {
          controls.forEach((n) => n.disabled = false);
          for (const b of grid.children) b.disabled = false;
        }
      };
      actions.append(test, save, status);
      editor.append(actions);
      for (const button4 of grid.children) button4.setAttribute("aria-pressed", String(button4.dataset.provider === id));
    }
    for (const service of services) {
      const button4 = el("button", "", "pi-provider-card"), badge = el("span", "", "pi-provider-badge"), copy2 = el("span", "", "pi-provider-copy");
      button4.type = "button";
      button4.dataset.provider = service.id;
      badge.append(icon(service.icon));
      copy2.append(el("strong", service.name), el("small", service.hint));
      button4.append(badge, copy2, el("span", "✓", "pi-provider-check"));
      button4.onclick = () => show2(service.id);
      grid.append(button4);
    }
    show2(selected2);
    const conversation = conversationSettings({ section: section2, config, call, onSave: async () => {
      const speech = await collect();
      await onSave(speech);
      config = structuredClone(speech);
    } });
    async function collect({ activate = false } = {}) {
      if (activate) {
        defaultChoice = selected2;
        fields.enabled.checked = true;
        fields.default.checked = true;
      }
      remember();
      for (const [provider, secret] of draftKeys) if (secret) {
        const profile = profiles[provider];
        if (!profile.keyRef) throw Error("请填写密钥名称。");
        await call(scope === "global" ? "team.extensions" : "team.secret.set", { ...scope === "global" ? { action: "speechSecretSet" } : { botId }, name: profile.keyRef, value: secret });
        draftKeys.set(provider, "");
        if (provider === selected2) fields.secret.value = "";
      }
      const active2 = profiles[selected2];
      return { ...active2, ...await conversation.collect(), provider: selected2, defaultProvider: defaultChoice, profiles: Object.fromEntries(Object.entries(profiles).filter(([, p]) => p.url)) };
    }
    return { collect };
  }

  // extensions.mjs
  var field3 = (value = "") => {
    const n = el("input");
    n.value = value;
    return n;
  };
  function createExtensions({ body, show: show2, call, getState, notice, download: download3, isCurrent }) {
    let browserTimer, disposed = false;
    const button4 = (name, run2) => {
      const n = el("button", name, "soft-button");
      n.type = "button";
      n.onclick = async () => {
        n.disabled = true;
        try {
          await run2();
        } catch (e) {
          notice(e.message || String(e));
        } finally {
          if (n.isConnected) n.disabled = false;
        }
      };
      return n;
    };
    const info = (text) => body.append(el("p", text, "feature-note"));
    function picker(id) {
      const s = el("select");
      s.setAttribute("aria-label", "Bot");
      for (const b of getState().bots) {
        const o = el("option", b.name);
        o.value = b.id;
        s.append(o);
      }
      if (id) s.value = id;
      return s;
    }
    async function settings(botId) {
      const generation = show2("扩展功能");
      const result = await call("team.extensions", { action: "get" });
      if (!isCurrent(generation)) return;
      const c = result.config;
      const id = getState().bots[0]?.id;
      info("语音转文字统一设置一次，所有 Bot 和群聊共用；新建 Bot 自动沿用。");
      const mic = el("section", "", "pi-microphone-settings");
      mic.append(el("h3", "麦克风设备"), el("p", "可检测输入设备、选择麦克风，并通过音量条测试。设备选择仅保存在本机；Windows 录音直接在 Bot 中进行，无需独立窗口。", "feature-note"), button4("检测与选择麦克风", () => body.dispatchEvent(new CustomEvent("pi-microphone-setup", { bubbles: true }))));
      body.append(mic);
      const speechPane = speechSettings({ body, config: c.speechGlobal || Object.values(c.speech || {})[0] || {}, scope: "global", call, onSave: async (speech) => {
        const saved = await call("team.extensions", { action: "speechSave", scope: "global", config: speech });
        Object.assign(c, saved.config);
        notice("语音设置已保存，所有 Bot 和群聊已使用所选服务。");
      } });
      const auto = el("input");
      auto.type = "checkbox";
      auto.checked = localStorage.getItem("pi-bot.autoread") === "true";
      auto.onchange = () => localStorage.setItem("pi-bot.autoread", String(auto.checked));
      body.append(label("自动朗读新完成的回复（当前设备）", auto));
      info("朗读使用系统语音；输入框右侧可开始语音对话；等待回复、朗读后再继续聆听。");
      body.append(el("h3", "图片 OCR"));
      info("在下方填入只支持文字的模型 key，每行一个。附加图片会缓存，并用 Windows OCR 识别后送给文字模型。视觉模型直接接收原图。Windows 需安装对应语言的 OCR。");
      const textOnly = el("textarea");
      textOnly.rows = 5;
      textOnly.className = "bt-input pi-code-editor";
      textOnly.placeholder = "每行填写一个仅支持文字的模型 key";
      textOnly.value = (c.images.textOnlyModels || []).join("\n");
      textOnly.setAttribute("aria-label", "只支持文字的模型 key");
      body.append(textOnly);
      body.append(el("h3", "命令与密钥环境变量"));
      info("配置一次后，Bot 可通过 run_bot_command 调用，仍需 DriFox 审批。只运行明确授权的 exe，不经过 shell。envRefs 引用当前 Bot 的密钥；DriFox 自带 shell 不受此配置影响。");
      const commands = el("textarea");
      commands.rows = 12;
      commands.className = "bt-input pi-code-editor";
      commands.spellcheck = false;
      commands.setAttribute("aria-label", "授权命令 JSON");
      commands.value = JSON.stringify(c.commands || [], null, 2);
      body.append(commands);
      const sample = el("details"), summary = el("summary", "查看命令配置示例");
      sample.append(summary, el("pre", JSON.stringify({ id: "my-tool", name: "我的工具", command: "C:\\Program Files\\nodejs\\node.exe", args: ["C:\\tools\\task.js"], botIds: [id], envRefs: { API_KEY: "API_TOKEN" }, cwd: "", enabled: false, allowExtraArgs: false, timeoutMs: 3e4 }, null, 2)));
      body.append(sample);
      body.append(el("h3", "本机 Bot API"));
      info("默认关闭，仅供同一电脑上的程序调用。启用后需 Bearer 令牌；浏览器跨站请求不接受。迁移备份后自动停用。");
      const enabled = el("input");
      enabled.type = "checkbox";
      enabled.checked = c.api.enabled;
      const port = field3(String(c.api.port || 0));
      port.type = "number";
      port.min = "0";
      port.max = "65535";
      const owner = picker(c.api.ownerId || id), allowed2 = el("fieldset");
      allowed2.append(el("legend", "API 可访问的 Bot"));
      for (const b of getState().bots) {
        const cb = el("input");
        cb.type = "checkbox";
        cb.value = b.id;
        cb.checked = c.api.botIds.includes(b.id);
        allowed2.append(label(b.name, cb));
      }
      body.append(label("启用本机 API", enabled), label("端口（0 为自动分配）", port), label("令牌所属 Bot", owner), allowed2, el("p", result.api.address ? "正在监听：" + result.api.address : result.api.error || "当前未启动", "feature-note"));
      const token = el("input");
      token.readOnly = true;
      token.type = "password";
      token.autocomplete = "off";
      token.setAttribute("aria-label", "API 令牌");
      body.append(token, button4("生成／更换 API 令牌", async () => {
        const r = await call("team.extensions", { action: "apiToken", botId: owner.value });
        if (!isCurrent(generation)) return;
        token.value = r.token;
        notice("令牌已更换。请复制后保存到调用方。");
      }), button4("复制令牌", async () => {
        if (!token.value) throw Error("请先生成令牌。");
        await window.driCopy(token.value);
        notice("已复制。");
      }));
      body.append(button4("保存扩展设置", async () => {
        let rows;
        try {
          rows = JSON.parse(commands.value);
        } catch {
          throw Error("命令配置不是有效 JSON。");
        }
        const next = { ...c, speech: { ...c.speech }, images: { textOnlyModels: textOnly.value.split(/\r?\n/).map((s) => s.trim()).filter(Boolean) }, commands: rows, api: { enabled: enabled.checked, port: Number(port.value), ownerId: owner.value, botIds: [...allowed2.querySelectorAll("input:checked")].map((n) => n.value) } };
        const speech = await speechPane.collect();
        if (speech.url) next.speechGlobal = speech;
        await call("team.extensions", { action: "save", config: next });
        notice("扩展设置已保存。");
        await settings(id);
      }));
      body.append(el("h3", "检索与诊断"), button4("完整历史检索", history), button4("清理无引用的旧图片缓存", async () => {
        const r = await call("team.extensions", { action: "pruneImages" });
        notice("图片缓存：" + r.files + " 个文件，" + (r.bytes / 1048576).toFixed(1) + " MB。");
      }), button4("导出诊断（不含聊天与密钥）", async () => download3("DriFox-Bot-diagnostics.json", JSON.stringify(await call("team.extensions", { action: "diagnostics" }), null, 2), "application/json")));
    }
    async function history() {
      const generation = show2("完整历史检索");
      const result = await call("team.extensions", { action: "get" });
      if (!isCurrent(generation)) return;
      info("包含插件聊天、归档与已迁入的会话。构建索引不会调用模型；保存在本机。新增内容需重新构建。");
      const status = el("p", "索引：" + result.index.phase + " · " + result.index.count + " 条", "feature-note");
      body.append(status, button4("构建／更新完整索引", async () => {
        await call("team.extensions", { action: "index" });
        poll();
      }), button4("停止构建", async () => {
        await call("team.extensions", { action: "cancelIndex" });
        poll();
      }));
      const query = field3(), results = el("div");
      query.placeholder = "搜索文字，多个词用空格分隔";
      query.setAttribute("aria-label", "完整历史关键词");
      const search = async () => {
        const r = await call("team.extensions", { action: "search", query: query.value });
        if (!isCurrent(generation)) return;
        results.replaceChildren();
        for (const row3 of r.results) {
          const card2 = el("section", "", "feature-card");
          card2.append(el("strong", row3.name + " · " + row3.who), el("small", String(row3.at || "")), el("pre", row3.text));
          if (row3.sessionId) card2.append(button4("打开关联记录", () => call("team.session.open", { sessionId: row3.sessionId })));
          results.append(card2);
        }
        if (!r.results.length) results.append(el("p", "没有匹配记录。"));
      };
      query.onkeydown = (e) => {
        if (e.key === "Enter") {
          e.preventDefault();
          search().catch((e2) => notice(e2.message));
        }
      };
      body.append(query, button4("搜索", search), results);
      async function poll() {
        if (!isCurrent(generation) || disposed) return;
        const r = await call("team.extensions", { action: "get" });
        if (!isCurrent(generation)) return;
        status.textContent = "索引：" + r.index.phase + " · " + r.index.count + " 条 · " + r.index.sessions + " 个会话" + (r.index.errors ? " · " + r.index.errors + " 个会话未能完整读取" : "");
        if (r.index.phase === "indexing") browserTimer = setTimeout(() => poll().catch((e) => notice(e.message)), 1500);
      }
      if (result.index.phase === "indexing") poll().catch((e) => notice(e.message));
    }
    async function browser(bot) {
      show2(bot.name + " · DriFox 浏览器");
      const address = field3("https://");
      address.setAttribute("aria-label", "网页地址");
      const open = button4("在工作台中打开", async () => {
        await call("team.browser", {action:"open",botId:bot.id,url:address.value});
      });
      address.onkeydown = event => {
        if (event.key === "Enter" && !event.isComposing) {
          event.preventDefault();
          open.click();
        }
      };
      body.append(address, open);
      info("浏览器标签页使用你的 DriFox 登录状态。网页内容不会自动发送给智能体。");
      address.focus();
    }
    return { extensions: settings, fullHistory: history, openBrowser: browser, dispose() {
      disposed = true;
      clearTimeout(browserTimer);
    } };
  }

  // skill-import.mjs
  function mountSkillImport({ body, call, isCurrent, onImported, notice }) {
    const section2 = el("section", "", "feature-card skill-import-card"), heading = el("strong", "从本地导入 Skill"), note = el("p", "选择 SKILL.md、Skill 文件夹，或 ZIP / .skill 安装包。预览确认后才会加入共享能力库。"), steps = el("p", "① 选择文件　→　② 确认导入　→　③ 完成", "pi-import-steps"), controls = el("div", "", "skill-import-controls"), status = el("p", "", "pi-import-status"), preview = el("div");
    status.setAttribute("role", "status");
    section2.append(heading, note, steps, controls, status, preview);
    body.append(section2);
    const files = el("input"), folder2 = el("input");
    files.type = folder2.type = "file";
    files.accept = ".md,.zip,.skill";
    folder2.multiple = true;
    folder2.setAttribute("webkitdirectory", "");
    files.hidden = folder2.hidden = true;
    files.setAttribute("aria-label", "选择 Skill 文件或安装包");
    folder2.setAttribute("aria-label", "选择 Skill 文件夹");
    section2.append(files, folder2);
    const button4 = (text, run2) => {
      const b = el("button", text, "soft-button");
      b.type = "button";
      b.onclick = () => Promise.resolve().then(run2).catch((e) => notice(e.message));
      return b;
    };
    async function discardUpload() {
      const id = uploadId;
      uploadId = null;
      if (id) await call("team.skill.import", { action: "cancel", id }).catch(() => {
      });
    }
    let busy = false, cancelled = false, uploadId = null;
    const fileButton = button4("选择文件／安装包", () => files.click()), folderButton = button4("选择文件夹", () => folder2.click()), cancel = button4("取消导入", async () => {
      cancelled = true;
      cancel.hidden = true;
      await discardUpload();
      status.textContent = "已取消导入。";
      section2.dataset.stage = "select";
      preview.replaceChildren();
    });
    cancel.hidden = true;
    controls.append(fileButton, folderButton, cancel);
    section2.dataset.stage = "select";
    async function importSelection(list, directory) {
      if (busy || !list?.length) return;
      busy = true;
      cancelled = false;
      fileButton.disabled = folderButton.disabled = true;
      preview.replaceChildren();
      section2.dataset.stage = "reading";
      status.textContent = "正在读取 Skill…";
      cancel.hidden = false;
      try {
        await discardUpload();
        const selected2 = [...list];
        if (selected2.length > 256 || selected2.reduce((n, f) => n + f.size, 0) > 8 * 1024 * 1024) throw Error("一次导入最多 256 个文件，总大小不超过 8 MB。");
        const zip = !directory && /\.(zip|skill)$/i.test(selected2[0].name), name = directory ? selected2[0].webkitRelativePath.split("/")[0] || "local-skills" : selected2[0].name;
        let text;
        if (zip) text = base64Of(new Uint8Array(await selected2[0].arrayBuffer()));
        else {
          const entries = [];
          for (const file of selected2) entries.push({ path: directory ? file.webkitRelativePath : file.name, data: base64Of(new Uint8Array(await file.arrayBuffer())) });
          text = JSON.stringify(entries);
        }
        if (cancelled || !isCurrent()) return;
        uploadId = (await call("team.skill.import", { action: "begin", format: zip ? "zip" : "files", name })).id;
        for (let offset = 0; offset < text.length; offset += 6e3) {
          if (cancelled || !isCurrent()) {
            await call("team.skill.import", { action: "cancel", id: uploadId }).catch(() => {
            });
            return;
          }
          status.textContent = "正在上传并解析… " + Math.floor(offset / text.length * 100) + "%";
          await call("team.skill.import", { action: "chunk", id: uploadId, offset, chunk: text.slice(offset, offset + 6e3) });
        }
        const parsed = await call("team.skill.import", { action: "preview", id: uploadId });
        if (cancelled || !isCurrent()) {
          await discardUpload();
          return;
        }
        section2.dataset.stage = "preview";
        status.textContent = "待确认：已识别 " + parsed.skills.length + " 个 Skill，尚未导入。";
        preview.append(el("strong", "待导入预览", "pi-import-preview-title"), el("p", "请检查下方内容，再点击“确认导入并加入能力库”完成。", "feature-note"));
        for (const skill of parsed.skills) {
          const row3 = el("section", "", "skill-import-preview");
          row3.append(el("strong", skill.name), el("p", skill.description), el("small", skill.files + " 个文件 · " + skill.characters + " 字符"));
          preview.append(row3);
        }
        const pack = el("input");
        pack.type = "checkbox";
        pack.checked = parsed.canCreatePack;
        const packLabel = el("label", "同时组合成能力包");
        packLabel.prepend(pack);
        const packName = el("input");
        packName.value = name.replace(/\.(zip|skill|md)$/i, "");
        packName.placeholder = "能力包名称（可选）";
        packName.setAttribute("aria-label", "导入能力包名称");
        packName.hidden = !pack.checked;
        pack.onchange = () => packName.hidden = !pack.checked;
        preview.append(packLabel, packName);
        const commit = button4("确认导入并加入能力库（" + parsed.skills.length + " 个）", async () => {
          if (busy) return;
          busy = true;
          commit.disabled = fileButton.disabled = folderButton.disabled = true;
          commit.textContent = "正在导入…";
          cancel.hidden = true;
          section2.dataset.stage = "saving";
          status.textContent = "正在保存 Skill 和资源文件，请稍候…";
          try {
            const r = await call("team.skill.import", { action: "commit", id: uploadId, createPack: pack.checked, packName: packName.value });
            uploadId = null;
            if (!isCurrent()) return;
            await onImported();
            notice("✓ 已成功导入：" + r.imported.map((i) => i.name).join("、") + "。现在可以批量分配给 Bot。");
          } catch (e) {
            if (!uploadId) {
              section2.dataset.stage = "done";
              status.textContent = "导入已完成，但列表刷新失败。请重新打开能力页。";
              commit.textContent = "已导入";
              notice(status.textContent);
            } else {
              section2.dataset.stage = "preview";
              status.textContent = "导入失败：" + e.message;
              notice(e.message);
              commit.textContent = "重试：确认导入并加入能力库";
              commit.disabled = false;
              cancel.hidden = false;
            }
          } finally {
            busy = false;
            fileButton.disabled = folderButton.disabled = false;
          }
        });
        commit.classList.add("pi-action-primary");
        const footer2 = el("div", "", "pi-import-confirm");
        footer2.append(el("span", "预览不代表已导入，确认后才会保存。"), commit);
        preview.append(footer2);
      } catch (error) {
        status.textContent = error.message;
        notice(error.message);
        if (uploadId) await call("team.skill.import", { action: "cancel", id: uploadId }).catch(() => {
        });
        uploadId = null;
        cancel.hidden = true;
      } finally {
        busy = false;
        fileButton.disabled = folderButton.disabled = false;
        files.value = folder2.value = "";
      }
    }
    files.onchange = () => importSelection(files.files, false);
    folder2.onchange = () => importSelection(folder2.files, true);
    return () => {
      cancelled = true;
      void discardUpload();
    };
  }

  // advanced.mjs
  var button2 = (text, run2) => {
    const b = el("button", text, "soft-button");
    b.type = "button";
    b.onclick = async () => {
      if (b.disabled) return;
      b.disabled = true;
      try {
        await run2();
      } finally {
        if (b.isConnected) b.disabled = false;
      }
    };
    return b;
  };
  var field4 = (placeholder, type = "text") => {
    const i = el("input");
    i.placeholder = placeholder;
    i.type = type;
    return i;
  };
  function createAdvanced({ body, show: show2, call, getState, notice, download: download3, isCurrent }) {
    const safe = (run2) => async () => {
      try {
        await run2();
      } catch (error) {
        notice(error.message || "操作失败。");
      }
    };
    const info = (text) => body.append(el("p", text, "feature-note"));
    const bots = (id) => {
      const s = el("select");
      s.setAttribute("aria-label", "选择 Bot");
      for (const b of getState().bots) {
        const o = el("option", b.name);
        o.value = b.id;
        s.append(o);
      }
      if (id) s.value = id;
      return s;
    };
    async function secrets(botId) {
      show2("Bot 密钥管理");
      const target = bots(botId);
      body.append(label("Bot", target));
      target.onchange = safe(() => secrets(target.value));
      const id = target.value, view = await call("team.secrets", { botId: id });
      if (!target.isConnected) return;
      info("密钥仅供此 Bot 的 MCP 环境变量引用，模型工具不会返回明文。由 DriFox 的密钥库保存。");
      if (view.error) info(view.error);
      for (const r of view.requests.filter((r2) => r2.status === "pending")) info("待填写：" + r.name + (r.reason ? " · " + r.reason : ""));
      for (const e of view.entries) {
        const card2 = el("section", "", "feature-card");
        const purpose = field4("例如：用于读取项目仓库");
        purpose.value = e.purpose || "";
        purpose.maxLength = 1e3;
        purpose.setAttribute("aria-label", e.name + " 用途备注");
        card2.append(el("strong", e.name), el("small", " · 已保存"), label("用途备注", purpose), button2("保存用途", safe(async () => {
          await call("team.secret.purpose", { botId: id, name: e.name, purpose: purpose.value });
          notice("用途备注已保存。");
        })), button2("删除密钥", safe(async () => {
          await call("team.secret.delete", { botId: id, name: e.name });
          await secrets(id);
        })));
        body.append(card2);
      }
      const name = field4("例如 API_TOKEN"), value = field4("输入密钥", "password");
      name.setAttribute("aria-label", "密钥名称");
      value.setAttribute("aria-label", "密钥值");
      value.autocomplete = "new-password";
      const save = button2("加密保存密钥", safe(async () => {
        const key = value.value;
        value.value = "";
        await call("team.secret.set", { botId: id, name: name.value.trim(), value: key });
        await secrets(id);
        notice("密钥已加密保存。");
      }));
      save.disabled = !view.available;
      body.append(label("密钥名称", name), label("密钥值", value), save);
      body.append(el("h3", "迁移到另一台电脑"));
      info("先导入团队个人备份，再导入此密钥文件。文件用迁移密码加密；忘记密码无法恢复。不会把密钥写进普通备份。");
      const pass = field4("至少 10 个字符", "password");
      pass.autocomplete = "new-password";
      pass.setAttribute("aria-label", "密钥迁移密码");
      body.append(label("迁移密码", pass), button2("导出加密密钥文件", safe(async () => {
        const password = pass.value;
        pass.value = "";
        const text = await call("team.secret.export", { password });
        download3("DriFox-Bot-secrets-encrypted.json", text, "application/json");
      })));
      const file = field4("", "file");
      file.accept = ".json,application/json";
      file.setAttribute("aria-label", "选择加密密钥文件");
      body.append(label("加密密钥文件", file), button2("导入加密密钥文件", safe(async () => {
        const selected2 = file.files?.[0];
        if (!selected2) throw Error("请选择加密密钥文件。");
        if (selected2.size > 2 * 1024 * 1024) throw Error("文件过大。");
        const password = pass.value;
        pass.value = "";
        const text = await selected2.text(), upload = await call("team.secret.transfer", { action: "begin" });
        try {
          for (let offset = 0; offset < text.length; offset += 6e3) await call("team.secret.transfer", { action: "chunk", id: upload.id, offset, chunk: text.slice(offset, offset + 6e3) });
          await call("team.secret.transfer", { action: "commit", id: upload.id, password });
        } catch (error) {
          await call("team.secret.transfer", { action: "cancel", id: upload.id }).catch(() => {
          });
          throw error;
        }
        await secrets(id);
        notice("密钥已导入本机的 DriFox 密钥库。");
      })));
    }
    async function mcp(botId, editing) {
      const token = show2("Bot MCP 授权");
      const view = await call("team.connectors");
      if (!isCurrent(token)) return;
      info(view.bridge?.note || "按 Bot 授权的本地 MCP 连接器。");
      info("只配置你信任的服务端。启用后可启动本地程序；调用工具可能修改文件或外部系统。env 填非敏感常量，凭据使用 envRefs 引用对应 Bot 的密钥。");
      for (const c of view.bridge?.servers || []) {
        const card2 = el("section", "", "feature-card");
        card2.append(el("strong", c.name), el("p", (c.enabled ? "已启用" : "已停用") + " · " + c.botIds.map((id) => getState().bots.find((b) => b.id === id)?.name || "已移除").join("、")), button2("编辑连接器", safe(() => mcp(botId, c))), button2(c.enabled ? "停用" : "启用", safe(async () => {
          await call("team.mcp.save", { ...c, enabled: !c.enabled });
          await mcp(botId);
        })));
        const remove = button2("删除连接器", safe(async () => {
          if (remove.dataset.confirm !== "yes") {
            remove.dataset.confirm = "yes";
            remove.textContent = "确认删除连接器";
            return;
          }
          await call("team.mcp.delete", { id: c.id });
          await mcp(botId);
        }));
        card2.append(remove);
        for (const id of c.botIds) {
          if (!c.enabled) break;
          if (c.type === "http") card2.append(button2("网页登录 " + (getState().bots.find((b) => b.id === id)?.name || id), safe(async () => {
            const login = await call("team.mcp.login", { botId: id, serverId: c.id });
            if (!isCurrent(token)) return;
            const url = new URL(login.url);
            if (url.protocol !== "https:") throw Error("授权页面必须使用 HTTPS。");
            card2.querySelector(".pi-mcp-login-link")?.remove();
            const link3 = el("a", "打开授权页面 · 在浏览器中完成登录", "pi-mcp-login-link bt-soft bt-soft-sm");
            link3.href = url.href;
            link3.target = "_blank";
            link3.rel = "noopener noreferrer";
            card2.append(link3);
            notice("请打开授权页面，完成后点击“检查工具”验证连接。授权链接 3 分钟内有效。");
          })));
          card2.append(button2("检查 " + (getState().bots.find((b) => b.id === id)?.name || id) + " 的工具", safe(async () => {
            const result = await call("team.mcp.tools", { botId: id, serverId: c.id });
            card2.append(el("pre", JSON.stringify(result, null, 2)));
          })));
        }
        body.append(card2);
      }
      body.append(el("h3", editing?.id ? "编辑配置" : "新增本地 / 远程 MCP 连接器"));
      const config = el("textarea");
      config.rows = 14;
      config.setAttribute("aria-label", "MCP 配置 JSON");
      config.value = JSON.stringify(editing || { name: "本地 MCP", command: "", args: [], cwd: "", env: {}, envRefs: { API_KEY: "API_TOKEN" }, allowedTools: [], enabled: false }, null, 2);
      const targets = el("fieldset");
      targets.append(el("legend", "授权 Bot"));
      for (const b of getState().bots) {
        const c = field4("", "checkbox");
        c.value = b.id;
        c.checked = editing ? editing.botIds.includes(b.id) : b.id === botId;
        targets.append(label(b.name, c));
      }
      info('allowedTools 填工具名称数组；["*"] 授权该服务的全部工具。[] 仅允许建立连接，不授予工具调用。保存后可点击“检查工具”。跨电脑导入的 MCP 默认停用，请检查程序路径和密钥后启用。');
      body.append(config, targets, button2("保存 MCP 配置", safe(async () => {
        let value;
        try {
          value = JSON.parse(config.value);
        } catch {
          throw Error("MCP 配置不是有效 JSON。");
        }
        await call("team.mcp.save", { ...value, botIds: [...targets.querySelectorAll("input:checked")].map((c) => c.value) });
        await mcp(botId);
        notice("MCP 配置与授权已保存。");
      })));
    }
    async function recovery(jobId) {
      const token = show2(jobId ? "核对与恢复" : "任务恢复中心", {single:!!jobId, page:"about"});
      const view = await call("team.recovery", { action: "list", jobId });
      if (!isCurrent(token)) return;
      if (!jobId) info(view.note);
      if (!view.jobs.length) info("没有待核对或可恢复的任务。");
      for (const j of view.jobs) {
        const card2 = el("section", "", "feature-card"), status = el("p"), controls = el("div");
        const outcome = j.needsInput ? "需要关注" : {aborted:"已停止", interrupted:"已中断", error:"执行出错", failed:"失败"}[j.status] || j.status;
        card2.append(el("strong", j.botName + " · " + outcome), el("p", j.task), el("small", j.error || ""), status, controls);
        body.append(card2);
        const refresh = safe(async () => {
          status.textContent = "正在核对…";
          const result = await call("team.recovery", { action: "inspect", jobId: j.id });
          if (!card2.isConnected) return;
          status.textContent = result.note;
          controls.replaceChildren();
          if (result.needsMaterial) {
            controls.append(button2("补充" + result.needsMaterial, () => {
              card2.closest("dialog")?.close();
              window.driFillMaterial(j.roomId, j.task);
            }));
          }
          if (result.reusedMembers?.length) controls.append(el("p", "已交回 · " + result.reusedMembers.join("、"), "dri-reused"));
          if (result.resumeMembers?.length) controls.append(el("p", "待回复 · " + result.resumeMembers.join("、"), "dri-remaining"));
          for (const t of result.tools) controls.append(el("p", t.name + " · " + t.calls + " 次请求 · 失败 " + t.failures + " 次 · 取消 " + t.cancelled + " 次"));
          if (result.result) controls.append(el("pre", result.result, "dri-recovery-output"));
          if (result.inputFound && (result.resultFound && !result.nativeRunning || result.ownRunning)) controls.append(button2(result.nativeRunning ? "接回运行中的任务" : "接回已保存结果", safe(async () => {
            await call("team.recovery", { action: "adopt", jobId: j.id });
            await recovery();
            notice("已接回原任务，没有再次提交。");
          })));
          if (result.canRetry) for (const action of ["continue", "retry"]) {
            if (action === "continue" && jobId && result.resumeCount == null) continue;
            if (action === "continue" && !result.canContinue) continue;
            const label = result.resumeMembers ? "仅请 " + result.resumeCount + " 位成员续答" :
              result.resumeCount === 0 ? "仅重新汇总" : result.resumeCount > 0 ?
              "续做 " + result.resumeCount + " 项并汇总" : "继续未完成步骤";
            const b = button2(action === "continue" ? label : "重新尝试原任务", safe(async () => {
              if (b.dataset.confirm !== "yes") {
                b.dataset.confirm = "yes";
                b.textContent = "已检查原输出，确认" + (action === "continue" ? "继续" : "重试");
                return;
              }
              await call("team.recovery", { action, jobId: j.id, confirm: true });
              if (jobId && isCurrent(token)) card2.closest("dialog")?.close();
              else if (isCurrent(token)) await recovery();
              notice("恢复任务已提交。");
            }));
            b.dataset.recovery = action;
            controls.append(b);
          }
        });
        const events = el("div");
        card2.append(button2("核对执行记录", refresh), button2("执行记录", safe(async () => {
          const result = await call("team.recovery", { action: "history", jobId: j.id });
          if (!card2.isConnected) return;
          events.replaceChildren(el("p", result.note));
          for (const event of result.events) events.append(el("p", new Date(event.at).toLocaleString() + " · " + (event.label || { queued: "排队", launching: "准备执行", running: "执行中", waiting: "等待审批", waiting_teammates: "等待队友", completed: "原生回合结束", error: "执行失败", aborted: "已停止", interrupted: "已中断", needs_review: "需要核对", not_started: "尚未执行", accepted: "派发已接收", admitting: "派发待确认", failed: "派发失败", reply_delivered: "结果已交回" }[event.status] || event.status)));
          if (!result.events.length) events.append(el("p", "暂无保留记录，旧任务不会补造历史。"));
        })), events);
        if (jobId) await refresh();
        if (j.sessionId) card2.append(button2("打开关联对话", safe(() => call("team.session.open", { sessionId: j.sessionId }))));
      }
    }
    return { secrets, mcp, recovery };
  }

  // attention.mjs
  function createAttention({ body, show: show2, call, isCurrent, selectChat, close, notice, recovery }) {
    const action = (label5, run2) => {
      const b = el("button", label5, "soft-button");
      b.type = "button";
      b.onclick = async () => {
        if (b.disabled) return;
        b.disabled = true;
        const prior = b.textContent;
        b.textContent = "正在处理…";
        try {
          await run2();
        } catch (error) {
          notice(error.message || "处理未完成，请重试。");
        } finally {
          if (b.isConnected) {
            b.disabled = false;
            b.textContent = b.dataset.restLabel || prior;
          }
        }
      };
      return b;
    };
    async function open(category = "needs", offset = 0) {
      const ticket = show2("待处理", { page: "attention" }), loading = el("p", "正在读取…");
      loading.setAttribute("role", "status");
      body.append(loading);
      let result;
      try {
        result = await call("team.attention", { category, offset, limit: 20 });
      } catch (error) {
        if (isCurrent(ticket)) {
          loading.textContent = error.message || "读取失败，请重试。";
          body.append(action("重新读取", () => open(category, offset)));
        }
        return;
      }
      if (!isCurrent(ticket)) return;
      body.replaceChildren();
      if (offset && offset >= result.total) return open(category, Math.max(0, Math.floor((result.total - 1) / 20) * 20));
      const tabs = el("div", "", "bt-actions");
      for (const [key, label5] of [["needs", "需要我处理"], ["issues", "运行异常"], ["done", "已完成待查看"]]) {
        const b = action(label5 + " · " + result.counts[key], () => open(key));
        b.setAttribute("aria-pressed", String(key === category));
        tabs.append(b);
      }
      body.append(tabs, el("p", result.note, "feature-note"));
      if (!result.rows.length) body.append(el("p", "当前没有这类项目。", "feature-note"));
      for (const row3 of result.rows) {
        const card2 = el("section", "", "feature-card"), controls = el("div", "", "bt-actions");
        card2.append(el("strong", row3.title), el("p", row3.detail));
        if (row3.at && Number.isFinite(Date.parse(row3.at))) card2.append(el("small", new Date(row3.at).toLocaleString()));
        if (row3.task) card2.append(el("p", row3.task));
        if (row3.botId || row3.roomId) controls.append(action("打开原聊天", () => {
          selectChat(row3.roomId ? "room" : "bot", row3.roomId || row3.botId);
          close();
        }));
        if (row3.sessionId) controls.append(action("打开关联对话", () => call("team.session.open", { sessionId: row3.sessionId })));
        if (["job", "delivery", "batch", "tool_loop", "schedule_run"].includes(row3.kind)) controls.append(action("核对与恢复", () => recovery()));
        if (["completed", "job", "tool_loop", "delivery"].includes(row3.kind)) controls.append(action("工作摘要", async () => {
          const result2 = await call("team.recovery", { action: "receipt", jobId: row3.sourceId });
          if (!card2.isConnected) return;
          card2.querySelector(".work-receipt")?.remove();
          const detail = el("div", "", "work-receipt");
          detail.append(el("p", result2.verification), el("p", "工具调用：" + result2.toolCalls + " 次；保留事件：" + result2.observedEvents + (result2.evidenceLimited ? "（记录有截断）" : "")), el("p", result2.files));
          for (const tool of result2.tools) detail.append(el("p", tool.name + " · " + tool.calls + " 次 · 失败 " + tool.failures + " 次 · 取消 " + (tool.cancelled || 0) + " 次"));
          if (result2.warning) detail.append(el("p", result2.warning.message));
          if (result2.result) {
            const d = el("details");
            d.append(el("summary", "已保存结果（最多最后 12000 字）"), el("pre", result2.result));
            detail.append(d);
          }
          card2.append(detail);
        }));
        if (row3.kind === "tool_loop" && row3.active) controls.append(action("停止此任务", async () => {
          await call("team.job.cancel", { jobId: row3.sourceId });
          notice("已请求停止对应任务。");
          await open(category, offset);
        }));
        if (row3.kind === "store") {
          card2.append(el("p", "当前插件副本：" + row3.localCopy), el("p", "外部副本：" + row3.externalCopy));
          const keep = action("保留当前插件数据", async () => {
            if (keep.dataset.confirm !== "yes") {
              keep.dataset.confirm = "yes";
              keep.dataset.restLabel = "再次点击确认保留";
              notice("请核对数据目录里的双方副本，再次点击以保留当前插件数据；未完成任务会暂停。");
              return;
            }
            const saved = await call("team.attention", { action: "resolve_store", confirm: true });
            notice(saved.note);
            await open("issues");
          });
          controls.append(keep);
        } else if (row3.category !== "needs") controls.append(action("标为已查看", async () => {
          await call("team.attention", { action: "seen", id: row3.id, version: row3.version });
          await open(category, offset);
        }));
        card2.append(controls);
        body.append(card2);
      }
      const pager = el("div", "", "bt-actions");
      if (offset) pager.append(action("上一页", () => open(category, Math.max(0, offset - 20))));
      if (result.next !== null) pager.append(action("下一页", () => open(category, result.next)));
      pager.append(action("刷新", () => open(category, offset)));
      body.append(pager);
    }
    return { open };
  }

  // settings-shell.mjs
  var SETTINGS_PAGES = [["general", "通用", "GearIcon"], ["attention", "待处理", "InfoIcon"], ["bots", "Bot", "PeopleIcon"], ["groups", "群聊", "ChatsIcon"], ["connectors", "连接器", "ConnectorIcon"], ["capabilities", "能力", "PlugIcon"], ["schedules", "定时任务", "ClockIcon"], ["usage", "用量", "GaugeIcon"], ["secrets", "密钥", "KeyIcon"], ["about", "关于 DriFox Bot", "InfoIcon"]];
  function createSettingsShell({ app, onNavigate, onNative, onLeave }) {
    const dialog = el("dialog", "", "feature-dialog bt-settings pi-settings"), nav = el("nav", "", "bt-settings-nav"), main = el("div", "", "bt-settings-main"), head = el("header", "", "bt-settings-head"), title = el("h2"), body = el("div", "", "feature-body bt-settings-scroll bt-settings-page"), back = el("button", "", "bt-icon-btn"), close = el("button", "", "bt-settings-close"), thumb = el("span", "", "bt-thumb");
    dialog.setAttribute("aria-label", "DriFox Bot 设置");
    nav.setAttribute("aria-label", "设置页面");
    thumb.setAttribute("aria-hidden", "true");
    nav.append(thumb);
    nav.dataset.glide = "";
    let route = "general", revision = 0, closeAnimation, disposed = false, depth = 0, enterTimer;
    const buttons = /* @__PURE__ */ new Map();
    for (const [id, label5, glyph] of SETTINGS_PAGES) {
      const b = el("button", label5, "bt-settings-item");
      b.type = "button";
      b.dataset.page = id;
      b.prepend(icon(glyph));
      b.onclick = () => onNavigate(id);
      nav.append(b);
      buttons.set(id, b);
    }
    const native = el("button", "返回编码", "bt-settings-item bt-settings-shell");
    native.type = "button";
    native.prepend(icon("SlidersIcon"));
    native.onclick = () => {
      dialog.close();
      onNative();
    };
    nav.append(native);
    const status = el("div", "", "pi-settings-status");
    status.setAttribute("role", "status");
    status.hidden = true;
    back.type = close.type = "button";
    back.hidden = true;
    back.append(icon("ChevronLeftIcon"));
    close.append(icon("CloseIcon"));
    close.setAttribute("aria-label", "关闭设置");
    close.onclick = closeDialog;
    head.append(back, title);
    main.append(head, status, body);
    dialog.append(nav, main, close);
    app.append(dialog);
    const reduced = () => matchMedia("(prefers-reduced-motion: reduce)").matches;
    function selectRoute(page) {
      route = page;
      dialog.dataset.page = page;
      dialog.toggleAttribute("data-wide", true);
      for (const [id, b] of buttons) id === page ? b.setAttribute("aria-current", "page") : b.removeAttribute("aria-current");
    }
    function show2(name, page = route, options = {}) {
      const nextDepth = options.back ? 1 : 0, move = options.move || (nextDepth > depth ? "in" : nextDepth < depth ? "out" : "up");
      depth = nextDepth;
      revision++;
      closeAnimation?.cancel();
      onLeave?.();
      selectRoute(page);
      dialog.toggleAttribute("data-single", Boolean(options.single));
      dialog.setAttribute("aria-label", options.single ? name : "DriFox Bot 设置");
      close.setAttribute("aria-label", options.single ? "关闭" : "关闭设置");
      title.textContent = name;
      status.hidden = true;
      body.replaceChildren();
      body.scrollTop = 0;
      body.dataset.move = move;
      back.hidden = !options.back;
      back.setAttribute("aria-label", page === "bots" ? "返回 Bot 列表" : page === "groups" ? "返回群聊列表" : "返回");
      back.onclick = options.back;
      if (!dialog.open) {
        dialog.showModal();
        depth = nextDepth;
        dialog.dataset.entering = "";
        clearTimeout(enterTimer);
        enterTimer = setTimeout(() => {
          delete dialog.dataset.entering;
        }, 420);
      }
      return revision;
    }
    function closeDialog() {
      if (!dialog.open) return;
      const ticket = ++revision;
      closeAnimation?.cancel();
      if (reduced()) {
        dialog.close();
        return;
      }
      const center = dialog.hasAttribute("data-single") ? "translate(-50%, -50%) " : "";
      closeAnimation = dialog.animate([
        { opacity: 1, transform: center + "translateY(0) scale(1)", filter: "blur(0)" },
        { opacity: 0, transform: center + "translateY(6px) scale(.975)", filter: "blur(3px)" }
      ], { duration: 160, easing: "cubic-bezier(.4,0,1,1)", fill: "both" });
      closeAnimation.finished.then(() => {
        if (ticket !== revision) return;
        dialog.close();
        closeAnimation.cancel();
        closeAnimation = null;
      }, () => {
      });
    }
    dialog.addEventListener("cancel", (e) => {
      e.preventDefault();
      closeDialog();
    });
    dialog.addEventListener("click", (e) => {
      if (e.target === dialog) {
        const r = dialog.getBoundingClientRect();
        if (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom) closeDialog();
      }
    });
    dialog.addEventListener("close", () => {
      revision++;
      onLeave?.();
    });
    return { dialog, body, title, show: show2, closeDialog, notify(text) {
      status.textContent = text;
      status.hidden = !text;
    }, route: () => route, isOpen: () => dialog.open, dispose() {
      disposed = true;
      clearTimeout(enterTimer);
      revision++;
      closeAnimation?.cancel();
      onLeave?.();
      dialog.remove();
    } };
  }

  // upstream/themes.mjs
  var THEMES = {
    drifox: { label: "跟随 DriFox" },
    deepseek: {
      label: "DeepSeek",
      light: { bg: "#fcfcfc", sidebar: "#f7f7f7", bubble: "#eeeeee", card: "#ffffff", text: "#141414", user: "#070707", userText: "#fcfcfc", accent: "#4d6bfe" },
      dark: { bg: "#141414", sidebar: "#1b1b1b", bubble: "#262626", card: "#1f1f1f", text: "#f2f2f2", user: "#f2f2f2", userText: "#141414", accent: "#5b7bff" }
    },
    mono: {
      label: "Mono",
      light: { bg: "#ffffff", sidebar: "#f9f9f9", bubble: "#f0f0f0", card: "#ffffff", text: "#0d0d0d", user: "#0d0d0d", userText: "#ffffff", accent: "#0d0d0d" },
      dark: { bg: "#0f0f0f", sidebar: "#171717", bubble: "#242424", card: "#1c1c1c", text: "#f4f4f4", user: "#f4f4f4", userText: "#0f0f0f", accent: "#f4f4f4" }
    },
    paper: {
      label: "Paper",
      light: { bg: "#faf9f5", sidebar: "#f3f0e8", bubble: "#ebe7dc", card: "#ffffff", text: "#1f1e1b", user: "#2b2a26", userText: "#faf9f5", accent: "#d97757" },
      dark: { bg: "#1f1e1b", sidebar: "#262521", bubble: "#34322d", card: "#2a2925", text: "#f3f0e8", user: "#f3f0e8", userText: "#1f1e1b", accent: "#e08a6d" }
    },
    moonlight: {
      label: "Moonlight",
      light: { bg: "#f7f9fc", sidebar: "#eef2f8", bubble: "#e5ebf5", card: "#ffffff", text: "#121826", user: "#1e3a8a", userText: "#ffffff", accent: "#1e86ff" },
      dark: { bg: "#0b1020", sidebar: "#10172a", bubble: "#1a2340", card: "#141c33", text: "#e8edf7", user: "#3b6fd8", userText: "#ffffff", accent: "#4f9dff" }
    }
  };

  // usage-label.mjs
  function cacheHitLabel(usage = {}) {
    const input3 = (usage.inputTokens || 0) + (usage.cacheReadTokens || 0) + (usage.cacheWriteTokens || 0);
    if (!usage.cacheReadKnown || input3 <= 0) return null;
    return Math.round((usage.cacheReadTokens || 0) / input3 * 100) + "%";
  }
  function detailUsageLabel(usage) {
    if (!Number.isFinite(usage?.tokens)) return "暂无记录";
    const tokens = usage.tokens >= 1e3 ? (usage.tokens / 1e3).toFixed(1) + "k" : String(usage.tokens), hit = cacheHitLabel(usage);
    let text = tokens + " tok · 缓存命中" + (hit === null ? "未上报" : " " + hit);
    if (Number.isFinite(usage.cost)) text += " · $" + usage.cost.toFixed(4);
    return text;
  }

  // settings-usage.mjs
  var DAY = 864e5;
  var compact = (n) => Number.isFinite(n) ? new Intl.NumberFormat("en", { notation: "compact", maximumFractionDigits: 2 }).format(n) : "—";
  var day = (d) => new Date(d).toLocaleDateString("sv-SE");
  var RANGES = [["1", "24 小时"], ["7", "7 天"], ["30", "30 天"], ["84", "12 周"], ["365", "12 个月"], ["custom", "自定义"]];
  var PALETTE = ["#6a84ff", "#ffb547", "#ff5a7a", "#00b7b0", "#a97efe", "#0aa8d6", "#959595"];
  function createUsagePage({ body, show: show2, call, getState, isCurrent, notice, avatar: avatar2 }) {
    let options = { days: "7" }, by = "bot";
    const cache = /* @__PURE__ */ new Map();
    const color = (key, index = 0) => {
      const bot = getState().bots.find((b) => b.id === key);
      return INKS[bot?.color]?.[0] || (/^#[a-f0-9]{6}$/i.test(bot?.color || "") ? bot.color : PALETTE[Math.max(0, index) % PALETTE.length]);
    };
    async function open(next = {}) {
      options = { ...options, ...next };
      const token = show2("用量", { page: "usage" }), root = el("div", "", "bt-us");
      body.append(root);
      const range = segments("用量时间范围", RANGES, options.days, (id) => open({ ...options, days: id }));
      root.append(range);
      const now = Date.now(), calendarStart = /* @__PURE__ */ new Date(day(now) + "T00:00:00");
      calendarStart.setDate(calendarStart.getDate() - Number(options.days) + 1);
      const fromMs = options.days === "custom" ? (/* @__PURE__ */ new Date((options.from || day(now - 6 * DAY)) + "T00:00:00")).getTime() : options.days === "1" ? now - DAY : calendarStart.getTime(), toMs = options.days === "custom" ? (/* @__PURE__ */ new Date((options.to || day(now)) + "T23:59:59")).getTime() : now;
      if (options.days === "custom") {
        const controls = el("form", "", "pi-usage-dates"), from = el("input"), to = el("input");
        from.type = to.type = "date";
        from.value = options.from || day(now - 6 * DAY);
        to.value = options.to || day(now);
        from.setAttribute("aria-label", "起始日期");
        to.setAttribute("aria-label", "结束日期");
        controls.append(from, el("span", "至"), to, soft("查看", () => open({ ...options, from: from.value, to: to.value })));
        controls.onsubmit = (e) => e.preventDefault();
        root.append(controls);
      }
      const filters = { fromMs, toMs, botId: options.botId || void 0, modelKey: options.modelKey || void 0 }, key = JSON.stringify({ ...filters, fromMs: Math.floor(fromMs / 6e4) * 6e4, toMs: Math.floor(toMs / 6e4) * 6e4 }), cached = cache.get(key);
      let view = cached && now - cached.at < 3e4 ? cached.view : null;
      try {
        if (!view) {
          view = await call("team.usage", filters);
          cache.set(key, { view, at: Date.now() });
          if (cache.size > 12) cache.delete(cache.keys().next().value);
        }
      } catch (e) {
        if (isCurrent(token)) root.append(el("p", e.message, "bt-us-none"));
        return;
      }
      if (!isCurrent(token)) return;
      const total = view.total || {}, sheet = el("div", "", "bt-us-sheet");
      root.append(sheet);
      if (options.botId || options.modelKey) {
        const focus = el("div", "", "bt-us-profile"), name = options.botId ? getState().bots.find((b) => b.id === options.botId)?.name : view.models?.find((model) => model.id === options.modelKey)?.name || options.modelKey;
        focus.append(soft("全部用量", () => open({ ...options, botId: null, modelKey: null }), "ChevronLeftIcon"), el("strong", name || "已移除的 Bot"));
        root.insertBefore(focus, sheet);
      }
      const stats = el("div", "", "bt-us-stats"), hit = cacheHitLabel(total) ?? "未上报";
      for (const [label5, value, unit] of [[options.days === "custom" ? "所选时间" : "最近 " + RANGES.find((r) => r[0] === options.days)?.[1], compact(total.tokens), "Token"], ["缓存命中率", hit, ""], ["输出", compact(total.outputTokens), ""], ["调用次数", String(total.calls ?? view.bots?.reduce((n, r) => n + r.calls, 0) ?? 0), ""]]) {
        const cell = el("div", "", "bt-us-stat" + (!stats.children.length ? " bt-us-stat-main" : "")), v = el("div", value, "bt-us-stat-value");
        if (unit) v.append(el("small", unit));
        cell.append(el("span", label5, "bt-us-stat-label"), v);
        stats.append(cell);
      }
      sheet.append(stats);
      const chart2 = el("section", "", "bt-us-card"), head = el("div", "", "bt-us-card-head"), heading = el("h3", "Token 趋势"), mode = segments("趋势分组", [["bot", "按 Bot"], ["model", "按模型"]], by, async (value) => {
        by = value;
        drawPlot();
      });
      heading.append(el("span", Number(options.days) > 84 ? "按月" : Number(options.days) > 30 ? "按周" : Number(options.days) === 1 ? "按小时" : "按天"));
      head.append(heading, mode);
      chart2.append(head);
      const chartBody = el("div", "", "bt-us-chart-body");
      chart2.append(chartBody);
      sheet.append(chart2);
      function drawPlot() {
        chartBody.replaceChildren();
        const plot = el("div", "", "bt-us-plot"), columns = el("div", "", "bt-us-cols"), ticks = el("div", "", "bt-us-ticks"), legend = el("div", "", "bt-us-legend"), rank2 = [...(by === "bot" ? view.bots : view.models) || []].sort((a, b) => (b.tokens || 0) - (a.tokens || 0)), top = rank2.slice(0, 6), series = top.map((r, i) => ({ id: r.id, name: r.name || r.id, detail: [r.name || r.id, r.providerName, r.id].filter(Boolean).join(" · "), color: color(by === "bot" ? r.id : null, i) }));
        if (rank2.length > 6) series.push({ id: "__others", name: "其他", color: "#aaa" });
        const end = toMs, days = (toMs - fromMs) / DAY, unit = days <= 2 ? 36e5 : days <= 31 ? DAY : days <= 100 ? 7 * DAY : 30 * DAY, start = unit === 36e5 ? Math.floor(fromMs / unit) * unit : (/* @__PURE__ */ new Date(day(fromMs) + "T00:00:00")).getTime(), count = Math.max(1, Math.ceil((end - start) / unit)), buckets = Array.from({ length: count }, (_, i) => ({ at: start + i * unit, values: /* @__PURE__ */ new Map() }));
        const source = view.buckets || view.days?.map((d) => ({ at: d.id, botId: rank2[0]?.id, modelKey: rank2[0]?.id, tokens: d.tokens })) || [];
        for (const item of source) {
          const at = Date.parse(item.at), idx = Math.min(count - 1, Math.max(0, Math.floor((at - start) / unit))), wanted = by === "bot" ? item.botId : item.modelKey, id = top.some((s) => s.id === wanted) ? wanted : "__others";
          buckets[idx].values.set(id, (buckets[idx].values.get(id) || 0) + (item.tokens || 0));
        }
        const totals = buckets.map((b) => [...b.values.values()].reduce((n, v) => n + v, 0)), maximum = Math.max(1, ...totals);
        for (const [percent, label5] of [[0, compact(maximum)], [50, compact(maximum / 2)], [100, "0"]]) {
          const line = el("div", "", "bt-us-grid" + (percent === 100 ? " bt-us-base" : ""));
          line.style.top = percent + "%";
          line.append(el("span", label5));
          plot.append(line);
        }
        buckets.forEach((bucket, i) => {
          const col = el("div", "", "bt-us-col"), stack = el("div", "", "bt-us-stack");
          stack.style.height = totals[i] / maximum * 100 + "%";
          stack.style.setProperty("--i", i);
          col.title = new Date(bucket.at).toLocaleString() + "\n" + series.filter((s) => bucket.values.get(s.id)).map((s) => s.name + ": " + (bucket.values.get(s.id) || 0).toLocaleString()).join("\n");
          for (const s of series) {
            const value = bucket.values.get(s.id) || 0;
            if (!value) continue;
            const bar = el("i");
            bar.style.background = s.color;
            bar.style.flexGrow = value;
            stack.append(bar);
          }
          col.append(totals[i] ? stack : el("div", "", "bt-us-stub"));
          columns.append(col);
          const tick = el("span", count > 16 && i % Math.ceil(count / 12) ? "" : unit === 36e5 ? String(new Date(bucket.at).getHours()).padStart(2, "0") + ":00" : new Date(bucket.at).toLocaleDateString("zh-CN", { month: "numeric", day: "numeric" }));
          ticks.append(tick);
        });
        plot.append(columns);
        for (const s of series) {
          const key2 = soft(s.name, () => s.id === "__others" ? null : open({ ...options, botId: by === "bot" ? s.id : null, modelKey: by === "model" ? s.id : null }));
          key2.className = "bt-us-key";
          key2.title = s.detail || s.name;
          const dot = el("i", "", "bt-us-dot");
          dot.style.background = s.color;
          key2.prepend(dot);
          legend.append(key2);
        }
        chartBody.append(plot, ticks, legend);
      }
      drawPlot();
      const pair = el("div", "", "bt-us-pair");
      sheet.append(pair);
      for (const [kind, title, rows] of [["bot", "Bot", view.bots || []], ["model", "模型", view.models || []]]) {
        const panel = el("section", "", "bt-us-card"), h = el("div", "", "bt-us-card-head"), name = el("h3", title), list = el("div", "", "bt-us-rows");
        name.append(el("span", String(rows.length)));
        h.append(name);
        panel.append(h, list);
        pair.append(panel);
        if (!rows.length) list.append(el("div", "暂无用量记录", "bt-us-none"));
        [...rows].sort((a, b) => (b.tokens || 0) - (a.tokens || 0)).forEach((r, i) => {
          const b = el("button", "", "bt-us-row");
          b.type = "button";
          if (kind === "model") {
            b.classList.add("bt-us-model-row");
            b.title = [r.name || r.id, r.providerName, r.id].filter(Boolean).join(" · ");
          }
          b.onclick = () => open({ ...options, botId: kind === "bot" ? r.id : null, modelKey: kind === "model" ? r.id : null });
          const glyph = el("span", "", "bt-us-row-glyph"), bot = getState().bots.find((b2) => b2.id === r.id);
          if (kind === "bot" && bot) glyph.append(avatar2(bot, 32, false, false));
          else {
            glyph.textContent = String(r.name || r.id || "?").slice(0, 1).toUpperCase();
            glyph.classList.add("bt-us-model");
            glyph.style.color = color(null, i);
            glyph.style.background = color(null, i) + "22";
          }
          const content = el("div", "", "bt-us-row-body"), line = el("div", "", "bt-us-row-line"), track = el("span", "", "bt-us-track"), bar = el("span"), number = el("span", "", "bt-us-row-num");
          line.append(el("span", r.name || r.id, "bt-us-row-name"));
          if (bot?.roleLabel) line.append(el("span", bot.roleLabel, "bt-us-row-sub"));
          const ratio = total.tokens > 0 ? Math.min(100, (r.tokens || 0) / total.tokens * 100) : 0;
          bar.style.width = ratio + "%";
          bar.style.background = color(kind === "bot" ? r.id : null, i);
          track.append(bar);
          content.append(line, track);
          number.append(el("b", compact(r.tokens)), el("small", Math.round(ratio) + "%"));
          b.append(glyph, content, number);
          list.append(b);
        });
      }
      const activity = view.activity || [], heat = el("section", "", "bt-us-card bt-us-heat"), heatHead = el("div", "", "bt-us-card-head"), heatTitle = el("h3", "活跃度"), months = el("div", "", "bt-us-heat-months"), grid = el("div", "", "bt-us-heat-grid"), entries = new Map(activity.map((d) => [d.id, d])), max = Math.max(1, ...activity.map((d) => d.tokens || 0));
      heatHead.append(heatTitle, el("span", "近一年有 " + activity.filter((d) => (d.tokens || 0) > 0).length + " 天在用", "bt-us-head-note"));
      heat.append(heatHead, months, grid);
      const today = /* @__PURE__ */ new Date(day(now) + "T00:00:00"), begin = new Date(today);
      begin.setDate(begin.getDate() - 364 - begin.getDay());
      let lastMonth = -1;
      for (let w = 0; w < 53; w++) {
        const d = new Date(begin);
        d.setDate(d.getDate() + w * 7);
        const month = el("span", d.getMonth() !== lastMonth ? d.getMonth() + 1 + "月" : "");
        lastMonth = d.getMonth();
        months.append(month);
        for (let j = 0; j < 7; j++) {
          const date = new Date(d);
          date.setDate(date.getDate() + j);
          const id = day(date), value = entries.get(id)?.tokens || 0, cell = el("button", "", "bt-us-cell");
          cell.type = "button";
          cell.title = id + " · " + value.toLocaleString() + " Token";
          cell.setAttribute("aria-label", cell.title);
          cell.style.setProperty("--w", w);
          if (date > today) {
            cell.dataset.future = "";
            cell.disabled = true;
          } else cell.onclick = () => open({ ...options, days: "custom", from: id, to: id });
          if (id === day(now)) cell.dataset.today = "";
          if (value > 0) {
            const fill = el("i");
            fill.style.background = "color-mix(in srgb,var(--bt-accent) " + Math.min(100, 20 + Math.ceil(value / max * 4) * 20) + "%,var(--bt-card))";
            cell.append(fill);
          }
          grid.append(cell);
        }
      }
      const scale = el("div", "", "bt-us-heat-scale");
      scale.setAttribute("aria-label", "活跃度：由少到多");
      scale.append(el("span", "少"));
      for (const percent of [0, 40, 60, 80, 100]) {
        const swatch = el("span", "", "bt-us-cell");
        swatch.setAttribute("aria-hidden", "true");
        if (percent) swatch.style.background = "color-mix(in srgb,var(--bt-accent) " + percent + "%,var(--bt-card))";
        scale.append(swatch);
      }
      scale.append(el("span", "多"));
      heat.append(scale);
      root.append(heat);
      root.append(el("p", view.coverage || "仅统计 DriFox Bot 已报告的真实用量。", "bt-set-hint"));
      if (total.incomplete) root.append(el("p", "部分记录未报告用量。缓存命中率无数据时显示“—”。", "bt-set-hint"));
    }
    return { open };
  }

  // profile-avatar.mjs
  function profileLook(image) {
    const valid = typeof image === "string" && image.length <= 36e3 && /^data:image\/(?:png|jpeg|webp|gif);base64,[A-Za-z0-9+/]+={0,2}$/.test(image);
    return { avatar: valid ? { image } : { shape: MAIN_LOOK.shape }, color: MAIN_LOOK.color };
  }

  // settings-pages.mjs
  function createSettingsPages({ body, show: show2, call, getState, update, savePreferences, notice, onNative, download: download3, editEntity, avatar: avatar2, cluster, isCurrent, legacy }) {
    const safe = (fn) => async (...args) => {
      try {
        return await fn(...args);
      } catch (e) {
        notice(e.message || "操作失败。");
      }
    };
    const savePrefs = safe(async (patch) => savePreferences ? savePreferences(patch) : update(await call("team.prefs", patch)));
    const usage = createUsagePage({ body, show: show2, call, getState, isCurrent, notice, avatar: avatar2 });
    function general() {
      show2("通用", { page: "general" });
      const prefs = getState().prefs || {};
      const profile = el("div", "", "pi-profile-avatar"), picture = el("span", "", "pi-profile-picture"), actions = el("div", "", "bt-actions"), status = el("p", "", "pi-profile-status");
      const file = el("input");
      file.type = "file";
      file.accept = "image/png,image/jpeg,image/webp,image/gif";
      file.hidden = true;
      file.setAttribute("aria-label", "选择我的头像");
      const upload = soft("更换头像", () => file.click()), reset = soft("恢复默认");
      reset.onclick = () => persistProfile(null);
      status.setAttribute("role", "status");
      function syncProfile() {
        const image = getState().prefs?.profileAvatar;
        picture.replaceChildren(avatar2(profileLook(image), 40, false, false));
        reset.disabled = !image;
      }
      async function persistProfile(image) {
        upload.disabled = reset.disabled = true;
        status.textContent = "正在保存头像…";
        try {
          if (savePreferences) await savePreferences({ profileAvatar: image });
          else update(await call("team.prefs", { profileAvatar: image }));
          status.textContent = image ? "头像已更新。" : "已恢复默认头像。";
        } catch (error) {
          status.textContent = "头像没有保存，请重试。";
        } finally {
          upload.disabled = false;
          syncProfile();
        }
      }
      file.onchange = async () => {
        const selected2 = file.files?.[0];
        file.value = "";
        if (!selected2) return;
        upload.disabled = reset.disabled = true;
        status.textContent = "正在处理图片…";
        try {
          await persistProfile(await avatarImage(selected2));
        } catch (error) {
          status.textContent = error.message || "图片无法读取，请换一张。";
        } finally {
          upload.disabled = false;
          syncProfile();
        }
      };
      syncProfile();
      actions.append(upload, reset);
      profile.append(picture, actions, file);
      body.append(section("我的头像", row("侧栏头像", "显示在左栏顶部的菜单入口。支持 PNG、JPEG、WebP、GIF。", profile)), status);
      const appearance = choose("明暗模式", [["host", "跟随 DriFox"], ["light", "浅色"], ["dark", "深色"]], prefs.appearanceMode === "independent" ? prefs.appearance || "light" : "host", safe(async (value) => {
        await savePrefs(value === "host" ? { appearanceMode: "host" } : { appearanceMode: "independent", appearance: value });
        const current = getState().prefs || {};
        appearance.value = current.appearanceMode === "independent" ? current.appearance || "light" : "host";
      }));
      const theme = choose("主题", Object.entries(THEMES).map(([id, t]) => [id, t.label]), prefs.theme || "drifox", safe(async (theme2) => {
        if (theme2 === "drifox") {
          await savePrefs({theme:theme2, appearanceMode:"host", accent:null});
          appearance.value = "host";
          for (const swatch of swatches.querySelectorAll("button"))
            swatch.setAttribute("aria-pressed", String(swatch.classList.contains("bt-swatch-default")));
          customLabel.dataset.on = "false";
        } else await savePrefs({theme:theme2});
      }));
      const swatches = el("div", "", "bt-swatches"), colors = [["主题强调色", null], ...ACCENT_INKS.map((id) => [id === "charcoal" ? "黑色" : id, INKS[id][0]])];
      for (const [name, color2] of colors) {
        const b = soft("", safe(async () => {
          await savePrefs({ accent: color2 });
          for (const n of swatches.querySelectorAll("button")) n.setAttribute("aria-pressed", String(n === b));
          customLabel.dataset.on = "false";
        }));
        b.className = "bt-swatch" + (color2 ? "" : " bt-swatch-default");
        b.title = name;
        b.setAttribute("aria-label", name);
        b.setAttribute("aria-pressed", String(color2 ? (prefs.accent || "").toLowerCase() === color2.toLowerCase() : !prefs.accent));
        if (color2) b.style.background = color2;
        swatches.append(b);
      }
      const customLabel = el("label", "", "bt-swatch bt-swatch-custom"), color = textInput("自定义强调色", "", "color");
      color.value = prefs.accent || "#4d6bfe";
      customLabel.title = "自定义强调色";
      customLabel.append(color);
      customLabel.dataset.on = String(!!prefs.accent && !ACCENT_INKS.some((id) => INKS[id][0].toLowerCase() === prefs.accent.toLowerCase()));
      color.onchange = safe(async () => {
        await savePrefs({ accent: color.value });
        for (const n of swatches.querySelectorAll("button")) n.setAttribute("aria-pressed", "false");
        customLabel.dataset.on = "true";
      });
      swatches.append(customLabel);
      const layout = choose("消息布局", [["bubble", "气泡"], ["flat", "平铺"]], prefs.messageLayout || "bubble", (v) => savePrefs({ messageLayout: v }));
      const widthControl = (label5, key, fallback) => {
        const box2 = el("label", "", "pi-width-control"), input3 = el("input"), output = el("output");
        input3.type = "range";
        input3.min = "50";
        input3.max = "100";
        input3.step = "5";
        input3.value = String(prefs[key] || fallback);
        input3.setAttribute("aria-label", label5);
        output.textContent = input3.value + "%";
        input3.oninput = () => {
          output.textContent = input3.value + "%";
          savePrefs({ [key]: Number(input3.value) });
        };
        box2.append(input3, output);
        return box2;
      };
      const thinking = el("input");
      thinking.type = "checkbox";
      thinking.setAttribute("aria-label", "显示思考过程");
      thinking.checked = prefs.showThinking === true;
      thinking.onchange = () => savePrefs({ showThinking: thinking.checked });
      body.append(section("外观", row("明暗模式", "统一在此设置浅色、深色或跟随客户端。", appearance), row("主题", "跟随 DriFox 时，切换宿主主题会同步更新整个团队的配色。", theme), row("强调色", "默认使用主题强调色。跟随 DriFox 时，消息气泡也使用宿主配色。", swatches), row("消息布局", "平铺模式不显示 Bot 回复的气泡底色。", layout), row("气泡宽度", "随聊天窗口宽度变化。", widthControl("气泡宽度", "bubbleWidth", 80)), row("平铺正文宽度", "独立调节平铺模式正文的宽度。", widthControl("平铺正文宽度", "textWidth", 100)), row("显示思考过程", "只改变显示，不关闭模型的思考能力。", thinking)));
      const memory = el("input");
      memory.type = "checkbox";
      memory.setAttribute("aria-label", "记忆建议");
      memory.checked = prefs.memoryReview !== false;
      memory.onchange = safe(() => savePrefs({ memoryReview: memory.checked }));
      body.append(section("工作经验",
        row("记忆建议", "在聊天中识别“记住”“以后”等偏好。确认后才保存到当前 Bot 或本群，不额外调用模型。", memory),
        row("复盘经验", "在私聊中发起复盘，确认后保存为技能。复盘会调用当前模型。")));
      const shortcuts = el("details", "", "pi-shortcuts");
      shortcuts.append(el("summary", "键盘快捷键"));
      for (const [name, key] of [["搜索 Bot、群聊、消息和附件", "Ctrl+K"], ["查找当前聊天", "Ctrl+F"], ["收起 / 展开左侧栏", "Ctrl+B"], ["新建聊天", "Ctrl+N"], ["打开设置", "Ctrl+,"], ["引用选中文字 / 聚焦输入框", "Ctrl+L"], ["聚焦输入框", "Ctrl+I"], ["切换上一 / 下一会话", "Alt+↑ / ↓"], ["打开第 1–9 个会话", "Ctrl+1–9"], ["发送 / 换行", "Enter / Shift+Enter"], ["语音输入", "Alt+V"]]) {
        const entry = el("div", "", "pi-shortcut-row");
        entry.append(el("span", name), el("kbd", key));
        shortcuts.append(entry);
      }
      body.append(shortcuts);
    }
    function mainBots() {
      const state = getState(), mains = state.bots.filter((b) => b.role === "Administrator"), first = mains[0], candidates = state.bots.filter((b) => b.role !== "Administrator");
      const setMain = safe(async (input3) => {
        update(await call("team.bot.main", input3));
        bots();
      });
      const card2 = section("主 Bot", row("主 Bot", first ? "排在侧栏最上方。选择其他成员会替换当前主 Bot。" : "", choose("主 Bot", state.bots.map((b) => [b.id, b.name]), first?.id, (id) => setMain({ id, enabled: true, replace: first?.id, primary: true }))));
      const list = card2.querySelector(".bt-set-card");
      for (const bot of mains.slice(1)) list.append(row(bot.name, "也是主 Bot。", soft("移到最前", () => setMain({ id: bot.id, enabled: true, primary: true })), soft("移除主 Bot 身份", () => setMain({ id: bot.id, enabled: false }))));
      if (candidates.length) list.append(row("添加主 Bot", "保留现有主 Bot，再选择一位成员协助分派任务。", choose("添加主 Bot", [["", "选择一个 Bot…"], ...candidates.map((b) => [b.id, b.name])], "", (id) => id && setMain({ id, enabled: true }))));
      return card2;
    }
    function bots() {
      show2("Bot", { page: "bots" });
      const state = getState(), motion = state.prefs?.motion || "normal", actions = el("div", "", "bt-actions");
      actions.append(soft("新 Bot", () => editEntity("bot"), "PlusIcon"));
      const list = section("Bot · " + state.bots.length);
      for (const bot of state.bots) {
        const r = el("button", "", "bt-set-row");
        r.type = "button";
        const who = el("span", "", "bt-set-bot");
        who.append(avatar2(bot, 28, false, false), el("span", bot.name, "bt-row-title"));
        if (bot.roleLabel) who.append(el("span", bot.roleLabel, "bt-tag"));
        if (bot.role === "Administrator") who.append(el("span", "主 Bot", "bt-tag"));
        if (bot.hidden) who.append(el("span", "已隐藏", "bt-tag"));
        const chevron = el("span", "", "bt-chevron");
        chevron.append(icon("ChevronRightIcon"));
        r.append(who, chevron);
        r.onclick = () => editEntity("bot", bot);
        list.querySelector(".bt-set-card").append(r);
      }
      body.append(mainBots(), section("动画", row("Bot 动画", "", segments("Bot 动画", [["quiet", "安静"], ["normal", "正常"], ["lively", "活泼"]], motion, (v) => savePrefs({ motion: v })))), actions, list);
    }
    async function presets() {
      const ticket = show2("组建工作组", {page:"groups", move:"in", back:groups2});
      const kits = await call("team.presets", {action:"list"});
      if (!isCurrent(ticket)) return;
      const preview = el("div", "", "dri-team-preview");
      const choices = [];
      function showKit(key) {
        const kit = kits[key];
        for (const b of choices) b.setAttribute("aria-pressed", String(b.dataset.preset === key));
        const roles = kit.roles.map(role => {
          const label = role.tools.includes("read") ? "只读文件" : role.tools.includes("websearch") ? "搜索与读网页" : "无工具";
          return row(role.name + " · " + label, role.task);
        });
        const create = soft("创建并打开群聊", async () => {
          const selected = await call("team.presets", {action:"create", key, confirm:true});
          if (!isCurrent(ticket)) return;
          update(await call("team.bootstrap", {}));
          if (isCurrent(ticket)) legacy.openTeam(selected.id);
        }, "PlusIcon");
        create.dataset.createTeam = key;
        preview.replaceChildren(section(kit.flow, ...roles),
          section("使用方式", row("新增 3 位 Bot 和 1 个群聊", "默认使用 DriFox 当前模型，新成员也可由 Chief 分派。创建时不发送消息，工具使用仍需审批。"),
            row("按分工执行", "点击群聊里的快捷按钮，补充任务后发送。两位成员交付后由管理员汇总。", create)));
      }
      const tabs = el("div", "", "bt-actions dri-team-options");
      for (const [key, kit] of Object.entries(kits)) {
        const b = soft(kit.name, () => showKit(key));
        b.dataset.preset = key;
        choices.push(b);
        tabs.append(b);
      }
      body.append(tabs, preview);
      showKit(Object.keys(kits)[0]);
      choices[0]?.focus({preventScroll:true});
    }
    function groups2() {
      show2("群聊", { page: "groups" });
      const state = getState(), actions = el("div", "", "bt-actions"), create = soft("新建群聊", () => editEntity("room"), "PlusIcon");
      create.disabled = state.bots.length < 2;
      actions.append(create, soft("组建工作组", presets, "PeopleIcon"));
      const list = section("群聊 · " + state.rooms.length), card2 = list.querySelector(".bt-set-card");
      for (const room of state.rooms) {
        const b = el("button", "", "bt-set-row");
        b.type = "button";
        const who = el("span", "", "bt-set-bot"), admin = state.bots.find((b2) => b2.id === room.adminId);
        who.append(cluster(room, 28, false), el("span", room.name, "bt-row-title"), el("span", room.members.length + " 位成员", "bt-tag"));
        if (admin) who.append(el("span", "✦ " + admin.name, "bt-tag bt-tag-admin"));
        const chevron = el("span", "", "bt-chevron");
        chevron.append(icon("ChevronRightIcon"));
        b.append(who, chevron);
        b.onclick = () => editEntity("room", room);
        card2.append(b);
      }
      if (!state.rooms.length) card2.append(row("还没有群聊", "群聊让多位 Bot 和你一起完成一件事。"));
      body.append(actions, list);
    }
    async function connectors() {
      const ticket = show2("连接器", { page: "connectors" });
      body.append(section("DriFox MCP", row("工具授权", "在 DriFox 中连接 MCP 服务，再到对话右上角的「工具」为每位智能体选择可用工具。")));
      const view = await call("team.github", { action: "status" });
      if (!isCurrent(ticket)) return;
      const list = section(""), card2 = list.querySelector(".bt-set-card"), line = connector("GitHub", view.connected ? "已连接 · " + view.login : "仓库、Issue 和 PR", safe(() => view.connected ? disconnect() : login()), view.connected ? "断开" : "连接");
      line.querySelector(".bt-connector-mark").replaceChildren(icon("GithubIcon"));
      card2.append(line);
      body.append(list);
      if (view.error) {
        body.append(el("p", view.error, "bt-error"));
        if (view.connected) body.append(soft("重新连接", safe(async () => {
          await call("team.github", { action: "retry" });
          await connectors();
        })));
      }
      const permissions = el("details", "", "pi-github-permissions");
      permissions.append(el("summary", "GitHub 令牌：仓库和权限怎么选？"), el("p", "推荐使用 Fine-grained token，仓库选择“仅选定的仓库”，勾选需要 Bot 工作的项目。“所有仓库”也能使用，但会涵盖当前和未来的仓库，通常没必要。"), el("p", "只查看代码：Contents → Read-only；查看问题和 PR 时，再加 Issues / Pull requests → Read-only。Metadata 为必需读取权限。"), el("p", "需要改代码、创建 PR 或处理 Issue 时，再将对应的 Contents、Pull requests、Issues 调为 Read and write。无需开启仓库管理、删除或工作流权限，除非确实要让 Bot 做这些事。"), href("GitHub 官方令牌说明", "https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens"));
      body.append(permissions);
      async function disconnect() {
        await call("team.github", { action: "disconnect" });
        await connectors();
      }
      function login() {
        if (card2.querySelector("form")) return;
        const form = el("form", "", "pi-github-login"), token = textInput("GitHub Personal Access Token", "github_pat_… / ghp_…", "password");
        token.autocomplete = "new-password";
        const note = el("p", "使用 Personal Access Token 连接。只授予所需仓库与权限；Bot 通过 GitHub MCP 调用工具，令牌不会传给模型。", "feature-note");
        const link3 = href("创建 GitHub 令牌", "https://github.com/settings/personal-access-tokens/new"), actions = el("div", "", "bt-actions"), submit = soft("连接", safe(async () => {
          submit.disabled = true;
          const value = token.value;
          token.value = "";
          try {
            await call("team.github", { action: "connect", token: value });
            await connectors();
          } finally {
            submit.disabled = false;
          }
        }));
        submit.type = "submit";
        actions.append(soft("取消", () => morphHeight(card2, () => form.remove())), submit);
        form.append(note, link3, row("访问令牌", "加密保存在当前用户的系统密钥库。", token), actions);
        form.onsubmit = (e) => e.preventDefault();
        morphHeight(card2, () => card2.append(form));
        token.focus();
      }
      const advanced = el("details", "", "pi-connector-advanced"), summary = el("summary", "已配置的其他连接器 · 本地 / 远程 MCP");
      advanced.append(summary);
      body.append(advanced);
      advanced.addEventListener("toggle", safe(async () => {
        if (!advanced.open || advanced.dataset.loaded) return;
        advanced.dataset.loaded = "";
        const native = await call("team.connectors");
        if (!isCurrent(ticket)) return;
        for (const server of native.servers || []) advanced.append(connector(server.name, "DriFox MCP", () => onNative(), "管理"));
        for (const server of native.bridge?.servers || []) advanced.append(connector(server.name, (server.enabled ? "已启用" : "已停用") + " · Bot 独立授权", () => legacy.mcp(void 0, server), "管理"));
        advanced.append(soft("添加本地 / 远程 MCP", () => legacy.mcp()));
      }));
    }
    function connector(name, hint, run2, text) {
      const c = el("div", "", "bt-connector"), head = el("div", "", "bt-connector-head"), mark2 = el("span", "", "bt-connector-mark"), copy2 = el("span", "", "bt-connector-text");
      mark2.append(icon("ConnectorIcon"));
      copy2.append(el("span", name, "bt-connector-name"), el("span", hint, "bt-connector-status"));
      head.append(mark2, copy2, soft(text, run2));
      c.append(head);
      return c;
    }
    async function secrets(options = {}) {
      const token = show2("密钥", { page: "secrets" }), bots2 = getState().bots, view = await call("team.secrets", {});
      if (!isCurrent(token)) return;
      const entries = view.entries.map((e) => ({ ...e, bot: bots2.find((b) => b.id === e.botId) || { id: e.botId, name: e.botId === "@apps" ? "应用连接配置" : e.botId === "@speech" ? "共享语音密钥" : "已移除的 Bot" } })), text = el("p", "Bot 请求过的密钥。密钥由 DriFox 的密钥库保存，供已授权的 MCP 与命令工具使用。", "bt-secret-about"), list = section("密钥 · " + entries.length), card2 = list.querySelector(".bt-set-card");
      if (!entries.length) card2.append(row("还没有密钥。Bot 需要时，会在对话里弹出一张卡片。", ""));
      for (const item of entries) {
        const purpose = textInput(item.name + " 用途备注", "例如：用于读取项目资料");
        purpose.classList.add("pi-secret-purpose-input");
        purpose.value = item.purpose || "";
        purpose.maxLength = 1e3;
        const save = soft("保存用途", safe(async () => {
          await call("team.secret.purpose", { botId: item.bot.id, name: item.name, purpose: purpose.value });
          notice("用途备注已保存。");
        }));
        save.classList.add("pi-secret-purpose-save");
        const line = row(item.name, item.bot.name + " · 已加密保存", soft("管理", () => legacy.secrets(item.bot.id)));
        card2.append(line, row("用途备注", "可留空，不需要重新填写密钥。", purpose, save));
      }
      const actions = el("div", "", "bt-actions");
      actions.append(soft("添加密钥", () => {
        const form = el("form", "", "pi-secret-add"), name = textInput("密钥名称", "NAME，例如 GITHUB_TOKEN"), value = textInput("密钥值", "输入密钥", "password"), target = choose("密钥所属 Bot", bots2.map((b) => [b.id, b.name]), options.botId || bots2[0]?.id);
        value.autocomplete = "new-password";
        name.oninput = () => name.value = name.value.toUpperCase();
        const save = soft("保存密钥", safe(async () => {
          const secret = value.value;
          value.value = "";
          await call("team.secret.set", { botId: target.value, name: name.value.trim(), value: secret });
          await secrets(options);
        }));
        save.type = "submit";
        form.onsubmit = (e) => {
          e.preventDefault();
        };
        form.append(row("Bot", "", target), row("名称", "", name), row("值", "", value), row("", "", soft("取消", () => form.remove()), save));
        card2.append(form);
        name.focus();
      }), soft("加密导入／导出", () => legacy.secrets(options.botId)));
      body.append(text, list, actions);
    }
    function about() {
      show2("关于 DriFox Bot", {page:"about"});
      const hero = el("div", "", "bt-about-hero"), copy = el("div", "", "bt-about-copy");
      copy.append(el("span", "DriFox Bot", "bt-about-name"), el("span", "系统插件 · 随 DriFox 更新", "bt-about-version"));
      hero.append(avatar2(profileLook(getState().prefs?.profileAvatar), 48, false, false), copy);
      body.append(hero,
        section("使用 Bot",
          row("工具与权限", "在对话右上角选择「工具」。群聊中可以按成员配置。"),
          row("工作目录", "优先使用群聊或智能体指定的文件夹，留空时跟随 DriFox 工作区。"),
          row("编码", "返回 DriFox 编码会话。", soft("切换到编码", () => onNative()))),
        section("本机数据",
          row("备份与恢复", "导出或恢复团队配置与对话记录。", soft("打开", legacy.backups)),
          row("任务恢复", "检查中断的任务。", soft("打开", legacy.recovery)),
          row("聊天历史", "搜索智能体和群聊的消息。", soft("打开", () => legacy.history()))));
    }
    const handlers = { general, bots, groups: groups2, presets, connectors, capabilities: () => legacy.capabilities(), schedules: () => legacy.schedules(), usage: usage.open, secrets, about };
    return { open: async (page, options) => {
      await (handlers[page] || general)(options);
    } };
  }

  // features.mjs
  function applyPreferences(app, prefs = {}) {
    const dark = app.hasAttribute("data-ds-dark-theme"), key = dark ? "dark" : "light";
    const native = !prefs.theme || prefs.theme === "drifox";
    const mode = (native ? window.driTheme[key] : THEMES[prefs.theme]?.[key]) || THEMES.deepseek[key];
    const alpha = (color, n) => "rgba(" + [1, 3, 5].map((i) => parseInt(color.slice(i, i + 2), 16)).join(",") + "," + n + ")";
    const preset = ACCENT_INKS.map((id) => INKS[id]).find((pair) => pair[0].toLowerCase() === (prefs.accent || "").toLowerCase());
    const accent = dark && preset ? preset[1] : isHex(prefs.accent) ? prefs.accent : mode.accent;
    const brightness = luminance(accent);
    const values = { "--bt-main": mode.bg, "--bt-sidebar": mode.sidebar, "--bt-bubble": mode.bubble, "--bt-card": mode.card, "--bt-ink": mode.text, "--bt-ink-2": alpha(mode.text, 0.6), "--bt-ink-3": alpha(mode.text, 0.36), "--bt-line": alpha(mode.text, 0.08), "--bt-line-2": alpha(mode.text, 0.15), "--bt-user": mode.user, "--bt-user-ink": mode.userText, "--bt-accent": accent };
    Object.assign(values, { "--bt-hover": dark ? "rgba(160,160,160,.12)" : "rgba(119,119,119,.09)", "--bt-active": dark ? "rgba(160,160,160,.2)" : "rgba(119,119,119,.17)", "--bt-accent-ink": brightness > 0.179 ? "#000000" : "#ffffff", "--bt-tag-bg": alpha(mode.text, dark ? 0.09 : 0.06), "--bt-tag-ink": alpha(mode.text, 0.58) });
    const backdrop = native && prefs.appearanceMode !== "independent" && key === window.driTheme.base;
    const baseLight = luminance(mode.bg);
    const contrast = (Math.max(brightness, baseLight) + .05) / (Math.min(brightness, baseLight) + .05);
    Object.assign(values, {
      "--dri-action-filter": brightness > .179 ? "brightness(0)" : "brightness(0) invert(1)",
      "--dri-text": "color-mix(in srgb,var(--bt-accent) " + (contrast < 3 ? 36 : 72) + "%,var(--bt-ink))",
      "--dri-canvas": backdrop && mode.chatArt ? "transparent" : mode.bg,
      "--dri-list": backdrop && mode.sideArt ? "transparent" : mode.sidebar,
      "--dri-glass": alpha(mode.card, dark ? .86 : .82),
      "--dri-mist": alpha(mode.bg, dark ? .64 : .55),
      "--dri-user": native ? mode.user : "color-mix(in srgb,var(--pi-user-bg,var(--bt-accent)) 11%,var(--bt-main))",
      "--dri-user-ink": native ? mode.userText : mode.text,
      "--dri-reply": native ? mode.bubble : "var(--dri-sheet)",
      "--dri-reply-ink": mode.bubbleText || mode.text,
      "--dri-input": mode.input || mode.card,
      "--dri-input-ink": mode.inputText || mode.text,
      "--dri-border": mode.border || values["--bt-line-2"],
      "--bt-danger": mode.danger || (dark ? "#fa827a" : "#b72e32")
    });
    // A style/attribute mutation on the app invalidates every descendant SVG in Servo.
    // Keep preference variables in a shadow stylesheet, separate from the element.
    if (!app._prefsStyle) {
      const sheet = document.createElement("style");
      sheet.textContent = ".pi-bot-app[data-dri] {}";
      app.getRootNode().append(sheet);
      app._prefsStyle = sheet.sheet.cssRules[0].style;
    }
    if (!window.driSide) {
      const transcript = app.querySelector("#transcript");
      const layout = prefs.messageLayout === "flat" ? "flat" : "bubble";
      if (transcript.dataset.messageLayout !== layout) transcript.dataset.messageLayout = layout;
      values["--pi-bubble-width"] = (Number(prefs.bubbleWidth) || 80) + "%";
      values["--pi-text-width"] = (Number(prefs.textWidth) || 100) + "%";
    }
    for (const [key, value] of Object.entries(values)) {
      if (app._prefsStyle.getPropertyValue(key).trim() !== value) app._prefsStyle.setProperty(key, value);
    }
    const art = Boolean(backdrop && (window.driSide ? mode.sideArt : mode.chatArt));
    if (app.hasAttribute("data-art") !== art) app.toggleAttribute("data-art",art);
    if (app.dataset.btMotion !== (prefs.motion || "normal")) app.dataset.btMotion = prefs.motion || "normal";
  }
  var button3 = (text, run2) => {
    const b = el("button", text, "soft-button");
    b.type = "button";
    b.onclick = () => Promise.resolve().then(run2).catch((error) => b.dispatchEvent(new CustomEvent("settings-error", { bubbles: true, detail: error })));
    return b;
  };
  var input = (placeholder, value = "") => {
    const i = el("input");
    i.placeholder = placeholder;
    i.value = value;
    return i;
  };
  var select = (choices, value) => {
    const s = el("select");
    for (const [id, name] of choices) {
      const o = el("option", name);
      o.value = id;
      s.append(o);
    }
    if (value !== void 0) s.value = value;
    return s;
  };
  var num = (value) => Number.isFinite(value) ? value.toLocaleString() : "未记录";
  function createFeatures({ app, call, getState, update, selectChat, onNative, notice, editEntity, avatar: avatar2, cluster, assignCapabilities, savePreferences }) {
    let generation = 0, memoryTimer, disposeBody;
    const leave = () => {
      disposeBody?.();
      disposeBody = null;
      clearTimeout(memoryTimer);
    };
    const shell = createSettingsShell({ app, onNative, onLeave: leave, onNavigate: (page) => (page === "attention" ? attention.open() : pages.open(page)).catch((e) => notice(e.message)) }), { dialog, body } = shell;
    const originalNotice = notice;
    notice = (value) => {
      originalNotice(value);
      if (dialog.open) shell.notify(value);
    };
    const goNative = () => {
      dialog.close();
      onNative();
    };
    const routes = { "通用": "general", "外观与记忆设置": "general", "能力库": "capabilities", "能力": "capabilities", "用量统计": "usage", "用量": "usage", "自动化任务": "schedules", "定时任务": "schedules", "Bot 密钥管理": "secrets", "密钥": "secrets", "连接器": "connectors", "Bot MCP 授权": "connectors", "关于 DriFox Bot": "about", "备份与恢复": "about", "扩展功能": "about", "任务恢复中心": "about", "反馈": "feedback" };
    const show2 = (name, options = {}) => {
      generation++;
      shell.show(name, options.page || routes[name] || shell.route(), options);
      return generation;
    };
    dialog.addEventListener("close", () => {
      generation++;
    });
    dialog.addEventListener("settings-error", (event) => notice(event.detail.message || "操作失败。"));
    const info = (text) => body.append(el("p", text, "feature-note"));
    async function preferences() {
      show2("外观与记忆设置");
      const prefs = getState().prefs || {};
      const appearanceMode = select([["host", "跟随 DriFox"], ["independent", "Bot 独立外观"]], prefs.appearanceMode || "host");
      const appearance = select([["light", "浅色"], ["dark", "暗色"]], prefs.appearance || "light");
      appearanceMode.setAttribute("aria-label", "明暗模式同步");
      appearance.setAttribute("aria-label", "Bot 独立明暗模式");
      const syncAppearance = () => {
        appearance.disabled = appearanceMode.value !== "independent";
      };
      appearanceMode.onchange = syncAppearance;
      syncAppearance();
      const theme = select(Object.entries(THEMES).map(([id, t]) => [id, t.label]), prefs.theme || "drifox");
      theme.setAttribute("aria-label", "主题");
      const color = input("", prefs.accent || "#4d6bfe");
      color.type = "color";
      const motion = select([["quiet", "安静"], ["normal", "普通"], ["lively", "活泼"]], prefs.motion || "normal");
      const review = el("input");
      review.type = "checkbox";
      review.checked = prefs.memoryReview !== false;
      body.append(label("明暗模式同步", appearanceMode), label("Bot 独立明暗模式", appearance), label("主题", theme), label("强调色", color), label("头像动效", motion), label("记忆建议", review));
      info("明暗模式位于插件设置的“通用 → 外观”；可跟随 DriFox，也可独立选择浅色或深色。此选项随团队备份迁移。");
      info("本机识别明确的偏好，确认后才保存。不会额外调用模型。");
      body.append(button3("保存", async () => {
        await savePreferences({ appearanceMode: appearanceMode.value, appearance: appearance.value, theme: theme.value, accent: color.value, motion: motion.value, memoryReview: review.checked });
        notice("设置已保存。");
        dialog.close();
      }), button3("恢复主题强调色", async () => {
        await savePreferences({ accent: null });
        dialog.close();
      }));
    }
    const advanced = createAdvanced({ body, show: show2, call, getState, notice, download, isCurrent: (token) => token === generation && dialog.open });
    const extensions = createExtensions({ body, show: show2, call, getState, notice, download, isCurrent: (token) => token === generation && dialog.open });
    async function connectors() {
      const token = show2("连接器");
      body.append(button3("管理 Bot MCP 授权", () => advanced.mcp()), button3("管理 Bot 密钥", () => advanced.secrets()));
      info("使用 DriFox MCP 连接器，每位成员使用自己的工具设置。此处读取真实状态；新增、登录与启停在 DriFox MCP 设置完成。");
      const view = await call("team.connectors");
      if (token !== generation) return;
      if (!view.servers.length) info("当前没有已配置的 MCP 连接器。");
      for (const server of view.servers) {
        const status = view.statuses.find((s) => s.serverId === server.id);
        const row3 = el("section", "", "feature-card");
        row3.append(el("strong", server.name), el("p", server.enabled === false ? "已停用" : status?.state || "状态未报告"), el("small", status?.tools !== void 0 ? "工具数：" + status.tools : ""));
        if (status?.error) row3.append(el("p", status.error));
        body.append(row3);
      }
      body.append(button3("刷新", connectors), button3("返回编码", () => {
        dialog.close();
        onNative();
      }));
    }
    async function capabilities(editing, botId, refresh = false, query = "") {
      const state = getState(), bots = state.bots;
      const owner = bots.find(b => b.id === (botId || state.selection?.id)) || bots[0];
      botId = owner?.id;
      const token = show2("能力", { page: "capabilities" });
      const view = await call("team.capabilities", { botId: owner?.id, refresh });
      if (token !== generation) return;
      const registered = view.skills || [], labels = new Map(registered.map(s => [s.name, s.label]));
      const available = registered.filter(s => !s.missing);
      const all = [...view.items, ...available];
      function labelOf(item) {
        return item.label ? item.label + " · " + item.source : item.name;
      }
      const current = () => getState().bots.find(b => b.id === owner?.id)?.capabilities || [];
      let syncSkills = () => {};
      if (!editing) {
        const section = el("section", "", "bt-set-section dri-skills");
        const heading = el("h3"), tools = el("div", "", "dri-skill-tools"), rows = el("div", "", "bt-set-card dri-skill-list");
        const target = select(bots.map(b => [b.id, b.name]), owner?.id);
        target.className = "bt-select";
        target.setAttribute("aria-label", "分配技能给 Bot");
        target.onchange = () => capabilities(void 0, target.value, false, search.value);
        const search = input("搜索技能、说明或来源", query);
        search.className = "bt-input";
        search.setAttribute("aria-label", "搜索 DriFox 技能");
        const reload = button3("刷新", () => capabilities(void 0, owner?.id, true, search.value));
        reload.className = "bt-soft bt-soft-sm";
        tools.append(target, search, reload);
        const hint = el("p", view.skillError || "分配后，下次对话将读取技能原文。工具权限仍由 Bot 设置控制。", "feature-note");
        let assignedOnly = false;
        const filterButton = button3("只看已分配", () => {
          assignedOnly = !assignedOnly;
          filterButton.setAttribute("aria-pressed", String(assignedOnly));
          filterButton.textContent = assignedOnly ? "显示全部" : "只看已分配";
          syncSkills();
        });
        filterButton.className = "dri-skill-filter";
        const title = el("div", "", "dri-skill-title");
        title.append(heading, filterButton);
        section.append(title, tools, hint, rows);
        body.append(section);
        const entries = registered.map(skill => {
          const row = el("div", "", "bt-set-row"), copy = el("div", "", "bt-set-copy");
          const name = el("span", skill.label, "dri-skill-name"), detail = el("span", skill.description || "", "dri-skill-description");
          name.append(el("small", skill.source + (skill.preferred ? " · 偏好" : "")));
          detail.title = skill.description || "";
          detail.onclick = () => detail.classList.toggle("expanded");
          copy.append(name, detail);
          const toggle = button3("", async () => {
            toggle.disabled = true;
            try {
              await save({botIds: [owner.id], names: [skill.name], mode: current().includes(skill.name) ? "remove" : "add"});
              assignment.refreshCounts();
            } finally {
              toggle.disabled = false;
            }
          });
          toggle.className = "bt-soft bt-soft-sm";
          row.append(copy, toggle);
          rows.append(row);
          return {row, skill, toggle, text: [skill.label,skill.source,skill.description].join(" ").toLowerCase()};
        });
        const empty = el("div", "", "pi-settings-empty");
        rows.append(empty);
        syncSkills = () => {
          const assigned = current(), filter = search.value.trim().toLowerCase();
          const viaPack = new Set(view.items.filter(i => i.kind === "pack" && assigned.includes(i.name)).flatMap(i => i.items || []));
          let visible = 0, count = 0;
          for (const {row, skill, toggle, text} of entries) {
            const direct = assigned.includes(skill.name), inherited = viaPack.has(skill.name);
            if ((direct || inherited) && !skill.missing) count++;
            row.hidden = !text.includes(filter) || ((assignedOnly || skill.missing) && !direct && !inherited);
            if (!row.hidden) visible++;
            toggle.disabled = !owner || (!direct && (inherited || !!skill.missing));
            toggle.textContent = direct ? (skill.missing ? "移除" : "已分配") : inherited ? "能力包" : "分配";
            toggle.setAttribute("aria-pressed", String(direct || inherited));
            toggle.title = direct ? "点击移除直接分配" : inherited ? "由能力包提供" : "分配给 " + (owner?.name || "Bot");
            toggle.setAttribute("aria-label", toggle.title + " · " + skill.label);
          }
          heading.textContent = "DriFox 技能 · " + available.length + " 项，已分配 " + count + " 项";
          empty.hidden = !!visible;
          empty.textContent = filter ? "没有匹配的技能" : assignedOnly ? "还没有分配技能" : "当前没有可用技能";
        };
        search.oninput = syncSkills;
        syncSkills();
      }
      async function save(change) {
        await assignCapabilities(change);
        if (token === generation) syncSkills();
      }
      const shared = el("section", "", "bt-set-section"), toolbar = el("div", "", "pi-capability-toolbar"), list = el("div", "", "bt-set-card"), importArea = el("div");
      shared.append(el("h3", "共享能力"), toolbar, list);
      body.append(shared);
      toolbar.append(button3("添加能力", () => capabilities({ kind: "skill" }, botId)), button3("导入 Skill", () => {
        importArea.hidden = !importArea.hidden;
      }));
      for (const b of toolbar.children) b.className = "bt-soft bt-soft-sm";
      if (!view.items.length) list.hidden = true;
      for (const item of view.items) {
        const card2 = el("div", "", "bt-connector"), head = el("div", "", "bt-connector-head"), copy2 = el("span", "", "bt-connector-text"), actions = el("div", "", "bt-connector-actions");
        copy2.append(el("span", item.name, "bt-connector-name"), el("span", item.description || (item.kind === "pack" ? "能力包 · " + item.items.map(key => labels.get(key) || key).join("、") : item.kind === "skill" ? "Skill" : "MCP"), "bt-connector-status"));
        const edit = button3("编辑", () => capabilities(item, botId)), remove = button3("删除", async () => {
          if (remove.dataset.confirm !== "yes") {
            remove.dataset.confirm = "yes";
            remove.textContent = "再次点击删除";
            return;
          }
          await call("team.capability.delete", { name: item.name });
          await capabilities(void 0, botId);
        });
        edit.className = remove.className = "bt-soft bt-soft-sm";
        actions.append(edit, remove);
        head.append(copy2, actions);
        card2.append(head);
        list.append(card2);
      }
      importArea.hidden = true;
      body.append(importArea);
      const disposeImport = mountSkillImport({ body: importArea, call, notice, isCurrent: () => token === generation && dialog.open, onImported: () => capabilities(void 0, botId) });
      if (editing) {
        const saved = Boolean(editing.name), form = el("form", "", "bt-set-card pi-capability-form"), name = input("例如 research-skill", editing.name), kind = select([["skill", "Skill"], ["pack", "能力包"], ["mcp", "DriFox MCP 引用"]], editing.kind || "skill"), description = input("用途描述", editing.description), fields = el("div"), content = el("textarea");
        content.value = editing.content || "";
        content.rows = 5;
        name.required = true;
        name.maxLength = 32;
        if (saved) {
          name.disabled = true;
          kind.disabled = true;
        }
        const mcp = await call("team.connectors");
        if (token !== generation) return;
        const server = select(mcp.servers.map((s) => [s.id, s.name]), editing.serverId), children = el("fieldset");
        children.append(el("legend", "选择能力包成员"));
        for (const item of [...view.items, ...registered].filter(i => i.kind !== "pack" && (!i.missing || editing.items?.includes(i.name)))) {
          const cb = el("input");
          cb.type = "checkbox";
          cb.value = item.name;
          cb.checked = (editing.items || []).includes(item.name);
          children.append(label(labelOf(item), cb));
        }
        const draw = () => {
          fields.replaceChildren();
          if (kind.value === "skill") fields.append(label("Skill 指令", content));
          else if (kind.value === "mcp") fields.append(label("DriFox 连接器", server));
          else fields.append(children);
        };
        kind.onchange = draw;
        draw();
        const save = el("button", saved ? "保存修改" : "添加能力", "bt-soft bt-soft-sm");
        save.type = "submit";
        form.append(label("名称", name), label("类型", kind), label("说明", description), fields, button3("取消", () => capabilities(void 0, botId)), save);
        body.append(form);
        form.onsubmit = async (e) => {
          e.preventDefault();
          save.disabled = true;
          try {
            await call("team.capability.save", { name: name.value, kind: kind.value, description: description.value, content: content.value, serverId: server.value, items: [...children.querySelectorAll("input:checked")].map((i) => i.value) });
            await capabilities(void 0, botId);
          } catch (e2) {
            notice(e2.message);
          } finally {
            save.disabled = false;
          }
        };
      }
      const assignment = mountCapabilityAssignment({ body, items: all, getState, botId: owner?.id, isCurrent: () => token === generation && dialog.open, save });
      assignment.section.hidden = true;
      const showAssignment = button3("批量分配", () => {
        assignment.section.hidden = !assignment.section.hidden;
        if (!assignment.section.hidden) assignment.section.scrollIntoView({ block: "start", behavior: "smooth" });
      });
      showAssignment.className = "bt-soft bt-soft-sm";
      toolbar.append(showAssignment);
      disposeBody = () => {
        disposeImport();
        assignment.dispose();
      };
      void installedPlugins(token);
    }
    async function usage(options = {}) {
      const token = show2("用量统计");
      const now = Date.now();
      const range = select([["1", "24 小时"], ["7", "7 天"], ["30", "30 天"], ["90", "90 天"], ["365", "一年"], ["custom", "自选日期"]], String(options.days || 30));
      const owner = select([["", "全部 Bot"], ...getState().bots.map((b) => [b.id, b.name])], options.botId || "");
      const from = input("", options.from || new Date(now - 30 * 864e5).toLocaleDateString("sv-SE")), to = input("", options.to || new Date(now).toLocaleDateString("sv-SE"));
      from.type = to.type = "date";
      const filters = el("div", "", "feature-filters");
      filters.append(range, owner, from, to, button3("查看", () => usage({ days: range.value, botId: owner.value, from: from.value, to: to.value })));
      body.append(filters);
      const fromMs = options.days === "custom" ? (/* @__PURE__ */ new Date(from.value + "T00:00:00")).getTime() : now - Number(options.days || 30) * 864e5;
      const toMs = options.days === "custom" ? (/* @__PURE__ */ new Date(to.value + "T23:59:59")).getTime() : now;
      const view = await call("team.usage", { fromMs, toMs, botId: options.botId || void 0 });
      if (token !== generation) return;
      const summary = el("div", "", "feature-card");
      summary.append(el("strong", num(view.total.tokens) + " tokens"), el("p", "输出 " + num(view.total.outputTokens) + " tokens · " + view.total.records + " 条任务/调用记录"), el("small", view.total.incomplete ? "部分记录没有报告 Token。" : "已按报告的用量统计。"));
      body.append(summary);
      const rows = (name, data) => {
        body.append(el("h3", name));
        const table = el("table", "", "feature-table");
        const head = el("tr");
        head.append(el("th", "名称"), el("th", "Token"), el("th", "调用"));
        table.append(head);
        for (const row3 of data) {
          const tr = el("tr");
          tr.append(el("td", row3.name || row3.id), el("td", num(row3.tokens)), el("td", String(row3.calls)));
          table.append(tr);
        }
        body.append(table);
      };
      rows("按 Bot", view.bots);
      rows("按模型", view.models);
      body.append(el("h3", "每日用量"));
      const bars = el("div", "", "usage-bars"), max = Math.max(1, ...view.days.map((d) => d.tokens || 0));
      for (const day2 of view.days) {
        const row3 = el("div", "", "usage-bar-row"), bar = el("span", "", "usage-bar");
        bar.style.width = Math.max(1, (day2.tokens || 0) / max * 100) + "%";
        row3.title = day2.id + " · " + num(day2.tokens);
        row3.append(el("small", day2.id), bar, el("small", num(day2.tokens)));
        bars.append(row3);
      }
      body.append(bars);
      info(view.coverage);
      body.append(button3("导出统计 JSON", () => download("DriFox-Bot-usage.json", JSON.stringify(view, null, 2), "application/json")));
    }
    async function schedules(editing, botId, destination) {
      const token = show2("定时任务", { page: "schedules", single:!!botId });
      info("打开 Bot 后，请保持 DriFox 运行。定时任务只发送任务文本，工具调用仍需审批。");
      const editor = editing ? el("div", "", "dri-schedule-editor") : null;
      if (editor) body.append(editor);
      const view = await call("team.schedules");
      if (token !== generation) return;
      const state = getState();
      const tasks = view.tasks.filter((task) => !botId || task.targetKind === "bot" && task.targetId === botId);
      const choices = [...state.bots.map((b) => ["bot:" + b.id, b.name]), ...state.rooms.map((r) => ["room:" + r.id, "群聊 · " + r.name])];
      const recipients = new Map(choices);
      if (!editing) {
        const create = button3("新建定时任务", () => schedules("new", botId, destination));
        const header = el("div", "", "dri-schedule-header");
        header.append(el("strong", tasks.length ? "任务列表 · " + tasks.length : "还没有定时任务"), create);
        body.append(header);
        for (const task of tasks) {
          const card2 = el("section", "", "feature-card");
          const recipient = recipients.get(task.targetKind + ":" + task.targetId) || "接收者已不可用";
          const next = task.enabled && task.nextAt ? " · 下次执行 " + localISO(new Date(task.nextAt)).replace("T", " ") : "";
          const status = task.enabled ? RUN_LABELS[task.status] || task.status : "已暂停";
          card2.append(el("strong", task.title));
          if (task.prompt !== task.title) card2.append(el("p", task.prompt));
          card2.append(el("p", "发送给 " + recipient + " · " + status + next, "feature-note"));
          if (task.error) card2.append(el("p", task.error, "message-error"));
          if (task.workspace) card2.append(el("p", "工作区 " + task.workspace, "feature-note"));
          card2.append(button3("编辑", () => schedules(task, botId, destination)), button3(task.enabled ? "暂停" : "启用", async () => {
            await call("team.schedule.toggle", { id: task.id, enabled: !task.enabled });
            await schedules(null, botId, destination);
          }));
          const remove = button3("删除", async () => {
            if (remove.dataset.confirm !== "yes") {
              remove.dataset.confirm = "yes";
              remove.textContent = "再次点击确认删除";
              return;
            }
            await call("team.schedule.delete", { id: task.id });
            await schedules(null, botId, destination);
          });
          card2.append(remove);
          if (task.runs?.length) {
            const details = el("details");
            details.append(el("summary", "最近执行记录（派发不等于完成）"));
            for (const run2 of task.runs.slice(-10).reverse()) details.append(el("p", new Date(run2.at).toLocaleString() + " · " + (RUN_LABELS[run2.status] || run2.status) + (run2.error ? " · " + run2.error : "")));
            card2.append(details);
          }
          body.append(card2);
        }
        await mountFileWaits({
          body, call, getState, notice, isCurrent: () => token === generation,
          refresh: () => schedules(null, botId, destination), selectChat,
          preferredId: botId || (destination?.kind === "bot" ? destination.id : null),
          editBot: bot => {
            // 已有 Bot 复用当前设置窗口，关闭事件会卸下刚挂载的表单。
            if (!bot) dialog.close();
            return editEntity("bot", bot);
          }
        });
        return;
      }
      editor.append(el("h3", editing?.id ? "编辑任务" : "新建任务"));
      const form = el("form", "", "feature-form"), name = input("任务名称", editing?.title), prompt = el("textarea");
      prompt.placeholder = "具体任务、输入、输出和验收要求";
      prompt.value = editing?.prompt || "";
      prompt.rows = 4;
      prompt.required = true;
      name.required = !!editing?.id;
      const suggestedName = () => Array.from(prompt.value.trim().split(/[\r\n]/, 1)[0].trim()).slice(0, 40).join("");
      if (!editing?.id) {
        const preview = () => {
          const title = suggestedName();
          name.placeholder = title ? "自动取名 · " + title : "留空时使用任务内容的第一行";
        };
        prompt.addEventListener("input", preview);
        preview();
      }
      const target = select(choices,
        editing?.id ? editing.targetKind + ":" + editing.targetId :
        destination ? destination.kind + ":" + destination.id : botId ? "bot:" + botId : choices[0]?.[0]);
      target.setAttribute("aria-label","定时任务接收者");
      const kind = select([["at", "指定时间"], ["every", "固定间隔"], ["daily", "每天"], ["weekly", "每周"]], editing?.when?.kind || "at");
      const initial = editing?.when?.at ? localISO(new Date(editing.when.at)) : "";
      const date = input("年-月-日", initial.slice(0, 10)), clock = input("时:分", initial.slice(11));
      date.type = "date";
      clock.type = "time";
      const onceFields = el("div", "", "dri-schedule-once");
      onceFields.append(label("日期", date), label("时刻（本机时间）", clock));
      const when = el("div"), time = input("", editing?.when?.time || "09:00"), minutes = input("", String(editing?.when?.minutes || 60)), zone = input("IANA 时区", editing?.when?.timeZone || Intl.DateTimeFormat().resolvedOptions().timeZone);
      const shortcuts = el("div", "", "dri-schedule-times");
      for (const [label, delay] of [["10 分钟后", 10], ["1 小时后", 60], ["明早 9 点", 0]]) {
        shortcuts.append(button3(label, () => {
          const value = new Date();
          if (delay) value.setMinutes(value.getMinutes() + delay);
          else {
            value.setDate(value.getDate() + 1);
            value.setHours(9, 0, 0, 0);
          }
          [date.value, clock.value] = localISO(value).split("T");
          clock.dispatchEvent(new Event("input", { bubbles: true }));
          clock.focus();
        }));
      }
      time.type = "time";
      minutes.type = "number";
      minutes.min = 1;
      minutes.max = 10080;
      const days = el("fieldset");
      days.append(el("legend", "星期"));
      for (let n = 1; n <= 7; n++) {
        const cb = el("input");
        cb.type = "checkbox";
        cb.value = n;
        cb.checked = (editing?.when?.weekdays || [1]).includes(n);
        days.append(label(["", "一", "二", "三", "四", "五", "六", "日"][n], cb));
      }
      const timing = () => {
        when.replaceChildren();
        if (kind.value === "at") when.append(onceFields, shortcuts);
        else if (kind.value === "every") when.append(label("每隔多少分钟", minutes));
        else {
          when.append(label("时刻", time), label("时区", zone));
          if (kind.value === "weekly") when.append(days);
        }
      };
      kind.onchange = timing;
      timing();
      const save = el("button", editing?.id ? "保存修改" : "创建任务", "soft-button");
      save.type = "submit";
      const errorText = el("p", "", "dri-schedule-error");
      errorText.setAttribute("role", "alert");
      const fromDraft = destination && editing?.prompt && !editing.id;
      const cancel = button3("取消", () => fromDraft ? dialog.close() : schedules(null, botId, destination));
      const actions = el("div", "", "dri-schedule-actions");
      actions.append(cancel, save);
      form.append(label(editing?.id ? "名称" : "名称（选填）", name), label("发送给", target),
        label("任务内容", prompt), label("何时执行", kind), when, errorText, actions);
      form.noValidate = true;
      const clearError = () => {
        errorText.textContent = "";
        actions.before(errorText);
        form.querySelector("[aria-invalid]")?.removeAttribute("aria-invalid");
      };
      form.addEventListener("input", clearError);
      form.addEventListener("change", clearError);
      const invalid = (field, message) => {
        errorText.textContent = message;
        (field.closest(".dri-schedule-once, fieldset") || field.closest("label")).after(errorText);
        field.setAttribute("aria-invalid", "true");
        field.focus();
      };
      editor.append(form);
      form.onsubmit = async (event) => {
        event.preventDefault();
        if (save.disabled) return;
        clearError();
        if (editing?.id && !name.value.trim()) return invalid(name, "请填写任务名称。");
        if (!recipients.has(target.value)) return invalid(target, "请选择接收任务的智能体或群聊。");
        if (!prompt.value.trim()) return invalid(prompt, "请填写任务内容。");
        const once = kind.value === "at";
        const local = date.value + "T" + clock.value;
        const scheduled = once ? new Date(local) : null;
        if (once && (!date.value || !clock.value)) {
          return invalid(!date.value ? date : clock, "请填写日期和时间，也可以点选下方的常用时间。");
        }
        if (once && (!Number.isFinite(scheduled.getTime()) || localISO(scheduled) !== local)) {
          return invalid(clock, "本机时间不存在，请核对日期和时刻。");
        }
        if (once && scheduled.getTime() <= Date.now()) return invalid(date, "请选择晚于现在的时间。");
        const interval = Number(minutes.value);
        if (kind.value === "every" && (!Number.isInteger(interval) || interval < 1 || interval > 10080)) {
          return invalid(minutes, "请输入 1 到 10080 之间的整数分钟数。");
        }
        const weekdays = [...days.querySelectorAll("input:checked")].map((i) => Number(i.value));
        if (kind.value === "daily" || kind.value === "weekly") {
          if (!/^([01]\d|2[0-3]):[0-5]\d$/.test(time.value)) return invalid(time, "请用 24 小时制填写执行时刻，例如 09:00。");
          if (kind.value === "weekly" && !weekdays.length) return invalid(days.querySelector("input"), "请至少选择一天。");
        }
        save.disabled = cancel.disabled = true;
        try {
          const [targetKind, targetId] = target.value.split(":");
          await call("team.schedule.save", {
            id: editing?.id, title: name.value.trim() || suggestedName(), prompt: prompt.value, targetKind, targetId,
            when: { kind: kind.value, at: scheduled?.toISOString() || null, time: time.value,
              minutes: interval, timeZone: zone.value.trim(), weekdays }
          });
          if (token === generation) await schedules();
        } catch (error) {
          errorText.textContent = error.message || "保存任务失败，请重试。";
        } finally {
          save.disabled = cancel.disabled = false;
        }
      };
    }
    async function history(query = "") {
      const token = show2("搜索聊天记录"), form = el("form"), q = input("搜索消息内容", query);
      const search = el("button", "搜索", "soft-button");
      search.type = "submit";
      form.append(q, search);
      body.append(form);
      form.onsubmit = (event) => {
        event.preventDefault();
        history(q.value).catch(() => {
        });
      };
      q.focus();
      if (!query) return;
      const view = await call("team.history.search", { query });
      if (token !== generation) return;
      if (!view.results.length) info("没有匹配的消息。");
      for (const result of view.results) {
        const row3 = el("section", "", "feature-card");
        row3.append(button3(result.name + (result.archived ? " · 已归档" : "") + " · " + result.who, () => {
          if (result.archived) return archivedHistory(result);
          selectChat(result.kind, result.targetId, result.lineId);
          dialog.close();
        }), el("p", result.text), el("small", new Date(result.at).toLocaleString()));
        body.append(row3);
      }
    }
    async function archivedHistory(result) {
      const token = show2(result.name + " · 已归档的聊天");
      info("删除前保存的历史，仅供阅读。");
      const view = await call("team.transcript", { kind: result.kind, id: result.targetId });
      if (token !== generation) return;
      let anchor;
      for (const line of view.lines || []) {
        const row3 = el("section", "", "feature-card");
        row3.append(el("strong", line.who || ""), el("p", line.text || ""), el("small", new Date(line.at).toLocaleString()));
        if (line.id === result.lineId) {
          anchor = row3;
          row3.dataset.searchMatch = "true";
        }
        body.append(row3);
      }
      anchor?.scrollIntoView({ block: "center", behavior: "instant" });
    }
    async function memory(bot, { group = false, single = false } = {}) {
      if (!bot?.id) {
        notice("请先保存机器人，再管理记忆。");
        return;
      }
      const target = group ? { roomId: bot.id } : { botId: bot.id };
      const token = show2(bot.name + (group ? " · 群聊记忆" : " · 长期记忆"), {single});
      const panel = el("section", "", "pi-memory-panel");
      body.append(panel);
      if (group) panel.append(el("p", "仅本群成员在此群聊中读取和更新这些记忆；不会自动写入其他群聊或私聊。历史上已保存到机器人或团队的条目不会被自动移动。", "feature-note"));
      const summary = el("div", "", "feature-card"), entries = el("div"), text = el("textarea");
      text.placeholder = "询问已保存的记忆，或说明要增加、纠正、删除的内容";
      text.rows = 3;
      const scope = select(group ? [["group", "本群共享记忆"]] : [["own", "机器人记忆"], ["team", "团队共享记忆"]]);
      const topic = input("主题（可留空）");
      const draw = async (regenerate = false) => {
        clearTimeout(memoryTimer);
        const view = await call("team.memory.view", { ...target, summarize: true, regenerate });
        if (token !== generation || !dialog.open) return;
        summary.replaceChildren(el("strong", "记忆摘要"), el("p", view.summary?.text || (view.summarizing ? "正在生成摘要…" : "尚无摘要。")));
        if (view.error) summary.append(el("p", view.error, "message-error"));
        summary.append(el("small", group ? "本群 " + view.sizes.group + " / " + view.limits.main + " 字符" : "机器人 " + view.sizes.own + " / " + view.limits.main + " 字符；团队 " + view.sizes.team + " 字符"));
        entries.replaceChildren();
        for (const entry of view.entries) {
          const row3 = el("section", "", "feature-card");
          const when = new Date(entry.added);
          const date = Number.isFinite(when.getTime()) ? when.toLocaleString("zh-CN", {
            year:"numeric", month:"numeric", day:"numeric", hour:"2-digit", minute:"2-digit"
          }) : "";
          const scopeName = { team: "团队", group: "本群", own: "当前助手" }[entry.scope] || "当前助手";
          row3.append(el("small", [scopeName, entry.topic, date].filter(Boolean).join(" · ")), el("p", entry.text));
          if (entry.source) row3.append(el("small", "来源：" + entry.source));
          if (entry.evidence) {
            row3.append(el("p", "原话：" + entry.evidence, "feature-note"), button3("查看原话", async () => {
              const result = await call("team.history.search", { query: entry.evidence, kind: group ? "room" : "bot", id: bot.id });
              const match = result.results?.find((r) => r.who === "User" && (!entry.lineId || r.lineId === entry.lineId));
              if (!match) {
                notice("原话可能已归档或清理，请按来源记录核对。");
                return;
              }
              selectChat(match.kind, match.targetId, match.lineId);
              dialog.close();
            }));
          }
          const remove = button3("删除", async () => {
            if (remove.dataset.confirm !== "yes") {
              remove.dataset.confirm = "yes";
              remove.textContent = "确认删除";
              return;
            }
            await call("team.memory.forget", { ...target, entryId: entry.id, scope: entry.scope, text: entry.text, topic: entry.topic });
            await draw();
          });
          row3.append(remove);
          entries.append(row3);
        }
        if (!view.entries.length) entries.append(el("p", "尚无记忆。"));
        if (view.summarizing) memoryTimer = setTimeout(() => draw().catch(() => {
        }), 1200);
      };
      const advanced = single ? el("details", "", "dri-memory-edit") : panel;
      const regenerate = button3("重新生成摘要", () => draw(true));
      if (single) {
        advanced.append(el("summary", "添加或调整记忆"));
        panel.append(el("p", "在对话里说“记住”加上偏好，确认后就能在其他任务中使用。", "feature-note"), entries, advanced);
      } else {
        panel.append(summary, regenerate, entries);
      }
      advanced.append(label("记忆范围", scope), label("主题", topic), text);
      advanced.append(button3("添加条目", async () => {
        await call("team.memory.add", { ...target, text: text.value, scope: scope.value, topic: topic.value || void 0 });
        text.value = "";
        await draw();
      }), button3("询问或更新记忆", async () => {
        const reply = await call("team.memory.ask", { ...target, text: text.value });
        notice(reply.reply || reply.text || JSON.stringify(reply));
        text.value = "";
        await draw();
      }));
      if (single) advanced.append(summary, regenerate);
      await draw();
    }
    async function backups() {
      const token = show2("备份与恢复");
      info("更新保留原配置；卸载重装时，从独立备份找回 Bot、群聊、头像、记忆和插件聊天记录。自动保留最近 30 份备份。");
      const view = await call("team.backup", { action: "status" });
      if (token !== generation) return;
      mountTeamTemplates({ body, call, notice, isCurrent: () => token === generation, download, update, getState });
      info("本机独立备份：" + view.path);
      if (view.error) info("备份异常：" + view.error);
      if (view.recovered) info("本次启动已恢复：" + view.recovered.reason);
      if (view.pending) {
        info("已准备恢复。请完整退出并重新打开 DriFox，旧任务不会自动重跑；定时任务将暂停，检查后可重新启用。");
        body.append(button3("取消待恢复操作", async () => {
          await call("team.backup", { action: "cancel" });
          await backups();
        }));
      }
      body.append(button3("立即备份", async () => {
        await call("team.backup", { action: "create" });
        await backups();
        notice("已生成独立备份。");
      }), button3("导出备份文件", async () => {
        const text = await call("team.backup", { action: "export" });
        download("DriFox-Bot-个人备份-" + (/* @__PURE__ */ new Date()).toISOString().replace(/[:.]/g, "-") + ".json", text, "application/json");
      }));
      body.append(button3("单独导出／导入加密密钥", () => advanced.secrets()));
      info("密钥不包含在普通个人备份中。迁移时另行导出加密密钥文件；本地 MCP 路径需要在新电脑检查后启用。");
      info("导出的个人备份含配置、记忆与插件聊天，请自行保管。新电脑安装插件后，在此导入个人备份；DriFox 模型账号、编码会话和电脑上的文件需要另行迁移。");
      const file = el("input");
      file.type = "file";
      file.accept = ".json,application/json";
      file.setAttribute("aria-label", "选择个人备份文件");
      const preview = el("section", "", "feature-card");
      preview.hidden = true;
      body.append(label("从文件恢复", file), preview);
      file.onchange = async () => {
        const selected2 = file.files?.[0];
        if (!selected2) return;
        preview.hidden = false;
        preview.replaceChildren(el("p", "正在检查备份…"));
        try {
          if (selected2.size > 32 * 1024 * 1024) throw Error("备份文件最多 32 MB。");
          const text = await selected2.text(), upload = await call("team.backup", { action: "begin" });
          for (let offset = 0; offset < text.length; offset += 6e3) await call("team.backup", { action: "chunk", id: upload.id, offset, chunk: text.slice(offset, offset + 6e3) });
          const checked = await call("team.backup", { action: "preview", id: upload.id });
          if (token !== generation) return;
          preview.replaceChildren(el("strong", checked.bots + " 个 Bot，" + checked.rooms + " 个群聊"), el("p", "备份时间：" + new Date(checked.at).toLocaleString()), el("p", "恢复将替换当前团队。会先备份当前数据，重启 DriFox 后生效。"));
          preview.append(button3("确认恢复这份个人备份", async () => {
            await call("team.backup", { action: "commit", id: upload.id });
            await backups();
            notice("备份已准备好，请完整退出并重新打开 DriFox。");
          }));
        } catch (error) {
          preview.replaceChildren(el("p", error.message, "message-error"));
        }
      };
      body.append(el("h3", "本机恢复点"));
      if (!view.items.length) info("还没有恢复点，点击“立即备份”创建。");
      for (const item of view.items) {
        const row3 = el("section", "", "feature-card");
        row3.append(el("strong", new Date(item.at).toLocaleString()), el("p", item.bots + " 个 Bot · " + item.rooms + " 个群聊"));
        const restore = button3("恢复这份备份", async () => {
          if (!restore.dataset.confirm) {
            restore.dataset.confirm = "yes";
            restore.textContent = "再次点击确认替换当前团队";
            return;
          }
          await call("team.backup", { action: "restore", id: item.id });
          await backups();
          notice("已准备恢复，请完整退出并重新打开 DriFox。");
        });
        row3.append(restore);
        body.append(row3);
      }
    }
    async function installedPlugins(ticket) {
      const section2 = el("section", "", "bt-set-section pi-installed-plugins"), actions = el("div", "", "bt-actions"), list = el("div", "", "bt-set-card"), status = el("p", "正在读取 DriFox 插件…", "feature-note");
      section2.append(el("h3", "已安装的 DriFox 插件"), el("p", "由 DriFox 管理安装和启停；与上方可分配给 Bot 的 Skill 能力库分别显示。", "feature-note"), actions, list);
      const manage = button3("返回编码", goNative), mcp = button3("连接 MCP", () => advanced.mcp());
      manage.className = mcp.className = "bt-soft bt-soft-sm";
      actions.append(mcp, manage);
      list.append(status);
      body.append(section2);
      const load = async () => {
        status.textContent = "正在读取 DriFox 插件…";
        list.replaceChildren(status);
        try {
          const result = await call("team.plugins");
          if (ticket !== generation || !dialog.open) return;
          const rows = Array.isArray(result) ? result : result?.plugins || [];
          list.replaceChildren();
          const labels2 = { ready: "可用", disabled: "已停用", enabled: "已启用", installed: "已安装", error: "异常" };
          for (const item of rows) {
            const card2 = el("div", "", "bt-connector"), head = el("div", "", "bt-connector-head"), copy2 = el("span", "", "bt-connector-text"), value = item.status || (item.enabled === false ? "disabled" : "installed");
            copy2.append(el("span", item.name || item.manifest?.name || item.id, "bt-connector-name"), el("span", [item.version || item.manifest?.version, labels2[value] || value].filter(Boolean).join(" · "), "bt-connector-status"));
            head.append(copy2);
            card2.append(head);
            list.append(card2);
          }
          if (!rows.length) list.append(el("div", "暂无可显示的 DriFox 插件；可在 DriFox 设置中管理。", "pi-settings-empty"));
        } catch {
          if (ticket !== generation || !dialog.open) return;
          const retry = button3("重新读取", load);
          retry.className = "bt-soft bt-soft-sm";
          status.textContent = "暂时无法读取 DriFox 插件列表，请重试或前往 DriFox 设置查看。";
          list.replaceChildren(status, retry);
        }
      };
      await load();
    }
    async function plugins() {
      return capabilities();
    }
    const attention = createAttention({ body, show: show2, call, isCurrent: (token) => token === generation && dialog.open, selectChat, close: () => dialog.close(), notice, recovery: advanced.recovery });
    const pages = createSettingsPages({ body, show: show2, call, getState, update, savePreferences, notice, onNative: goNative, download, editEntity, avatar: avatar2, cluster, isCurrent: (token) => token === generation && dialog.open, legacy: { openTeam: id => { dialog.close(); selectChat("room", id); }, preferences, capabilities, schedules, secrets: advanced.secrets, mcp: advanced.mcp, recovery: advanced.recovery, backups, extensions: extensions.extensions, history } });
    return { ...advanced, ...extensions, plugins, preferences: () => pages.open("general"), connectors: () => pages.open("connectors"), capabilities, usage: (options) => pages.open("usage", options), schedules, secrets: (botId) => pages.open("secrets", { botId }), history, archivedHistory, memory, backups, about: () => pages.open("about"), settings: (page) => pages.open(page || "general"), isSettingsOpen: shell.isOpen, presentEntity(kind, name, form, restore) {
      show2(name, { page: kind === "bot" ? "bots" : "groups", move: "in", back: () => pages.open(kind === "bot" ? "bots" : "groups") });
      const wrap = el("div", "", "bt-settings-form");
      wrap.append(form);
      body.append(wrap);
      disposeBody = restore;
    }, close() {
      extensions.dispose();
      shell.dispose();
    } };
  }
  function localISO(date) {
    const pad = (n) => String(n).padStart(2, "0");
    return date.getFullYear() + "-" + pad(date.getMonth() + 1) + "-" + pad(date.getDate()) + "T" + pad(date.getHours()) + ":" + pad(date.getMinutes());
  }

  return Object.freeze({
    soft, detailUsageLabel, profileLook, applyPreferences, createFeatures
  });
})();
