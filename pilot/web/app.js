(() => {
  const $ = (id) => document.getElementById(id);
  const state = {
    tab: "task", // "task" | "cmd"
    agent: localStorage.getItem("pilot_agent") || "codex",
    attachScreenshot: true,
    autoSendRelay: false,
    replyTargetId: null,
    streaming: true,
    zoomed: false,
    status: null,
    tasks: [],
    confirms: [],
    sse: null,
    lastSeq: 0,
  };

  function toast(msg, ms = 2600) {
    const el = $("toast");
    el.textContent = msg;
    el.classList.remove("hidden");
    clearTimeout(toast._t);
    toast._t = setTimeout(() => el.classList.add("hidden"), ms);
  }

  function esc(str) {
    return String(str ?? "").replace(/[&<>"']/g, (c) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    }[c]));
  }

  async function api(path, opts = {}) {
    const res = await fetch(path, {
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", ...(opts.headers || {}) },
      ...opts,
    });
    const text = await res.text();
    let data = {};
    try { data = text ? JSON.parse(text) : {}; } catch { data = { raw: text }; }
    return { status: res.status, ok: res.ok, data };
  }

  function initTheme() {
    const saved = localStorage.getItem("pilot_theme") || "light";
    document.documentElement.setAttribute("data-theme", saved);
    $("themeBtn").onclick = () => {
      const cur = document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark";
      document.documentElement.setAttribute("data-theme", cur);
      localStorage.setItem("pilot_theme", cur);
    };
  }

  async function pairWithInvite(code) {
    const ua = /Android/i.test(navigator.userAgent) ? "Android" : /iPhone|iPad/i.test(navigator.userAgent) ? "iOS" : "Browser";
    const r = await api("/api/v1/pair", {
      method: "POST",
      body: JSON.stringify({ invite: code, device_name: ua }),
    });
    if (!r.ok) {
      $("authMsg").textContent = r.data.detail || "配对失败，请重新扫码";
      showAuthGate();
      return false;
    }
    toast("设备配对成功");
    return true;
  }

  function showAuthGate(msg) {
    if (msg) $("authMsg").textContent = msg;
    $("authGate").classList.remove("hidden");
    $("cockpit").classList.add("hidden");
    $("composer").classList.add("hidden");
  }

  function showCockpit() {
    $("authGate").classList.add("hidden");
    $("cockpit").classList.remove("hidden");
    $("composer").classList.remove("hidden");
  }

  function updateScreenSrc() {
    const img = $("screenImg");
    if (state.streaming) {
      img.src = `/api/v1/screen.mjpeg?t=${Date.now()}`;
      $("streamToggleBtn").classList.add("active");
      $("streamToggleBtn").textContent = "实时流 · 开";
    } else {
      img.src = `/api/v1/screen.jpg?t=${Date.now()}`;
      $("streamToggleBtn").classList.remove("active");
      $("streamToggleBtn").textContent = "实时流 · 关";
    }
  }

  async function refreshAll() {
    const [st, tk, cf] = await Promise.all([
      api("/api/v1/status"),
      api("/api/v1/tasks?limit=40"),
      api("/api/v1/confirms"),
    ]);
    if (st.status === 401) {
      showAuthGate("会话已过期或已被吊销，请重新扫码配对。");
      return false;
    }
    if (!st.ok) {
      toast(st.data.detail || "状态拉取失败");
      return false;
    }
    state.status = st.data;
    state.tasks = tk.ok ? (tk.data.tasks || []) : [];
    state.confirms = cf.ok ? (cf.data.confirms || []) : [];
    renderWakeBar();
    renderStatus();
    renderAgentOpts();
    renderLiveStack();
    renderTasks();
    return true;
  }

  function renderWakeBar() {
    const bar = $("wakeBar");
    const apps = state.status?.wake_apps || [];
    bar.innerHTML = apps.map((a) => `
      <button class="wake-chip ${a.running ? "running" : ""}" data-wake="${esc(a.app_id)}" title="${esc(a.name)}">
        <span class="dot ${a.running ? "ok" : ""}" style="width:7px;height:7px;"></span>
        <span>${esc(a.short_label)}</span>
      </button>
    `).join("");
    bar.querySelectorAll("[data-wake]").forEach((btn) => {
      btn.onclick = async () => {
        const id = btn.getAttribute("data-wake");
        const r = await api(`/api/v1/wake/${encodeURIComponent(id)}`, { method: "POST" });
        if (r.ok && r.data.ok) {
          toast(r.data.action === "focused" ? `已置顶 ${r.data.name}` : `正在启动 ${r.data.name}`);
        } else {
          toast(r.data.message || r.data.detail || "启动失败");
        }
        setTimeout(refreshAll, 900);
      };
    });
  }

  function currentAgentInfo() {
    const list = state.status?.agents || [];
    return list.find((a) => a.id === state.agent) || null;
  }

  function renderStatus() {
    const s = state.status;
    if (!s) return;
    const b = s.brain || {};
    const ag = currentAgentInfo();
    $("agentSelect").value = state.agent;
    $("agentDot").className = "dot " + (ag?.available ? "ok" : "warn");
    $("connDot").className = "dot " + (b.connected ? "ok" : "err");
    const suffix = s.high_risk_blocked ? " · 公网受限" : "";
    $("deviceTitle").textContent = `${s.device_name}${suffix}`;
    $("screenBadge").textContent = `${ag?.short_name || state.agent} · ${b.mode || "dry-run"} · #${b.frame_seq || 0}`;

    const dl = $("deepLinks");
    dl.innerHTML = "";
    if (s.deep_links?.rustdesk) {
      const a = document.createElement("a");
      a.className = "tool-chip";
      a.href = s.deep_links.rustdesk;
      a.textContent = "RustDesk 接管";
      dl.appendChild(a);
    }
    updatePlaceholder();
  }

  function updatePlaceholder() {
    if (state.tab === "cmd") {
      $("inputBox").placeholder = "输入系统命令（高风险需二次确认）…";
      return;
    }
    if (state.replyTargetId) {
      $("inputBox").placeholder = `追问任务 #${state.replyTargetId}（点右侧×取消）…`;
      return;
    }
    const ag = currentAgentInfo();
    $("inputBox").placeholder = `给 ${ag?.short_name || state.agent} 下达指令…`;
  }

  function renderAgentOpts() {
    const el = $("agentOpts");
    const ag = currentAgentInfo();
    const b = state.status?.brain || {};
    if (!ag || state.tab === "cmd") {
      el.innerHTML = "";
      return;
    }

    if (ag.id === "codex") {
      const full = ag.sandbox === "danger-full-access";
      el.innerHTML = `
        <button id="optShot" class="tool-chip ${state.attachScreenshot ? "active" : ""}">
          ${state.attachScreenshot ? "✓ 附带当前屏幕截图" : "不附带截图"}
        </button>
        <button id="optSandbox" class="tool-chip ${full ? "active" : ""}" style="${full ? "background:var(--amber);color:#111;border-color:var(--amber);" : ""}">
          ${full ? "⚠ 全权限操控" : "安全沙箱 (workspace-write)"}
        </button>
      `;
      $("optShot").onclick = () => { state.attachScreenshot = !state.attachScreenshot; renderAgentOpts(); };
      $("optSandbox").onclick = async () => {
        const next = full ? "workspace-write" : "danger-full-access";
        const r = await api("/api/v1/codex/sandbox", { method: "POST", body: JSON.stringify({ sandbox: next }) });
        if (r.status === 409) toast("开启全权限需在上方卡片确认");
        else if (!r.ok) toast(r.data.detail || "切换失败");
        else toast(`Codex 已切换为 ${next}`);
        await refreshAll();
      };
    } else if (ag.id === "freefall") {
      const m = b.mode || "dry-run";
      el.innerHTML = ["dry-run", "guide", "drive"].map((mode) => `
        <button class="tool-chip ${m === mode ? "active" : ""}" data-ff-mode="${mode}">
          ${mode === "dry-run" ? "Dry-Run 预览" : mode === "guide" ? "Guide 引导" : "Drive 实操"}
        </button>
      `).join("");
      el.querySelectorAll("[data-ff-mode]").forEach((btn) => {
        btn.onclick = async () => {
          const mode = btn.getAttribute("data-ff-mode");
          const r = await api("/api/v1/mode", { method: "POST", body: JSON.stringify({ mode }) });
          if (r.status === 409) toast("开启 Drive 实操需在上方确认卡片批准");
          else if (!r.ok) toast(r.data.detail || "切换失败");
          else toast(`Freefall 已切换为 ${mode}`);
          await refreshAll();
        };
      });
    } else if (ag.transport === "window_relay") {
      el.innerHTML = `
        <span style="color:var(--muted);">通道：窗口接力</span>
        <button id="optAutoSend" class="tool-chip ${state.autoSendRelay ? "active" : ""}">
          ${state.autoSendRelay ? "✓ 聚焦后自动 Ctrl+V + 回车" : "仅聚焦并写入剪贴板（安全）"}
        </button>
      `;
      $("optAutoSend").onclick = () => { state.autoSendRelay = !state.autoSendRelay; renderAgentOpts(); };
    } else {
      el.innerHTML = `<span style="color:var(--muted);">原生通道：${esc(ag.transport)} · ${esc(ag.detail || "")}</span>`;
    }
  }

  function renderLiveStack() {
    const stack = $("liveStack");
    const cards = [];
    const pinRequired = Boolean(state.status?.pin_configured);

    for (const c of state.confirms) {
      const remain = Math.max(0, Math.ceil(c.expires_at - Date.now() / 1000));
      const titleMap = {
        freefall: "Freefall · 需要你审批操作",
        command: "系统命令 · 高风险二次确认",
        mode: "模式切换 · 开启 Drive 实操",
        codex_sandbox: "GPT/Codex · 开启全权限操控",
      };
      cards.push(`
        <div class="live-card state-amber" data-confirm-id="${esc(c.confirm_id)}">
          <div class="live-head">
            <span class="live-badge">${esc(titleMap[c.kind] || "需要确认")}</span>
            <span class="live-timer">剩余 ${remain}s</span>
          </div>
          <div class="live-body">${esc(c.summary)}</div>
          ${pinRequired ? `<div class="pin-row"><input type="password" inputmode="numeric" class="dark-input pin-input" placeholder="输入确认 PIN（拒绝无需 PIN）" /></div>` : ""}
          <div class="live-actions">
            <button class="btn btn-approve" data-act="approve" data-cid="${esc(c.confirm_id)}">批准执行</button>
            <button class="btn btn-reject" data-act="reject" data-cid="${esc(c.confirm_id)}">拒绝</button>
          </div>
        </div>
      `);
    }

    const relevant = state.tasks.filter((t) =>
      t.source === "pilot" && (t.state === "active" || t.state === "queued" || t.outcome === "needs_input" || t.state === "stale_unknown")
    ).slice(0, 3);

    for (const t of relevant) {
      const agLabel = t.agent || "freefall";
      if (t.outcome === "needs_input" && !t.answer) {
        cards.push(`
          <div class="live-card state-amber">
            <div class="live-head">
              <span class="live-badge">${esc(agLabel)} · 需要你回答</span>
              <span class="live-timer">#${t.local_id}</span>
            </div>
            <div class="live-body">${esc(t.question || t.text)}</div>
            <div class="pin-row">
              <input class="dark-input ans-input" data-tid="${t.local_id}" placeholder="补充信息后继续…" />
            </div>
            <div class="live-actions">
              <button class="btn btn-primary" data-act="answer" data-tid="${t.local_id}">回答并续跑</button>
            </div>
          </div>
        `);
      } else if (t.state === "active" || t.state === "queued") {
        cards.push(`
          <div class="live-card state-emerald">
            <div class="live-head">
              <span class="live-badge">${esc(agLabel)} · 执行中 (${esc(t.mode)})</span>
              <span class="live-timer">#${t.local_id}</span>
            </div>
            <div class="live-body">${esc(t.text)}</div>
          </div>
        `);
      } else if (t.state === "stale_unknown") {
        cards.push(`
          <div class="live-card state-danger">
            <div class="live-head">
              <span class="live-badge">状态未知 · 禁止自动重提</span>
              <span class="live-timer">#${t.local_id}</span>
            </div>
            <div class="live-body">${esc(t.text)}<br/><small style="color:#94A3B8;">${esc(t.stale_reason || "请查看屏幕后决定是否重新派发")}</small></div>
          </div>
        `);
      }
    }

    stack.innerHTML = cards.join("");
    stack.querySelectorAll("[data-act='approve'],[data-act='reject']").forEach((btn) => {
      btn.onclick = async () => {
        const cid = btn.getAttribute("data-cid");
        const approved = btn.getAttribute("data-act") === "approve";
        const card = btn.closest(".live-card");
        const pinEl = card ? card.querySelector(".pin-input") : null;
        const pin = pinEl ? pinEl.value : undefined;
        const r = await api(`/api/v1/confirm/${encodeURIComponent(cid)}`, {
          method: "POST",
          body: JSON.stringify({ approved, pin }),
        });
        toast(r.ok ? (approved ? "已批准" : "已拒绝") : (r.data.detail || "操作失败"));
        await refreshAll();
      };
    });

    stack.querySelectorAll("[data-act='answer']").forEach((btn) => {
      btn.onclick = async () => {
        const tid = btn.getAttribute("data-tid");
        const inp = stack.querySelector(`.ans-input[data-tid='${tid}']`);
        const ans = inp ? inp.value.trim() : "";
        if (!ans) return toast("请输入回答内容");
        const r = await api(`/api/v1/tasks/${tid}/answer`, {
          method: "POST",
          body: JSON.stringify({ answer: ans }),
        });
        toast(r.ok ? `已作为新任务 #${r.data.new_local_id} 继续` : (r.data.detail || "提交失败"));
        await refreshAll();
      };
    });
  }

  function renderTasks() {
    const el = $("taskList");
    if (!state.tasks.length) {
      el.innerHTML = `<div class="task-item" style="color:var(--muted);font-size:13px;">暂无任务，选择顶部智能体并在下方输入指令即可接管。</div>`;
      return;
    }
    el.innerHTML = state.tasks.map((t) => {
      const badgeCls = t.outcome || t.state;
      const badgeLabel = {
        completed: "已完成",
        needs_input: "需要回答",
        stopped: "已停止",
        active: "执行中",
        queued: "排队中",
        stale_unknown: "状态未知",
        failed: "失败",
        error: "失败",
      }[badgeCls] || badgeCls;
      const chain = t.parent_local_id ? ` · 续自 #${t.parent_local_id}` : "";
      const extTag = t.source === "external" ? `<span class="pill-tag external">外部</span>` : "";
      const agTag = `<span class="pill-tag">${esc(t.agent || "freefall")}</span>`;
      const notes = (t.notes || []).slice(-3).join("\n");
      const canFollowup = t.source === "pilot" && t.session_id && (t.agent === "codex" || t.agent === "claude") && t.state === "done";
      return `
        <div class="task-item">
          <div class="task-meta">
            <span>#${t.local_id} ${agTag} ${esc(t.mode)}${chain}</span>
            <span>${extTag} <span class="pill-tag ${esc(badgeCls)}">${esc(badgeLabel)}</span></span>
          </div>
          <div class="task-text">${esc(t.text)}</div>
          ${t.reply ? `<div class="task-reply">${esc(t.reply)}</div>` : ""}
          ${t.question ? `<div class="task-notes">问：${esc(t.question)}</div>` : ""}
          ${notes ? `<div class="task-notes">${esc(notes)}</div>` : ""}
          ${canFollowup ? `<div class="task-footer"><button class="tool-chip" data-followup="${t.local_id}">继续追问此对话</button></div>` : ""}
        </div>
      `;
    }).join("");

    el.querySelectorAll("[data-followup]").forEach((btn) => {
      btn.onclick = () => {
        state.replyTargetId = Number(btn.getAttribute("data-followup"));
        state.tab = "task";
        $("tabTask").classList.add("active");
        $("tabCmd").classList.remove("active");
        $("quickCmdPanel").classList.add("hidden");
        updatePlaceholder();
        $("inputBox").focus();
        toast(`接下来发送的内容将续聊任务 #${state.replyTargetId}`);
      };
    });
  }

  function connectSSE() {
    if (state.sse) state.sse.close();
    const url = state.lastSeq ? `/api/v1/events?last_event_id=${state.lastSeq}` : "/api/v1/events";
    const es = new EventSource(url, { withCredentials: true });
    state.sse = es;
    const onEvt = (e) => {
      try {
        const d = JSON.parse(e.data);
        if (d.seq) state.lastSeq = d.seq;
      } catch {}
      refreshAll();
    };
    [
      "task.created", "task.running", "task.needs_input", "task.completed",
      "task.stopped", "task.stale", "task.external", "task.say",
      "confirm.required", "confirm.resolved", "stop.result", "wake.result",
      "freefall.up", "freefall.down", "brain.mode", "brain.label", "command.result",
    ].forEach((ev) => es.addEventListener(ev, onEvt));
    es.onerror = () => {
      es.close();
      setTimeout(connectSSE, 3000);
    };
  }

  async function submitInput() {
    const box = $("inputBox");
    const text = box.value.trim();
    if (!text) return;
    box.value = "";
    if (state.tab === "cmd") {
      await sendSystemCommand(text);
      return;
    }
    if (state.replyTargetId) {
      const tid = state.replyTargetId;
      state.replyTargetId = null;
      updatePlaceholder();
      const r = await api(`/api/v1/tasks/${tid}/reply`, {
        method: "POST",
        body: JSON.stringify({ answer: text, attach_screenshot: state.attachScreenshot }),
      });
      toast(r.ok ? `已续聊任务 #${r.data.new_local_id}` : (r.data.detail || "续聊失败"));
      await refreshAll();
      return;
    }
    const r = await api("/api/v1/tasks", {
      method: "POST",
      body: JSON.stringify({
        agent: state.agent,
        text,
        attach_screenshot: state.agent === "codex" ? state.attachScreenshot : false,
        auto_send: state.autoSendRelay,
      }),
    });
    if (!r.ok) toast(r.data.detail || "任务派发失败");
    else toast(`已交由 ${state.agent} 处理 (#${r.data.task.local_id})`);
    await refreshAll();
  }

  async function sendSystemCommand(text) {
    const r = await api("/api/v1/commands", { method: "POST", body: JSON.stringify({ text }) });
    if (r.status === 409 && r.data.confirm_required) {
      toast("高风险命令：请在上方确认卡片二次确认");
    } else if (!r.ok) {
      toast(r.data.detail || r.data.result?.message || "命令被拒绝或失败");
    } else {
      toast(r.data.result?.message || "命令已执行");
    }
    await refreshAll();
  }

  function setupVoice() {
    const btn = $("voiceBtn");
    let stream = null, ctx = null, proc = null, pcm = [];

    function encodeWav(samples, sr) {
      const buf = new ArrayBuffer(44 + samples.length * 2);
      const view = new DataView(buf);
      const writeStr = (o, s) => { for (let i = 0; i < s.length; i++) view.setUint8(o + i, s.charCodeAt(i)); };
      writeStr(0, "RIFF");
      view.setUint32(4, 36 + samples.length * 2, true);
      writeStr(8, "WAVE");
      writeStr(12, "fmt ");
      view.setUint32(16, 16, true);
      view.setUint16(20, 1, true);
      view.setUint16(22, 1, true);
      view.setUint32(24, sr, true);
      view.setUint32(28, sr * 2, true);
      view.setUint16(32, 2, true);
      view.setUint16(34, 16, true);
      writeStr(36, "data");
      view.setUint32(40, samples.length * 2, true);
      let off = 44;
      for (let i = 0; i < samples.length; i++, off += 2) {
        const s = Math.max(-1, Math.min(1, samples[i]));
        view.setInt16(off, s < 0 ? s * 0x8000 : s * 0x7fff, true);
      }
      return new Blob([buf], { type: "audio/wav" });
    }

    async function startRec() {
      if (!navigator.mediaDevices?.getUserMedia) return toast("非 HTTPS 或浏览器不支持麦克风");
      try {
        pcm = [];
        stream = await navigator.mediaDevices.getUserMedia({ audio: true });
        ctx = new (window.AudioContext || window.webkitAudioContext)({ sampleRate: 16000 });
        const src = ctx.createMediaStreamSource(stream);
        proc = ctx.createScriptProcessor(4096, 1, 1);
        proc.onaudioprocess = (ev) => pcm.push(new Float32Array(ev.inputBuffer.getChannelData(0)));
        src.connect(proc);
        proc.connect(ctx.destination);
        btn.classList.add("recording");
        btn.textContent = "松开转写";
      } catch (err) {
        toast("无法打开麦克风：" + err.message);
      }
    }

    async function stopRec() {
      if (!btn.classList.contains("recording")) return;
      btn.classList.remove("recording");
      btn.textContent = "转写中…";
      try {
        const sr = ctx ? ctx.sampleRate : 16000;
        if (proc) proc.disconnect();
        if (stream) stream.getTracks().forEach((t) => t.stop());
        if (ctx) await ctx.close();
        const total = pcm.reduce((acc, a) => acc + a.length, 0);
        const flat = new Float32Array(total);
        let pos = 0;
        for (const chunk of pcm) { flat.set(chunk, pos); pos += chunk.length; }
        const res = await fetch("/api/v1/transcribe", {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "audio/wav" },
          body: encodeWav(flat, sr),
        });
        const data = await res.json();
        if (data.ok && data.text) {
          $("inputBox").value = data.text;
          toast("已转写到输入框，请确认后发送");
        } else {
          toast(data.message || "未识别到语音");
        }
      } catch (err) {
        toast("转写失败：" + err.message);
      } finally {
        btn.textContent = "语音";
      }
    }

    btn.addEventListener("pointerdown", (e) => { e.preventDefault(); startRec(); });
    btn.addEventListener("pointerup", stopRec);
    btn.addEventListener("pointercancel", stopRec);
  }

  function bindUI() {
    $("manualPairBtn").onclick = async () => {
      const code = $("manualInvite").value.trim();
      if (!code) return;
      if (await pairWithInvite(code)) {
        showCockpit();
        await refreshAll();
        updateScreenSrc();
        connectSSE();
      }
    };
    $("refreshBtn").onclick = refreshAll;
    $("reconcileBtn").onclick = async () => {
      const r = await api("/api/v1/reconcile", { method: "POST" });
      toast(r.ok ? `对账完成：活跃差异 ${r.data.active_diff}` : (r.data.detail || "对账失败"));
      await refreshAll();
    };
    $("estopBtn").onclick = async () => {
      state.replyTargetId = null;
      const r = await api("/api/v1/stop", { method: "POST" });
      toast(r.ok ? `已全局急停 (${r.data.via}, ${r.data.elapsed_ms}ms)` : (r.data.detail || "急停失败"));
      await refreshAll();
    };
    $("agentSelect").onchange = (e) => {
      state.agent = e.target.value;
      state.replyTargetId = null;
      localStorage.setItem("pilot_agent", state.agent);
      renderStatus();
      renderAgentOpts();
    };
    $("streamToggleBtn").onclick = () => {
      state.streaming = !state.streaming;
      updateScreenSrc();
    };
    $("snapBtn").onclick = () => {
      state.streaming = false;
      updateScreenSrc();
    };
    $("zoomBtn").onclick = () => {
      state.zoomed = !state.zoomed;
      $("screenImg").classList.toggle("zoomed", state.zoomed);
      $("zoomBtn").classList.toggle("active", state.zoomed);
    };
    $("tabTask").onclick = () => {
      state.tab = "task";
      $("tabTask").classList.add("active");
      $("tabCmd").classList.remove("active");
      $("quickCmdPanel").classList.add("hidden");
      renderAgentOpts();
      updatePlaceholder();
    };
    $("tabCmd").onclick = () => {
      state.tab = "cmd";
      state.replyTargetId = null;
      $("tabCmd").classList.add("active");
      $("tabTask").classList.remove("active");
      $("quickCmdPanel").classList.remove("hidden");
      renderAgentOpts();
      updatePlaceholder();
    };
    $("quickCmdPanel").querySelectorAll("[data-cmd]").forEach((b) => {
      b.onclick = () => sendSystemCommand(b.getAttribute("data-cmd"));
    });
    $("sendBtn").onclick = submitInput;
    $("inputBox").addEventListener("keydown", (e) => {
      if (e.key === "Enter") submitInput();
    });
    setupVoice();
    setInterval(() => {
      if (state.confirms.length) renderLiveStack();
    }, 1000);
  }

  async function boot() {
    initTheme();
    bindUI();
    const params = new URLSearchParams(location.search);
    const invite = params.get("invite");
    if (invite) {
      history.replaceState({}, "", "/");
      const ok = await pairWithInvite(invite);
      if (!ok) return;
    }
    const ok = await refreshAll();
    if (ok) {
      showCockpit();
      updateScreenSrc();
      connectSSE();
    }
  }

  boot();
})();
