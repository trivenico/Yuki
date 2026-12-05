(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const state = { token: sessionStorage.getItem("yuki_token"), user: null, conversations: [], active: null, busy: false, abort: null, version: 0, requestId: null };
  const api = async (path, options = {}) => {
    const headers = { "Content-Type": "application/json", ...(options.headers || {}) };
    if (state.token) headers.Authorization = "Bearer " + state.token;
    const response = await fetch(path, { ...options, headers });
    const data = response.status === 204 ? {} : await response.json().catch(() => ({}));
    if (!response.ok) {
      if (response.status === 401) signOut(false);
      throw new Error(data.error || "Request failed (" + response.status + ")");
    }
    return data;
  };
  const toast = (message) => { $("toast").textContent = message; $("toast").classList.add("visible"); setTimeout(() => $("toast").classList.remove("visible"), 3200); };
  const showLogin = () => { $("login-view").hidden = false; $("chat-view").hidden = true; };
  const showChat = () => { $("login-view").hidden = true; $("chat-view").hidden = false; };
  const signOut = (notify = true) => {
    state.token = null; state.user = null; state.active = null; state.version = 0;
    sessionStorage.removeItem("yuki_token"); showLogin();
    if (notify) toast("You have signed out.");
  };
  const makeMessage = (role, content) => {
    const row = document.createElement("article"); row.className = "message " + role;
    const avatar = document.createElement("div"); avatar.className = "message-avatar"; avatar.textContent = role === "assistant" ? "雪" : "You";
    const body = document.createElement("div"); body.className = "message-body";
    const label = document.createElement("div"); label.className = "message-label"; label.textContent = role === "assistant" ? "Yuki" : "You";
    const text = document.createElement("div"); text.className = "message-text"; text.textContent = content;
    body.append(label, text); row.append(avatar, body); $("messages").append(row); return text;
  };
  const showWelcome = () => {
    $("messages").replaceChildren();
    const welcome = document.createElement("div"); welcome.className = "welcome";
    const mark = document.createElement("div"); mark.className = "brand-mark"; mark.textContent = "雪";
    const eyebrow = document.createElement("p"); eyebrow.className = "eyebrow"; eyebrow.textContent = "A NEW WAY TO THINK";
    const title = document.createElement("h1"); title.textContent = "What can I help you with?";
    const sub = document.createElement("p"); sub.className = "muted"; sub.textContent = "Ask a question, explore an idea, or get something done.";
    welcome.append(mark, eyebrow, title, sub); $("messages").append(welcome);
  };
  const loadProviderStatus = async () => {
    const label = $("provider-label");
    const select = $("provider-select");
    if (!label) return;
    try {
      const data = await api("/v1/providers");
      const providers = data.providers || [];
      window.__yukiProviders = providers;
      const selected = providers.find((item) => item.selected);
      if (!selected) {
        label.textContent = "Model status unavailable";
        label.title = "No provider is selected in server configuration.";
        if (select) select.hidden = true;
        return;
      }
      const model = selected.configured_model || "model not configured";
      label.textContent = (selected.label || selected.name) + " · " + model;
      label.title = [
        "Status: " + (selected.ready ? "configured (connectivity not verified)" : selected.status),
        "Privacy: " + selected.privacy,
        "Credential configured: " + (selected.credential_configured ? "yes" : "no"),
        "Provider changes affect every user of this Yuki server."
      ].join("\n");
      label.dataset.ready = selected.ready ? "true" : "false";
      if (select) {
        select.replaceChildren();
        providers.filter((item) => item.implemented).forEach((item) => {
          const option = document.createElement("option");
          option.value = item.name;
          option.textContent = (item.label || item.name) + (item.ready ? "" : " — not ready");
          option.disabled = !item.ready && !item.selected;
          option.selected = Boolean(item.selected);
          select.append(option);
        });
        select.hidden = !state.user || state.user.role !== "admin";
      }
    } catch (_) {
      label.textContent = "Model status unavailable";
      label.title = "Unable to load provider metadata.";
      if (select) select.hidden = true;
    }
  };
  const loadIntegrations = async () => {
    const list = $("integration-list");
    if (!list || !state.user) return;
    list.replaceChildren();
    try {
      const [catalog, connected] = await Promise.all([
        api("/v1/integrations/oauth/providers"),
        api("/v1/integrations/oauth/connections")
      ]);
      const records = connected.connections || [];
      const providers = catalog.providers || [];
      const heading = document.createElement("p");
      heading.className = "integration-subheading";
      heading.textContent = "CONNECTED";
      list.append(heading);
      if (!records.length) {
        const empty = document.createElement("p");
        empty.className = "integration-empty";
        empty.textContent = "No services connected.";
        list.append(empty);
      }
      records.forEach((record) => {
        const row = document.createElement("div");
        row.className = "integration-row";
        const detail = document.createElement("div");
        detail.className = "integration-detail";
        const name = document.createElement("strong");
        name.textContent = record.provider_id;
        const scopes = document.createElement("span");
        scopes.textContent = (record.scopes || []).join(", ") || "No scopes reported";
        detail.append(name, scopes);
        const disconnect = document.createElement("button");
        disconnect.className = "integration-action danger-action";
        disconnect.type = "button";
        disconnect.textContent = "Disconnect";
        disconnect.addEventListener("click", async () => {
          if (!window.confirm("Disconnect " + record.provider_id + "? This removes its saved Yuki credentials.")) return;
          disconnect.disabled = true;
          try {
            await api("/v1/integrations/oauth/connections/" +
              encodeURIComponent(record.provider_id) + "/" + encodeURIComponent(record.account_id),
              { method: "DELETE" });
            toast(record.provider_id + " disconnected.");
            await loadIntegrations();
          } catch (error) { toast(error.message); disconnect.disabled = false; }
        });
        row.append(detail, disconnect);
        list.append(row);
      });
      const available = providers.filter((item) => item.available === true);
      if (available.length) {
        const heading2 = document.createElement("p");
        heading2.className = "integration-subheading";
        heading2.textContent = "AVAILABLE";
        list.append(heading2);
      }
      available.forEach((provider) => {
        if (records.some((record) => record.provider_id === provider.provider_id)) return;
        const row = document.createElement("div");
        row.className = "integration-row";
        const detail = document.createElement("div");
        detail.className = "integration-detail";
        const name = document.createElement("strong");
        name.textContent = provider.display_name || provider.provider_id;
        const description = document.createElement("span");
        description.textContent = provider.description || "Owner-controlled connection";
        detail.append(name, description);
        const connect = document.createElement("button");
        connect.className = "integration-action";
        connect.type = "button";
        connect.textContent = "Connect";
        connect.addEventListener("click", async () => {
          connect.disabled = true;
          try {
            const result = await api("/v1/integrations/oauth/providers/" +
              encodeURIComponent(provider.provider_id) + "/authorize",
              { method: "POST", body: "{}" });
            const target = new URL(result.authorization_url);
            if (target.protocol !== "https:") throw new Error("Provider authorization URL must use HTTPS.");
            window.location.assign(target.href);
          } catch (error) { toast(error.message); connect.disabled = false; }
        });
        row.append(detail, connect);
        list.append(row);
      });
      if (!records.length && !available.length) {
        const empty = document.createElement("p");
        empty.className = "integration-empty";
        empty.textContent = "No OAuth providers are configured by the Yuki host.";
        list.append(empty);
      }
    } catch (error) {
      const message = document.createElement("p");
      message.className = "integration-empty";
      message.textContent = "Integrations unavailable: " + error.message;
      list.append(message);
    }
  };
  const handleOAuthCallback = async () => {
    const segments = window.location.pathname.split("/");
    const provider = segments.length === 4 && segments[1] === "oauth" &&
      segments[2] === "callback" && /^[A-Za-z0-9][A-Za-z0-9_.:@+-]{0,127}$/.test(segments[3])
      ? segments[3] : null;
    if (!provider) return false;
    const callbackUrl = window.location.href;
    if (!state.token) {
      toast("Sign in with the account that started this connection, then retry the callback.");
      return true;
    }
    try {
      await api("/v1/integrations/oauth/providers/" + encodeURIComponent(provider) + "/callback", {
        method: "POST", body: JSON.stringify({ callback_url: callbackUrl })
      });
      window.history.replaceState({}, document.title, "/" + window.location.hash);
      toast(provider + " connected successfully.");
      await loadIntegrations();
    } catch (error) {
      if (!state.token) {
        toast("Session expired. Sign in with the account that started this connection to retry.");
      } else {
        window.history.replaceState({}, document.title, "/" + window.location.hash);
        toast("OAuth connection failed: " + error.message);
      }
    }
    return true;
  };
  const loadConversations = async () => {
    const data = await api("/v1/conversations");
    state.conversations = data.conversations || [];
    const nav = $("conversation-list"); nav.replaceChildren();
    state.conversations.forEach((item) => {
      const button = document.createElement("button"); button.className = "conversation-item" + (item.conversation_id === state.active ? " active" : "");
      button.textContent = item.title || "New conversation";
      button.title = item.title || "New conversation";
      button.addEventListener("click", () => openConversation(item.conversation_id));
      nav.append(button);
    });
  };
  const openConversation = async (id) => {
    state.active = id; await loadConversations();
    const data = await api("/v1/conversations/" + encodeURIComponent(id) + "/messages");
    $("messages").replaceChildren();
    (data.messages || []).forEach((item) => makeMessage(item.role, item.content));
    state.version = state.conversations.find((item) => item.conversation_id === id)?.version ?? 0;
    if (!(data.messages || []).length) showWelcome();
    $("messages").scrollTop = $("messages").scrollHeight;
  };
  const loadMissionActivity = async () => {
    const panel = $("mission-panel");
    if (!panel) return;
    const list = $("mission-list");
    list.replaceChildren();
    try {
      const data = await api("/v1/agent-plans");
      const plans = Array.isArray(data.plans) ? data.plans : [];
      if (!plans.length) {
        const empty = document.createElement("p");
        empty.className = "mission-empty";
        empty.textContent = "No specialist missions yet. Missions appear here when JARVIS delegates work.";
        list.append(empty);
        return;
      }
      plans.forEach((plan) => {
        const card = document.createElement("article");
        card.className = "mission-card";
        const heading = document.createElement("div");
        heading.className = "mission-card-heading";
        const title = document.createElement("strong");
        title.textContent = "Mission " + plan.plan_id.slice(0, 8);
        const completed = (plan.subtasks || []).filter((task) => task.status === "succeeded").length;
        const total = (plan.subtasks || []).length;
        const count = document.createElement("span");
        count.textContent = completed + " / " + total + " execution complete";
        heading.append(title, count);
        card.append(heading);
        (plan.subtasks || []).forEach((task) => {
          const row = document.createElement("div");
          row.className = "mission-task";
          const name = document.createElement("strong");
          name.textContent = task.subtask_id + " · " + task.agent_id;
          const execution = document.createElement("span");
          execution.textContent = "Execution: " + task.status;
          const verification = document.createElement("span");
          verification.textContent = "Evidence: " + (task.verification_status || "unverified");
          verification.dataset.state = task.verification_status || "unverified";
          const criteria = document.createElement("span");
          const criterionCount = (task.acceptance_criteria || []).length;
          const historyCount = (task.verification_history || []).length;
          criteria.textContent = criterionCount ? criterionCount + " acceptance criteria · " +
            historyCount + " verification records" : "No acceptance criteria · not independently verified";
          row.append(name, execution, verification, criteria);
          const report = task.verification_report;
          if (report && Array.isArray(report.criteria)) {
            report.criteria.forEach((item) => {
              const evidence = document.createElement("small");
              evidence.textContent = item.criterion_id + ": " + item.status + " · " + item.reason;
              row.append(evidence);
            });
          }
          card.append(row);
        });
        list.append(card);
      });
    } catch (error) {
      const unavailable = document.createElement("p");
      unavailable.className = "mission-empty";
      unavailable.textContent = error.message === "agent_coordination_unavailable" ?
        "Mission coordination is not configured on this Yuki host." : "Mission activity unavailable: " + error.message;
      list.append(unavailable);
    }
  };

  const loadMissionProposals = async () => {
    const list = $("proposal-list");
    if (!list) return;
    list.replaceChildren();
    try {
      const data = await api("/v1/mission-proposals");
      const proposals = Array.isArray(data.proposals) ? data.proposals : [];
      if (!proposals.length) {
        const empty = document.createElement("p");
        empty.className = "mission-empty";
        empty.textContent = "No proposed missions awaiting review.";
        list.append(empty);
        return;
      }
      proposals.forEach((proposal) => {
        const card = document.createElement("article");
        card.className = "mission-card";
        const heading = document.createElement("div");
        heading.className = "mission-card-heading";
        const title = document.createElement("strong");
        title.textContent = proposal.objective;
        const status = document.createElement("span");
        status.textContent = proposal.status.replaceAll("_", " ");
        heading.append(title, status);
        const summary = document.createElement("p");
        summary.className = "mission-caption";
        summary.textContent = proposal.summary;
        card.append(heading, summary);
        if (typeof proposal.proposal_digest === "string" && /^[a-f0-9]{64}$/.test(proposal.proposal_digest)) {
          const fingerprint = document.createElement("small");
          fingerprint.className = "mission-caption";
          fingerprint.textContent = "Review fingerprint: " + proposal.proposal_digest.slice(0, 16);
          card.append(fingerprint);
        }
        (proposal.subtasks || []).forEach((task) => {
          const row = document.createElement("div");
          row.className = "mission-task";
          const name = document.createElement("strong");
          name.textContent = task.subtask_id + " · " + task.description;
          const detail = document.createElement("span");
          detail.textContent = "Capabilities: " + (task.required_capabilities || []).join(", ") +
            " · Approval required: " + (task.requires_approval ? "yes" : "no");
          const dependencies = document.createElement("small");
          dependencies.textContent = "Dependencies: " + ((task.depends_on || []).join(", ") || "none");
          row.append(name, detail, dependencies);
          card.append(row);
        });
        const notice = document.createElement("p");
        notice.className = "mission-caption";
        notice.textContent = "Proposal only. No specialist has been dispatched.";
        card.append(notice);
        list.append(card);
      });
    } catch (error) {
      const unavailable = document.createElement("p");
      unavailable.className = "mission-empty";
      unavailable.textContent = error.message === "mission_proposals_unavailable" ?
        "Mission proposal storage is not configured on this Yuki host." :
        "Proposed missions unavailable: " + error.message;
      list.append(unavailable);
    }
  };

  let pendingMissionDraft = null;
  const renderMissionDraft = (result) => {
    const panel = $("mission-draft-preview");
    panel.replaceChildren();
    const draft = result.draft;
    const card = document.createElement("article");
    card.className = "mission-card";
    const title = document.createElement("strong");
    title.textContent = draft.objective;
    const summary = document.createElement("p");
    summary.className = "mission-caption";
    summary.textContent = draft.summary;
    card.append(title, summary);
    (draft.subtasks || []).forEach((task) => {
      const row = document.createElement("div");
      row.className = "mission-task";
      const name = document.createElement("strong");
      name.textContent = task.subtask_id + " · " + task.description;
      const assignment = (result.assignments || []).find((item) => item.subtask_id === task.subtask_id);
      const detail = document.createElement("span");
      detail.textContent = "Specialist: " + (assignment ? assignment.agent_name : "Not assigned") +
        " · Capabilities: " + (task.required_capabilities || []).join(", ") +
        " · Approval required";
      const dependencies = document.createElement("small");
      dependencies.textContent = "Depends on: " + ((task.depends_on || []).join(", ") || "none");
      row.append(name, detail, dependencies);
      card.append(row);
    });
    const notice = document.createElement("p");
    notice.className = "mission-caption";
    notice.textContent = "Draft only. Review the task breakdown before saving. Nothing has been dispatched.";
    const save = document.createElement("button");
    save.type = "button";
    save.className = "quiet-button";
    save.textContent = "Save proposal for review";
    save.addEventListener("click", async () => {
      if (!pendingMissionDraft || save.disabled) return;
      save.disabled = true;
      try {
        await api("/v1/mission-proposals", {
          method: "POST",
          body: JSON.stringify({
            idempotency_key: pendingMissionDraft.idempotencyKey,
            objective: draft.objective,
            summary: draft.summary,
            subtasks: draft.subtasks
          })
        });
        toast("Mission proposal saved for review. No work has started.");
        pendingMissionDraft = null;
        panel.replaceChildren();
        await loadMissionProposals();
      } catch (error) {
        toast(error.message);
        save.disabled = false;
      }
    });
    card.append(notice, save);
    panel.append(card);
  };

  $("mission-draft-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const objective = $("mission-objective").value.trim();
    if (!objective) return;
    const submit = $("mission-draft-submit");
    submit.disabled = true;
    submit.textContent = "Planning…";
    $("mission-draft-preview").replaceChildren();
    pendingMissionDraft = null;
    try {
      const result = await api("/v1/mission-drafts", {
        method: "POST",
        body: JSON.stringify({ objective })
      });
      if (!result || !result.draft || !Array.isArray(result.draft.subtasks) || !Array.isArray(result.assignments)) {
        throw new Error("invalid_mission_draft_response");
      }
      pendingMissionDraft = { idempotencyKey: crypto.randomUUID() };
      renderMissionDraft(result);
    } catch (error) {
      const message = document.createElement("p");
      message.className = "mission-empty";
      message.textContent = error.message === "mission_planner_unavailable" ?
        "AI mission planning is not configured on this Yuki host." :
        "Unable to draft mission: " + error.message;
      $("mission-draft-preview").append(message);
    } finally {
      submit.disabled = false;
      submit.textContent = "Draft mission";
    }
  });

  const loadLearningControl = async () => {
    const panel = $("learning-panel");
    if (!panel || !state.user || state.user.role !== "admin") { if (panel) panel.hidden = true; return; }
    panel.hidden = false;
    const statusNode = $("learning-state");
    const proposalsNode = $("learning-proposals");
    const reviewsNode = $("learning-reviews");
    statusNode.textContent = "Loading learning controls…";
    proposalsNode.replaceChildren(); reviewsNode.replaceChildren();
    try {
      const [control, proposalData, reviewData] = await Promise.all([
        api("/v1/learning/control"), api("/v1/learning/proposals"), api("/v1/learning/reviews")
      ]);
      statusNode.textContent = control.paused ? "Learning is paused" : "Learning is enabled";
      statusNode.dataset.paused = control.paused ? "true" : "false";
      $("pause-learning").disabled = Boolean(control.paused);
      $("resume-learning").disabled = !control.paused;
      const proposalsTitle = document.createElement("p");
      proposalsTitle.className = "learning-subheading"; proposalsTitle.textContent = "IMPROVEMENT PROPOSALS";
      proposalsNode.append(proposalsTitle);
      const proposals = proposalData.proposals || [];
      if (!proposals.length) {
        const empty = document.createElement("p"); empty.className = "learning-empty";
        empty.textContent = "No improvement proposals yet."; proposalsNode.append(empty);
      }
      proposals.forEach((proposal) => {
        const row = document.createElement("article"); row.className = "learning-card";
        const title = document.createElement("strong"); title.textContent = proposal.task_type + " workflow";
        const detail = document.createElement("span");
        detail.textContent = proposal.failure_count + " failures / " + proposal.sample_count + " outcomes · " +
          Math.round(proposal.failure_rate * 100) + "% failure rate · " + proposal.status;
        const recommendation = document.createElement("p"); recommendation.textContent = proposal.recommendation;
        row.append(title, detail, recommendation);
        if (proposal.status === "proposed") {
          const dismiss = document.createElement("button"); dismiss.type = "button";
          dismiss.className = "learning-button danger-action"; dismiss.textContent = "Dismiss proposal";
          dismiss.addEventListener("click", async () => {
            if (!window.confirm("Dismiss this recommendation? This does not approve or reject a code or model change.")) return;
            dismiss.disabled = true;
            try {
              await api("/v1/learning/proposals/" + encodeURIComponent(proposal.proposal_id) + "/dismiss", {
                method: "POST", body: JSON.stringify({ confirm: true })
              });
              toast("Proposal dismissed."); await loadLearningControl();
            } catch (error) { toast(error.message); dismiss.disabled = false; }
          });
          row.append(dismiss);
        }
        proposalsNode.append(row);
      });
      const reviewsTitle = document.createElement("p");
      reviewsTitle.className = "learning-subheading"; reviewsTitle.textContent = "SPECIALIST REVIEWS";
      reviewsNode.append(reviewsTitle);
      const reviews = reviewData.reviews || [];
      if (!reviews.length) {
        const empty = document.createElement("p"); empty.className = "learning-empty";
        empty.textContent = "No specialist reviews yet."; reviewsNode.append(empty);
      }
      reviews.forEach((packet) => {
        const row = document.createElement("article"); row.className = "learning-card";
        const title = document.createElement("strong"); title.textContent = "Review " + packet.status;
        const detail = document.createElement("span"); detail.textContent = packet.reviews.length + " of " + packet.required_reviewers.length + " specialists reported";
        row.append(title, detail);
        packet.reviews.forEach((review) => {
          const opinion = document.createElement("p");
          opinion.textContent = review.reviewer_role + ": " + review.verdict + " · " + review.findings.join(", ");
          row.append(opinion);
        });
        reviewsNode.append(row);
      });
    } catch (error) {
      statusNode.textContent = error.message === "learning_control_unavailable" ?
        "Learning controls are not configured on this Yuki host." : "Unable to load learning controls.";
      $("pause-learning").disabled = true; $("resume-learning").disabled = true;
    }
  };
  const setLearningPaused = async (paused) => {
    const action = paused ? "pause" : "resume";
    const message = paused ? "Pause new background learning and specialist task claims?" :
      "Resume background learning and allow approved specialist tasks to be claimed?";
    if (!window.confirm(message)) return;
    $("pause-learning").disabled = true; $("resume-learning").disabled = true;
    try {
      await api("/v1/learning/" + action, { method: "POST", body: JSON.stringify({ confirm: true }) });
      toast(paused ? "Learning paused." : "Learning resumed.");
      await loadLearningControl();
    } catch (error) { toast(error.message); await loadLearningControl(); }
  };

  const newConversation = async () => {
    const data = await api("/v1/conversations", { method: "POST", body: JSON.stringify({ title: "New conversation" }) });
    state.active = data.conversation_id; state.version = data.version || 0;
    await loadConversations(); showWelcome(); $("message-input").focus();
  };
  const setBusy = (busy) => {
    state.busy = busy; $("send-button").hidden = busy; $("cancel-button").hidden = !busy;
    $("message-input").disabled = busy; $("connection-label").textContent = busy ? "Yuki is thinking…" : "Connected";
  };
  const sendMessage = async (text) => {
    if (!text.trim() || state.busy) return;
    if (!state.active) await newConversation();
    const userText = text.trim(); $("message-input").value = "";
    makeMessage("user", userText);
    const assistantText = makeMessage("assistant", "");
    const requestId = crypto.randomUUID(); state.requestId = requestId;
    state.abort = new AbortController(); setBusy(true);
    try {
      const response = await fetch("/v1/conversations/" + encodeURIComponent(state.active) + "/messages/stream", {
        method: "POST", headers: { "Content-Type": "application/json", Authorization: "Bearer " + state.token },
        body: JSON.stringify({ content: userText, request_id: requestId, expected_version: state.version }),
        signal: state.abort.signal
      });
      if (!response.ok) {
        const error = await response.json().catch(() => ({}));
        throw new Error(error.error || "Unable to send message (" + response.status + ")");
      }
      const reader = response.body.getReader(); const decoder = new TextDecoder(); let buffer = "";
      while (true) {
        const { value, done } = await reader.read(); if (done) break;
        buffer += decoder.decode(value, { stream: true });
        let boundary;
        while ((boundary = buffer.indexOf("\n\n")) !== -1) {
          const frame = buffer.slice(0, boundary); buffer = buffer.slice(boundary + 2);
          const eventLine = frame.split("\n").find((line) => line.startsWith("event: "));
          const dataLine = frame.split("\n").find((line) => line.startsWith("data: "));
          if (!dataLine) continue;
          const event = JSON.parse(dataLine.slice(6));
          if (event.type === "delta") assistantText.textContent += event.text;
          if (event.type === "completed" || event.type === "cancelled") {
            state.version = event.result.version; if (event.type === "cancelled") toast("Generation stopped.");
          }
          if (event.type === "error") throw new Error(event.error || "Generation failed.");
          $("messages").scrollTop = $("messages").scrollHeight;
        }
      }
      if (!assistantText.textContent) await openConversation(state.active);
      await loadConversations();
    } catch (error) {
      if (error.name === "AbortError") toast("Connection closed.");
      else { assistantText.textContent = assistantText.textContent || "I couldn't complete that request."; toast(error.message); }
      try { await openConversation(state.active); } catch (_) {}
    } finally { state.abort = null; state.requestId = null; setBusy(false); $("message-input").focus(); }
  };
  $("login-form").addEventListener("submit", async (event) => {
    event.preventDefault(); $("login-error").textContent = "";
    try {
      const data = await api("/v1/auth/login", { method: "POST", body: JSON.stringify({ username: $("username").value, password: $("password").value }) });
      state.token = data.access_token; state.user = data.user; sessionStorage.setItem("yuki_token", state.token);
      $("account-label").textContent = data.user.username; showChat(); await loadProviderStatus(); await loadIntegrations(); await loadLearningControl(); await loadMissionActivity(); await loadMissionProposals(); await handleOAuthCallback(); await loadConversations();
      if (state.conversations.length) await openConversation(state.conversations[0].conversation_id); else showWelcome();
    } catch (error) { $("login-error").textContent = error.message === "invalid_credentials" ? "Incorrect username or password." : error.message; }
  });
  $("provider-select").addEventListener("change", async () => {
    const select = $("provider-select");
    const provider = select.value;
    const target = (window.__yukiProviders || []).find((item) => item.name === provider);
    const cloud = !target || target.privacy !== "local_runtime";
    const warning = "This changes the active provider for EVERY user on this Yuki server. Existing in-flight requests may finish on their current provider. Continue?" +
      (cloud ? "\n\nThis provider may send conversation content to a cloud service or configured remote endpoint. Confirm that this data-routing change is permitted." : "");
    if (!window.confirm(warning)) { await loadProviderStatus(); return; }
    select.disabled = true;
    try {
      await api("/v1/providers/active", {
        method: "PUT",
        body: JSON.stringify({ provider, confirm_global: true, confirm_cloud: cloud })
      });
      toast("Active provider changed. New requests will use the selected provider.");
      await loadProviderStatus();
    } catch (error) {
      toast(error.message);
      await loadProviderStatus();
    } finally { select.disabled = false; }
  });
  $("new-chat").addEventListener("click", () => newConversation().catch((error) => toast(error.message)));
  $("refresh-integrations").addEventListener("click", () => loadIntegrations());
  $("refresh-learning").addEventListener("click", () => loadLearningControl());
  $("refresh-missions").addEventListener("click", () => { loadMissionActivity(); loadMissionProposals(); });
  $("pause-learning").addEventListener("click", () => setLearningPaused(true));
  $("resume-learning").addEventListener("click", () => setLearningPaused(false));
  $("logout").addEventListener("click", async () => { try { await api("/v1/auth/logout", { method: "POST", body: "{}" }); } catch (_) {} signOut(); });
  $("composer").addEventListener("submit", (event) => { event.preventDefault(); sendMessage($("message-input").value).catch((error) => toast(error.message)); });
  $("cancel-button").addEventListener("click", async () => {
    if (!state.active || !state.requestId) return;
    try { await api("/v1/conversations/" + encodeURIComponent(state.active) + "/messages/cancel", { method: "POST", body: JSON.stringify({ request_id: state.requestId }) }); }
    catch (error) { toast(error.message); }
  });
  $("message-input").addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey) { event.preventDefault(); $("composer").requestSubmit(); }
  });
  const boot = async () => {
    if (!state.token) return showLogin();
    try {
      const identity = await api("/v1/auth/me"); state.user = identity.user;
      const data = await api("/v1/conversations"); state.conversations = data.conversations || [];
      showChat(); $("account-label").textContent = state.user.username;
      await loadProviderStatus(); await loadIntegrations(); await loadLearningControl(); await loadMissionActivity(); await handleOAuthCallback(); await loadConversations();
      if (state.conversations.length) await openConversation(state.conversations[0].conversation_id); else showWelcome();
    } catch (_) { signOut(false); }
  };
  boot();
})();
