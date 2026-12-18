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
  const renderSpecialistAuditEvents = (container, events) => {
    container.replaceChildren();
    if (!events.length) {
      const empty = document.createElement("p");
      empty.className = "integration-empty";
      empty.textContent = "No audit events matched this query.";
      container.append(empty);
      return;
    }
    events.forEach((event) => {
      const card = document.createElement("article");
      card.className = "specialist-audit-event";
      const heading = document.createElement("strong");
      heading.textContent = (event.event_type || "Audit event") + " · " +
        (event.outcome || "unknown") + " · #" + event.sequence;
      const detail = document.createElement("span");
      detail.textContent = (event.occurred_at || "Timestamp unavailable") +
        " · " + (event.payload && event.payload.agent_id || "Agent unknown");
      const correlation = document.createElement("code");
      correlation.textContent = event.correlation_id || "Correlation unavailable";
      card.append(heading, detail, correlation);
      if (typeof event.correlation_id === "string" && event.correlation_id) {
        const trace = document.createElement("button");
        trace.type = "button";
        trace.className = "quiet-button";
        trace.textContent = "Open invocation trace";
        trace.addEventListener("click", async () => {
          trace.disabled = true;
          try {
            const result = await api("/v1/specialist-tool-audit/correlations/" +
              encodeURIComponent(event.correlation_id) + "?limit=200");
            renderSpecialistAuditEvents(container, result.events || []);
          } catch (error) {
            toast("Invocation trace unavailable: " + error.message);
          } finally {
            trace.disabled = false;
          }
        });
        card.append(trace);
      }
      container.append(card);
    });
  };
  const loadSpecialistAuditStatus = async () => {
    const status = $("specialist-audit-status");
    if (!status || !state.user) return;
    if (!["admin", "operator"].includes(state.user.role)) {
      status.textContent = "Audit inspection requires agents:read permission.";
      return;
    }
    status.textContent = "Loading audit capacity…";
    try {
      const result = await api("/v1/specialist-tool-audit/status");
      const capacity = result.capacity || {};
      status.textContent = "Entries: " + (capacity.entries ?? "—") +
        " · Remaining: " + (capacity.remaining ?? "—") +
        " · Capacity: " + (capacity.capacity ?? "—") +
        (capacity.capacity_reached ? " · FULL — new audited tool calls fail closed" : "");
    } catch (error) {
      status.textContent = "Audit status unavailable: " + error.message;
    }
  };
  const verifySpecialistAuditIntegrity = async () => {
    const status = $("specialist-audit-status");
    const button = $("verify-specialist-audit");
    if (!status || !state.user) return;
    button.disabled = true;
    status.textContent = "Verifying the complete audit chain. This may take time for large ledgers…";
    try {
      const result = await api("/v1/specialist-tool-audit/integrity");
      const integrity = result.integrity || {};
      status.textContent = "Chain " + (integrity.valid ? "valid" : "INVALID") +
        " · Verified entries: " + (integrity.verified_entries ?? 0) +
        (integrity.failed_sequence ? " · Failed sequence: " + integrity.failed_sequence : "");
    } catch (error) {
      status.textContent = "Integrity verification unavailable: " + error.message;
    } finally {
      button.disabled = false;
    }
  };
  const searchSpecialistAudit = async () => {
    const results = $("specialist-audit-results");
    const button = $("search-specialist-audit");
    if (!results || !state.user) return;
    const agentId = $("specialist-audit-agent").value.trim();
    const correlationId = $("specialist-audit-correlation").value.trim();
    const query = new URLSearchParams({ limit: "100" });
    if (agentId) query.set("agent_id", agentId);
    if (correlationId) query.set("correlation_id", correlationId);
    results.textContent = "Loading audit history…";
    button.disabled = true;
    try {
      const result = await api("/v1/specialist-tool-audit?" + query.toString());
      renderSpecialistAuditEvents(results, result.events || []);
    } catch (error) {
      results.textContent = "Audit history unavailable: " + error.message;
    } finally {
      button.disabled = false;
    }
  };
  let specialistProfiles = [];
  const canReadSpecialists = () => state.user && ["admin", "operator"].includes(state.user.role);
  const canManageSpecialists = () => state.user && state.user.role === "admin";
  const renderGovernanceActions = (container, manifestRecord, pending) => {
    const manifest = manifestRecord.manifest || manifestRecord;
    const digest = manifestRecord.digest;
    const agentId = manifest.agent_id;
    const version = manifest.version;
    const row = document.createElement("article");
    row.className = "specialist-governance-item";
    const heading = document.createElement("strong");
    heading.textContent = manifest.name + " · " + agentId + " · v" + version;
    const detail = document.createElement("span");
    detail.textContent = (pending ? "Pending review" : "Approved") +
      " · SHA-256 " + String(digest || "").slice(0, 16) + "…";
    row.append(heading, detail);
    const actions = document.createElement("div");
    actions.className = "specialist-governance-row-actions";
    const runAction = async (button, action, successMessage) => {
      button.disabled = true;
      try {
        await action();
        toast(successMessage);
        await loadSpecialistGovernance();
      } catch (error) {
        toast("Governance action failed: " + error.message);
      } finally {
        button.disabled = false;
      }
    };
    if (pending && canManageSpecialists()) {
      for (const [label, approve] of [["Approve", true], ["Reject", false]]) {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "quiet-button";
        button.textContent = label;
        button.addEventListener("click", () => runAction(
          button,
          () => api("/v1/agent-manifests/" + encodeURIComponent(agentId) + "/" +
            encodeURIComponent(version) + "/review", {
              method: "POST", body: JSON.stringify({ digest, approve }),
            }),
          "Manifest " + (approve ? "approved." : "rejected."),
        ));
        actions.append(button);
      }
    } else if (!pending) {
      const check = document.createElement("button");
      check.type = "button";
      check.className = "quiet-button";
      check.textContent = "Check activation";
      check.addEventListener("click", async () => {
        check.disabled = true;
        try {
          const result = await api("/v1/agent-activations/" + encodeURIComponent(agentId));
          const activation = result.activation;
          actions.querySelectorAll("[data-activation-action]").forEach((item) => item.remove());
          detail.textContent = (activation ? "Active" : "Not active") +
            " · SHA-256 " + String(digest || "").slice(0, 16) + "…";
          if (activation && canManageSpecialists()) {
            const deactivate = document.createElement("button");
            deactivate.type = "button";
            deactivate.className = "quiet-button";
            deactivate.textContent = "Deactivate";
            deactivate.dataset.activationAction = "true";
            deactivate.addEventListener("click", () => runAction(
              deactivate,
              () => api("/v1/agent-activations/" + encodeURIComponent(agentId), {
                method: "DELETE",
                body: JSON.stringify({ version: activation.version, digest: activation.digest }),
              }),
              "Specialist deactivated.",
            ));
            actions.append(deactivate);
          } else if (!activation && canManageSpecialists()) {
            const activate = document.createElement("button");
            activate.type = "button";
            activate.className = "quiet-button";
            activate.textContent = "Activate";
            activate.dataset.activationAction = "true";
            activate.addEventListener("click", () => runAction(
              activate,
              () => api("/v1/agent-activations/" + encodeURIComponent(agentId), {
                method: "POST", body: JSON.stringify({ version, digest }),
              }),
              "Specialist activated.",
            ));
            actions.append(activate);
          }
        } catch (error) {
          detail.textContent = "Activation status unavailable: " + error.message;
        } finally {
          check.disabled = false;
        }
      });
      actions.append(check);
      if (canManageSpecialists()) {
        const revoke = document.createElement("button");
        revoke.type = "button";
        revoke.className = "quiet-button";
        revoke.textContent = "Revoke manifest";
        revoke.addEventListener("click", () => runAction(
          revoke,
          () => api("/v1/agent-manifests/" + encodeURIComponent(agentId) + "/" +
            encodeURIComponent(version) + "/revoke", {
              method: "POST", body: JSON.stringify({ digest }),
            }),
          "Manifest revoked; future worker resolution will fail closed.",
        ));
        actions.append(revoke);
      }
    }
    row.append(actions);
    container.append(row);
  };
  const loadSpecialistGovernance = async () => {
    const status = $("specialist-governance-status");
    const approvedContainer = $("specialist-governance-approved");
    const pendingContainer = $("specialist-governance-pending");
    if (!status || !state.user) return;
    if (!canReadSpecialists()) {
      status.textContent = "Specialist governance requires agents:read permission.";
      return;
    }
    status.textContent = "Loading specialist profiles and manifests…";
    try {
      const [agentsResult, approvedResult] = await Promise.all([
        api("/v1/agents"),
        api("/v1/agent-manifests"),
      ]);
      specialistProfiles = agentsResult.agents || [];
      const select = $("specialist-governance-agent");
      const selected = select.value;
      select.replaceChildren();
      specialistProfiles.forEach((agent) => {
        const option = document.createElement("option");
        option.value = agent.agent_id;
        option.textContent = agent.name + " · " + agent.agent_id;
        select.append(option);
      });
      if (specialistProfiles.some((agent) => agent.agent_id === selected)) select.value = selected;
      approvedContainer.replaceChildren();
      const approved = approvedResult.manifests || [];
      const approvedHeading = document.createElement("p");
      approvedHeading.className = "integration-empty";
      approvedHeading.textContent = "Approved manifests (" + approved.length + ")";
      approvedContainer.append(approvedHeading);
      approved.forEach((record) => renderGovernanceActions(approvedContainer, record, false));
      pendingContainer.replaceChildren();
      if (canManageSpecialists()) {
        const pendingResult = await api("/v1/agent-manifests/pending");
        const pending = pendingResult.manifests || [];
        const pendingHeading = document.createElement("p");
        pendingHeading.className = "integration-empty";
        pendingHeading.textContent = "Pending review (" + pending.length + ")";
        pendingContainer.append(pendingHeading);
        pending.forEach((record) => renderGovernanceActions(pendingContainer, record, true));
      } else {
        const readOnly = document.createElement("p");
        readOnly.className = "integration-empty";
        readOnly.textContent = "Manifest review and activation require administrator permission.";
        pendingContainer.append(readOnly);
      }
      status.textContent = "Profiles: " + specialistProfiles.length +
        " · Approved: " + approved.length +
        (canManageSpecialists() ? " · Pending review loaded" : " · Read-only view");
    } catch (error) {
      status.textContent = "Specialist governance unavailable: " + error.message;
    }
  };
  const submitSpecialistManifest = async () => {
    const button = $("submit-specialist-manifest");
    const status = $("specialist-governance-status");
    const agent = specialistProfiles.find(
      (item) => item.agent_id === $("specialist-governance-agent").value,
    );
    const version = $("specialist-governance-version").value.trim();
    if (!agent) {
      status.textContent = "Choose a built-in specialist profile first.";
      return;
    }
    if (!/^[0-9]{1,5}(?:\.[0-9]{1,5}){2}$/.test(version)) {
      status.textContent = "Version must use semantic numeric form, for example 1.0.0.";
      return;
    }
    button.disabled = true;
    try {
      await api("/v1/agent-manifests", {
        method: "POST",
        body: JSON.stringify({ manifest: {
          agent_id: agent.agent_id, name: agent.name, version,
          capabilities: agent.capabilities, action: agent.action || "emit",
          permissions: [],
        } }),
      });
      toast("Manifest submitted for review. It is not active.");
      await loadSpecialistGovernance();
    } catch (error) {
      status.textContent = "Manifest submission failed: " + error.message;
    } finally {
      button.disabled = false;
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
      $("account-label").textContent = data.user.username; showChat(); await loadProviderStatus(); await loadIntegrations(); await loadSpecialistAuditStatus(); await loadSpecialistGovernance(); await handleOAuthCallback(); await loadConversations();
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
  $("refresh-specialist-audit").addEventListener("click", () => loadSpecialistAuditStatus());
  $("refresh-specialist-governance").addEventListener("click", () => loadSpecialistGovernance());
  $("submit-specialist-manifest").addEventListener("click", () => submitSpecialistManifest());
  $("verify-specialist-audit").addEventListener("click", () => verifySpecialistAuditIntegrity());
  $("search-specialist-audit").addEventListener("click", () => searchSpecialistAudit());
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
      await loadProviderStatus(); await loadIntegrations(); await loadSpecialistAuditStatus(); await loadSpecialistGovernance(); await handleOAuthCallback(); await loadConversations();
      if (state.conversations.length) await openConversation(state.conversations[0].conversation_id); else showWelcome();
    } catch (_) { signOut(false); }
  };
  boot();
})();
