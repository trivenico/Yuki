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
  const auditNode = (tag, className, text) => {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = String(text);
    return node;
  };
  const renderSpecialistAuditEvents = (container, events) => {
    container.replaceChildren();
    if (!events.length) {
      container.append(auditNode("p", "integration-empty", "No audit events matched this query."));
      return;
    }
    events.forEach((event) => {
      const card = auditNode("article", "specialist-audit-event");
      const heading = auditNode("div", "specialist-audit-event-heading");
      heading.append(
        auditNode("strong", "", (event.event_type || "Audit event") + " · " + (event.outcome || "unknown")),
        auditNode("span", "recurring-status", "#" + event.sequence)
      );
      card.append(heading);
      card.append(auditNode("p", "recurring-detail",
        (event.occurred_at || "Timestamp unavailable") + " · " +
        (event.payload && event.payload.agent_id || "Agent unknown")));
      card.append(auditNode("p", "agent-review-digest",
        "Correlation: " + (event.correlation_id || "Unavailable")));
      if (typeof event.correlation_id === "string" && event.correlation_id.trim()) {
        const trace = auditNode("button", "quiet-button", "Inspect invocation trace");
        trace.type = "button";
        trace.addEventListener("click", async () => {
          trace.disabled = true;
          try {
            const result = await api("/v1/specialist-tool-audit/correlations/" +
              encodeURIComponent(event.correlation_id));
            renderSpecialistAuditEvents(container, result.events || []);
          } catch (error) { toast("Invocation trace unavailable: " + error.message); }
          finally { trace.disabled = false; }
        });
        card.append(trace);
      }
      container.append(card);
    });
  };
  const loadSpecialistAuditStatus = async (verifyIntegrity = false) => {
    const statusNode = $("specialist-audit-status");
    if (!statusNode || !state.user) return;
    statusNode.replaceChildren(auditNode("p", "integration-empty", "Checking audit ledger…"));
    const [statusResult, integrityResult] = await Promise.allSettled([
      api("/v1/specialist-tool-audit/status"),
      verifyIntegrity ? api("/v1/specialist-tool-audit/integrity") : Promise.resolve(null)
    ]);
    statusNode.replaceChildren();
    const addMetric = (label, value, detail, status) => {
      const card = auditNode("article", "agent-operations-metric");
      card.dataset.status = status;
      card.append(
        auditNode("span", "agent-operations-label", label),
        auditNode("strong", "agent-operations-value", value),
        auditNode("span", "agent-operations-detail", detail)
      );
      statusNode.append(card);
    };
    if (statusResult.status === "fulfilled") {
      const capacity = statusResult.value.capacity || {};
      const remaining = Number(capacity.remaining);
      const reached = capacity.capacity_reached === true;
      addMetric("AUDIT ENTRIES", capacity.entries ?? "—",
        "Last sequence: " + (capacity.last_sequence ?? "—"), "neutral");
      addMetric("REMAINING CAPACITY", Number.isFinite(remaining) ? remaining : "—",
        "Configured limit: " + (capacity.capacity ?? "—"),
        reached || (Number.isFinite(remaining) && remaining < 1000) ? "warning" : "good");
    } else {
      addMetric("AUDIT CAPACITY", "Unavailable",
        statusResult.reason?.message || "Operations API unavailable", "warning");
    }
    if (!verifyIntegrity) {
      addMetric("CHAIN INTEGRITY", "Not checked",
        "Use Refresh status to run full verification.", "neutral");
    } else if (integrityResult.status === "fulfilled") {
      const integrity = integrityResult.value.integrity || {};
      addMetric("CHAIN INTEGRITY", integrity.valid === true ? "Valid" : "Invalid",
        (integrity.verified_entries ?? 0) + " entries verified",
        integrity.valid === true ? "good" : "warning");
    } else {
      addMetric("CHAIN INTEGRITY", "Unavailable",
        integrityResult.reason?.message || "Verification unavailable", "warning");
    }
  };
  const searchSpecialistAudit = async () => {
    const results = $("specialist-audit-results");
    if (!results || !state.user) return;
    const agentInput = $("specialist-audit-agent");
    const correlationInput = $("specialist-audit-correlation");
    const query = new URLSearchParams({ limit: "100" });
    if (agentInput.value.trim()) query.set("agent_id", agentInput.value.trim());
    if (correlationInput.value.trim()) query.set("correlation_id", correlationInput.value.trim());
    results.replaceChildren(auditNode("p", "integration-empty", "Loading specialist audit history…"));
    try {
      const result = await api("/v1/specialist-tool-audit?" + query.toString());
      renderSpecialistAuditEvents(results, result.events || []);
    } catch (error) {
      results.replaceChildren(auditNode("p", "integration-empty",
        error.message === "forbidden" ? "Audit inspection requires agents:read." :
          "Specialist audit unavailable: " + error.message));
    }
  };
  const loadAgentGovernance = async () => {
    const pendingList = $("agent-governance-list");
    const historyList = $("agent-catalog-history-list");
    if (!pendingList || !historyList || !state.user) return;
    if (state.user.role !== "admin") {
      pendingList.replaceChildren(auditNode("p", "integration-empty",
        "Manifest review requires administrator permission agents:manage."));
      historyList.replaceChildren(auditNode("p", "integration-empty",
        "Catalog history and revocation are administrator-only."));
      return;
    }
    pendingList.replaceChildren(auditNode("p", "integration-empty",
      "Loading pending manifest submissions…"));
    historyList.replaceChildren(auditNode("p", "integration-empty",
      "Loading catalog history…"));
    try {
      const [pendingData, catalogData] = await Promise.all([
        api("/v1/agent-manifests/pending"),
        api("/v1/agent-manifests/governance")
      ]);
      const pending = pendingData.manifests || [];
      const records = catalogData.manifests || [];
      pendingList.replaceChildren();
      historyList.replaceChildren();

      const showAudit = async (card, agentId, version, button) => {
        button.disabled = true;
        try {
          const result = await api("/v1/agent-manifests/" +
            encodeURIComponent(agentId) + "/" + encodeURIComponent(version) + "/audit");
          const events = result.events || [];
          const history = auditNode("pre", "agent-review-audit",
            events.length ? events.map((event) =>
              [event.occurred_at, event.action, "by", event.actor_id,
                "·", event.digest].join(" ")
            ).join("\n") : "No governance events recorded.");
          const previous = card.querySelector(".agent-review-audit");
          if (previous) previous.replaceWith(history);
          else card.append(history);
        } catch (error) { toast("Manifest audit unavailable: " + error.message); }
        finally { button.disabled = false; }
      };

      if (!pending.length) {
        pendingList.append(auditNode("p", "integration-empty",
          "No pending specialist manifests."));
      }
      pending.forEach((record) => {
        const manifest = record.manifest || {};
        const agentId = manifest.agent_id || "unknown";
        const version = manifest.version || "unknown";
        const card = auditNode("article", "agent-review-card");
        const heading = auditNode("div", "specialist-audit-event-heading");
        heading.append(
          auditNode("strong", "", (manifest.name || agentId) + " · v" + version),
          auditNode("span", "recurring-status", "Pending")
        );
        card.append(heading);
        card.append(auditNode("p", "recurring-detail",
          "Submitted by: " + (record.owner_id || "Unknown") + " · " +
          (record.submitted_at || "Timestamp unavailable")));
        card.append(auditNode("p", "recurring-detail",
          "Capabilities: " + (manifest.capabilities || []).join(", ")));
        card.append(auditNode("p", "recurring-detail",
          "Requested permissions: " + ((manifest.permissions || []).join(", ") || "None")));
        card.append(auditNode("p", "agent-review-digest",
          "SHA-256: " + (record.digest || "Unavailable")));
        const actions = auditNode("div", "agent-review-actions");
        const auditButton = auditNode("button", "quiet-button", "View audit");
        auditButton.type = "button";
        auditButton.addEventListener("click", () =>
          showAudit(card, agentId, version, auditButton));
        actions.append(auditButton);
        ["Approve", "Reject"].forEach((label) => {
          const approve = label === "Approve";
          const button = auditNode("button", "integration-action", label);
          button.type = "button";
          button.addEventListener("click", async () => {
            const message = (approve ? "Approve" : "Reject") + " " + agentId +
              " version " + version + "? This is a catalog decision only; it does not activate or execute the specialist.";
            if (!window.confirm(message)) return;
            button.disabled = true;
            try {
              await api("/v1/agent-manifests/" + encodeURIComponent(agentId) +
                "/" + encodeURIComponent(version) + "/review", {
                  method: "POST",
                  body: JSON.stringify({ digest: record.digest, approve })
                });
              toast("Manifest " + (approve ? "approved" : "rejected") + ".");
              await loadAgentGovernance();
            } catch (error) {
              toast("Manifest review failed: " + error.message);
              button.disabled = false;
            }
          });
          actions.append(button);
        });
        card.append(actions);
        pendingList.append(card);
      });

      const historyRecords = records.filter((record) =>
        record.state === "approved" || record.state === "revoked");
      if (!historyRecords.length) {
        historyList.append(auditNode("p", "integration-empty",
          "No approved or revoked manifest versions."));
      }
      historyRecords.forEach((record) => {
        const manifest = record.manifest || {};
        const agentId = manifest.agent_id || "unknown";
        const version = manifest.version || "unknown";
        const card = auditNode("article", "agent-review-card");
        const heading = auditNode("div", "specialist-audit-event-heading");
        heading.append(
          auditNode("strong", "", (manifest.name || agentId) + " · v" + version),
          auditNode("span", "recurring-status", record.state || "Unknown")
        );
        card.append(heading);
        card.append(auditNode("p", "recurring-detail",
          "Capabilities: " + (manifest.capabilities || []).join(", ")));
        card.append(auditNode("p", "recurring-detail",
          "Permissions: " + ((manifest.permissions || []).join(", ") || "None")));
        card.append(auditNode("p", "agent-review-digest",
          "SHA-256: " + (record.digest || "Unavailable")));
        const actions = auditNode("div", "agent-review-actions");
        const auditButton = auditNode("button", "quiet-button", "View audit");
        auditButton.type = "button";
        auditButton.addEventListener("click", () =>
          showAudit(card, agentId, version, auditButton));
        actions.append(auditButton);
        if (record.state === "approved") {
          const revoke = auditNode("button", "integration-action danger-action", "Revoke");
          revoke.type = "button";
          revoke.addEventListener("click", async () => {
            const message = "Revoke " + agentId + " version " + version +
              "? Subsequent activation resolution will fail closed. This does not forcibly stop an in-flight handler; deactivate the pin separately.";
            if (!window.confirm(message)) return;
            revoke.disabled = true;
            try {
              await api("/v1/agent-manifests/" + encodeURIComponent(agentId) +
                "/" + encodeURIComponent(version) + "/revoke", {
                  method: "POST", body: JSON.stringify({ digest: record.digest })
                });
              toast("Manifest version revoked.");
              await loadAgentGovernance();
            } catch (error) {
              toast("Manifest revocation failed: " + error.message);
              revoke.disabled = false;
            }
          });
          actions.append(revoke);
        }
        card.append(actions);
        historyList.append(card);
      });
    } catch (error) {
      pendingList.replaceChildren(auditNode("p", "integration-empty",
        "Governance unavailable: " + error.message));
      historyList.replaceChildren(auditNode("p", "integration-empty",
        "Catalog history unavailable: " + error.message));
    }
  };
  const loadAgentOperationsOverview = async () => {
    const summary = $("agent-operations-summary");
    const footnote = $("agent-operations-footnote");
    if (!summary || !state.user) return;
    summary.replaceChildren(auditNode("p", "integration-empty",
      "Refreshing specialist operations…"));
    const addMetric = (label, value, detail, status = "neutral") => {
      const card = auditNode("article", "agent-operations-metric");
      card.dataset.status = status;
      card.append(
        auditNode("span", "agent-operations-label", label),
        auditNode("strong", "agent-operations-value", value),
        auditNode("span", "agent-operations-detail", detail)
      );
      summary.append(card);
    };
    const settled = await Promise.allSettled([
      api("/v1/agent-manifests"),
      api("/v1/worker-fleet"),
      api("/v1/worker-fleet/audit?limit=1")
    ]);
    summary.replaceChildren();
    const [manifestResult, fleetResult, auditResult] = settled;
    const approved = manifestResult.status === "fulfilled"
      ? manifestResult.value.manifests || [] : [];
    const agentIds = [...new Set(approved.map((record) =>
      record.manifest && record.manifest.agent_id).filter(Boolean))];
    let activeCount = 0;
    let activationFailures = 0;
    if (manifestResult.status === "fulfilled") {
      for (let offset = 0; offset < agentIds.length; offset += 8) {
        const batch = agentIds.slice(offset, offset + 8);
        const results = await Promise.allSettled(batch.map((agentId) =>
          api("/v1/agent-activations/" + encodeURIComponent(agentId))));
        results.forEach((result) => {
          if (result.status === "fulfilled") {
            if (result.value.activation) activeCount += 1;
          } else if (!result.reason || result.reason.message !== "not_found") {
            activationFailures += 1;
          }
        });
      }
    }
    const uniqueAgents = agentIds.length;
    addMetric("APPROVED VERSIONS",
      manifestResult.status === "fulfilled" ? approved.length : "—",
      manifestResult.status === "fulfilled"
        ? uniqueAgents + " specialist identities" : "Catalog unavailable",
      manifestResult.status === "fulfilled" ? "good" : "warning");
    addMetric("ACTIVE PINS",
      manifestResult.status !== "fulfilled" ? "—" : activeCount,
      manifestResult.status !== "fulfilled" ? "Activation catalog unavailable" :
        activationFailures ? activationFailures + " activation reads unavailable" :
          "Approved-version activation pins",
      manifestResult.status === "fulfilled" && !activationFailures ? "good" : "warning");

    if (state.user.role === "admin") {
      const governance = await Promise.allSettled([
        api("/v1/agent-manifests/pending"),
        api("/v1/agent-manifests/governance")
      ]);
      const pending = governance[0].status === "fulfilled"
        ? governance[0].value.manifests || [] : null;
      const catalog = governance[1].status === "fulfilled"
        ? governance[1].value.manifests || [] : null;
      addMetric("PENDING REVIEWS", pending === null ? "—" : pending.length,
        pending === null ? "Governance unavailable" : "Awaiting administrator decision",
        pending === null || pending.length ? "warning" : "good");
      const revoked = catalog === null ? null :
        catalog.filter((record) => record.state === "revoked").length;
      addMetric("REVOKED VERSIONS", revoked === null ? "—" : revoked,
        revoked === null ? "Catalog history unavailable" : "Terminal catalog records",
        revoked === null ? "warning" : "neutral");
    } else {
      addMetric("GOVERNANCE", "Restricted",
        "Review and revocation are administrator-only", "neutral");
    }

    if (fleetResult.status === "fulfilled") {
      const fleet = fleetResult.value.fleet || {};
      addMetric("RUNNING WORKERS", fleet.running_count ?? "—",
        (fleet.stopped_count ?? "—") + " stopped · " +
          (fleet.unresolved_count ?? "—") + " unresolved",
        fleet.unresolved_count ? "warning" : "good");
    } else {
      addMetric("WORKER FLEET", "Unavailable",
        "Host fleet API is not configured or not reachable", "warning");
    }
    if (auditResult.status === "fulfilled") {
      const capacity = auditResult.value.capacity || {};
      addMetric("FLEET AUDIT", capacity.entries ?? "—",
        "Last sequence: " + (capacity.last_sequence ?? "—"),
        capacity.capacity_reached ? "warning" : "neutral");
    } else {
      addMetric("FLEET AUDIT", "Unavailable",
        "Lifecycle audit store is not configured or not reachable", "warning");
    }
    if (footnote) {
      footnote.textContent = "Point-in-time summary · refreshed on demand · " +
        "integrity verification and worker lifecycle actions remain explicit controls.";
    }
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
      $("account-label").textContent = data.user.username; showChat(); await loadProviderStatus(); await loadIntegrations(); await loadSpecialistAuditStatus(); await loadAgentGovernance(); await loadAgentOperationsOverview(); await handleOAuthCallback(); await loadConversations();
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
  $("refresh-specialist-audit")?.addEventListener("click", () => loadSpecialistAuditStatus(true));
  $("refresh-agent-governance")?.addEventListener("click", () => loadAgentGovernance());
  $("refresh-agent-operations")?.addEventListener("click", () => loadAgentOperationsOverview());
  $("search-specialist-audit")?.addEventListener("click", () => searchSpecialistAudit());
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
      await loadProviderStatus(); await loadIntegrations(); await loadSpecialistAuditStatus(); await loadAgentGovernance(); await loadAgentOperationsOverview(); await handleOAuthCallback(); await loadConversations();
      if (state.conversations.length) await openConversation(state.conversations[0].conversation_id); else showWelcome();
    } catch (_) { signOut(false); }
  };
  boot();
})();
