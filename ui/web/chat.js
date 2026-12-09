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
  const loadProviderHealth = async () => {
    const list = $("provider-health-list");
    if (!list || !state.user) return;
    list.replaceChildren(recurringNode("p", "integration-empty", "Loading provider health…"));
    try {
      const data = await api("/v1/providers/health");
      const providers = Array.isArray(data.providers) ? data.providers : [];
      const alertData = await api("/v1/providers/alerts");
      const alerts = Array.isArray(alertData.alerts) ? alertData.alerts : [];
      const notificationData = await api("/v1/providers/notifications");
      const notifications = Array.isArray(notificationData.notifications) ? notificationData.notifications : [];
      list.replaceChildren();
      if (!providers.length) {
        list.append(recurringNode("p", "integration-empty", "No provider health records yet."));
      }
      if (alerts.length) {
        list.append(recurringNode("p", "integration-subheading", "RECORDED ALERTS · " + alerts.length));
        alerts.forEach((alert) => {
          const row = recurringNode("div", "provider-health-row provider-health-alert");
          row.dataset.severity = alert.category === "provider_circuit_open" ? "critical" : "warning";
          const title = recurringNode("strong", "", alert.subject);
          const detail = recurringNode("span", "", alert.message);
          row.append(title, detail);
          if (alert.acknowledged_at) {
            row.append(recurringNode("span", "provider-alert-acknowledged",
              "Acknowledged by " + alert.acknowledged_by));
          } else {
            const acknowledge = recurringNode("button", "provider-alert-acknowledge", "Acknowledge");
            acknowledge.type = "button";
            acknowledge.addEventListener("click", async () => {
              acknowledge.disabled = true;
              try {
                await api("/v1/providers/alerts/" + encodeURIComponent(alert.fingerprint) + "/acknowledge", {
                  method: "POST", body: "{}"
                });
                await loadProviderHealth();
              } catch (error) {
                acknowledge.disabled = false;
                toast("Could not acknowledge alert: " + error.message);
              }
            });
            row.append(acknowledge);
          }
          list.append(row);
        });
      } else {
        list.append(recurringNode("p", "integration-empty", "No current provider health alerts."));
      }
      list.append(recurringNode("p", "integration-subheading", "PROVIDERS"));
      providers.forEach((provider) => {
        const row = recurringNode("div", "provider-health-row");
        const status = provider.available === true ? "Available" :
          provider.circuit_state === "open" ? "Circuit open" :
          provider.circuit_state === "half_open" ? "Half-open" : "Probe stale / unavailable";
        row.append(
          recurringNode("strong", "", provider.provider_id),
          recurringNode("span", "", status + " · " + (provider.outcome_count || 0) +
            " outcomes · " + (provider.success_rate == null ? "no success data" :
              Math.round(provider.success_rate * 100) + "% success"))
        );
        list.append(row);
      });
      list.append(recurringNode("p", "integration-subheading",
        "NOTIFICATION DELIVERY · " + notifications.length));
      if (notifications.length) {
        notifications.forEach((notification) => {
          const row = recurringNode("div", "provider-health-row");
          const title = recurringNode("strong", "", notification.subject);
          const details = notification.status + " · " + notification.category +
            " · " + notification.attempts + " attempts" +
            (notification.delivered_at ? " · delivered " + notification.delivered_at : "");
          row.append(title, recurringNode("span", "", details));
          list.append(row);
        });
      } else {
        list.append(recurringNode("p", "integration-empty", "No notification delivery records yet."));
      }
      list.append(recurringNode("p", "provider-health-note",
        "Delivery history is read-only. It does not trigger sends, retries, or task execution."));
    } catch (error) {
      list.replaceChildren(recurringNode("p", "integration-empty",
        error.message === "forbidden" ? "Provider health requires agents:read permission." :
          "Provider health unavailable: " + error.message));
    }
  };
  const loadNotificationPreferences = async () => {
    const list = $("notification-preferences-list");
    if (!list || !state.user) return;
    list.replaceChildren(recurringNode("p", "integration-empty", "Loading notification settings…"));
    try {
      const data = await api("/v1/notifications/preferences");
      const preferences = Array.isArray(data.preferences) ? data.preferences : [];
      const byChannel = new Map(preferences.map((item) => [item.channel, item]));
      list.replaceChildren();
      ["email", "push", "in_app"].forEach((channel) => {
        const preference = byChannel.get(channel);
        const row = recurringNode("div", "notification-preference-row");
        const detail = recurringNode("div", "integration-detail");
        detail.append(
          recurringNode("strong", "", channel === "in_app" ? "In-app notifications" :
            channel === "email" ? "Email notifications" : "Push notifications"),
          recurringNode("span", "", preference && preference.authorized
            ? "Verified channel configured"
            : "Not configured by your administrator")
        );
        const label = recurringNode("label", "notification-toggle");
        const input = recurringNode("input", "");
        input.type = "checkbox";
        input.checked = Boolean(preference && preference.enabled);
        input.disabled = !preference || !preference.authorized;
        input.setAttribute("aria-label", "Enable " + channel + " notifications");
        input.addEventListener("change", async () => {
          input.disabled = true;
          try {
            await api("/v1/notifications/preferences", {
              method: "PUT",
              body: JSON.stringify({ channel, enabled: input.checked })
            });
            toast(input.checked ? "Notification channel enabled." : "Notification channel disabled.");
            await loadNotificationPreferences();
          } catch (error) {
            input.checked = !input.checked;
            input.disabled = !preference || !preference.authorized;
            toast("Could not update notification settings: " + error.message);
          }
        });
        label.append(input, recurringNode("span", "", input.checked ? "On" : "Off"));
        row.append(detail, label);
        list.append(row);
      });
      list.append(recurringNode("p", "provider-health-note",
        "Only administrator-verified destinations can be enabled. Changing a destination requires fresh consent."));
    } catch (error) {
      list.replaceChildren(recurringNode("p", "integration-empty",
        error.message === "forbidden" ? "Notification settings require agents:read permission." :
          "Notification settings unavailable: " + error.message));
    }
  };
  const renderSpecialistAuditEvents = (container, events) => {
    container.replaceChildren();
    if (!events.length) {
      container.append(recurringNode("p", "integration-empty", "No audit events matched this query."));
      return;
    }
    events.forEach((event) => {
      const card = recurringNode("article", "agent-review-card");
      const heading = recurringNode("div", "recurring-card-heading");
      heading.append(
        recurringNode("strong", "", (event.event_type || "Audit event") + " · " + (event.outcome || "unknown")),
        recurringNode("span", "recurring-status", "#" + event.sequence)
      );
      card.append(heading);
      card.append(recurringNode("p", "recurring-detail",
        (event.occurred_at || "Timestamp unavailable") + " · " + (event.payload && event.payload.agent_id || "Agent unknown")));
      card.append(recurringNode("p", "agent-review-digest",
        "Correlation: " + (event.correlation_id || "Unavailable")));
      if (typeof event.correlation_id === "string" && event.correlation_id.trim()) {
        const trace = recurringNode("button", "quiet-button", "Inspect invocation trace");
        trace.type = "button";
        trace.addEventListener("click", async () => {
          trace.disabled = true;
          try {
            const result = await api("/v1/specialist-tool-audit/correlations/" + encodeURIComponent(event.correlation_id));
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
    const statusNode = $("specialist-audit-status");
    const metricsNode = $("specialist-reliability-metrics");
    const trendsNode = $("specialist-reliability-trends");
    const incidentsNode = $("specialist-reliability-incidents");
    const reconciliationNode = $("notification-reconciliation-list");
    if (reconciliationNode) {
      reconciliationNode.replaceChildren(recurringNode("p", "integration-empty",
        "Loading quarantined notification claims…"));
      {
        try {
          const claims = await api("/v1/specialist-tool-audit/notification-reconciliation/expired?limit=100");
          reconciliationNode.replaceChildren();
          const items = Array.isArray(claims.expired_claims) ? claims.expired_claims : [];
          if (!items.length) {
            reconciliationNode.append(recurringNode("p", "integration-empty",
              "No expired notification claims are awaiting reconciliation."));
          }
          items.forEach((item) => {
            const card = recurringNode("article", "agent-review-card");
            card.append(
              recurringNode("strong", "", item.category || "Notification"),
              recurringNode("p", "agent-review-digest", "ID " + item.notification_id),
              recurringNode("p", "recurring-detail", "Created " + item.created_at +
                " · attempts " + item.attempts + " · lease expired " + item.lease_expires_at),
              recurringNode("p", "recurring-detail", "Last error class: " +
                (item.last_error_type || "not recorded"))
            );
            const actions = recurringNode("div", "agent-review-actions");
            const resolve = async (decision) => {
              const isRetry = decision === "confirmed_not_delivered";
              const warning = isRetry
                ? "Only proceed after provider-side evidence confirms the message was NOT delivered. This returns it to the pending queue and permits another delivery attempt. Continue?"
                : "Only proceed after provider-side evidence confirms delivery. This permanently marks the notification delivered. Continue?";
              if (!window.confirm(warning)) return;
              const evidenceRef = window.prompt("Enter the bounded provider evidence reference (not a secret or free-form note):");
              if (evidenceRef === null) return;
              const button = actions.querySelectorAll("button");
              button.forEach((control) => { control.disabled = true; });
              try {
                await api("/v1/specialist-tool-audit/notification-reconciliation/" +
                  encodeURIComponent(item.notification_id), {
                    method: "POST",
                    body: JSON.stringify({ decision, evidence_ref: evidenceRef })
                  });
                toast("Notification reconciliation recorded.");
                await loadSpecialistAuditStatus();
              } catch (error) {
                toast("Reconciliation failed: " + error.message);
                button.forEach((control) => { control.disabled = false; });
              }
            };
            const delivered = recurringNode("button", "integration-action", "Confirm delivered");
            delivered.type = "button";
            delivered.addEventListener("click", () => resolve("confirmed_delivered"));
            const notDelivered = recurringNode("button", "integration-action danger-action",
              "Confirm not delivered · retry");
            notDelivered.type = "button";
            notDelivered.addEventListener("click", () => resolve("confirmed_not_delivered"));
            actions.append(delivered, notDelivered);
            card.append(actions);
            reconciliationNode.append(card);
          });
        } catch (error) {
          reconciliationNode.replaceChildren(recurringNode("p", "integration-empty",
            error.message === "forbidden"
            ? "Quarantined claims require agents:manage."
            : "Quarantined claims unavailable: " + error.message));
        }
      }
    }
    const evaluateButton = $("evaluate-specialist-incidents");
    if (evaluateButton) evaluateButton.hidden = !state.user;
    if (!statusNode || !state.user) return;
    statusNode.replaceChildren(recurringNode("p", "integration-empty", "Checking audit ledger…"));
    if (metricsNode) metricsNode.replaceChildren(recurringNode("p", "integration-empty", "Loading 24-hour reliability window…"));
    if (trendsNode) trendsNode.replaceChildren(recurringNode("p", "integration-empty", "Loading daily reliability trends…"));
    const [statusResult, integrityResult, metricsResult, trendsResult, incidentsResult, scheduleResult, reconciliationIntegrityResult] = await Promise.allSettled([
      api("/v1/specialist-tool-audit/status"),
      api("/v1/specialist-tool-audit/integrity"),
      api("/v1/specialist-tool-audit/metrics?window_seconds=86400"),
      api("/v1/specialist-tool-audit/trends?days=7"),
      api("/v1/specialist-tool-audit/incidents?status=open&limit=100"),
      api("/v1/specialist-tool-audit/incidents/schedule"),
      api("/v1/specialist-tool-audit/notification-reconciliation/integrity")
    ]);
    statusNode.replaceChildren();
    const addMetric = (container, label, value, detail, status) => {
      const card = recurringNode("article", "agent-operations-metric");
      card.dataset.status = status;
      card.append(
        recurringNode("span", "agent-operations-label", label),
        recurringNode("strong", "agent-operations-value", String(value)),
        recurringNode("span", "agent-operations-detail", detail)
      );
      container.append(card);
    };
    if (statusResult.status === "fulfilled") {
      const capacity = statusResult.value.capacity || {};
      const remaining = Number(capacity.remaining);
      const reached = capacity.capacity_reached === true;
      addMetric(statusNode, "AUDIT ENTRIES", capacity.entries ?? "—",
        "Last sequence: " + (capacity.last_sequence ?? "—"), "neutral");
      addMetric(statusNode, "REMAINING CAPACITY", Number.isFinite(remaining) ? remaining : "—",
        "Configured limit: " + (capacity.capacity ?? "—"),
        reached || (Number.isFinite(remaining) && remaining < 1000) ? "warning" : "good");
    } else {
      addMetric(statusNode, "AUDIT CAPACITY", "Unavailable",
        statusResult.reason?.message || "Operations API unavailable", "warning");
    }
    if (integrityResult.status === "fulfilled") {
      const integrity = integrityResult.value.integrity || {};
      addMetric(statusNode, "CHAIN INTEGRITY", integrity.valid === true ? "Valid" : "Invalid",
        (integrity.verified_entries ?? 0) + " entries verified",
        integrity.valid === true ? "good" : "warning");
    } else {
      addMetric(statusNode, "CHAIN INTEGRITY", "Unavailable",
        integrityResult.reason?.message || "Verification unavailable", "warning");
    }
    if (!metricsNode) return;
    metricsNode.replaceChildren();
    if (metricsResult.status !== "fulfilled") {
      metricsNode.append(recurringNode("p", "integration-empty",
        "Reliability metrics unavailable: " + (metricsResult.reason?.message || "request failed")));
      return;
    }
    const metrics = metricsResult.value.metrics || {};
    const agents = Array.isArray(metrics.agents) ? metrics.agents : [];
    const truncated = metrics.sample_truncated === true;
    const windowLabel = metrics.window_started_at && metrics.window_ended_at
      ? metrics.window_started_at + " → " + metrics.window_ended_at : "Window boundaries unavailable";
    const header = recurringNode("p", "provider-health-note",
      "24-hour event window · " + windowLabel + " · " +
      (metrics.terminal_event_sample_count ?? 0) + "/" + (metrics.sample_limit ?? "—") +
      " terminal events sampled");
    metricsNode.append(header);
    if (truncated) {
      metricsNode.append(recurringNode("p", "provider-health-note",
        "Latency sample truncated: latency summaries cover only the newest bounded terminal-event sample. Event counts remain exact for the reported window."));
    }
    if (!agents.length) {
      metricsNode.append(recurringNode("p", "integration-empty",
        "No valid specialist invocation events were recorded in this window."));
    }
    agents.forEach((agent) => {
      const card = recurringNode("article", "agent-operations-metric");
      card.dataset.status = Number(agent.failed || 0) > 0 ? "warning" : "good";
      const denied = Number(agent.denied || 0);
      const failed = Number(agent.failed || 0) + denied;
      const terminal = Number(agent.completed || 0) + failed;
      const failureRate = terminal > 0
        ? (failed / terminal * 100).toFixed(1) + "%" : "—";
      card.append(
        recurringNode("span", "agent-operations-label", agent.agent_id || "Unknown specialist"),
        recurringNode("strong", "agent-operations-value", failureRate + " failed"),
        recurringNode("span", "agent-operations-detail",
          (agent.started || 0) + " started · " + (agent.completed || 0) + " completed · " +
          (agent.failed || 0) + " failed · " + denied + " denied"),
        recurringNode("span", "agent-operations-detail",
          "Latency avg " + (agent.latency_avg_ms == null ? "—" : agent.latency_avg_ms + " ms") +
          " · min " + (agent.latency_min_ms == null ? "—" : agent.latency_min_ms + " ms") +
          " · max " + (agent.latency_max_ms == null ? "—" : agent.latency_max_ms + " ms") +
          " · n=" + (agent.latency_samples || 0))
      );
      metricsNode.append(card);
    });
    if (trendsNode) {
      trendsNode.replaceChildren();
      if (trendsResult.status !== "fulfilled") {
        trendsNode.append(recurringNode("p", "integration-empty",
          "Trend history unavailable: " + (trendsResult.reason?.message || "request failed")));
      } else {
        const trends = trendsResult.value.trends || {};
        const agentsWithHistory = Array.isArray(trends.agents) ? trends.agents : [];
        trendsNode.append(recurringNode("p", "provider-health-note",
          "Daily UTC buckets · " + (trends.window_started_date || "—") + " → " +
          (trends.window_ended_date || "—") + " · " + (trends.event_count ?? 0) +
          " invocation events · exact aggregation"));
        if (!agentsWithHistory.length) {
          trendsNode.append(recurringNode("p", "integration-empty",
            "No specialist trend history is available for this window."));
        }
        agentsWithHistory.forEach((agent) => {
          const card = recurringNode("article", "agent-operations-metric");
          card.append(recurringNode("span", "agent-operations-label", agent.agent_id || "Unknown specialist"));
          (agent.days || []).slice(-7).forEach((day) => {
            const signal = day.signal || "insufficient_data";
            const status = signal === "severe_degradation" || signal === "degradation"
              ? "warning" : signal === "within_threshold" ? "good" : "neutral";
            const row = recurringNode("div", "agent-operations-detail");
            row.dataset.status = status;
            const rate = day.failure_rate == null ? "not enough data" :
              (Number(day.failure_rate) * 100).toFixed(1) + "% failure";
            row.textContent = day.date + " · " + rate + " · " + signal.replaceAll("_", " ") +
              " · " + day.terminal_events + " terminal";
            card.append(row);
          });
          trendsNode.append(card);
        });
        trendsNode.append(recurringNode("p", "provider-health-note",
          "Signals require at least " + (trends.minimum_terminal_events || 5) +
          " terminal events per day. Degradation ≥20% failures; severe degradation ≥50%. " +
          "Denied invocations count as failures. Low-volume days remain insufficient data."));
      }
    }
    const reconciliationIntegrityNode = $("notification-reconciliation-integrity");
    if (reconciliationIntegrityNode) {
      if (reconciliationIntegrityResult.status === "fulfilled") {
        const integrity = reconciliationIntegrityResult.value.integrity || {};
        reconciliationIntegrityNode.textContent = integrity.valid === true
          ? "Reconciliation ledger integrity valid · " + (integrity.verified_entries || 0) + " records verified"
          : "Reconciliation ledger integrity FAILED · " + (integrity.failure || "unknown verification error");
        reconciliationIntegrityNode.dataset.status = integrity.valid === true ? "good" : "warning";
      } else {
        reconciliationIntegrityNode.textContent =
          "Reconciliation ledger integrity unavailable: " + reconciliationIntegrityResult.reason.message;
        reconciliationIntegrityNode.dataset.status = "warning";
      }
    }
    const scheduleNode = $("specialist-incident-schedule-status");
    const scheduleButton = $("toggle-specialist-incident-schedule");
    if (scheduleResult.status === "fulfilled") {
      const schedule = scheduleResult.value.schedule || {};
      if (scheduleNode) scheduleNode.textContent = schedule.enabled
        ? "Scheduled scans enabled · every " + Math.round(schedule.interval_seconds / 60) +
          " minutes · next " + (schedule.next_run_at || "pending")
        : "Scheduled scans disabled";
      if (scheduleButton) scheduleButton.textContent = schedule.enabled
        ? "Disable schedule" : "Enable schedule";
      const intervalSelect = $("specialist-incident-schedule-interval");
      if (intervalSelect) intervalSelect.value = String(schedule.interval_seconds || 3600);
    } else if (scheduleNode) {
      scheduleNode.textContent = "Schedule status unavailable";
    }
    if (incidentsNode) {
      incidentsNode.replaceChildren();
      if (incidentsResult.status !== "fulfilled") {
        incidentsNode.append(recurringNode("p", "integration-empty",
          "Incident history unavailable: " + (incidentsResult.reason?.message || "request failed")));
      } else {
        const incidents = Array.isArray(incidentsResult.value.incidents) ? incidentsResult.value.incidents : [];
        if (!incidents.length) {
          incidentsNode.append(recurringNode("p", "integration-empty",
            "No open specialist reliability incidents."));
        }
        incidents.forEach((incident) => {
          const card = recurringNode("article", "agent-review-card");
          const heading = recurringNode("div", "recurring-card-heading");
          heading.append(
            recurringNode("strong", "", (incident.agent_id || "Specialist") + " · " +
              (incident.severity || "degradation").replaceAll("_", " ")),
            recurringNode("span", "recurring-status", "OPEN")
          );
          card.append(heading);
          card.append(recurringNode("p", "recurring-detail",
            (Number(incident.failure_rate) * 100).toFixed(1) + "% failure · " +
            incident.terminal_events + " terminal events"));
          card.append(recurringNode("p", "agent-review-digest",
            "First detected " + incident.first_detected_at + " · Last observed " + incident.last_observed_at));
          incidentsNode.append(card);
        });
      }
    }
  };
  const evaluateSpecialistIncidents = async () => {
    const button = $("evaluate-specialist-incidents");
    if (!button || !state.user) return;
    button.disabled = true;
    try {
      const result = await api("/v1/specialist-tool-audit/incidents/evaluate", {
        method: "POST", body: "{}"
      });
      const evaluation = result.evaluation || {};
      toast("Incident evaluation complete · " + (evaluation.created || []).length +
        " new · " + (evaluation.updated || []).length + " updated · " +
        (evaluation.recovered || []).length + " recovered");
      await loadSpecialistAuditStatus();
    } catch (error) {
      toast("Incident evaluation failed: " + error.message);
    } finally {
      button.disabled = false;
    }
  };
  const toggleSpecialistIncidentSchedule = async () => {
    const button = $("toggle-specialist-incident-schedule");
    const interval = Number($("specialist-incident-schedule-interval")?.value || 3600);
    if (!button) return;
    button.disabled = true;
    try {
      const current = await api("/v1/specialist-tool-audit/incidents/schedule");
      const enabled = !(current.schedule && current.schedule.enabled);
      await api("/v1/specialist-tool-audit/incidents/schedule?enabled=" +
        (enabled ? "true" : "false") + "&interval_seconds=" + interval, { method: "PUT" });
      toast(enabled ? "Scheduled incident scans enabled." : "Scheduled incident scans disabled.");
      await loadSpecialistAuditStatus();
    } catch (error) {
      toast("Could not update incident schedule: " + error.message);
    } finally {
      button.disabled = false;
    }
  };
  const assessCheckpointRecovery = async () => {
    const button = $("assess-checkpoint-recovery");
    const input = $("checkpoint-recovery-receipts");
    const results = $("checkpoint-recovery-results");
    if (!button || !input || !results || !state.user) return;
    let payload;
    try {
      payload = JSON.parse(input.value);
      if (!payload || typeof payload !== "object" || Array.isArray(payload) ||
          !Array.isArray(payload.receipts) || payload.receipts.length < 1 ||
          payload.receipts.length > 25) {
        throw new Error("Provide a JSON object with 1–25 receipts in a receipts array.");
      }
    } catch (error) {
      results.replaceChildren(recurringNode("p", "integration-empty",
        "Invalid receipt JSON: " + error.message));
      return;
    }
    button.disabled = true;
    results.replaceChildren(recurringNode("p", "integration-empty",
      "Verifying archived checkpoint objects and local ledger prefixes…"));
    try {
      const response = await api(
        "/v1/specialist-tool-audit/notification-reconciliation/checkpoint/restore/assess",
        { method: "POST", body: JSON.stringify(payload) }
      );
      const assessment = response.recovery_assessment || {};
      results.replaceChildren();
      const summary = recurringNode("article", "agent-review-card");
      summary.append(
        recurringNode("strong", "", "Recovery recommendation"),
        recurringNode("p", "recurring-detail",
          String(assessment.recommendation || "No recommendation returned").replaceAll("_", " ")),
        recurringNode("p", "agent-review-digest",
          (assessment.authenticated_checkpoints || 0) + " authenticated of " +
          (assessment.receipts_assessed || 0) + " receipts assessed"),
        recurringNode("p", "provider-health-note",
          "Read-only assessment · automatic restore: " +
          (assessment.automatic_restore_performed === true ? "reported" : "not performed"))
      );
      if (Array.isArray(assessment.conflicting_signed_sequences) &&
          assessment.conflicting_signed_sequences.length) {
        summary.append(recurringNode("p", "recurring-detail",
          "Conflicting signed sequences: " + assessment.conflicting_signed_sequences.join(", ")));
      }
      results.append(summary);
      (Array.isArray(assessment.assessments) ? assessment.assessments : []).forEach((item) => {
        const card = recurringNode("article", "agent-review-card");
        const label = item.valid ? "Verified local prefix" :
          item.signature_verified ? "Authenticated checkpoint · local history issue" : "Not authenticated";
        card.append(
          recurringNode("strong", "", "Receipt " + (Number(item.index) + 1) + " · " + label),
          recurringNode("p", "recurring-detail",
            "Sequence " + (item.checkpoint_sequence ?? "unknown") + " · " +
            String(item.reason || "verified").replaceAll("_", " ")),
          recurringNode("p", "agent-review-digest",
            "Local entries " + (item.local_chain_entries ?? "unknown") +
            (item.checkpoint_is_current_head ? " · current local head" : ""))
        );
        if (item.object_key) card.append(recurringNode("p", "recurring-detail",
          "Object " + item.object_key + (item.version_id ? " · version " + item.version_id : "")));
        results.append(card);
      });
      if (!assessment.candidate) {
        results.append(recurringNode("p", "provider-health-note",
          "No recovery candidate was selected. Resolve conflicts or invalid evidence before any recovery operation."));
      } else {
        results.append(recurringNode("p", "provider-health-note",
          "A candidate is evidence for operator review, not an instruction to restore or promote a database."));
      }
    } catch (error) {
      results.replaceChildren(recurringNode("p", "integration-empty",
        "Recovery assessment failed: " + error.message));
    } finally {
      button.disabled = false;
    }
  };
  const recordCheckpointRecoveryReview = async () => {
    const button = $("record-checkpoint-recovery-review");
    const input = $("checkpoint-recovery-receipts");
    const evidence = $("checkpoint-recovery-evidence");
    const decision = $("checkpoint-recovery-decision");
    const history = $("checkpoint-recovery-review-history");
    if (!button || !input || !evidence || !decision || !history || !state.user) return;
    let receipts;
    try {
      const parsed = JSON.parse(input.value);
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed) ||
          !Array.isArray(parsed.receipts) || parsed.receipts.length < 1 || parsed.receipts.length > 25) {
        throw new Error("Provide 1–25 receipts in a receipts array.");
      }
      receipts = parsed.receipts;
      if (!/^[A-Za-z0-9][A-Za-z0-9._:/#-]{0,299}$/.test(evidence.value.trim())) {
        throw new Error("Enter a bounded, non-secret evidence reference.");
      }
    } catch (error) {
      history.replaceChildren(recurringNode("p", "integration-empty", "Review not recorded: " + error.message));
      return;
    }
    if (decision.value === "approved_for_manual_recovery" &&
        !window.confirm("This records approval for a separately controlled manual recovery only. It does not restore data. Continue?")) return;
    button.disabled = true;
    try {
      const result = await api(
        "/v1/specialist-tool-audit/notification-reconciliation/checkpoint/restore/reviews",
        { method: "POST", body: JSON.stringify({
          receipts, decision: decision.value, evidence_ref: evidence.value.trim()
        }) }
      );
      toast("Operator recovery review recorded · " + result.recovery_review.review_id);
      const listed = await api(
        "/v1/specialist-tool-audit/notification-reconciliation/checkpoint/restore/reviews?limit=50"
      );
      history.replaceChildren();
      (listed.reviews || []).forEach((review) => {
        const card = recurringNode("article", "agent-review-card");
        card.append(
          recurringNode("strong", "", String(review.decision || "").replaceAll("_", " ")),
          recurringNode("p", "recurring-detail",
            (review.reviewed_at || "") + " · " + (review.actor_id || "Operator") +
            " · " + (review.evidence_ref || "No evidence reference")),
          recurringNode("p", "agent-review-digest",
            "Candidate sequence " + (review.candidate_sequence ?? "none") +
            " · assessment SHA-256 " + (review.assessment_sha256 || "unavailable")),
          recurringNode("p", "provider-health-note",
            "Audit record only · automatic restore was not performed")
        );
        history.append(card);
      });
      if (!(listed.reviews || []).length) {
        history.append(recurringNode("p", "integration-empty", "No operator reviews recorded."));
      }
    } catch (error) {
      history.replaceChildren(recurringNode("p", "integration-empty", "Review failed: " + error.message));
    } finally {
      button.disabled = false;
    }
  };
  const runCheckpointRecoveryRehearsal = async () => {
    const button = $("run-checkpoint-recovery-rehearsal");
    const history = $("checkpoint-recovery-gate-history");
    const reviewId = $("checkpoint-recovery-review-id")?.value.trim();
    if (!button || !history || !reviewId || !state.user) return;
    if (!window.confirm("This will verify the backup and execute an isolated recovery rehearsal using the configured host adapters. It will not restore production or replay notifications. Continue?")) return;
    button.disabled = true;
    try {
      const result = await api(
        "/v1/specialist-tool-audit/notification-reconciliation/checkpoint/restore/rehearsals",
        { method: "POST", body: JSON.stringify({ review_id: reviewId }) }
      );
      const evidence = result.rehearsal_evidence;
      $("checkpoint-recovery-evidence-receipt").value = JSON.stringify(evidence.receipt, null, 2);
      toast("Signed rehearsal evidence archived · run " + evidence.run_id);
      history.replaceChildren(recurringNode("p", "integration-empty",
        "Rehearsal passed and evidence was archived. A different admin must review and authorize the recovery gate."));
    } catch (error) {
      history.replaceChildren(recurringNode("p", "integration-empty",
        "Recovery rehearsal failed closed: " + error.message));
    } finally {
      button.disabled = false;
    }
  };
  const authorizeCheckpointRecoveryGate = async () => {
    const button = $("authorize-checkpoint-recovery-gate");
    const history = $("checkpoint-recovery-gate-history");
    const value = (id) => $(id)?.value.trim() || "";
    if (!button || !history || !state.user) return;
    let evidenceReceipt;
    try {
      evidenceReceipt = JSON.parse(value("checkpoint-recovery-evidence-receipt"));
    } catch {
      history.replaceChildren(recurringNode("p", "integration-empty",
        "Paste a valid signed immutable rehearsal evidence receipt in JSON format."));
      return;
    }
    const payload = {
      review_id: value("checkpoint-recovery-review-id"),
      evidence_receipt: evidenceReceipt
    };
    if (!payload.review_id || !evidenceReceipt || typeof evidenceReceipt !== "object" ||
        Array.isArray(evidenceReceipt)) {
      history.replaceChildren(recurringNode("p", "integration-empty",
        "Provide the approved review ID and a valid evidence receipt."));
      return;
    }
    if (!window.confirm("The server will verify signed rehearsal evidence and its immutable archive version. This records manual recovery authorization only; no restore or replay will occur. Continue?")) return;
    button.disabled = true;
    try {
      const result = await api(
        "/v1/specialist-tool-audit/notification-reconciliation/checkpoint/restore/gates",
        { method: "POST", body: JSON.stringify(payload) }
      );
      toast("Verified recovery gate recorded · " + result.recovery_gate.gate_id);
      const listed = await api(
        "/v1/specialist-tool-audit/notification-reconciliation/checkpoint/restore/gates?limit=50"
      );
      history.replaceChildren();
      (listed.recovery_gates || []).forEach((gate) => {
        const card = recurringNode("article", "agent-review-card");
        card.append(
          recurringNode("strong", "", "Verified manual recovery authorization recorded"),
          recurringNode("p", "recurring-detail",
            (gate.authorized_at || "") + " · independent approver " + (gate.approver_id || "")),
          recurringNode("p", "agent-review-digest",
            "Review " + (gate.review_id || "") + " · candidate sequence " + gate.candidate_sequence),
          recurringNode("p", "provider-health-note",
            "Rehearsal run " + gate.rehearsal_run_id + " · signer " +
            gate.rehearsal_signer_key_id + " · evidence SHA-256 " + gate.rehearsal_evidence_sha256),
          recurringNode("p", "provider-health-note",
            "Authorization record only · automatic restore was not performed")
        );
        history.append(card);
      });
      if (!(listed.recovery_gates || []).length) {
        history.append(recurringNode("p", "integration-empty", "No independent recovery gates recorded."));
      }
    } catch (error) {
      history.replaceChildren(recurringNode("p", "integration-empty", "Authorization failed: " + error.message));
    } finally {
      button.disabled = false;
    }
  };
  const searchSpecialistAudit = async () => {
    const results = $("specialist-audit-results");
    if (!results || !state.user) return;
    const agentId = $("specialist-audit-agent").value.trim();
    const correlationId = $("specialist-audit-correlation").value.trim();
    const query = new URLSearchParams({ limit: "100" });
    if (agentId) query.set("agent_id", agentId);
    if (correlationId) query.set("correlation_id", correlationId);
    results.replaceChildren(recurringNode("p", "integration-empty", "Loading specialist audit history…"));
    try {
      const result = await api("/v1/specialist-tool-audit?" + query.toString());
      renderSpecialistAuditEvents(results, result.events || []);
    } catch (error) {
      results.replaceChildren(recurringNode("p", "integration-empty",
        error.message === "forbidden" ? "Audit inspection requires agents:read." :
          "Specialist audit unavailable: " + error.message));
    }
  };
  const renderWorkflowEvents = (container, events) => {
    container.replaceChildren();
    if (!events.length) {
      container.append(recurringNode("p", "integration-empty", "No workflow events recorded."));
      return;
    }
    const specialistLink = /^Specialist invocation: agent=([A-Za-z0-9][A-Za-z0-9_.-]{0,79}); correlation_id=([0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12})$/;
    events.forEach((event) => {
      const card = recurringNode("article", "agent-review-card");
      const heading = recurringNode("div", "recurring-card-heading");
      heading.append(
        recurringNode("strong", "", event.kind || "Workflow event"),
        recurringNode("span", "recurring-status", "#" + event.sequence)
      );
      card.append(heading);
      card.append(recurringNode("p", "recurring-detail",
        (event.created_at || "Timestamp unavailable") + " · " + (event.actor_id || "System actor")));
      const message = event.payload && typeof event.payload.message === "string"
        ? event.payload.message : "";
      const match = specialistLink.exec(message);
      if (match) {
        card.append(recurringNode("p", "recurring-detail",
          "Specialist invocation reference · " + match[1]));
        const inspect = recurringNode("button", "quiet-button", "Open specialist audit trace");
        inspect.type = "button";
        inspect.addEventListener("click", () => {
          $("specialist-audit-agent").value = match[1];
          $("specialist-audit-correlation").value = match[2];
          searchSpecialistAudit();
          $("specialist-audit-results").scrollIntoView({ behavior: "smooth", block: "nearest" });
        });
        card.append(inspect);
      }
      container.append(card);
    });
  };
  const renderUnifiedSpecialistTraces = (container, result) => {
    container.replaceChildren();
    const traces = Array.isArray(result.traces) ? result.traces : [];
    if (!traces.length) {
      container.append(recurringNode("p", "integration-empty",
        result.task_events_has_more
          ? "No specialist invocation is linked in this event page. More task events remain; inspect the lifecycle timeline for later checkpoints."
          : "No linked specialist invocation was found in the available task events."));
      return;
    }
    traces.forEach((trace) => {
      const card = recurringNode("article", "workflow-specialist-trace-card");
      const heading = recurringNode("div", "recurring-card-heading");
      heading.append(
        recurringNode("strong", "", "Specialist · " + trace.agent_id),
        recurringNode("span", "recurring-status",
          trace.audit_has_more ? "Partial audit trace" : "Audit page loaded")
      );
      card.append(heading);
      card.append(recurringNode("p", "recurring-detail",
        "Task event #" + trace.task_event_sequence + " · " + trace.correlation_id));
      const auditEvents = Array.isArray(trace.audit_events) ? trace.audit_events : [];
      if (!auditEvents.length) {
        card.append(recurringNode("p", "integration-empty",
          "Audit evidence is unavailable for this correlation. Treat this trace as incomplete."));
      } else {
        auditEvents.forEach((event) => {
          card.append(recurringNode("p", "workflow-specialist-audit-event",
            "#" + event.sequence + " · " + (event.event_type || "Audit event") + " · " +
            (event.outcome || "outcome unavailable") + " · " + (event.occurred_at || "timestamp unavailable")));
        });
      }
      if (trace.audit_has_more) {
        card.append(recurringNode("p", "provider-health-note",
          "Showing the first 50 correlated audit events. Additional evidence remains."));
      }
      const inspect = recurringNode("button", "quiet-button",
        trace.audit_has_more ? "Open full audit history" : "Open audit history");
      inspect.type = "button";
      inspect.addEventListener("click", () => {
        $("specialist-audit-agent").value = trace.agent_id;
        $("specialist-audit-correlation").value = trace.correlation_id;
        searchSpecialistAudit();
        $("specialist-audit-results").scrollIntoView({ behavior: "smooth", block: "nearest" });
      });
      card.append(inspect);
      container.append(card);
    });
    if (result.task_events_has_more) {
      container.append(recurringNode("p", "provider-health-note",
        "This trace view scanned only the current 20-task-event page. Additional task events may contain more specialist checkpoints."));
    }
  };
  const loadWorkflowTimeline = async () => {
    const list = $("workflow-timeline-list");
    const panel = $("workflow-timeline-panel");
    if (!list || !panel || !state.user) return;
    if (state.user.role !== "admin") {
      panel.hidden = true;
      return;
    }
    panel.hidden = false;
    list.replaceChildren(recurringNode("p", "integration-empty", "Loading recent workflow runs…"));
    try {
      const result = await api("/v1/workflows?limit=25");
      const workflows = result.workflows || [];
      list.replaceChildren();
      if (!workflows.length) {
        list.append(recurringNode("p", "integration-empty", "No workflow runs are available."));
        return;
      }
      workflows.forEach((workflow) => {
        const card = recurringNode("article", "workflow-timeline-card");
        const heading = recurringNode("div", "recurring-card-heading");
        heading.append(
          recurringNode("strong", "", workflow.workflow_name || "Workflow"),
          recurringNode("span", "recurring-status", workflow.state || "unknown")
        );
        card.append(heading);
        card.append(recurringNode("p", "recurring-detail",
          "Run " + workflow.run_id + " · version " + workflow.version + " · attempts " + workflow.attempts));
        card.append(recurringNode("p", "recurring-detail",
          "Updated " + (workflow.updated_at || "timestamp unavailable")));
        const inspect = recurringNode("button", "quiet-button", "Inspect lifecycle timeline");
        inspect.type = "button";
        inspect.addEventListener("click", async () => {
          inspect.disabled = true;
          let timeline = card.querySelector(".workflow-timeline-events");
          if (timeline) timeline.remove();
          timeline = recurringNode("div", "workflow-timeline-events");
          timeline.append(recurringNode("p", "integration-empty", "Loading workflow events…"));
          card.append(timeline);
          try {
            const data = await api("/v1/workflows/" + encodeURIComponent(workflow.run_id) + "/events?limit=100");
            renderWorkflowEvents(timeline, data.events || []);
          } catch (error) {
            timeline.replaceChildren(recurringNode("p", "integration-empty",
              error.message === "forbidden" ? "Workflow history requires administrator access." :
                "Workflow timeline unavailable: " + error.message));
          } finally { inspect.disabled = false; }
        });
        card.append(inspect);
        const specialistInspect = recurringNode("button", "quiet-button", "Inspect specialist execution");
        specialistInspect.type = "button";
        specialistInspect.addEventListener("click", async () => {
          specialistInspect.disabled = true;
          let tracePanel = card.querySelector(".workflow-specialist-traces");
          if (tracePanel) tracePanel.remove();
          tracePanel = recurringNode("div", "workflow-specialist-traces");
          tracePanel.append(recurringNode("p", "integration-empty", "Loading correlated specialist audit evidence…"));
          card.append(tracePanel);
          try {
            const traceResult = await api("/v1/workflows/" +
              encodeURIComponent(workflow.run_id) + "/specialist-traces?limit=20");
            renderUnifiedSpecialistTraces(tracePanel, traceResult);
          } catch (error) {
            tracePanel.replaceChildren(recurringNode("p", "integration-empty",
              error.message === "forbidden"
                ? "This workflow trace is not available to the current account."
                : "Unified specialist trace unavailable: " + error.message));
          } finally { specialistInspect.disabled = false; }
        });
        card.append(specialistInspect);
        list.append(card);
      });
    } catch (error) {
      list.replaceChildren(recurringNode("p", "integration-empty",
        error.message === "forbidden" ? "Workflow operations require administrator access." :
          "Workflow operations unavailable: " + error.message));
    }
  };
  const loadAgentOperationsOverview = async () => {
    const summary = $("agent-operations-summary");
    const footnote = $("agent-operations-footnote");
    if (!summary || !state.user) return;
    summary.replaceChildren(recurringNode("p", "integration-empty", "Refreshing specialist operations…"));
    const addMetric = (label, value, detail, status = "neutral") => {
      const card = recurringNode("article", "agent-operations-metric");
      card.dataset.status = status;
      card.append(
        recurringNode("span", "agent-operations-label", label),
        recurringNode("strong", "agent-operations-value", String(value)),
        recurringNode("span", "agent-operations-detail", detail)
      );
      summary.append(card);
    };
    const settled = await Promise.allSettled([
      api("/v1/agent-manifests"),
      api("/v1/worker-fleet"),
      api("/v1/worker-fleet/audit/verify")
    ]);
    summary.replaceChildren();
    const [manifestResult, fleetResult, auditResult] = settled;
    let approvedRecords = [];
    let activationStatus = "unavailable";
    let activeCount = 0;
    if (manifestResult.status === "fulfilled") {
      approvedRecords = manifestResult.value.manifests || [];
      const agentIds = [...new Set(approvedRecords.map((record) =>
        record.manifest && record.manifest.agent_id).filter(Boolean))];
      let failed = 0;
      for (let offset = 0; offset < agentIds.length; offset += 8) {
        const batch = agentIds.slice(offset, offset + 8);
        const results = await Promise.allSettled(batch.map((agentId) =>
          api("/v1/agent-activations/" + encodeURIComponent(agentId))));
        results.forEach((result) => {
          if (result.status === "fulfilled") {
            if (result.value.activation) activeCount += 1;
          } else if (!result.reason || result.reason.message !== "not_found") {
            failed += 1;
          }
        });
      }
      activationStatus = failed ? "partial" : "available";
    }
    const uniqueAgents = new Set(approvedRecords.map((record) =>
      record.manifest && record.manifest.agent_id).filter(Boolean));
    addMetric("APPROVED VERSIONS", manifestResult.status === "fulfilled" ? approvedRecords.length : "—",
      manifestResult.status === "fulfilled" ? uniqueAgents.size + " specialist identities" : "Catalog unavailable",
      manifestResult.status === "fulfilled" ? "good" : "warning");
    addMetric("ACTIVE PINS", activationStatus === "unavailable" ? "—" : activeCount,
      activationStatus === "partial" ? "Some activation records unavailable" :
        activationStatus === "available" ? "Current approved-version pins" : "Activation status unavailable",
      activationStatus === "available" ? "good" : "warning");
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
        pending === null ? "Governance endpoint unavailable" : "Awaiting administrator decision",
        pending === null ? "warning" : pending.length ? "warning" : "good");
      const revoked = catalog === null ? null : catalog.filter((record) => record.state === "revoked").length;
      addMetric("REVOKED VERSIONS", revoked === null ? "—" : revoked,
        revoked === null ? "Catalog history unavailable" : "Terminal catalog records",
        revoked === null ? "warning" : "neutral");
    } else {
      addMetric("GOVERNANCE", "Restricted", "Review and revocation are administrator-only", "neutral");
    }
    if (fleetResult.status === "fulfilled") {
      const fleet = fleetResult.value.fleet || {};
      addMetric("WORKERS", fleet.running_count || 0,
        (fleet.stopped_count || 0) + " stopped · " + (fleet.unresolved_count || 0) + " unresolved",
        fleet.unresolved_count ? "warning" : "good");
    } else {
      addMetric("WORKERS", "—", "Worker fleet status unavailable", "warning");
    }
    if (auditResult.status === "fulfilled") {
      const integrity = auditResult.value.integrity || {};
      addMetric("FLEET AUDIT", integrity.valid === true ? "Verified" : "Failed",
        (integrity.event_count || 0) + " events checked",
        integrity.valid === true ? "good" : "warning");
    } else {
      addMetric("FLEET AUDIT", "—", "Audit integrity status unavailable", "warning");
    }
    if (footnote) {
      footnote.textContent = "Point-in-time summary · refreshed on demand · " +
        (state.user.role === "admin"
          ? "review, revocation, activation, and worker lifecycle remain separate controls."
          : "governance decisions and management controls remain restricted by server permissions.");
    }
  };
  const loadAgentActivations = async () => {
    const list = $("agent-activation-list");
    if (!list || !state.user) return;
    list.replaceChildren(recurringNode("p", "integration-empty", "Loading approved specialists…"));
    try {
      const data = await api("/v1/agent-manifests");
      const manifests = data.manifests || [];
      const byAgent = new Map();
      manifests.forEach((record) => {
        const manifest = record.manifest || {};
        const id = manifest.agent_id;
        if (!id) return;
        if (!byAgent.has(id)) byAgent.set(id, []);
        byAgent.get(id).push(record);
      });
      const agents = [...byAgent.entries()];
      const activations = await Promise.all(agents.map(async ([agentId]) => {
        try {
          const result = await api("/v1/agent-activations/" + encodeURIComponent(agentId));
          return [agentId, result.activation || null];
        } catch (error) {
          if (error.message === "not_found") return [agentId, null];
          throw error;
        }
      }));
      const activeByAgent = new Map(activations);
      list.replaceChildren();
      if (!agents.length) {
        list.append(recurringNode("p", "integration-empty", "No approved specialist manifests are available."));
      }
      agents.forEach(([agentId, records]) => {
        const active = activeByAgent.get(agentId);
        const card = recurringNode("article", "agent-activation-card");
        const heading = recurringNode("div", "recurring-card-heading");
        heading.append(
          recurringNode("strong", "", records[0].manifest.name || agentId),
          recurringNode("span", "recurring-status", active ? "Active" : "Inactive")
        );
        card.append(heading);
        card.append(recurringNode("p", "recurring-detail", agentId));
        records.forEach((record) => {
          const manifest = record.manifest || {};
          const row = recurringNode("div", "agent-version-row");
          const details = recurringNode("span", "recurring-detail",
            "v" + manifest.version + (active && active.version === manifest.version ? " · active pin" : ""));
          row.append(details);
          if (state.user.role === "admin") {
            const selected = active && active.version === manifest.version && active.digest === record.digest;
            const control = recurringNode("button", "integration-action",
              selected ? "Deactivate" : "Activate");
            control.type = "button";
            control.addEventListener("click", async () => {
              const action = selected ? "deactivate" : "activate";
              const warning = selected
                ? "Deactivate " + agentId + " version " + manifest.version + "? Workers will fail closed when they next resolve this agent."
                : "Activate " + agentId + " version " + manifest.version + "? This pins the exact approved manifest digest for future handler resolution.";
              if (!window.confirm(warning)) return;
              control.disabled = true;
              try {
                const path = "/v1/agent-activations/" + encodeURIComponent(agentId);
                await api(path, {
                  method: selected ? "DELETE" : "POST",
                  body: JSON.stringify(selected
                    ? { version: active.version, digest: active.digest }
                    : { version: manifest.version, digest: record.digest })
                });
                toast("Specialist " + (selected ? "deactivation" : "activation") + " completed.");
                await loadAgentActivations();
              } catch (error) {
                toast("Specialist " + (selected ? "deactivation" : "activation") + " failed: " + error.message);
                control.disabled = false;
              }
            });
            row.append(control);
          }
          card.append(row);
        });
        if (active) {
          const pinned = records.find((record) =>
            record.manifest.version === active.version && record.digest === active.digest);
          if (!pinned) card.append(recurringNode("p", "provider-health-note",
            "Active pin does not match a currently listed approved manifest. Investigate catalog or activation state."));
        }
        list.append(card);
      });
      if (state.user.role !== "admin") {
        list.append(recurringNode("p", "provider-health-note",
          "Read-only view. Administrator permission is required to change activation state."));
      }
    } catch (error) {
      list.replaceChildren(recurringNode("p", "integration-empty",
        error.message === "forbidden" ? "Specialist catalog access requires agents:read." :
          error.message === "not_found" ? "Specialist catalog is not configured on this host." :
            "Specialist activation data unavailable: " + error.message));
    }
  };
  const loadAgentGovernance = async () => {
    const list = $("agent-governance-list");
    const historyList = $("agent-catalog-history-list");
    if (!list || !historyList || !state.user) return;
    if (state.user.role !== "admin") {
      list.replaceChildren(recurringNode("p", "integration-empty",
        "Manifest review is restricted to administrators with agents:manage."));
      historyList.replaceChildren(recurringNode("p", "integration-empty",
        "Catalog history and revocation require agents:manage."));
      return;
    }
    list.replaceChildren(recurringNode("p", "integration-empty", "Loading pending manifest submissions…"));
    historyList.replaceChildren(recurringNode("p", "integration-empty", "Loading governance history…"));
    try {
      const [pendingData, catalogData] = await Promise.all([
        api("/v1/agent-manifests/pending"),
        api("/v1/agent-manifests/governance")
      ]);
      const pending = pendingData.manifests || [];
      const records = (catalogData.manifests || []).filter((record) =>
        record.state === "approved" || record.state === "revoked");
      list.replaceChildren();
      historyList.replaceChildren();
      if (!pending.length) {
        list.append(recurringNode("p", "integration-empty", "No pending specialist manifests."));
      }
      const renderAudit = async (card, agentId, version, button) => {
        button.disabled = true;
        try {
          const result = await api("/v1/agent-manifests/" + encodeURIComponent(agentId) + "/" + encodeURIComponent(version) + "/audit");
          const events = result.events || [];
          const history = recurringNode("pre", "agent-review-audit");
          history.textContent = events.length ? events.map((event) =>
            [event.occurred_at, event.action, "by", event.actor_id, "·", event.digest].join(" ")
          ).join("\n") : "No governance events recorded.";
          const old = card.querySelector(".agent-review-audit");
          if (old) old.replaceWith(history); else card.append(history);
        } catch (error) {
          toast("Manifest audit unavailable: " + error.message);
        } finally {
          button.disabled = false;
        }
      };
      pending.forEach((record) => {
        const manifest = record.manifest || {};
        const agentId = manifest.agent_id;
        const version = manifest.version;
        const card = recurringNode("article", "agent-review-card");
        const heading = recurringNode("div", "recurring-card-heading");
        heading.append(
          recurringNode("strong", "", (manifest.name || agentId) + " · v" + version),
          recurringNode("span", "recurring-status", "Pending")
        );
        card.append(heading);
        card.append(recurringNode("p", "recurring-detail", "Agent: " + agentId));
        card.append(recurringNode("p", "recurring-detail", "Submitted by: " + (record.owner_id || "Unknown") + " · " + (record.submitted_at || "Timestamp unavailable")));
        card.append(recurringNode("p", "recurring-detail", "Capabilities: " + (manifest.capabilities || []).join(", ")));
        card.append(recurringNode("p", "recurring-detail", "Requested permissions: " + ((manifest.permissions || []).join(", ") || "None")));
        card.append(recurringNode("p", "agent-review-digest", "SHA-256: " + (record.digest || "Unavailable")));
        const actions = recurringNode("div", "agent-review-actions");
        const auditButton = recurringNode("button", "quiet-button", "View audit");
        auditButton.type = "button";
        auditButton.addEventListener("click", () => renderAudit(card, agentId, version, auditButton));
        actions.append(auditButton);
        ["Approve", "Reject"].forEach((label) => {
          const approve = label === "Approve";
          const button = recurringNode("button", "integration-action", label);
          button.type = "button";
          button.addEventListener("click", async () => {
            const warning = (approve ? "Approve" : "Reject") + " " + agentId + " version " + version + "? This records a governance decision only; it does not activate or execute the agent.";
            if (!window.confirm(warning)) return;
            button.disabled = true;
            try {
              await api("/v1/agent-manifests/" + encodeURIComponent(agentId) + "/" + encodeURIComponent(version) + "/review", {
                method: "POST", body: JSON.stringify({ digest: record.digest, approve })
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
        list.append(card);
      });
      const agentIds = [...new Set(records.map((record) => record.manifest && record.manifest.agent_id).filter(Boolean))];
      let activationLookupFailed = false;
      const activeByAgent = new Map(await Promise.all(agentIds.map(async (agentId) => {
        try {
          const result = await api("/v1/agent-activations/" + encodeURIComponent(agentId));
          return [agentId, result.activation || null];
        } catch (_) {
          activationLookupFailed = true;
          return [agentId, null];
        }
      })));
      if (activationLookupFailed) {
        historyList.append(recurringNode("p", "provider-health-note",
          "Activation status could not be fully verified. Review the Specialist Agents panel before operational changes."));
      }
      if (!records.length) {
        historyList.append(recurringNode("p", "integration-empty", "No approved or revoked manifest versions."));
      }
      records.forEach((record) => {
        const manifest = record.manifest || {};
        const agentId = manifest.agent_id;
        const version = manifest.version;
        const active = activeByAgent.get(agentId);
        const pinned = Boolean(active && active.version === version && active.digest === record.digest);
        const card = recurringNode("article", "agent-review-card");
        const heading = recurringNode("div", "recurring-card-heading");
        heading.append(
          recurringNode("strong", "", (manifest.name || agentId) + " · v" + version),
          recurringNode("span", "recurring-status", record.state || "Unknown")
        );
        card.append(heading);
        card.append(recurringNode("p", "recurring-detail", "Agent: " + agentId));
        card.append(recurringNode("p", "recurring-detail", "Reviewed: " + (record.reviewed_at || "Not reviewed") + " · by " + (record.reviewed_by || "—")));
        card.append(recurringNode("p", "agent-review-digest", "SHA-256: " + (record.digest || "Unavailable")));
        if (pinned) {
          card.append(recurringNode("p", "provider-health-note",
            "Currently pinned. Revocation makes future handler resolution fail closed, but does not terminate in-flight work or erase the stored activation pin. Deactivate separately in Specialist Agents."));
        }
        const actions = recurringNode("div", "agent-review-actions");
        const auditButton = recurringNode("button", "quiet-button", "View audit");
        auditButton.type = "button";
        auditButton.addEventListener("click", () => renderAudit(card, agentId, version, auditButton));
        actions.append(auditButton);
        if (record.state === "approved") {
          const revokeButton = recurringNode("button", "integration-action", "Revoke");
          revokeButton.type = "button";
          revokeButton.addEventListener("click", async () => {
            const warning = "Revoke " + agentId + " version " + version + "? Future handler resolutions will fail closed. In-flight work is not forcibly terminated. " +
              (pinned ? "This version is currently pinned; the stored pin will remain until separately deactivated." : "");
            if (!window.confirm(warning)) return;
            revokeButton.disabled = true;
            try {
              await api("/v1/agent-manifests/" + encodeURIComponent(agentId) + "/" + encodeURIComponent(version) + "/revoke", {
                method: "POST", body: JSON.stringify({ digest: record.digest })
              });
              toast("Manifest version revoked. Review activation state separately.");
              await loadAgentGovernance();
              await loadAgentActivations();
            } catch (error) {
              toast("Manifest revocation failed: " + error.message);
              revokeButton.disabled = false;
            }
          });
          actions.append(revokeButton);
        }
        card.append(actions);
        historyList.append(card);
      });
    } catch (error) {
      list.replaceChildren(recurringNode("p", "integration-empty",
        error.message === "forbidden" ? "Manifest review requires agents:manage." :
          "Manifest review unavailable: " + error.message));
      historyList.replaceChildren(recurringNode("p", "integration-empty",
        "Governance history unavailable: " + error.message));
    }
  };
  const loadWorkerFleet = async () => {
    const list = $("worker-fleet-list");
    if (!list || !state.user) return;
    list.replaceChildren(recurringNode("p", "integration-empty", "Loading worker fleet…"));
    try {
      const [snapshot, integrity] = await Promise.all([
        api("/v1/worker-fleet"),
        api("/v1/worker-fleet/audit/verify")
      ]);
      const fleet = snapshot.fleet || {};
      const audit = integrity.integrity || {};
      list.replaceChildren();
      const summary = recurringNode("div", "worker-fleet-summary");
      summary.append(
        recurringNode("strong", "worker-fleet-state", String(fleet.status || "unknown").toUpperCase()),
        recurringNode("span", "", (fleet.running_count || 0) + " running · " +
          (fleet.stopped_count || 0) + " stopped · " + (fleet.unresolved_count || 0) + " unresolved")
      );
      list.append(summary);
      const integrityRow = recurringNode("div", "worker-fleet-integrity");
      integrityRow.dataset.valid = audit.valid === true ? "true" : "false";
      integrityRow.append(
        recurringNode("strong", "", audit.valid === true ? "Audit chain verified" : "Audit integrity check failed"),
        recurringNode("span", "", audit.valid === true
          ? (audit.event_count || 0) + " events verified"
          : "Failure at sequence " + (audit.failed_sequence ?? "unknown"))
      );
      list.append(integrityRow);
      list.append(recurringNode("p", "integration-subheading", "WORKERS"));
      (fleet.workers || []).forEach((worker) => {
        const row = recurringNode("div", "worker-fleet-row");
        row.append(
          recurringNode("strong", "", worker.worker_id || "Unnamed worker"),
          recurringNode("span", "", String(worker.status || "unknown") +
            (worker.process_id ? " · PID " + worker.process_id : ""))
        );
        list.append(row);
      });
      const auditHeading = recurringNode("div", "worker-fleet-audit-heading");
      auditHeading.append(
        recurringNode("span", "integration-subheading", "RECENT AUDIT EVENTS"),
        recurringNode("button", "quiet-button", "Load history")
      );
      const historyButton = auditHeading.querySelector("button");
      historyButton.type = "button";
      historyButton.addEventListener("click", async () => {
        historyButton.disabled = true;
        try {
          const history = await api("/v1/worker-fleet/audit?after_sequence=0&limit=10");
          const output = list.querySelector(".worker-fleet-history");
          if (output) output.remove();
          const pre = recurringNode("pre", "worker-fleet-history",
            (history.events || []).map((event) =>
              "#" + event.sequence + " · " + event.operation + " · " + event.outcome +
              " · " + event.occurred_at).join("\n") || "No audit events recorded.");
          list.append(pre);
        } catch (error) { toast("Could not load worker audit history: " + error.message); }
        finally { historyButton.disabled = false; }
      });
      list.append(auditHeading);
      if (state.user.role === "admin") {
        const stop = recurringNode("button", "integration-action danger-action worker-fleet-stop",
          "Stop all workers");
        stop.type = "button";
        stop.addEventListener("click", async () => {
          if (!window.confirm("Stop every specialist worker in this Yuki process? Shutdown is cooperative; unresponsive workers may remain unresolved. This does not cancel or replay tasks.")) return;
          stop.disabled = true;
          try {
            const report = await api("/v1/worker-fleet/stop", {
              method: "POST", body: JSON.stringify({ confirm: true })
            });
            const outcome = report.report || {};
            toast("Fleet stop: " + outcome.outcome +
              (outcome.audit_recorded === false ? " · audit write failed" : ""));
            await loadWorkerFleet();
          } catch (error) { toast("Fleet stop was not confirmed: " + error.message); stop.disabled = false; }
        });
        list.append(stop);
      }
      list.append(recurringNode("p", "provider-health-note",
        "Status is a point-in-time process-liveness view. Refresh to fetch a new snapshot; no workers are started automatically."));
    } catch (error) {
      list.replaceChildren(recurringNode("p", "integration-empty",
        error.message === "forbidden" ? "Worker fleet access requires workers:read or workers:manage." :
          error.message === "not_found" ? "Worker fleet operator API is not configured on this host." :
            "Worker fleet unavailable: " + error.message));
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
  const recurringTimezone = () => {
    try { return Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC"; }
    catch (_) { return "UTC"; }
  };
  const localDate = () => {
    const now = new Date();
    return [now.getFullYear(), String(now.getMonth() + 1).padStart(2, "0"),
      String(now.getDate()).padStart(2, "0")].join("-");
  };
  const recurringNode = (tag, className, value) => {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (value !== undefined) node.textContent = value;
    return node;
  };
  const loadRecurring = async () => {
    const list = $("recurring-list");
    if (!list || !state.user) return;
    list.replaceChildren(recurringNode("p", "integration-empty", "Loading schedules…"));
    try {
      const data = await api("/v1/automation/recurring?limit=50");
      list.replaceChildren();
      const jobs = data.jobs || [];
      if (!jobs.length) {
        list.append(recurringNode("p", "integration-empty", "No recurring schedules yet. Create one to get started."));
      }
      jobs.forEach((job) => {
        const card = recurringNode("article", "recurring-card");
        const heading = recurringNode("div", "recurring-card-heading");
        const name = recurringNode("strong", "", job.name || "Untitled schedule");
        const status = recurringNode("span", "recurring-status", job.enabled ? "Active" : "Paused");
        status.dataset.active = job.enabled ? "true" : "false";
        heading.append(name, status);
        const rule = job.rule || {};
        const detail = recurringNode("p", "recurring-detail",
          [rule.frequency, rule.local_time, rule.timezone_name].filter(Boolean).join(" · "));
        const next = recurringNode("p", "recurring-detail",
          job.next_run_at ? "Next run: " + new Date(job.next_run_at).toLocaleString() : "No upcoming run");
        const actions = recurringNode("div", "recurring-actions");
        const control = recurringNode("button", "integration-action", job.enabled ? "Pause" : "Resume");
        control.type = "button";
        control.addEventListener("click", async () => {
          control.disabled = true;
          try {
            await api("/v1/automation/recurring/" + encodeURIComponent(job.job_id) +
              (job.enabled ? "/pause" : "/resume"), {
                method: "POST", body: JSON.stringify({ expected_version: job.version })
              });
            toast(job.enabled ? "Schedule paused." : "Schedule resumed.");
            await loadRecurring();
          } catch (error) { toast(error.message); control.disabled = false; }
        });
        const history = recurringNode("button", "integration-action", "History");
        history.type = "button";
        history.addEventListener("click", async () => {
          history.disabled = true;
          try {
            const result = await api("/v1/automation/recurring/" + encodeURIComponent(job.job_id) + "/occurrences?limit=10");
            const rows = (result.occurrences || []).map((item) =>
              new Date(item.scheduled_for).toLocaleString() + " — " + item.state);
            const detailText = rows.length ? rows.join("\\n") : "No occurrences recorded yet.";
            const output = card.querySelector(".recurring-history");
            if (output) output.remove();
            card.append(recurringNode("pre", "recurring-history", detailText));
          } catch (error) { toast(error.message); }
          finally { history.disabled = false; }
        });
        const cancel = recurringNode("button", "integration-action danger-action", "Cancel");
        cancel.type = "button";
        cancel.addEventListener("click", async () => {
          if (!window.confirm("Cancel this recurring schedule and its pending occurrences?")) return;
          cancel.disabled = true;
          try {
            await api("/v1/automation/recurring/" + encodeURIComponent(job.job_id) + "/cancel", {
              method: "POST", body: JSON.stringify({ expected_version: job.version })
            });
            toast("Schedule cancelled.");
            await loadRecurring();
          } catch (error) { toast(error.message); cancel.disabled = false; }
        });
        actions.append(control, history, cancel);
        card.append(heading, detail, next, actions);
        list.append(card);
      });
      const create = recurringNode("button", "recurring-create", "＋ Create schedule");
      create.type = "button";
      create.addEventListener("click", () => showRecurringForm(list));
      list.append(create);
    } catch (error) {
      list.replaceChildren(recurringNode("p", "integration-empty", "Schedules unavailable: " + error.message));
    }
  };
  const showRecurringForm = (list) => {
    if (list.querySelector(".recurring-form")) return;
    const form = recurringNode("form", "recurring-form");
    const field = (labelText, name, type, value) => {
      const label = recurringNode("label", "recurring-field", labelText);
      const input = document.createElement("input");
      input.name = name; input.type = type; input.required = true; input.value = value;
      label.append(input); form.append(label); return input;
    };
    field("Schedule name", "name", "text", "Daily check-in");
    field("What should Yuki prepare?", "instruction", "text", "Prepare a short daily summary for my review.");
    const frequencyLabel = recurringNode("label", "recurring-field", "Frequency");
    const frequency = document.createElement("select");
    frequency.name = "frequency";
    [["daily","Daily"],["weekly","Weekly"],["monthly","Monthly"]].forEach(([value,label]) => {
      const option = document.createElement("option"); option.value = value; option.textContent = label; frequency.append(option);
    });
    frequencyLabel.append(frequency); form.append(frequencyLabel);
    field("Start date", "start_date", "date", localDate());
    field("Local time", "local_time", "time", "09:00");
    field("IANA time zone", "timezone_name", "text", recurringTimezone());
    const weekdaysLabel = recurringNode("label", "recurring-field", "Weekday (Monday = 0, Sunday = 6)");
    const weekdays = document.createElement("select"); weekdays.name = "weekdays";
    ["Monday","Tuesday","Wednesday","Thursday","Friday","Saturday","Sunday"].forEach((day,index) => {
      const option = document.createElement("option"); option.value = String(index); option.textContent = day; weekdays.append(option);
    });
    weekdays.value = String((new Date().getDay() + 6) % 7);
    weekdaysLabel.append(weekdays); form.append(weekdaysLabel);
    const help = recurringNode("p", "recurring-help",
      "Each schedule creates a queued workflow that still follows Yuki’s existing approval requirements.");
    const submit = recurringNode("button", "integration-action recurring-submit", "Save schedule");
    submit.type = "submit";
    const cancel = recurringNode("button", "quiet-button", "Dismiss");
    cancel.type = "button"; cancel.addEventListener("click", () => form.remove());
    const buttons = recurringNode("div", "recurring-actions"); buttons.append(submit, cancel);
    form.append(help, buttons);
    frequency.addEventListener("change", () => { weekdaysLabel.hidden = frequency.value !== "weekly"; });
    weekdaysLabel.hidden = true;
    form.addEventListener("submit", async (event) => {
      event.preventDefault(); submit.disabled = true;
      const values = new FormData(form);
      const freq = String(values.get("frequency"));
      const start = String(values.get("start_date"));
      const rule = {
        frequency: freq, start_date: start, local_time: String(values.get("local_time")),
        timezone_name: String(values.get("timezone_name")).trim(), interval: 1
      };
      if (freq === "weekly") rule.weekdays = [Number(values.get("weekdays"))];
      if (freq === "monthly") rule.day_of_month = Number(start.slice(-2));
      try {
        await api("/v1/automation/recurring", {
          method: "POST", body: JSON.stringify({
            name: String(values.get("name")).trim(), rule,
            workflow_definition: [{
              name: "Prepare scheduled task",
              action: "note",
              argument: String(values.get("instruction")).trim(),
              requires_approval: true
            }]
          })
        });
        form.remove(); toast("Recurring schedule created. Its workflow will remain approval-gated.");
        await loadRecurring();
      } catch (error) { toast(error.message); submit.disabled = false; }
    });
    list.append(form);
    form.querySelector('input[name="name"]').focus();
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
  const loadMemoryReview = async () => {
    const list = $("memory-review-list");
    const detail = $("memory-review-detail");
    if (!list || !state.user) return;
    list.replaceChildren();
    detail.hidden = true;
    detail.replaceChildren();
    try {
      const data = await api("/v1/memory/review?limit=100");
      const groups = [
        ["Possible contradictions", data.contradictions || []],
        ["Possible duplicates", data.duplicates || []]
      ];
      let count = 0;
      groups.forEach(([label, candidates]) => {
        const heading = document.createElement("p");
        heading.className = "integration-subheading";
        heading.textContent = label + " · " + candidates.length;
        list.append(heading);
        candidates.forEach((candidate) => {
          count += 1;
          const row = document.createElement("div");
          row.className = "integration-row";
          const info = document.createElement("div");
          info.className = "integration-detail";
          const title = document.createElement("strong");
          title.textContent = (candidate.signals || []).join(", ") || "Shared-content candidate";
          const meta = document.createElement("span");
          meta.textContent = "Match " + Number(candidate.shared_context_overlap ?? candidate.similarity ?? 0).toFixed(2) + " · " + candidate.category;
          info.append(title, meta);
          const inspect = document.createElement("button");
          inspect.className = "integration-action";
          inspect.type = "button";
          inspect.textContent = "Inspect";
          inspect.addEventListener("click", async () => {
            inspect.disabled = true;
            try {
              const pair = await api("/v1/memory/review/" + encodeURIComponent(candidate.left_id) + "/" + encodeURIComponent(candidate.right_id));
              detail.replaceChildren();
              pair.memories.forEach((memory) => {
                const article = document.createElement("article");
                article.className = "memory-review-entry";
                const heading = document.createElement("strong");
                heading.textContent = memory.category + " · " + memory.id;
                const content = document.createElement("p");
                content.textContent = memory.text;
                const editor = document.createElement("textarea");
                editor.className = "memory-review-editor";
                editor.rows = 3;
                editor.maxLength = 4000;
                editor.value = memory.text;
                editor.setAttribute("aria-label", "Correct memory text");
                const category = document.createElement("select");
                category.className = "memory-review-category";
                ["note", "preference", "lesson"].forEach((value) => {
                  const option = document.createElement("option");
                  option.value = value;
                  option.textContent = value;
                  option.selected = value === memory.category;
                  category.append(option);
                });
                const actions = document.createElement("div");
                actions.className = "memory-review-actions";
                const saveCorrection = document.createElement("button");
                saveCorrection.className = "integration-action";
                saveCorrection.type = "button";
                saveCorrection.textContent = "Save correction";
                saveCorrection.addEventListener("click", async () => {
                  if (!editor.value.trim()) { toast("Memory text cannot be empty."); return; }
                  if (!window.confirm("Save this correction? It will mark the entry as owner-confirmed.")) return;
                  saveCorrection.disabled = true;
                  try {
                    const result = await api("/v1/memory/" + encodeURIComponent(memory.id), {
                      method: "PATCH",
                      body: JSON.stringify({ text: editor.value, category: category.value })
                    });
                    content.textContent = result.memory.text;
                    heading.textContent = result.memory.category + " · " + result.memory.id;
                    editor.value = result.memory.text;
                    category.value = result.memory.category;
                    toast("Memory correction saved.");
                  } catch (error) { toast(error.message); }
                  finally { saveCorrection.disabled = false; }
                });
                const confirmMemory = document.createElement("button");
                confirmMemory.className = "integration-action";
                confirmMemory.type = "button";
                confirmMemory.textContent = "Confirm accurate";
                confirmMemory.addEventListener("click", async () => {
                  if (!window.confirm("Confirm this saved memory is accurate? This records your confirmation; it does not resolve the other candidate.")) return;
                  confirmMemory.disabled = true;
                  try {
                    await api("/v1/memory/" + encodeURIComponent(memory.id) + "/confirm", { method: "POST", body: "{}" });
                    confirmMemory.textContent = "Owner confirmed";
                    toast("Memory confirmation recorded.");
                  } catch (error) { toast(error.message); confirmMemory.disabled = false; }
                });
                actions.append(saveCorrection, confirmMemory);
                article.append(heading, content, editor, category, actions);
                detail.append(article);
              });
              detail.hidden = false;
            } catch (error) { toast(error.message); }
            finally { inspect.disabled = false; }
          });
          const dismiss = document.createElement("button");
          dismiss.className = "integration-action";
          dismiss.type = "button";
          dismiss.textContent = "Hide this suggestion";
          dismiss.addEventListener("click", async () => {
            dismiss.disabled = true;
            const pairPath = "/v1/memory/review/" + encodeURIComponent(candidate.left_id) + "/" + encodeURIComponent(candidate.right_id);
            try {
              if (dismiss.dataset.dismissed === "true") {
                await api(pairPath + "/restore", { method: "POST", body: "{}" });
                toast("Suggestion restored to the review queue.");
                await loadMemoryReview();
                return;
              }
              await api(pairPath + "/dismiss", { method: "POST", body: "{}" });
              dismiss.textContent = "Undo dismissal";
              dismiss.disabled = false;
              dismiss.dataset.dismissed = "true";
              toast("Suggestion dismissed for this owner. The decision is stored encrypted.");
            } catch (error) { toast(error.message); dismiss.disabled = false; }
          });
          row.append(info, inspect, dismiss);
          list.append(row);
        });
      });
      if (!count) list.append(recurringNode("p", "integration-empty", "No review candidates found."));
    } catch (error) {
      list.append(recurringNode("p", "integration-empty", "Unable to load memory review: " + error.message));
    }
  };
  $("login-form").addEventListener("submit", async (event) => {
    event.preventDefault(); $("login-error").textContent = "";
    try {
      const data = await api("/v1/auth/login", { method: "POST", body: JSON.stringify({ username: $("username").value, password: $("password").value }) });
      state.token = data.access_token; state.user = data.user; sessionStorage.setItem("yuki_token", state.token);
      $("account-label").textContent = data.user.username; showChat(); await loadProviderStatus(); await loadIntegrations(); await loadRecurring(); await loadMemoryReview(); await loadMemoryRetention(); await loadMemoryRetentionPolicy(); await loadProviderHealth(); await loadNotificationPreferences(); await loadWorkerFleet(); await loadAgentActivations(); await loadAgentGovernance(); await loadAgentOperationsOverview(); await loadSpecialistAuditStatus(); await loadWorkflowTimeline(); await handleOAuthCallback(); await loadConversations();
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
  const loadMemoryRetentionPolicy = async () => {
    const category = $("memory-retention-category");
    const days = $("memory-retention-days");
    if (!category || !days || !state.user) return;
    try {
      const policy = await api("/v1/memory/retention/policy");
      days.value = policy.category_days?.[category.value] ?? "";
    } catch (error) { toast("Unable to load encrypted retention profile: " + error.message); }
  };
  $("memory-retention-category")?.addEventListener("change", () => loadMemoryRetentionPolicy());
  $("save-memory-retention-policy")?.addEventListener("click", async () => {
    const category = $("memory-retention-category")?.value;
    const raw = $("memory-retention-days")?.value.trim();
    const days = raw === "" ? null : Number(raw);
    if (days !== null && (!Number.isInteger(days) || days < 1 || days > 3650)) {
      toast("Choose no expiry or a whole number from 1 to 3650 days.");
      return;
    }
    try {
      await api("/v1/memory/retention/policy", {
        method: "PUT", body: JSON.stringify({ category, days })
      });
      toast("Retention profile saved. Existing memories were not changed.");
      await loadMemoryRetentionPolicy();
    } catch (error) { toast(error.message); }
  });
  const loadMemoryRetention = async () => {
    const panel = $("memory-retention-list");
    if (!panel || !state.user) return;
    panel.hidden = false;
    panel.replaceChildren();
    try {
      const data = await api("/v1/memory/retention");
      const entries = data.entries || [];
      const expired = entries.filter((entry) => entry.status === "expired");
      const summary = document.createElement("p");
      summary.className = "integration-subheading";
      summary.textContent = "Expired memories · " + expired.length + " / " + entries.length + " · pinned " + entries.filter((entry) => entry.retention_pinned).length;
      panel.append(summary);
      if (!entries.length) {
        panel.append(recurringNode("p", "integration-empty", "No saved memories to manage."));
        return;
      }
      const selected = new Set();
      const cleanup = document.createElement("button");
      cleanup.className = "integration-action";
      cleanup.type = "button";
      cleanup.textContent = "Delete selected expired memories";
      cleanup.disabled = true;
      entries.forEach((entry) => {
        const row = document.createElement("div");
        row.className = "integration-row";
        if (entry.status === "expired") {
          const checkbox = document.createElement("input");
          checkbox.type = "checkbox";
          checkbox.setAttribute("aria-label", "Select expired memory " + entry.id + " for deletion");
          checkbox.addEventListener("change", () => {
            if (checkbox.checked) selected.add(entry.id);
            else selected.delete(entry.id);
            cleanup.disabled = selected.size === 0;
          });
          row.append(checkbox);
        }
        const info = document.createElement("span");
        info.className = "integration-detail";
        const title = document.createElement("strong");
        title.textContent = (entry.retention_pinned ? "Pinned memory · " : entry.status === "expired" ? "Expired memory · " : "Active memory · ") + entry.id;
        const meta = document.createElement("span");
        meta.textContent = (entry.expires_at ? (entry.status === "expired" ? "Expired " : "Expires ") + new Date(entry.expires_at).toLocaleString() : "No expiry set") + " · importance " + Number(entry.importance).toFixed(2);
        info.append(title, meta);
        const pin = document.createElement("button");
        pin.className = "quiet-button";
        pin.type = "button";
        pin.textContent = entry.retention_pinned ? "Unpin" : "Pin";
        pin.setAttribute("aria-label", (entry.retention_pinned ? "Remove retention pin from " : "Protect from retention cleanup ") + entry.id);
        pin.addEventListener("click", async () => {
          pin.disabled = true;
          try {
            await api("/v1/memory/" + encodeURIComponent(entry.id) + "/retention-pin", {
              method: "POST", body: JSON.stringify({ pinned: !entry.retention_pinned })
            });
            toast(entry.retention_pinned ? "Retention pin removed." : "Memory protected from retention cleanup.");
            await loadMemoryRetention();
          } catch (error) { toast(error.message); pin.disabled = false; }
        });
        row.append(info, pin);
        panel.append(row);
      });
      if (expired.length) {
        cleanup.addEventListener("click", async () => {
          const ids = Array.from(selected);
          if (!ids.length || !window.confirm("Permanently delete " + ids.length + " selected memories that are still expired and not pinned? This cannot be undone.")) return;
          cleanup.disabled = true;
          try {
            const result = await api("/v1/memory/retention/cleanup", {
              method: "POST",
              body: JSON.stringify({ memory_ids: ids, confirmation: "DELETE_EXPIRED_MEMORIES" })
            });
            toast("Deleted " + result.deleted_count + "; kept " + result.skipped_count + " that were pinned or no longer expired.");
            await loadMemoryRetention();
          } catch (error) { toast(error.message); cleanup.disabled = selected.size === 0; }
        });
        panel.append(cleanup);
      } else {
        panel.append(recurringNode("p", "integration-empty", "No expired memories need cleanup."));
      }
    } catch (error) {
      panel.append(recurringNode("p", "integration-empty", "Unable to load retention preview: " + error.message));
    }
  };
  $("refresh-memory-retention")?.addEventListener("click", () => loadMemoryRetention());
  const loadMemoryReviewHistory = async () => {
    const panel = $("memory-review-history");
    if (!panel || !state.user) return;
    panel.hidden = false;
    panel.replaceChildren();
    try {
      const data = await api("/v1/memory/review/history?limit=100");
      const heading = document.createElement("p");
      heading.className = "integration-subheading";
      heading.textContent = "Dismissed suggestions · " + (data.history || []).length;
      panel.append(heading);
      if (!(data.history || []).length) {
        panel.append(recurringNode("p", "integration-empty", "No dismissed suggestions."));
        return;
      }
      data.history.forEach((entry) => {
        const row = document.createElement("div");
        row.className = "integration-row";
        const info = document.createElement("div");
        info.className = "integration-detail";
        const title = document.createElement("strong");
        title.textContent = entry.left_id + " · " + entry.right_id;
        const meta = document.createElement("span");
        meta.textContent = entry.dismissed_at === "unknown" ? "Dismissed before history timestamps were introduced" : "Dismissed " + new Date(entry.dismissed_at).toLocaleString();
        info.append(title, meta);
        const restore = document.createElement("button");
        restore.className = "integration-action";
        restore.type = "button";
        restore.textContent = "Restore";
        restore.addEventListener("click", async () => {
          restore.disabled = true;
          try {
            const path = "/v1/memory/review/" + encodeURIComponent(entry.left_id) + "/" + encodeURIComponent(entry.right_id) + "/restore";
            await api(path, { method: "POST", body: "{}" });
            toast("Suggestion restored to the review queue.");
            await loadMemoryReviewHistory();
            await loadMemoryReview();
          } catch (error) { toast(error.message); restore.disabled = false; }
        });
        row.append(info, restore);
        panel.append(row);
      });
    } catch (error) {
      panel.append(recurringNode("p", "integration-empty", "Unable to load dismissal history: " + error.message));
    }
  };
  $("refresh-memory-review-history")?.addEventListener("click", () => loadMemoryReviewHistory());
  $("new-chat").addEventListener("click", () => newConversation().catch((error) => toast(error.message)));
  $("refresh-integrations").addEventListener("click", () => loadIntegrations());
  $("refresh-memory-review")?.addEventListener("click", () => loadMemoryReview());
  $("refresh-recurring").addEventListener("click", () => loadRecurring());
  $("refresh-provider-health").addEventListener("click", () => loadProviderHealth());
  $("refresh-notification-preferences").addEventListener("click", () => loadNotificationPreferences());
  $("refresh-worker-fleet").addEventListener("click", () => loadWorkerFleet());
  $("refresh-agent-operations").addEventListener("click", () => loadAgentOperationsOverview());
  $("refresh-specialist-audit")?.addEventListener("click", () => loadSpecialistAuditStatus());
  $("evaluate-specialist-incidents")?.addEventListener("click", () => evaluateSpecialistIncidents());
  $("assess-checkpoint-recovery")?.addEventListener("click", () => assessCheckpointRecovery());
  $("record-checkpoint-recovery-review")?.addEventListener("click", () => recordCheckpointRecoveryReview());
  $("run-checkpoint-recovery-rehearsal")?.addEventListener("click", () => runCheckpointRecoveryRehearsal());
  $("authorize-checkpoint-recovery-gate")?.addEventListener("click", () => authorizeCheckpointRecoveryGate());
  $("toggle-specialist-incident-schedule")?.addEventListener("click", () => toggleSpecialistIncidentSchedule());
  $("refresh-workflow-timeline")?.addEventListener("click", () => loadWorkflowTimeline());
  $("search-specialist-audit")?.addEventListener("click", () => searchSpecialistAudit());
  $("refresh-agent-activations").addEventListener("click", () => loadAgentActivations());
  $("refresh-agent-governance").addEventListener("click", () => loadAgentGovernance());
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
      await loadProviderStatus(); await loadIntegrations(); await loadRecurring(); await loadProviderHealth(); await loadNotificationPreferences(); await loadWorkerFleet(); await loadAgentActivations(); await loadAgentGovernance(); await loadAgentOperationsOverview(); await loadSpecialistAuditStatus(); await loadWorkflowTimeline(); await handleOAuthCallback(); await loadConversations();
      if (state.conversations.length) await openConversation(state.conversations[0].conversation_id); else showWelcome();
    } catch (_) { signOut(false); }
  };
  boot();
})();
