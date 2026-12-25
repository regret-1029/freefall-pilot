(() => {
  const $ = (id) => document.getElementById(id);
  const state = {
    tab: "task", // "task" | "cmd"
    agent: localStorage.getItem("pilot_agent") || "codex",
    selectionVersion: 0,
    switchingAgent: false,
    stagedAttachment: null, // B2: explicit per-message previewed frame {token, seq, scope_label, preview_url}
    autoSendRelay: true,
    replyTargetId: null,
    pendingRequestId: null,
    streaming: true,
    zoomed: false,
    status: null,
    tasks: [],
    confirms: [],
    liveStackSig: "",
    sse: null,
    lastSeq: 0,
  };

  function newReqId() {
    return "web_" + Date.now().toString(36) + "_" + Math.random().toString(36).slice(2, 8);
  }

  function outcomeLabel(t) {
    const out = t.outcome || "";
    if (out === "copied") return "已复制，尚未发送";
    if (out === "sent_unconfirmed") return "已尝试发送，等待核实";
    if (out === "launch_requested") return "已请求打开，请查看电脑";
    if (out === "previewed") return "已演练，未操作电脑";
    if (out === "needs_input") return "等待你回答";
    if (out === "acknowledged") return "已人工核查";
    if (out === "completed") return "已收到回复";
    if (out === "stopped" || t.state === "stopped") return "任务已停止";
    if (out === "error" || t.state === "failed") return "执行失败";
    if (t.state === "stale_unknown") return "状态未知，请核查";
    if (t.state === "active") return "执行中";
    if (t.state === "queued") return "排队中";
    if (t.state === "done") return "已结束（待核实）";
    return t.state || "未知";
  }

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
    try {
      const res = await fetch(path, {
        credentials: "same-origin",
        headers: { "Content-Type": "application/json", ...(opts.headers || {}) },
        ...opts,
      });
      const text = await res.text();
      let data = {};
      try { data = text ? JSON.parse(text) : {}; } catch { data = { raw: text }; }
      return { status: res.status, ok: res.ok, data };
    } catch (err) {
      return {
        status: 0,
        ok: false,
        data: { detail: "网络中断，结果未确认（草稿已保留，重试不会重复派发）" },
      };
    }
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

  function renderAgentSelector() {
    const selEl = $("agentSelect");
    const list = state.status?.agents || [];
    const srvSel = state.status?.session_selection;
    if (srvSel && srvSel.confirmed && (srvSel.selection_version || 0) > state.selectionVersion && srvSel.selected_agent) {
      state.agent = srvSel.selected_agent;
      state.selectionVersion = srvSel.selection_version || 0;
      localStorage.setItem("pilot_agent", state.agent);
    } else if (list.length && !list.some((a) => a.id === state.agent) && srvSel?.selected_agent) {
      state.agent = srvSel.selected_agent;
    }
    const statusTag = {
      ready: "",
      window_relay_ready: " · 窗口投递",
      installed_needs_setup: "（待配置工作目录）",
      installed_launch_only: "（仅打开）",
      offline: "（离线）",
      disabled: "（已停用）",
      not_installed: "（未安装）",
    };
    if (list.length) {
      selEl.innerHTML = list.map((a) => {
        const tag = statusTag[a.status] ?? (a.available ? "" : "（不可用）");
        const model = a.available && a.model_label ? ` · ${a.model_label}` : "";
        return `<option value="${esc(a.id)}" ${!a.available ? "disabled" : ""}>${esc(a.short_name || a.name)}${esc(tag)}${esc(model)}</option>`;
      }).join("");
      if (list.some((a) => a.id === state.agent)) {
        selEl.value = state.agent;
      }
    }
  }

  function renderStatus() {
    const s = state.status;
    if (!s) return;
    renderAgentSelector();
    const b = s.brain || {};
    const ag = currentAgentInfo();
    $("agentDot").className = "dot " + (ag?.available ? "ok" : "warn");
    $("connDot").className = "dot " + (b.connected ? "ok" : "err");
    const sendBtn = $("sendBtn");
    if (sendBtn) {
      const blocked = state.switchingAgent || (state.tab === "task" && !state.replyTargetId && ag && !ag.available);
      sendBtn.disabled = Boolean(blocked);
    }
    const suffix = s.high_risk_blocked ? " · 公网受限" : "";
    $("deviceTitle").textContent = `${s.device_name}${suffix}`;
    const modelHint = ag?.model_label ? ` · ${ag.model_label}` : "";
    if (b.viewport_status === "paused_unavailable") {
      state.stagedAttachment = null;
      $("screenBadge").textContent = `画面已暂停 · ${b.viewport_error || "目标窗口不可用"}`;
    } else {
      const scopeTag = b.viewport_scope === "desktop_region" ? `桌面区域:${b.viewport_title || ""}` : (b.viewport_title || "整屏");
      $("screenBadge").textContent = `${ag?.short_name || state.agent}${modelHint} · ${scopeTag} · #${b.frame_seq || 0}`;
    }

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
      const parent = state.tasks.find((t) => t.local_id === state.replyTargetId);
      const pAg = parent?.agent || "codex";
      $("inputBox").placeholder = `续聊 ${pAg} 任务 #${state.replyTargetId}（点击×取消）…`;
      return;
    }
    const ag = currentAgentInfo();
    $("inputBox").placeholder = `给 ${ag?.short_name || state.agent} 下达指令…`;
  }

  function renderAgentOpts() {
    const el = $("agentOpts");
    const parent = state.replyTargetId ? state.tasks.find((t) => t.local_id === state.replyTargetId) : null;
    const effectiveId = parent?.agent || state.agent;
    const ag = (state.status?.agents || []).find((a) => a.id === effectiveId) || currentAgentInfo();
    const b = state.status?.brain || {};
    if (!ag || state.tab === "cmd") {
      el.innerHTML = "";
      return;
    }
    const replyBanner = parent
      ? `<button id="cancelReplyBtn" class="tool-chip active">续聊 ${esc(ag.short_name || effectiveId)} #${parent.local_id}${parent.session_id ? ` (${esc(parent.session_id.slice(-6))})` : ""} ×</button>`
      : "";

    if (ag.id === "codex") {
      const sb = ag.sandbox || "workspace-write";
      const att = state.stagedAttachment;
      el.innerHTML = `
        ${replyBanner}
        <button id="optShot" class="tool-chip ${att ? "active" : ""}">
          ${att ? `✓ 已选预览帧 #${att.seq}（点击移除）` : "📷 添加当前画面（默认不附图）"}
        </button>
        ${att ? `<img src="${esc(att.preview_url)}" alt="预览" style="height:28px;border-radius:6px;border:1px solid var(--line);" title="${esc(att.scope_label)}" />` : ""}
        <button class="tool-chip ${sb === "read-only" ? "active" : ""}" data-sb="read-only">只读模式</button>
        <button class="tool-chip ${sb === "workspace-write" ? "active" : ""}" data-sb="workspace-write">工作区安全</button>
        <button class="tool-chip ${sb === "danger-full-access" ? "active" : ""}" data-sb="danger-full-access" style="${sb === "danger-full-access" ? "background:var(--amber);color:#111;border-color:var(--amber);" : ""}">⚠ 全权限</button>
      `;
      if ($("cancelReplyBtn")) {
        $("cancelReplyBtn").onclick = () => { state.replyTargetId = null; state.pendingRequestId = null; renderAgentOpts(); updatePlaceholder(); };
      }
      $("optShot").onclick = async () => {
        if (state.stagedAttachment) {
          state.stagedAttachment = null;
          renderAgentOpts();
          return;
        }
        const r = await api("/api/v1/attachments/frame", { method: "POST" });
        if (!r.ok) return toast(r.data.detail || "无法获取预览画面");
        state.stagedAttachment = {
          token: r.data.frame_token,
          seq: r.data.frame_seq,
          scope_label: r.data.scope_label,
          preview_url: r.data.preview_url,
        };
        toast(`已固定预览帧 #${r.data.frame_seq}（${r.data.scope_label}）`);
        renderAgentOpts();
      };
      el.querySelectorAll("[data-sb]").forEach((btn) => {
        btn.onclick = async () => {
          const next = btn.getAttribute("data-sb");
          const r = await api("/api/v1/codex/sandbox", { method: "POST", body: JSON.stringify({ sandbox: next }) });
          if (r.status === 409) toast("开启全权限需在上方卡片确认");
          else if (!r.ok) toast(r.data.detail || "切换失败");
          else toast(`Codex 已切换为 ${next}`);
          await refreshAll();
        };
      });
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
        <span style="color:var(--muted);">已开启防误发保护</span>
        <button id="optAutoSend" class="tool-chip ${state.autoSendRelay ? "active" : ""}">
          ${state.autoSendRelay ? "✓ 核对窗口后自动发送" : "仅复制到剪贴板"}
        </button>
      `;
      $("optAutoSend").onclick = () => { state.autoSendRelay = !state.autoSendRelay; renderAgentOpts(); };
    } else {
      el.innerHTML = `<span style="color:var(--muted);">${esc(ag.role_desc || ag.detail || "")}</span>`;
    }
  }

  function updateConfirmTimersOnly() {
    const now = Date.now() / 1000;
    for (const c of state.confirms) {
      const el = document.querySelector(`[data-confirm-timer="${CSS.escape(c.confirm_id)}"]`);
      if (el) {
        const remain = Math.max(0, Math.ceil(c.expires_at - now));
        el.textContent = `剩余 ${remain}s`;
      }
    }
  }

  function renderLiveStack(force = false) {
    const stack = $("liveStack");
    const estopLocked = Boolean(state.status?.estop_locked);
    const relevant = state.tasks.filter((t) =>
      t.source === "pilot" && (t.state === "active" || t.state === "queued" || t.outcome === "needs_input" || t.state === "stale_unknown")
    ).slice(0, 3);

    // C2: Preserve input focus & typed PIN/answer text when live cards haven't structurally changed!
    const sig = JSON.stringify({
      locked: estopLocked,
      c: state.confirms.map((x) => [x.confirm_id, x.status]),
      t: relevant.map((x) => [x.local_id, x.state, x.outcome, Boolean(x.answer)]),
    });
    if (!force && sig === state.liveStackSig) {
      updateConfirmTimersOnly();
      return;
    }
    state.liveStackSig = sig;

    const cards = [];
    const pinRequired = Boolean(state.status?.pin_configured);

    if (estopLocked) {
      cards.push(`
        <div class="live-card state-danger">
          <div class="live-head">
            <span class="live-badge">已急停锁定 · 本机输入已拦截</span>
          </div>
          <div class="live-body">当前已暂停所有新操作与键鼠注入。核查电脑状态后，可手动恢复为安全低权限控制。</div>
          <div class="live-actions">
            <button class="btn btn-approve" id="resumeControlBtn">恢复控制（安全低权限）</button>
          </div>
        </div>
      `);
    }

    for (const c of state.confirms) {
      const remain = Math.max(0, Math.ceil(c.expires_at - Date.now() / 1000));
      const titleMap = {
        freefall: "Freefall · 需要你审批操作",
        command: "系统命令 · 高风险二次确认",
        mode: "模式切换 · 开启 Drive 实操",
        codex_sandbox: "GPT/Codex · 开启全权限操控",
      };
      const taskHint = c.local_task_id ? ` · 任务 #${c.local_task_id}` : (c.kind === "freefall" ? " · 归属待核对" : "");
      cards.push(`
        <div class="live-card state-amber" data-confirm-id="${esc(c.confirm_id)}">
          <div class="live-head">
            <span class="live-badge">${esc((titleMap[c.kind] || "需要确认") + taskHint)}</span>
            <span class="live-timer" data-confirm-timer="${esc(c.confirm_id)}">剩余 ${remain}s</span>
          </div>
          <div class="live-body">${esc(c.summary)}</div>
          ${pinRequired ? `<div class="pin-row"><input type="password" inputmode="numeric" autocomplete="off" class="dark-input pin-input" placeholder="输入确认 PIN（拒绝无需 PIN）" /></div>` : ""}
          <div class="live-actions">
            <button class="btn btn-approve" data-act="approve" data-cid="${esc(c.confirm_id)}">批准执行</button>
            <button class="btn btn-reject" data-act="reject" data-cid="${esc(c.confirm_id)}">拒绝</button>
          </div>
        </div>
      `);
    }

    for (const t of relevant) {
      const agLabel = t.agent || "freefall";
      if (t.outcome === "needs_input" && !t.answer) {
        cards.push(`
          <div class="live-card state-amber">
            <div class="live-head">
              <span class="live-badge">${esc(agLabel)} · 等待你回答</span>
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
            <div class="live-actions">
              <button class="btn btn-primary" data-act="ack" data-tid="${t.local_id}">我已在电脑核查</button>
            </div>
          </div>
        `);
      }
    }

    stack.innerHTML = cards.join("");
    const resumeBtn = $("resumeControlBtn");
    if (resumeBtn) {
      resumeBtn.onclick = async () => {
        const r = await api("/api/v1/resume", { method: "POST" });
        toast(r.ok ? "已恢复安全低权限控制" : (r.data.detail || "恢复失败"));
        await refreshAll();
      };
    }
    stack.querySelectorAll("[data-act='approve'],[data-act='reject']").forEach((btn) => {
      btn.onclick = async () => {
        const cid = btn.getAttribute("data-cid");
        const approved = btn.getAttribute("data-act") === "approve";
        const card = btn.closest(".live-card");
        const pinEl = card ? card.querySelector(".pin-input") : null;
        const pin = pinEl ? pinEl.value : undefined;
        if (pinEl) pinEl.value = "";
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
        const reqId = btn.dataset.reqId || newReqId();
        btn.dataset.reqId = reqId;
        const r = await api(`/api/v1/tasks/${tid}/answer`, {
          method: "POST",
          body: JSON.stringify({ answer: ans, request_id: reqId }),
        });
        if (r.ok) {
          if (inp) inp.value = "";
          delete btn.dataset.reqId;
          toast(`已作为新任务 #${r.data.new_local_id} 继续`);
        } else {
          toast(r.data.detail || "提交失败，回答内容已保留");
        }
        await refreshAll();
      };
    });

    stack.querySelectorAll("[data-act='ack']").forEach((btn) => {
      btn.onclick = async () => {
        const tid = btn.getAttribute("data-tid");
        const r = await api(`/api/v1/tasks/${tid}/acknowledge`, {
          method: "POST",
          body: JSON.stringify({ resolution: "verified" }),
        });
        toast(r.ok ? `任务 #${tid} 已标记为人工核查` : (r.data.detail || "核查确认失败"));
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
      const badgeLabel = outcomeLabel(t);
      const chain = t.parent_local_id ? ` · 续自 #${t.parent_local_id}` : "";
      const extTag = t.source === "external" ? `<span class="pill-tag external">外部</span>` : "";
      const agTag = `<span class="pill-tag">${esc(t.agent || "freefall")}</span>`;
      const notes = (t.notes || []).slice(-3).join("\n");
      const canFollowup = t.source === "pilot" && t.session_id && t.agent === "codex" && t.state === "done";
      const canAck = t.state === "stale_unknown";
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
          ${(canFollowup || canAck) ? `<div class="task-footer">${canFollowup ? `<button class="tool-chip" data-followup="${t.local_id}">继续追问此对话</button>` : ""}${canAck ? `<button class="tool-chip" data-ack-task="${t.local_id}">我已核查</button>` : ""}</div>` : ""}
        </div>
      `;
    }).join("");

    el.querySelectorAll("[data-ack-task]").forEach((btn) => {
      btn.onclick = async () => {
        const tid = btn.getAttribute("data-ack-task");
        const r = await api(`/api/v1/tasks/${tid}/acknowledge`, {
          method: "POST",
          body: JSON.stringify({ resolution: "verified" }),
        });
        toast(r.ok ? `任务 #${tid} 已标记为人工核查` : (r.data.detail || "核查确认失败"));
        await refreshAll();
      };
    });

    el.querySelectorAll("[data-followup]").forEach((btn) => {
      btn.onclick = () => {
        state.replyTargetId = Number(btn.getAttribute("data-followup"));
        state.pendingRequestId = null;
        state.tab = "task";
        $("tabTask").classList.add("active");
        $("tabCmd").classList.remove("active");
        $("quickCmdPanel").classList.add("hidden");
        renderAgentOpts();
        updatePlaceholder();
        $("inputBox").focus();
        const p = state.tasks.find((t) => t.local_id === state.replyTargetId);
        toast(`接下来将续聊 ${p?.agent || "codex"} 任务 #${state.replyTargetId}`);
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
      "task.relayed", "task.previewed", "task.failed",
      "task.stopped", "task.stale", "task.acknowledged", "task.external", "task.say",
      "confirm.required", "confirm.resolved", "stop.result", "control.resumed", "wake.result",
      "window.ready", "viewport.updated",
      "session.agent_selected", "tools.updated", "roles.updated", "task.model_reported",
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
    if (state.tab === "cmd") {
      await sendSystemCommand(text, box);
      return;
    }
    const reqId = state.pendingRequestId || newReqId();
    state.pendingRequestId = reqId;
    const att = state.stagedAttachment;

    if (state.replyTargetId) {
      const tid = state.replyTargetId;
      const r = await api(`/api/v1/tasks/${tid}/reply`, {
        method: "POST",
        body: JSON.stringify({
          answer: text,
          attach_screenshot: Boolean(att),
          attachment_frame_token: att?.token || null,
          attachment_frame_seq: att?.seq || null,
          request_id: reqId,
        }),
      });
      if (r.ok) {
        box.value = "";
        state.replyTargetId = null;
        state.pendingRequestId = null;
        state.stagedAttachment = null;
        updatePlaceholder();
        renderAgentOpts();
        toast(`已续聊任务 #${r.data.new_local_id}`);
      } else {
        if (r.status === 409 || r.status === 410) {
          state.stagedAttachment = null;
          renderAgentOpts();
        }
        toast(r.data.detail || "续聊失败，草稿已保留");
      }
      await refreshAll();
      return;
    }

    let targetAgent = state.agent;
    let effectiveText = text;
    let requestedModel = null;

    // Conservative deterministic intent routing (aligned with Android & Orca)
    const vr = await api("/api/v1/voice/resolve", {
      method: "POST",
      body: JSON.stringify({ text, apply_switch: true }),
    });
    if (vr.ok && vr.data?.intent) {
      const intent = vr.data.intent;
      if (intent.kind === "stop_takeover") {
        box.value = "";
        state.pendingRequestId = null;
        $("estopBtn").click();
        return;
      }
      if (intent.kind === "pc_command" && intent.payload) {
        await sendSystemCommand(intent.payload, box);
        return;
      }
      if (intent.kind === "switch_agent") {
        const sel = vr.data.selection;
        if (sel) {
          state.agent = sel.selected_agent;
          state.selectionVersion = sel.selection_version || state.selectionVersion;
          localStorage.setItem("pilot_agent", state.agent);
          box.value = "";
          state.pendingRequestId = null;
          toast(`已切换至 ${sel.short_name} · ${sel.model_label || "模型未回传"}`);
        } else {
          toast(intent.switch_error || "切换失败，保留原选择");
        }
        await refreshAll();
        return;
      }
      if (intent.kind === "ambiguous") {
        toast("目标助手有多个匹配，请在顶部下拉框手动选择");
        return;
      }
      if (intent.kind === "oneshot_delegate" && intent.target_agent && intent.payload) {
        targetAgent = intent.target_agent;
        effectiveText = intent.payload;
      } else if (intent.kind === "model_request" && intent.requested_model && intent.payload) {
        requestedModel = intent.requested_model;
        effectiveText = intent.payload;
      }
    }

    const r = await api("/api/v1/tasks", {
      method: "POST",
      body: JSON.stringify({
        agent: targetAgent,
        text: effectiveText,
        requested_model: requestedModel,
        attach_screenshot: targetAgent === "codex" && Boolean(att),
        attachment_frame_token: targetAgent === "codex" ? (att?.token || null) : null,
        attachment_frame_seq: targetAgent === "codex" ? (att?.seq || null) : null,
        auto_send: state.autoSendRelay,
        request_id: reqId,
      }),
    });
    if (!r.ok) {
      if (r.status === 409 || r.status === 410) {
        state.stagedAttachment = null;
        renderAgentOpts();
      }
      toast(r.data.detail || "任务派发失败，草稿已保留");
    } else {
      box.value = "";
      state.pendingRequestId = null;
      state.stagedAttachment = null;
      renderAgentOpts();
      const tk = r.data.task || {};
      toast(tk.reply ? `${outcomeLabel(tk)}：${tk.reply.slice(0, 60)}` : `已受理 (#${tk.local_id})`);
    }
    await refreshAll();
  }

  async function sendSystemCommand(text, boxEl = null) {
    const r = await api("/api/v1/commands", { method: "POST", body: JSON.stringify({ text }) });
    if (r.status === 409 && r.data.confirm_required) {
      if (boxEl) boxEl.value = "";
      toast("高风险命令：请在上方确认卡片二次确认");
    } else if (!r.ok) {
      toast(r.data.detail || r.data.result?.message || "命令被拒绝或失败");
    } else {
      if (boxEl) boxEl.value = "";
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
      state.stagedAttachment = null;
      try {
        const r = await api("/api/v1/stop", { method: "POST" });
        if (r.data && r.data.stop_status === "confirmed" && r.ok) {
          toast(`已确认急停（${r.data.elapsed_ms}ms）`);
        } else if (r.data && r.data.stop_status === "partial") {
          toast("本机已停止输入，但仍有外部任务需核查（请查看记录）", 4500);
        } else {
          toast(r.data?.detail || "尚未确认急停生效，请检查连接和电脑状态", 4500);
        }
      } catch {
        toast("急停请求超时或失败，请检查连接和电脑状态", 4500);
      }
      await refreshAll();
    };
    $("agentSelect").onchange = async (e) => {
      const next = e.target.value;
      const prev = state.agent;
      state.switchingAgent = true;
      renderStatus();
      toast("正在向电脑确认切换助手…", 1500);
      const r = await api("/api/v1/session/select-agent", {
        method: "POST",
        body: JSON.stringify({ agent: next }),
      });
      state.switchingAgent = false;
      if (r.ok && r.data?.selection) {
        const sel = r.data.selection;
        state.agent = sel.selected_agent;
        state.selectionVersion = sel.selection_version || state.selectionVersion;
        state.replyTargetId = null;
        localStorage.setItem("pilot_agent", state.agent);
        toast(`已切换至 ${sel.short_name} · ${sel.model_label || "模型未回传"}`);
      } else if (r.status === 404) {
        state.agent = next;
        state.replyTargetId = null;
        localStorage.setItem("pilot_agent", state.agent);
        toast("旧版电脑端未确认切换");
      } else {
        state.agent = prev;
        $("agentSelect").value = prev;
        toast(r.data?.detail || "切换失败，已保留原助手");
      }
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
    $("inputBox").addEventListener("input", () => { state.pendingRequestId = null; });
    setupVoice();
    setInterval(() => {
      if (state.confirms.length) updateConfirmTimersOnly();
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
