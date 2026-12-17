(() => {
  "use strict";

  const state = { token: null, user: null, deals: [], deal: null, documents: [], methodology: null, aiPolicy: null, run: null, reviewHistory: null, report: null, equityBrief: null };
  const sessionKey = "deallens.session";
  const viewKey = "deallens.view";
  const uploadingDeals = new Set();
  const analyzingDeals = new Set();
  const questionWorkstreams = {
    financial: "Financial",
    commercial: "Commercial",
    legal_contractual: "Legal",
    operational: "Operational",
  };
  let viewRevision = 0;
  let openingDeal = false;
  const loginView = document.querySelector("#login-view");
  const application = document.querySelector("#application");
  const pageContent = document.querySelector("#page-content");
  const pageTitle = document.querySelector("#page-title");
  const breadcrumb = document.querySelector("#breadcrumb");
  const dialog = document.querySelector("#create-deal-dialog");

  document.querySelector("#login-form").addEventListener("submit", login);
  document.querySelector("#logout-button").addEventListener("click", logout);
  document.querySelector("#create-deal-form").addEventListener("submit", createDeal);
  document.querySelector("#workspace-type").addEventListener("change", (event) => {
    const equity = event.currentTarget.value === "equity_research";
    document.querySelector("#buyer-field").hidden = equity;
    if (equity) document.querySelector('[name="buyer_name"]').value = "";
  });
  document.querySelectorAll("[data-route]").forEach((element) => {
    element.addEventListener("click", (event) => {
      event.preventDefault();
      route(element.dataset.route);
    });
  });
  window.addEventListener("popstate", () => {
    if (dialog.open) dialog.close();
    if (state.user) void restoreView(readLocationView());
  });

  void restoreSession();

  function readTabValue(key) {
    try { return window.sessionStorage.getItem(key); } catch (_) { return null; }
  }

  function writeTabValue(key, value) {
    try {
      if (value === null) window.sessionStorage.removeItem(key);
      else window.sessionStorage.setItem(key, value);
    } catch (_) { /* The app can still run in memory when tab storage is disabled. */ }
  }

  function readSavedView() {
    try { return JSON.parse(readTabValue(viewKey)); } catch (_) { return null; }
  }

  function readLocationView() {
    if (window.location.hash === "#deals") return { page: "deals", dealId: null };
    const match = /^#deal\/([a-z0-9-]+)\/([a-z]+)$/i.exec(window.location.hash);
    return match ? { dealId: match[1], page: match[2] } : null;
  }

  function rememberView(page, dealId, mode) {
    const hash = dealId === null ? "#deals" : `#deal/${dealId}/${page}`;
    writeTabValue(viewKey, JSON.stringify({ page, dealId }));
    if (window.location.hash === hash) return;
    if (mode === "replace") window.history.replaceState(null, "", hash);
    else window.history.pushState(null, "", hash);
  }

  function dealPage(deal, page) {
    const equity = deal.transaction_type === "equity_research";
    const available = equity
      ? ["overview", "documents", "equity"]
      : ["overview", "documents", "analysis", "findings", "financials", "rules", "review", "tracker", "brief", "report"];
    return available.includes(page) ? page : "overview";
  }

  async function restoreView(view) {
    const deal = view?.dealId && state.deals.find((item) => item.deal_id === view.dealId);
    if (!deal) {
      route("deals", "replace");
    } else if (state.deal === deal && !openingDeal) {
      route(dealPage(deal, view.page), "replace");
    } else {
      await setDeal(deal.deal_id, view.page, "replace");
    }
  }

  async function restoreSession() {
    const token = readTabValue(sessionKey);
    if (!token) return;
    state.token = token;
    loginView.hidden = true;
    try {
      const user = await api("/pilot/me");
      await loadDeals(user, readLocationView() ?? readSavedView());
    } catch (_) {
      if (!state.token) return; // A 401 already cleared the invalid session.
      state.token = null;
      state.user = null;
      application.hidden = true;
      loginView.hidden = false;
      const error = document.querySelector("#login-error");
      error.textContent = "Could not restore your workspace. Refresh to try again, or sign in below.";
      error.hidden = false;
    }
  }

  async function api(path, options = {}) {
    const headers = { "Content-Type": "application/json", ...(options.headers || {}) };
    const token = state.token;
    if (token) headers.Authorization = `Bearer ${token}`;
    const response = await fetch(path, { ...options, headers });
    if (response.status === 204) return null;
    const body = await response.json().catch(() => ({}));
    if (!response.ok) {
      if (response.status === 401 && token && state.token === token) resetSession();
      const detail = Array.isArray(body.detail)
        ? body.detail.map((item) => item.msg || "Invalid value").join(" ")
        : typeof body.detail === "object"
          ? body.detail.message || body.detail.code
          : body.detail;
      throw new Error(detail || "The request could not be completed.");
    }
    return body;
  }

  async function login(event) {
    event.preventDefault();
    const form = event.currentTarget;
    const error = document.querySelector("#login-error");
    error.hidden = true;
    setBusy(form, true);
    try {
      const payload = await api("/pilot/auth/login", {
        method: "POST",
        body: JSON.stringify({
          email: form.email.value,
          password: form.password.value,
        }),
      });
      state.token = payload.access_token;
      await loadDeals(payload.user);
      writeTabValue(sessionKey, state.token);
    } catch (failure) {
      if (state.token) resetSession();
      error.textContent = failure.message;
      error.hidden = false;
    } finally {
      setBusy(form, false);
    }
  }

  async function logout() {
    try { await api("/pilot/auth/logout", { method: "POST" }); } catch (_) { /* session reset below */ }
    resetSession();
  }

  function resetSession() {
    viewRevision += 1;
    openingDeal = false;
    writeTabValue(sessionKey, null);
    writeTabValue(viewKey, null);
    state.token = null;
    state.user = null;
    state.deals = [];
    state.deal = null;
    state.documents = [];
    state.methodology = null;
    state.aiPolicy = null;
    state.run = null;
    state.reviewHistory = null;
    state.report = null;
    state.equityBrief = null;
    application.hidden = true;
    loginView.hidden = false;
    document.querySelector("#password").value = "";
  }

  async function loadDeals(user, savedView = null) {
    state.deals = await api("/pilot/deals");
    state.user = user;
    document.querySelector("#user-name").textContent = user.display_name;
    document.querySelector("#user-role").textContent = user.is_pilot_admin
      ? "Pilot administrator"
      : "Deal team member";
    document.querySelector("#user-avatar").textContent = initials(user.display_name);
    loginView.hidden = true;
    application.hidden = false;
    await restoreView(savedView);
  }

  function route(name, mode = "push") {
    if (name !== "deals" && (!state.deal || openingDeal)) return;
    document.querySelectorAll(".nav-item").forEach((item) => {
      item.classList.toggle("is-active", item.dataset.route === name);
    });
    const renderers = {
      deals: renderDeals,
      overview: renderOverview,
      documents: renderDocuments,
      equity: renderEquity,
      analysis: renderAnalysis,
      findings: renderFindings,
      financials: renderFinancials,
      rules: renderDealRules,
      review: renderReview,
      tracker: renderTracker,
      brief: renderDealBrief,
      report: renderReport,
    };
    if (!Object.hasOwn(renderers, name)) return;
    viewRevision += 1;
    openingDeal = false;
    rememberView(name, name === "deals" ? null : state.deal.deal_id, mode);
    renderers[name]();
    pageContent.focus();
  }

  async function setDeal(dealId, page = "overview", mode = "push") {
    const deal = state.deals.find((item) => item.deal_id === dealId);
    if (!deal) return;
    const requestedPage = dealPage(deal, page);
    const revision = ++viewRevision;
    openingDeal = true;
    state.deal = deal;
    rememberView(requestedPage, dealId, mode);
    state.documents = [];
    state.methodology = null;
    state.aiPolicy = null;
    state.run = null;
    state.reviewHistory = null;
    state.report = null;
    state.equityBrief = null;
    const equity = state.deal.transaction_type === "equity_research";
    document.querySelectorAll(".nav-item").forEach((item) => {
      item.hidden = equity ? ["analysis", "findings", "financials", "rules", "review", "tracker", "brief", "report"].includes(item.dataset.route) : item.dataset.route === "equity";
      if (item.dataset.route !== "deals") item.disabled = true;
    });
    pageContent.innerHTML = loading("Opening workspace…");
    try {
      const [permissions, run] = await Promise.all([
        api(`/pilot/deals/${dealId}/permissions`),
        equity ? null : api(`/pilot/deals/${dealId}/runs/latest`),
      ]);
      if (revision !== viewRevision) return;
      state.permissions = permissions;
      state.run = run;
      if (run) deal.status = run.status;
    } catch (failure) {
      if (revision !== viewRevision) return;
      state.deals = state.deals.filter((item) => item.deal_id !== dealId);
      toast(failure.message, true);
      route("deals", "replace");
      return;
    }
    openingDeal = false;
    document.querySelectorAll(".nav-item").forEach((item) => { item.disabled = item.hidden; });
    route(requestedPage, "replace");
  }

  function renderDeals() {
    state.deal = null;
    state.documents = [];
    state.aiPolicy = null;
    state.run = null;
    state.reviewHistory = null;
    state.equityBrief = null;
    document.querySelectorAll(".nav-item").forEach((item) => {
      item.hidden = item.dataset.route === "equity";
      if (item.dataset.route !== "deals") item.disabled = true;
    });
    setHeading("Deals", "Deal workspaces");
    const createButton = state.user?.is_pilot_admin
      ? '<button id="new-deal" class="button button-primary" type="button">Create deal</button>'
      : "";
    const reviewCount = state.deals.filter((deal) => deal.status === "review_required").length;
    const completedCount = state.deals.filter((deal) => ["completed", "completed_with_warnings"].includes(deal.status)).length;
    const stages = [...new Set(state.deals.map((deal) => deal.status))];
    const rows = state.deals.map((deal) => `<tr data-deal-row="${escapeHtml(deal.deal_id)}">
      <th scope="row"><button class="deal-link" type="button" data-deal-id="${escapeHtml(deal.deal_id)}">${escapeHtml(deal.name)}</button>
        <span class="deal-target">${escapeHtml(deal.target_name)}</span></th>
      <td>${escapeHtml(pretty(deal.transaction_type))}</td>
      <td>${status(deal.status)}</td>
      <td class="numeric-cell">${escapeHtml(deal.as_of_date)}</td>
      <td><span class="currency-code">${escapeHtml(deal.reporting_currency)}</span></td>
    </tr>`).join("");
    pageContent.innerHTML = `
      <section class="transaction-hero">
        <div><h2>Your workspaces</h2><p>Manage deal diligence and public equity research.</p></div>${createButton}
      </section>
      ${state.deals.length ? `
        <div class="stats portfolio-stats">${stat("Deal workspaces", state.deals.length)}
          ${stat("Awaiting review", reviewCount)}${stat("Analysis completed", completedCount)}</div>
        <section class="panel desk-panel">
          <div class="desk-toolbar"><h3>Deal register</h3>
            <div class="desk-filters">
              <label>Search workspaces<input id="deal-search" type="search" placeholder="Deal or company" /></label>
              <label>Analysis status<select id="deal-filter"><option value="">All statuses</option>
                ${stages.map((stage) => `<option value="${escapeHtml(stage)}">${escapeHtml(pretty(stage))}</option>`).join("")}
              </select></label>
            </div>
          </div>
          <div class="deal-table-scroll"><table class="deal-table">
            <thead><tr><th scope="col">Workspace / target</th><th scope="col">Transaction</th><th scope="col">Status</th><th scope="col">As of</th><th scope="col">Currency</th></tr></thead>
            <tbody>${rows}<tr id="empty-deal-filter" hidden><td colspan="5">No workspaces match these filters.</td></tr></tbody>
          </table></div>
          <p class="table-count" id="deal-count" role="status">${state.deals.length} workspaces</p>
        </section>` : empty("◆", "No deals assigned", "Ask a pilot administrator to assign you to a deal workspace.")}`;
    const dealSearch = pageContent.querySelector("#deal-search");
    const dealFilter = pageContent.querySelector("#deal-filter");
    if (dealSearch && dealFilter) {
      const registerRows = [...pageContent.querySelectorAll("[data-deal-row]")];
      const refreshRegister = () => {
        const query = dealSearch.value.trim().toLowerCase();
        let visible = 0;
        registerRows.forEach((row, index) => {
          const deal = state.deals[index];
          const matchesSearch = [deal.name, deal.target_name, deal.buyer_name]
            .some((value) => value?.toLowerCase().includes(query));
          row.hidden = !matchesSearch || Boolean(dealFilter.value && deal.status !== dealFilter.value);
          if (!row.hidden) visible += 1;
        });
        pageContent.querySelector("#empty-deal-filter").hidden = visible !== 0;
        pageContent.querySelector("#deal-count").textContent = `${visible} of ${registerRows.length} workspaces`;
      };
      dealSearch.addEventListener("input", refreshRegister);
      dealFilter.addEventListener("change", refreshRegister);
      pageContent.querySelectorAll("[data-deal-id]").forEach((button) => {
        button.addEventListener("click", () => setDeal(button.dataset.dealId));
      });
    }
    document.querySelector("#new-deal")?.addEventListener("click", () => dialog.showModal());
  }

  function renderOverview() {
    if (state.deal.transaction_type === "equity_research") {
      setHeading(`Equity / ${state.deal.name}`, "Company overview");
      pageContent.innerHTML = `<div class="page-heading"><div><h2>${escapeHtml(state.deal.target_name)}</h2><p>Public equity research · workspace as of ${escapeHtml(state.deal.as_of_date)}</p></div></div>
        <section class="panel"><h3>Evidence-first research</h3><p class="muted">Upload public filings and earnings materials, then inspect source-linked evidence across six research topics. This workspace has no live market feed or automated investment recommendation.</p><button class="button button-primary" data-action="equity" type="button">Open equity research</button></section>`;
      bindWorkspaceSettings();
      bindRouteButtons();
      return;
    }
    setHeading(`Deals / ${state.deal.name}`, "Executive overview");
    const run = state.run;
    const financial = run?.financial;
    pageContent.innerHTML = `
      <section class="transaction-hero">
        <div><h2>${escapeHtml(state.deal.target_name)}</h2><p>${escapeHtml(pretty(state.deal.transaction_type))} · ${escapeHtml(state.deal.reporting_currency)} · As of ${escapeHtml(state.deal.as_of_date)}</p>
          ${state.deal.buyer_name ? `<p class="transaction-buyer">Acquirer · ${escapeHtml(state.deal.buyer_name)}</p>` : ""}</div>
        <div class="transaction-actions">${run ? status(run.status) : status("not_started")}
          <button class="button button-primary" data-action="${run?.review_required ? "review" : run?.report_available ? "report" : "analysis"}" type="button">${run?.review_required ? "Open review queue" : run?.report_available ? "Open report" : "Open analysis"}</button>
        </div>
      </section>
      <div class="stats">
        ${stat("Documents", run?.document_count ?? "—")}
        ${stat("Findings", run?.finding_count ?? "—")}
        ${stat("Adjusted EBITDA", money(financial?.adjusted_ebitda, financial))}
        ${stat("Largest customer", financial?.largest_customer_percent ? `${financial.largest_customer_percent}%` : "—")}
      </div>
      ${run ? priorityFindings(run.findings.slice(0, 4)) : empty("◎", "No analysis run yet", "Start the controlled demo analysis to populate evidence-linked findings and financial outputs.", "Open analysis", "analysis")}`;
    bindWorkspaceSettings();
    bindRouteButtons();
  }

  function bindWorkspaceSettings() {
    if (!state.user?.is_pilot_admin) return;
    const details = document.createElement("details");
    details.className = "panel";
    details.innerHTML = '<summary>Workspace access, models and review policy</summary><div class="workspace-settings"></div>';
    pageContent.append(details);
    bindIncidentSettings();
    details.addEventListener("toggle", () => {
      if (details.open) loadWorkspaceSettings(details.querySelector(".workspace-settings"));
    });
  }

  function bindIncidentSettings() {
    const path = `/pilot/deals/${state.deal.deal_id}`;
    const details = document.createElement("details");
    details.className = "panel";
    details.innerHTML = '<summary>Incident controls and audit trail</summary><div class="workspace-settings"></div>';
    pageContent.append(details);
    const container = details.querySelector(".workspace-settings");
    details.addEventListener("toggle", async () => {
      if (!details.open || container.childElementCount) return;
      container.textContent = "Loading incident controls…";
      try {
        const incident = await api(`${path}/incident`);
        if (!container.isConnected) return;
        container.innerHTML = `<form id="incident-mode-form">
          <label>Deal mode<select name="mode">
            <option value="normal">Normal operation</option>
            <option value="pause_ai">Pause AI drafting</option>
            <option value="suspend_access">Suspend team access and AI drafting</option>
          </select></label>
          <label>Incident reference<input name="reference" required maxlength="40" pattern="[A-Z][A-Z0-9]*-[0-9]+" placeholder="INC-123"></label>
          <button type="submit" class="button button-secondary">Save incident mode</button>
          <p data-incident-status role="status"></p>
        </form>
        <h3>Deal audit trail</h3><div data-audit-events></div>
        <button type="button" class="button button-secondary" data-load-audit>Load older events</button>`;
        const form = container.querySelector("form");
        form.elements.mode.value = incident.mode;
        const status = container.querySelector("[data-incident-status]");
        const list = container.querySelector("[data-audit-events]");
        const older = container.querySelector("[data-load-audit]");
        let before = null;
        const loadAudit = async (reset = false) => {
          older.disabled = true;
          try {
            const page = await api(`${path}/audit${!reset && before ? `?before=${before}` : ""}`);
            if (reset) list.replaceChildren();
            list.insertAdjacentHTML("beforeend", page.events.map((event) => `<details class="review-decision">
              <summary>${escapeHtml(event.action)} · ${escapeHtml(event.occurred_at)}</summary>
              <p>Actor ${escapeHtml(event.actor_id)} · ${escapeHtml(event.object_type)} ${escapeHtml(event.object_id)}</p>
              ${Object.keys(event.detail).length ? `<pre>${escapeHtml(JSON.stringify(event.detail, null, 2))}</pre>` : ""}
            </details>`).join("") || '<p class="muted">No audit events recorded.</p>');
            before = page.next_before;
            older.hidden = before === null;
          } finally {
            older.disabled = false;
          }
        };
        older.addEventListener("click", () => loadAudit().catch((failure) => { status.textContent = failure.message; }));
        form.addEventListener("submit", async (event) => {
          event.preventDefault();
          const fields = new FormData(form);
          const submit = form.querySelector("button");
          submit.disabled = true;
          try {
            const saved = await api(`${path}/incident`, {
              method: "PUT",
              body: JSON.stringify({ mode: fields.get("mode"), reference: fields.get("reference") }),
            });
            form.elements.mode.value = saved.mode;
            form.elements.reference.value = "";
            state.aiPolicy = null;
            status.textContent = "Incident mode saved.";
            await loadAudit(true);
          } catch (failure) {
            status.textContent = failure.message;
          } finally {
            submit.disabled = false;
          }
        });
        await loadAudit(true).catch((failure) => { status.textContent = failure.message; });
      } catch (failure) {
        if (container.isConnected) container.textContent = failure.message;
      }
    });
  }

  async function loadWorkspaceSettings(container) {
    const path = `/pilot/deals/${state.deal.deal_id}`;
    const isDiligence = state.deal.transaction_type !== "equity_research";
    container.textContent = "Loading workspace settings…";
    const roleOptions = ["viewer", "analyst", "reviewer"].map((role) =>
      `<option value="${role}">${pretty(role)}</option>`).join("");
    try {
      const [members, modelPolicy, reviewPolicy] = await Promise.all([
        api(`${path}/memberships`),
        isDiligence ? api(`${path}/model-policy`) : null,
        isDiligence ? api(`${path}/review-policy`) : null,
      ]);
      if (!container.isConnected) return;
      container.innerHTML = `
        <h3>Deal members</h3>
        <details>
          <summary>Create a deal account</summary>
          <form id="provision-member-form">
            <div class="field-grid">
              <label>New member name<input name="display_name" maxlength="100" required></label>
              <label>New member email<input name="email" type="email" maxlength="254" required></label>
              <label>New member role<select name="role">${roleOptions}</select></label>
            </div>
            <label class="permission-check"><input name="can_export" type="checkbox"> Allow report exports</label>
            <button type="submit" class="button button-secondary">Create and assign account</button>
          </form>
        </details>
        <div data-new-member-credential hidden role="status"></div>
        <form id="deal-member-form">
          <div class="field-grid">
            <label>Existing account email<input name="email" type="email" required maxlength="254"></label>
            <label>Deal role<select name="role">${roleOptions}</select></label>
          </div>
          <label class="permission-check"><input name="can_export" type="checkbox"> Allow report exports</label>
          <button type="submit" class="button button-secondary">Save member access</button>
        </form>
        <div class="review-list">${members.map((member, index) => `
          <div class="review-row">
            <span>${escapeHtml(member.email)} · ${escapeHtml(pretty(member.role))} · ${member.can_export ? "Can export" : "Exports restricted"}</span>
            <span><button type="button" class="button button-secondary" data-edit-member="${index}">Edit</button>
              <button type="button" class="button button-secondary" data-remove-member="${index}">Revoke access</button></span>
          </div>`).join("")}</div>
        ${modelPolicy ? `<h3>Approved model builds</h3>
          <p>Approve exact builds for this deal. With an empty list, cited drafting is disabled and source excerpts stay available.</p>
          <form id="deal-model-policy">${modelPolicy.qualified.map((model, index) => `
            <label class="permission-check"><input type="checkbox" name="model" value="${index}" ${modelPolicy.approved.some(
              (row) => row.name === model.name && row.digest === model.digest) ? "checked" : ""}>
              ${escapeHtml(model.name)} · <code>${escapeHtml(model.digest.slice(0, 12))}</code></label>`).join("")
              || '<p class="muted">No local build is qualified on this deployment.</p>'}
            <button type="submit" class="button button-secondary">Save approved models</button>
          </form>` : ""}
        ${reviewPolicy ? `<h3>Review and release</h3>
          <form id="deal-review-policy">
            <label>Review layout<select name="layout">
              <option value="individual" ${reviewPolicy.layout === "individual" ? "selected" : ""}>Individual decisions</option>
              <option value="demo_grouped" ${reviewPolicy.layout === "demo_grouped" ? "selected" : ""}>Grouped demo decisions</option>
            </select></label>
            <label class="permission-check"><input type="checkbox" name="allow_information_exceptions" ${reviewPolicy.allow_information_exceptions ? "checked" : ""}>
              Allow reviewers to accept a release exception and own the follow-up</label>
            <p>When exceptions are disabled, missing blocking evidence must be supplied and reassessed before release.</p>
            <button type="submit" class="button button-secondary">Save review policy</button>
          </form>` : ""}<p class="form-error" role="status"></p>`;
      const change = async (button, request) => {
        button.disabled = true;
        try {
          await request();
          await loadWorkspaceSettings(container);
        } catch (failure) {
          container.querySelector("[role=status]").textContent = failure.message;
        } finally {
          button.disabled = false;
        }
      };
      const provision = container.querySelector("#provision-member-form");
      provision.addEventListener("submit", async (event) => {
        event.preventDefault();
        const fields = new FormData(provision);
        const button = provision.querySelector("button");
        button.disabled = true;
        try {
          const member = await api(`${path}/memberships`, {
            method: "POST",
            body: JSON.stringify({ display_name: fields.get("display_name"), email: fields.get("email"),
              role: fields.get("role"), can_export: fields.has("can_export") }),
          });
          if (!container.isConnected) return;
          const output = container.querySelector("[data-new-member-credential]");
          if (!output) return;
          const secret = document.createElement("code");
          secret.textContent = member.initial_password;
          output.textContent = `Account created for ${member.email}. Share this password through your approved secure channel. It is shown once. `;
          output.append(secret);
          output.hidden = false;
          provision.reset();
        } catch (failure) {
          const output = container.querySelector("[data-new-member-credential]");
          if (output) { output.textContent = failure.message; output.hidden = false; }
        } finally {
          button.disabled = false;
        }
      });
      const form = container.querySelector("#deal-member-form");
      form.addEventListener("submit", (event) => {
        event.preventDefault();
        const fields = new FormData(form);
        change(form.querySelector("button"), () => api(`${path}/memberships`, {
          method: "PUT",
          body: JSON.stringify({ email: fields.get("email"), role: fields.get("role"), can_export: fields.has("can_export") }),
        }));
      });
      container.querySelectorAll("[data-edit-member]").forEach((button) => button.addEventListener("click", () => {
        const member = members[Number(button.dataset.editMember)];
        form.elements.email.value = member.email;
        form.elements.role.value = member.role;
        form.elements.can_export.checked = member.can_export;
        form.elements.email.focus();
      }));
      container.querySelectorAll("[data-remove-member]").forEach((button) => button.addEventListener("click", () => {
        const member = members[Number(button.dataset.removeMember)];
        change(button, () => api(`${path}/memberships/${encodeURIComponent(member.user_id)}`, { method: "DELETE" }));
      }));
      container.querySelector("#deal-review-policy")?.addEventListener("submit", (event) => {
        event.preventDefault();
        const form = event.currentTarget;
        const data = new FormData(form);
        change(form.querySelector("button"), () => api(`${path}/review-policy`, {
          method: "PUT",
          body: JSON.stringify({ layout: data.get("layout"), allow_information_exceptions: data.has("allow_information_exceptions") }),
        }));
      });
      container.querySelector("#deal-model-policy")?.addEventListener("submit", (event) => {
        event.preventDefault();
        const form = event.currentTarget;
        const models = new FormData(form).getAll("model").map((index) => modelPolicy.qualified[Number(index)]);
        change(form.querySelector("button"), () => api(`${path}/model-policy`, { method: "PUT", body: JSON.stringify({ models }) }));
      });
    } catch (failure) {
      if (container.isConnected) container.textContent = failure.message;
    }
  }

  async function renderDocuments() {
    const revision = viewRevision;
    setHeading(`${state.deal.transaction_type === "equity_research" ? "Equity" : "Deals"} / ${state.deal.name}`, "Documents");
    const dealId = state.deal.deal_id;
    pageContent.innerHTML = loading("Loading the encrypted document inventory…");
    let documents;
    try {
      documents = await api(`/pilot/deals/${dealId}/documents`);
    } catch (failure) {
      if (revision === viewRevision) {
        pageContent.innerHTML = `<p class="form-error">${escapeHtml(failure.message)}</p>`;
      }
      return;
    }
    if (revision !== viewRevision) return;
    state.documents = documents;
    const indexed = state.documents.filter((item) => item.status === "indexed").length;
    const exceptions = state.documents.filter((item) => ["partial", "failed"].includes(item.status)).length;
    const isEquity = state.deal.transaction_type === "equity_research";
    const rows = state.documents.length
      ? `<div class="document-list">${state.documents.map(documentRow).join("")}</div>`
      : empty("▤", "No pilot documents uploaded", "Upload supported PDF, XLSX, CSV, TXT, Markdown, or HTML files. Each file is validated, screened, encrypted, parsed, and retained with a visible status.");
    pageContent.innerHTML = `
      <div class="page-heading"><div><h2>${isEquity ? "Public document library" : "Virtual data room"}</h2><p>${isEquity ? "Encrypted document inventory and processing status." : "Add files here and check their status before opening Analysis."}</p></div><div><button class="button button-primary" id="choose-documents" type="button">Upload documents</button><input id="document-upload" type="file" multiple hidden accept=".pdf,.docx,.xlsx,.csv,.txt,.md,.markdown,.html,.htm" /></div></div>
      <div class="stats">${stat("Uploaded", state.documents.length)}${stat("Indexed", indexed)}${stat("Exceptions", exceptions)}${stat("Maximum file", "50 MB")}</div>
      <p id="upload-progress" class="muted" aria-live="polite"></p>
      ${rows}`;
    const input = document.querySelector("#document-upload");
    const choose = document.querySelector("#choose-documents");
    choose.disabled = !state.permissions.can_upload || uploadingDeals.has(dealId);
    choose.addEventListener("click", () => input.click());
    input.addEventListener("change", uploadDocuments);
  }

  async function uploadDocuments(event) {
    const input = event.currentTarget;
    const files = Array.from(input.files || []);
    if (!files.length) return;
    const dealId = state.deal.deal_id;
    if (uploadingDeals.has(dealId)) return;
    const token = state.token;
    const isEquity = state.deal.transaction_type === "equity_research";
    const batchId = `batch-${crypto.randomUUID()}`;
    const progress = document.querySelector("#upload-progress");
    uploadingDeals.add(dealId);
    document.querySelector("#choose-documents").disabled = true;
    let accepted = 0;
    const failures = [];
    let currentFile = "";
    const stopWatching = watchDealWork(dealId, token, (work) => {
      if (!currentFile) return;
      progress.textContent = work.running === "upload" && !work.uploads_waiting
        ? `Processing ${currentFile}` : `Waiting to process ${currentFile}`;
    });
    for (const [index, file] of files.entries()) {
      currentFile = `${index + 1} of ${files.length}: ${file.name}`;
      progress.textContent = `Waiting to process ${currentFile}`;
      try {
        const response = await submitUpload(dealId, token, batchId, file);
        const body = await response.json().catch(() => ({}));
        if (!response.ok) {
          const detail = typeof body.detail === "object" ? body.detail.message : body.detail;
          throw new Error(detail || "Upload failed.");
        }
        if (!["indexed", "partial"].includes(body.status)) {
          throw new Error("The file was stored but no readable evidence was indexed.");
        }
        accepted += 1;
      } catch (failure) {
        failures.push(`${file.name}: ${failure.message}`);
      }
    }
    stopWatching();
    uploadingDeals.delete(dealId);
    if (state.deal?.deal_id !== dealId || state.token !== token) return;
    state.equityBrief = null;
    toast(`${accepted} of ${files.length} documents indexed${failures.length ? `; ${failures.length} need attention` : ""}.`, Boolean(failures.length));
    if (document.querySelector('[data-route="analysis"].is-active')) {
      await renderAnalysis();
      return;
    }
    if (!document.querySelector('[data-route="documents"].is-active')) return;
    await renderDocuments();
    const summary = document.querySelector("#upload-progress");
    if (summary && state.deal?.deal_id === dealId) {
      const nextStep = !isEquity && accepted ? " Open Analysis when you’re ready to run diligence." : "";
      summary.textContent = failures.length
        ? failures.join(" · ") + nextStep
        : `${accepted} files ready.${nextStep}`;
    }
  }

  async function submitUpload(dealId, token, batchId, file) {
    const headers = {
      Authorization: `Bearer ${token}`,
      "Content-Type": file.type || "application/octet-stream",
      "X-Filename": encodeURIComponent(file.name),
      "X-Upload-Batch": batchId,
      "X-Upload-Request-Id": crypto.randomUUID(),
    };
    for (let attempt = 0; ; attempt += 1) {
      if (state.token !== token) throw new Error("Sign in again to continue uploading.");
      try {
        const response = await fetch(`/pilot/deals/${dealId}/documents`, {
          method: "POST", headers, body: file,
        });
        if (response.status !== 503 || attempt >= 2) return response;
      } catch (failure) {
        if (!(failure instanceof TypeError) || attempt >= 2) throw failure;
      }
      await new Promise((resolve) => setTimeout(resolve, 2000 * (attempt + 1)));
    }
  }

  function watchDealWork(dealId, token, update) {
    let active = true;
    let checking = false;
    const timer = setInterval(async () => {
      if (checking || state.token !== token || state.deal?.deal_id !== dealId) return;
      checking = true;
      try {
        const work = await api(`/pilot/deals/${dealId}/work-status`);
        if (active && state.token === token && state.deal?.deal_id === dealId) update(work);
      } catch {
        // The upload or analysis request handles its own outcome.
      } finally {
        checking = false;
      }
    }, 1000);
    return () => { active = false; clearInterval(timer); };
  }

  function documentRow(item) {
    const issues = [...(item.warnings || []), ...(item.issues || []).map((issue) => issue.message)];
    const details = [
      item.document_type ? pretty(item.document_type) : "Classification unavailable",
      `${formatBytes(item.size_bytes)}`,
      item.page_count ? `${item.page_count} pages` : null,
      item.chunk_count != null ? `${item.chunk_count} chunks` : null,
      item.table_row_count ? `${item.table_row_count} table rows` : null,
    ].filter(Boolean).join(" · ");
    return `<article class="document-row">
      <div><h3>${escapeHtml(item.filename)}</h3><p>${escapeHtml(details)}</p>${issues.length ? `<small>${escapeHtml(issues.join(" · "))}</small>` : ""}</div>
      ${status(item.status)}
    </article>`;
  }

  async function renderEquity() {
    const revision = viewRevision;
    const dealId = state.deal.deal_id;
    setHeading(`Equity / ${state.deal.name}`, "Equity research");
    pageContent.innerHTML = loading("Reviewing indexed public documents…");
    try {
      const brief = await api(`/pilot/deals/${dealId}/equity-research/brief`);
      if (revision !== viewRevision) return;
      state.equityBrief = brief;
    } catch (failure) {
      if (revision === viewRevision) pageContent.innerHTML = `<p class="form-error">${escapeHtml(failure.message)}</p>`;
      return;
    }
    const brief = state.equityBrief;
    const gaps = brief.sections.filter((section) => section.status === "evidence_gap").length;
    pageContent.innerHTML = `
      <div class="page-heading"><div><h2>${escapeHtml(brief.company)}</h2><p>Source-linked research working paper · workspace as of ${escapeHtml(brief.as_of_date)}</p></div>
        ${state.permissions.can_export ? `<button id="equity-export" class="button button-secondary" type="button" ${brief.document_count ? "" : "disabled"}>Download working paper</button>` : ""}</div>
      <div class="stats">${stat("Indexed sources", brief.document_count)}${stat("Evidence chunks", brief.chunk_count)}${stat("Topics", brief.sections.length)}${stat("Evidence gaps", gaps)}</div>
      <section class="panel"><p class="warning-box">Evidence matches are leads for analyst verification. No live market prices, automated valuation, target price, or buy/sell rating.</p>
        <p class="muted">Upload annual reports, quarterly results, earnings releases, and investor materials for this company. Check company identity and reporting periods in every source.</p>
        <button class="button button-secondary" data-action="documents" type="button">Manage documents</button></section>
      <section class="panel"><h3>Ask your documents</h3><form id="equity-search-form" class="research-search"><input name="question" required maxlength="500" placeholder="For example: How did revenue change?" aria-label="Research question" /><button class="button button-primary" type="submit">Find evidence</button></form><div id="equity-search-results" aria-live="polite"></div></section>
      <section class="panel"><h3>Valuation scenario</h3><p class="muted">Enter analyst-supplied figures to inspect deterministic calculations. Amounts and diluted shares are in millions. Confirm every input against a source before use.</p>
        <form id="equity-scenario-form"><div class="field-grid">
          <label>Reporting period<input name="period" required maxlength="80" placeholder="FY2025 or LTM Sep 2026" /></label>
          <label>Share price (${escapeHtml(state.deal.reporting_currency)} per share)<input name="share_price" type="number" min="0.000001" step="any" required /></label>
          <label>Diluted shares (millions)<input name="diluted_shares_millions" type="number" min="0.000001" step="any" required /></label>
          <label>Debt (millions)<input name="debt_millions" type="number" min="0" step="any" /></label>
          <label>Cash (millions)<input name="cash_millions" type="number" min="0" step="any" /></label>
          <label>Revenue (millions)<input name="revenue_millions" type="number" step="any" /></label>
          <label>EBITDA (millions)<input name="ebitda_millions" type="number" step="any" /></label>
          <label>Net income (millions)<input name="net_income_millions" type="number" step="any" /></label>
          <label>Operating cash flow (millions)<input name="operating_cash_flow_millions" type="number" step="any" /></label>
          <label>Capital expenditure (millions)<input name="capex_millions" type="number" min="0" step="any" /></label>
        </div><button class="button button-primary" type="submit">Calculate scenario</button></form><div id="equity-scenario-results" aria-live="polite"></div></section>
      ${brief.sections.map((section) => `<section class="panel research-topic"><div class="page-heading"><div><h3>${escapeHtml(section.title)}</h3><p>${escapeHtml(section.question)}</p></div>${status(section.status)}</div>${section.evidence.length ? researchEvidence(section.evidence) : '<p class="warning-box">Evidence gap: no matching excerpt found. Add a relevant source or investigate manually.</p>'}</section>`).join("")}
      <section class="panel"><h3>Method and limits</h3><p class="muted">${escapeHtml(brief.method)}</p><ul>${brief.limitations.map((item) => `<li>${escapeHtml(item)}</li>`).join("")}</ul></section>`;
    document.querySelector("#equity-search-form").addEventListener("submit", searchEquity);
    document.querySelector("#equity-scenario-form").addEventListener("submit", calculateEquityScenario);
    document.querySelector("#equity-export")?.addEventListener("click", exportEquity);
    bindRouteButtons();
  }

  function researchEvidence(items) {
    return `<div class="research-evidence">${items.map((item) => {
      const location = [item.pages?.length ? `page ${item.pages.join(", ")}` : null, item.sheet_name ? `sheet ${item.sheet_name}` : null, item.cell_range, item.section].filter(Boolean).join(" · ");
      return `<article class="research-source"><strong>${escapeHtml(item.filename)}</strong><small>${escapeHtml(location || "Location unavailable")} · ${escapeHtml(item.chunk_id)}</small><blockquote>${escapeHtml(item.text)}</blockquote></article>`;
    }).join("")}</div>`;
  }

  async function searchEquity(event) {
    event.preventDefault();
    const form = event.currentTarget;
    const results = document.querySelector("#equity-search-results");
    setBusy(form, true);
    results.innerHTML = loading("Searching indexed evidence…");
    try {
      const found = await api(`/pilot/deals/${state.deal.deal_id}/equity-research/search`, {
        method: "POST", body: JSON.stringify({ question: form.question.value }),
      });
      results.innerHTML = `<p class="muted">${escapeHtml(found.warning)}</p>${researchEvidence(found.evidence)}`;
    } catch (failure) {
      results.innerHTML = `<p class="form-error">${escapeHtml(failure.message)}</p>`;
    } finally { setBusy(form, false); }
  }

  async function calculateEquityScenario(event) {
    event.preventDefault();
    const form = event.currentTarget;
    const results = document.querySelector("#equity-scenario-results");
    const fields = new FormData(form);
    const payload = { currency: state.deal.reporting_currency };
    for (const [key, value] of fields.entries()) payload[key] = value === "" ? null : value;
    setBusy(form, true);
    try {
      const scenario = await api(`/pilot/deals/${state.deal.deal_id}/equity-research/scenario`, {
        method: "POST", body: JSON.stringify(payload),
      });
      results.innerHTML = `<p class="warning-box">${escapeHtml(scenario.basis)} ${escapeHtml(scenario.warning)}</p>
        <div class="financial-grid">${scenario.calculations.map((item) => `<div class="financial-value"><span>${escapeHtml(item.label)}</span><strong>${escapeHtml(item.value)} ${escapeHtml(item.unit)}</strong><small>${escapeHtml(item.formula)}</small></div>`).join("")}</div>
        ${scenario.gaps.length ? `<p class="muted"><strong>Uncalculated:</strong> ${scenario.gaps.map(escapeHtml).join(" ")}</p>` : ""}`;
    } catch (failure) { results.innerHTML = `<p class="form-error">${escapeHtml(failure.message)}</p>`; }
    finally { setBusy(form, false); }
  }

  async function exportEquity(event) {
    const button = event.currentTarget;
    button.disabled = true;
    try {
      const response = await fetch(`/pilot/deals/${state.deal.deal_id}/equity-research/export.md`, { headers: { Authorization: `Bearer ${state.token}` } });
      if (!response.ok) throw new Error("Working paper could not be downloaded.");
      const blob = await response.blob();
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = "equity-evidence-working-paper.md";
      link.click();
      URL.revokeObjectURL(url);
      toast("Evidence working paper downloaded.");
    } catch (failure) { toast(failure.message, true); }
    finally { button.disabled = false; }
  }

  async function renderAnalysis(savedAssistance = null) {
    const revision = viewRevision;
    setHeading(`Deals / ${state.deal.name}`, "Analysis");
    const dealId = state.deal.deal_id;
    pageContent.innerHTML = loading("Loading analysis and document status…");
    let documents;
    let assistance;
    try {
      [documents, assistance] = await Promise.all([
        api(`/pilot/deals/${dealId}/documents`),
        savedAssistance ?? api(`/pilot/deals/${dealId}/assistance`).catch(() => ({ configured: false })),
      ]);
    } catch (failure) {
      if (revision === viewRevision) {
        pageContent.innerHTML = `<p class="form-error">${escapeHtml(failure.message)}</p>`;
      }
      return;
    }
    if (revision !== viewRevision) return;
    const readyUploads = documents.filter((item) => ["indexed", "partial"].includes(item.status));
    const hasUploads = readyUploads.length > 0;
    const uploaded = state.run?.source === "uploaded";
    const analyzedDocuments = uploaded ? (state.run.source_documents || []) : [];
    const analyzedIds = new Set(analyzedDocuments.map((item) => item.document_id));
    const currentRun = uploaded && analyzedIds.size === readyUploads.length
      && readyUploads.every((item) => analyzedIds.has(item.document_id));
    const uploading = uploadingDeals.has(dealId);
    const analyzing = analyzingDeals.has(dealId);
    const canUseDemo = !uploading && documents.length === 0;
    let action = "";
    if (uploading) {
      action = '<button class="button button-primary" type="button" disabled>Uploading documents…</button>';
    } else if ((currentRun || canUseDemo) && state.run?.review_required) {
      action = '<button class="button button-primary" type="button" data-route-target="review">Open review queue</button>';
    } else if ((currentRun || canUseDemo) && state.run?.report_available) {
      action = '<button class="button button-primary" type="button" data-route-target="report">Open report</button>';
    } else if (!hasUploads) {
      action = '<button class="button button-primary" type="button" data-route-target="documents">Open documents</button>';
    }
    const questionForm = state.permissions.can_analyze && !uploading && (hasUploads || canUseDemo)
      ? renderQuestionForm(hasUploads ? "uploaded" : "demo", analyzing)
      : "";
    const sourceNames = uploaded ? (state.run.source_documents || []).map((item) =>
      `<li>${escapeHtml(item.filename)}</li>`).join("") : "";
    const body = state.run
      ? `<section class="panel analysis-run"><div class="page-heading"><div><h2>Run ${escapeHtml(state.run.run_id.slice(-8))}</h2><p>${uploaded ? "Uploaded documents" : "Bundled synthetic data room"}</p></div>${status(state.run.status)}</div>
          <div class="review-list run-checks">
            ${progress("VDR ingestion", true, `${state.run.document_count} documents`)}
            ${progress("Hybrid evidence retrieval", true, "Evidence retained with provenance")}
            ${progress("Financial diligence", Boolean(state.run.financial), uploaded ? "Available reported revenue and EBITDA checked" : state.run.financial ? "Calculations complete" : "Unavailable")}
            ${progress("Specialist investigation", state.run.finding_count > 0, `${state.run.finding_count} findings`) }
            ${progress("Human review", !state.run.review_required, state.run.review_required ? "Open the review queue" : "Complete")}
          </div>${sourceNames ? `<details><summary>Files used in this run</summary><ul>${sourceNames}</ul></details>` : ""}
          ${renderRerunChanges(state.run.rerun)}
          ${renderRunRules(state.run)}
          ${renderQuestionResults(state.run.question_results || [], assistance.configured && state.permissions.can_analyze)}
          ${[...(state.run.errors || []), ...(state.run.warnings || [])].map((item) => `<p class="muted">${escapeHtml(item)}</p>`).join("")}</section>`
      : empty("◎", hasUploads ? "Ready for analysis" : "No analysis yet",
          hasUploads ? "Run diligence using the documents already in this workspace." : "Add documents to start an uploaded analysis.");
    pageContent.innerHTML = `<div class="page-heading"><div><h2>Diligence workflow</h2><p>Traceable processing from evidence to human-reviewed report.</p></div>
      ${action}</div>${renderLocalModelSettings(state.permissions.can_analyze ? assistance.local : null)}${state.run ? body + questionForm : questionForm + body}`;
    pageContent.querySelector("[data-route-target]")?.addEventListener("click", (event) => route(event.currentTarget.dataset.routeTarget));
    pageContent.querySelector("#diligence-questions")?.addEventListener("submit", startRun);
    pageContent.querySelector("#local-model-settings")?.addEventListener("submit", async (event) => {
      event.preventDefault();
      const form = event.currentTarget;
      const choice = new FormData(form).get("model");
      const [mode, name = ""] = String(choice).split("|");
      const button = form.querySelector("button");
      const output = form.querySelector("[role=status]");
      button.disabled = true;
      output.textContent = "Checking model settings…";
      try {
        const saved = await api(`/pilot/deals/${dealId}/assistance`, {
          method: "PUT", body: JSON.stringify({ mode, name }),
        });
        if (revision === viewRevision) await renderAnalysis(saved);
      } catch (failure) {
        output.textContent = failure.message;
      } finally {
        button.disabled = false;
      }
    });
    pageContent.querySelectorAll("[data-question-answer]").forEach((button) =>
      button.addEventListener("click", requestQuestionAnswer));
    pageContent.querySelector("#previous-report")?.addEventListener("click", (event) =>
      downloadExport("report.pdf", event.currentTarget, state.run.rerun.previous_run_id));
  }

  function renderLocalModelSettings(config) {
    if (!config) return "";
    const option = (value, label, selected) =>
      `<option value="${escapeHtml(value)}" ${selected ? "selected" : ""}>${escapeHtml(label)}</option>`;
    const available = config.models.some((model) => model.name === config.name);
    return `<form id="local-model-settings" class="panel">
      <h3>Local answer model</h3>
      <p>${escapeHtml(config.selected ? `Selected · ${config.selected}` : config.reason)}</p>
      <label>Model<select name="model">
        ${option("auto", "Auto (recommended)", config.mode === "auto")}
        ${option("off", "Off", config.mode === "off")}
        ${config.models.map((model) => option(`manual|${model.name}`, model.name,
          config.mode === "manual" && config.name === model.name)).join("")}
        ${config.mode === "manual" && !available
          ? option(`manual|${config.name}`, `${config.name} (unavailable)`, true) : ""}
      </select></label>
      <button type="submit" class="button button-secondary">Save model preference</button>
      <p role="status"></p>
    </form>`;
  }

  function renderQuestionForm(source, analyzing) {
    const fields = Object.entries(questionWorkstreams).map(([workstream, label]) => {
      const previous = (state.run?.questions || []).filter((item) => item.workstream === workstream)
        .map((item) => item.text).join("\n");
      return `<label>${label} questions<textarea name="${workstream}" rows="4">${escapeHtml(previous)}</textarea></label>`;
    }).join("");
    return `<form id="diligence-questions" class="panel" data-source="${source}">
      <h3>Diligence questions</h3>
      <p>Enter one question per line in the relevant workstream. Leave any workstream blank.</p>
      ${source === "demo" ? '<p>This run uses the bundled synthetic data room. Open Documents to use your own files.</p>' : ""}
      ${state.run ? "<p>A new run can reuse evidence for unchanged questions. You can compare its findings with the previous run.</p>" : ""}
      <fieldset ${analyzing ? "disabled" : ""}>
        <div class="field-grid">${fields}</div>
        <p class="form-error" role="alert" hidden></p>
        <button class="button button-primary" type="submit">${analyzing ? "Analyzing…" : source === "demo" ? "Run demo analysis" : state.run ? "Run new analysis" : "Run analysis"}</button>
      </fieldset>
    </form>`;
  }

  function renderRerunChanges(rerun) {
    if (!rerun) return "";
    const removed = rerun.removed_questions.map((question) =>
      `<li>${escapeHtml(questionWorkstreams[question.workstream])} · ${escapeHtml(question.text)}</li>`).join("");
    const changes = rerun.finding_changes.map((finding) =>
      `<li>${escapeHtml(pretty(finding.change))} · ${escapeHtml(finding.title)}</li>`).join("");
    return `<section class="question-results"><h3>What changed since the last run?</h3>
      <p>${rerun.searched_count} ${rerun.searched_count === 1 ? "question" : "questions"} searched · ${rerun.reused_count} reused · ${rerun.removed_questions.length} removed</p>
      ${removed ? `<details><summary>Removed questions</summary><ul>${removed}</ul></details>` : ""}
      ${changes ? `<details><summary>Finding changes</summary><ul>${changes}</ul></details>` : "<p>No finding changes.</p>"}
      ${rerun.previous_report_available && state.permissions.can_export ? '<button type="button" class="button button-secondary" id="previous-report">Download previous report</button>' : ""}
    </section>`;
  }

  function renderQuestionResults(results, assistanceEnabled) {
    if (!results.length) return "";
    return `<section class="question-results" id="question-evidence"><h3>Evidence by question</h3>
      <p>Open a question to inspect the retrieved excerpts and source locations.</p>
      ${assistanceEnabled ? "" : '<p class="muted">Answer drafting is awaiting a model provider.</p>'}
      ${results.map((result, index) => `<details>
        <summary class="question-row"><span><strong class="workstream-label">${escapeHtml(questionWorkstreams[result.workstream])}</strong>
          <span class="question-title">${escapeHtml(result.text)}</span></span>
          <span class="question-meta">${result.matches.length} matches · ${result.reused ? "Reused evidence" : "New search"}</span></summary>
        ${assistanceEnabled ? `<button type="button" class="button button-secondary" data-question-answer="${index}">Draft cited answer</button>
          <div class="question-answer" aria-live="polite"></div>` : ""}
        ${result.warnings.map((warning) => `<p class="muted">${escapeHtml(warning)}</p>`).join("")}
        ${result.matches.map((match) => `<blockquote><strong>${escapeHtml(match.filename)}</strong>
          <small>${escapeHtml(match.locator)}</small><p>${escapeHtml(match.excerpt)}</p></blockquote>`).join("")}
      </details>`).join("")}</section>`;
  }

  async function requestQuestionAnswer(event) {
    const button = event.currentTarget;
    const output = button.nextElementSibling;
    const path = `/pilot/deals/${state.deal.deal_id}/runs/${state.run.run_id}/questions/${button.dataset.questionAnswer}/answer`;
    button.disabled = true;
    output.innerHTML = '<p class="draft-progress"><span class="spinner" aria-hidden="true"></span>Preparing cited answer… <small>The first draft can take longer while the local model loads.</small></p>';
    try {
      const answer = await api(path, { method: "POST" });
      const label = { answered: "Draft answer", conflicting: "Conflicting evidence", review_required: "Review amendment", insufficient: "Insufficient evidence" }[answer.status];
      const attribution = answer.model
        ? `<p class="muted">${escapeHtml(answer.model.name)} · ${escapeHtml(answer.model.digest.slice(0, 12))}</p>` : "";
      output.innerHTML = `<h4>${escapeHtml(label)}</h4>${answer.reason ? `<p>${escapeHtml(answer.reason)}</p>` : ""}${attribution}${answer.points.map((point) => `${answer.model || answer.method === "evidence_check" ? "" : `<p>${escapeHtml(point.text)}</p>`}
        ${point.citations.map((citation) => `<blockquote><strong>${escapeHtml(citation.filename)}</strong>
          <small>${escapeHtml(citation.locator)}</small><p>${escapeHtml(citation.quote)}</p></blockquote>`).join("")}`).join("")}`;
    } catch (failure) {
      output.textContent = failure.message;
    } finally {
      button.disabled = false;
    }
  }

  async function startRun(event) {
    event.preventDefault();
    const form = event.currentTarget;
    const dealId = state.deal.deal_id;
    if (analyzingDeals.has(dealId)) return;
    const fields = new FormData(form);
    const questions = Object.keys(questionWorkstreams).flatMap((workstream) =>
      String(fields.get(workstream) || "").split("\n").map((line) => line.trim()).filter(Boolean)
        .map((text) => ({ workstream, text })));
    const error = form.querySelector(".form-error");
    const message = !questions.length ? "Add at least one diligence question." :
      questions.some(({ text }) => [...text].length > 500) ? "Keep each question to 500 characters or fewer." : "";
    error.hidden = !message;
    error.textContent = message;
    if (message) return;
    form.querySelector("fieldset").disabled = true;
    analyzingDeals.add(dealId);
    let completed = false;
    try {
      completed = await runAnalysis(form.dataset.source, dealId, questions);
    } finally {
      analyzingDeals.delete(dealId);
      form.querySelector("fieldset").disabled = false;
      const activeForm = pageContent.querySelector("#diligence-questions");
      if (state.deal?.deal_id === dealId && document.querySelector('[data-route="analysis"].is-active')
        && (completed || (activeForm && activeForm !== form))) void renderAnalysis();
    }
  }

  async function runAnalysis(source, dealId, questions) {
    const token = state.token;
    const pending = document.createElement("div");
    pending.innerHTML = loading("Waiting to start analysis…");
    pageContent.append(pending);
    const stopWatching = watchDealWork(dealId, token, (work) => {
      if (work.running !== "analysis") return;
      pending.innerHTML = loading(source === "uploaded"
        ? "Analyzing files from this workspace…" : "Analyzing the bundled synthetic data room…");
    });
    try {
      const run = await api(`/pilot/deals/${dealId}/runs?source=${source}`, {
        method: "POST",
        body: JSON.stringify({ questions }),
      });
      if (state.deal?.deal_id !== dealId || state.token !== token) return false;
      state.run = run;
      state.reviewHistory = null;
      state.report = null;
      toast(run.review_required ? "Analysis is ready for human review." :
        run.status === "failed" ? "The analysis could not finish." : "Analysis finished.", run.status === "failed");
      return true;
    } catch (failure) {
      toast(failure.message, true);
      return false;
    } finally {
      stopWatching();
      pending.remove();
    }
  }

  function renderFindings() {
    setHeading(`Deals / ${state.deal.name}`, "Findings");
    pageContent.innerHTML = `
      <div class="page-heading"><div><h2>Evidence-linked findings</h2><p>Expand any finding to inspect its source excerpts and support status.</p></div>${state.run ? status(state.run.status) : ""}</div>
      ${state.run ? '<button class="button button-secondary" type="button" data-action="tracker">Open diligence tracker</button>' : ""}
      ${state.run ? findingList(state.run.findings) : empty("!", "No findings yet", "Start an analysis run before reviewing findings.", "Open analysis", "analysis")}`;
    bindRouteButtons();
  }

  async function renderDealBrief() {
    const revision = viewRevision;
    const deal = state.deal;
    setHeading(`Deals / ${deal.name}`, "Deal brief");
    pageContent.innerHTML = loading("Loading the deal brief…");
    let brief;
    try { brief = await api(`/pilot/deals/${deal.deal_id}/brief`); }
    catch (failure) {
      if (revision === viewRevision) pageContent.innerHTML = `<p class="form-error">${escapeHtml(failure.message)}</p>`;
      return;
    }
    if (revision !== viewRevision) return;
    const e = escapeHtml;
    const list = (items, format, emptyText) => items.length
      ? `<ul class="brief-list">${items.map((item) => `<li>${format(item)}</li>`).join("")}</ul>`
      : `<p class="muted">${e(emptyText)}</p>`;
    const panel = (title, body) => `<section class="panel tracker-card"><h3>${title}</h3>${body}</section>`;
    const owner = (item) => item.owner_available
      ? e(item.owner_name) : item.owner_name ? `${e(item.owner_name)} · Reassign` : "Unassigned";
    const finding = (item) => `<strong>${e(item.title)}</strong>
      <span class="muted"> · ${e(pretty(item.severity))} severity · ${e(pretty(item.review_status))} · ${e(pretty(item.support))}</span>
      <p>${e(item.description)}</p>
      ${item.citations.length ? `<details><summary>Source citations</summary>${list(item.citations, (source) =>
        `${e(source.filename || source.document_id || "Source")} · ${e(source.locator)}`, "")}</details>` : ""}`;
    const request = (item) => `<strong>${e(item.title)}</strong>
      <span class="muted"> · ${owner(item)}${item.due_date ? ` · Due ${e(item.due_date)}` : ""}</span>
      <p>${e(pretty(item.status))} · ${e(item.reason)}${item.document_name ? ` · Evidence: ${e(item.document_name)}` : ""}</p>`;
    const action = (item) => `<strong>${e(item.action)}</strong>
      <span class="muted"> · ${owner(item)} · ${e(pretty(item.category))}</span>
      <p>${e(item.finding_title)}${item.from_earlier_run ? " · Based on an earlier run" : ""}</p>
      <p>${e(item.rationale)}</p>`;
    const comparison = brief.comparison;
    const changes = comparison ? `
      ${list(comparison.added_documents, (name) => `New source · ${e(name)}`, "No new source files.")}
      ${list(comparison.removed_documents, (name) => `Removed source · ${e(name)}`, "No source files removed.")}
      ${list(comparison.finding_changes, (item) => `${e(pretty(item.change))} · ${e(item.title)}`, "No finding changes detected.")}
      <details><summary>Tracker updates since the previous run started</summary>
        ${list(comparison.tracker_updates, (item) =>
          `${e(item.title)} · ${e(pretty(item.status))}${item.owner_name ? ` · ${e(item.owner_name)}` : ""}`,
        "No tracker updates in this period.")}</details>` :
      '<p class="muted">A comparable earlier run is needed to show changes.</p>';
    pageContent.innerHTML = `
      <div class="page-heading"><div><h2>Deal decision brief</h2>
        <p>${e(deal.name)} · ${e(deal.target_name)} · ${brief.run_id
          ? (brief.report_available ? "Reviewed report available" : `Report pending · ${e(pretty(brief.run_status))}`)
          : "Analysis has not run"}</p></div></div>
      <div class="rule-buttons">
        <button class="button button-secondary" type="button" data-action="tracker">Open diligence tracker</button>
        ${brief.report_available ? '<button class="button button-secondary" type="button" data-action="report">Open reviewed report</button>' :
          '<button class="button button-secondary" type="button" data-action="analysis">Open analysis</button>'}
      </div>
      ${panel("Material findings", list(brief.findings, finding, "No material findings in the latest run."))}
      ${panel("Open requests", list(brief.open_requests, request, "No outstanding requests."))}
      ${panel("Agreed actions", list(brief.agreed_actions, action, "No agreed deal actions recorded."))}
      ${brief.proposed_actions.length ? panel("Decisions pending", list(brief.proposed_actions, action, "")) : ""}
      ${panel("Changes since the last run", changes)}`;
    bindRouteButtons();
  }

  async function renderTracker() {
    const revision = viewRevision;
    const deal = state.deal;
    const root = `/pilot/deals/${deal.deal_id}`;
    const path = `${root}/tracker`;
    setHeading(`Deals / ${deal.name}`, "Diligence tracker");
    pageContent.innerHTML = loading("Loading the diligence tracker…");
    let tracker, documents;
    try {
      [tracker, documents] = await Promise.all([api(path), api(`${root}/documents`)]);
    } catch (failure) {
      if (revision === viewRevision) pageContent.innerHTML = `<p class="form-error">${escapeHtml(failure.message)}</p>`;
      return;
    }
    if (revision !== viewRevision) return;
    const e = escapeHtml;
    const opts = (choices, current = "") => choices.map(([value, label]) =>
      `<option value="${e(value)}"${value === current ? " selected" : ""}>${e(label)}</option>`).join("");
    const ownerChoices = [["", "Select an owner"], ...tracker.owners.map((item) => [item.id, item.name])];
    const owners = (owner = "") => `<label>Owner<select name="owner_id" required>${opts(ownerChoices, owner)}</select></label>`;
    const due = (value = "") => `<label>Due date<input name="due_date" type="date" required value="${e(value)}"></label>`;
    const area = (label, name, value = "", required = false) =>
      `<label>${e(label)}<textarea name="${name}" maxlength="2400" rows="2"${required ? " required" : ""}>${e(value)}</textarea></label>`;
    const saveButton = (label) => `<button class="button button-primary" type="submit">${e(label)}</button><p class="form-error" role="alert" hidden></p>`;
    const evidenceOptions = [["", "Select a document"], ...documents.filter((item) =>
      ["indexed", "partial"].includes(item.status)).map((item) => [item.document_id, item.filename])];
    const requests = tracker.requests.sort((a, b) =>
      Number(a.status === "resolved") - Number(b.status === "resolved") || a.due_date.localeCompare(b.due_date));
    const impactKinds = [["valuation_assumption", "Valuation assumption"], ["purchase_price", "Purchase price"],
      ["deal_term", "Deal term"], ["closing_action", "Closing action"]];
    const informationItems = state.run?.review_information_items ?? [];
    const approvedFindings = (state.run?.findings ?? []).filter((item) => item.status === "confirmed" && item.evidence.length);
    const rowTitle = (item) => item.title || item.finding_title;
    const history = (kind, item) =>
      `<details data-tracker-history="${kind}/${e(item.id)}"><summary>History</summary><div class="tracker-history"></div></details>`;
    const requestCards = requests.map((item) => {
      const editable = tracker.can_write && (item.status !== "resolved" || tracker.can_review);
      const states = [["open", "Open"], ["response_received", "Response received"]];
      if (tracker.can_review) states.push(["resolved", "Resolved"]);
      return `<article class="panel tracker-card">
        <div class="page-heading"><div><h3>${e(item.title)}</h3><p>${e(item.reason)}</p></div>${status(item.status)}</div>
        <p>${e(questionWorkstreams[item.workstream])} · ${e(item.owner_name)} · Due ${e(item.due_date)}</p>
        ${item.response ? `<p>${e(item.response)}</p>` : ""}
        ${item.document_name ? `<p>Evidence: ${e(item.document_name)}</p>` : ""}
        ${item.review_event_id ? '<p>Reviewer confirmed the attached evidence.</p>' : ""}
        ${editable ? `<details><summary>Update request</summary>
          <form data-tracker-form="requests/${e(item.id)}" data-version="${item.version}">
            <div class="field-grid">${owners(item.owner_id)}${due(item.due_date)}
              <label>Status<select name="status">${opts(states, item.status)}</select></label>
              <label>Evidence document<select name="document_id">${opts(evidenceOptions, item.document_id)}</select></label></div>
            ${area("Seller response or evidence received", "response", item.response ?? "")}
            ${area("Reason for this update", "rationale", "", true)}
            ${item.source_item_id && tracker.can_review ? "<p class=\"muted\">To resolve this request, first confirm the evidence in the Review queue for the relevant run.</p>" : ""}
            ${saveButton("Save request")}
          </form></details>` : ""}
        ${history("requests", item)}
      </article>`;
    }).join("");
    const impactFields = (item = {}) => `<div class="field-grid">${owners(item.owner_id)}
      <label>Impact type<select name="category">${opts(impactKinds, item.category)}</select></label>
      <label>Status<select name="status">${opts([["proposed", "Proposed"], ["decided", "Decided"]], item.status)}</select></label>
      <label>Related request<select name="request_id">${opts([["", "None"], ...requests.map((r) => [r.id, r.title])], item.request_id)}</select></label></div>
      ${area("Proposed action or decision", "action", item.action ?? "", true)}
      ${area("Rationale", "rationale", item.rationale ?? "", true)}`;
    const impactCards = tracker.impacts.map((item) => `<article class="panel tracker-card">
      <div class="page-heading"><div><h3>${e(item.finding_title)}</h3>
        <p>${e(impactKinds.find(([value]) => value === item.category)?.[1])} · ${e(item.owner_name)}</p></div>${status(item.status)}</div>
      <p>${e(item.action)}</p><p class="muted">${e(item.rationale)}</p>
      ${item.source_run_id !== state.run?.run_id ? '<p class="muted">Based on an earlier analysis run.</p>' : ""}
      ${item.request_id ? `<p>Related request: ${e(requests.find((request) => request.id === item.request_id)?.title ?? item.request_id)}</p>` : ""}
      <details data-tracker-finding="${e(item.source_run_id)}" data-finding-id="${e(item.finding_id)}"><summary>Reviewed finding and citations</summary><div></div></details>
      ${tracker.can_review ? `<details><summary>Update impact</summary><form data-tracker-form="impacts/${e(item.id)}" data-version="${item.version}">
        ${impactFields(item)}${saveButton("Save deal impact")}</form></details>` : ""}
      ${history("impacts", item)}</article>`).join("");
    pageContent.innerHTML = `
      <div class="page-heading"><div><h2>Diligence tracker</h2><p>Track outstanding evidence and the deal decisions tied to reviewed findings.</p></div></div>
      <section class="panel tracker-card"><h3>Information requests</h3>
        <p>${requests.filter((item) => item.status !== "resolved").length} outstanding · ${requests.filter((item) => item.status === "resolved").length} resolved</p>
        ${tracker.can_write ? `<details><summary>Add a request</summary><form data-tracker-form="requests">
          ${informationItems.length ? `<label>Request from latest run<select name="source_item_id">${opts([["", "Enter a new request"], ...informationItems.map((item) => [item.item_id, item.title])])}</select></label>` : ""}
          <fieldset data-manual-request><label>Request title<input name="title" maxlength="240" required></label>
            ${area("Why this is needed", "reason", "", true)}
            <label>Workstream<select name="workstream">${opts(Object.entries(questionWorkstreams))}</select></label></fieldset>
          <div class="field-grid">${owners()}${due()}</div>${saveButton("Add request")}</form></details>` : ""}
      </section>
      ${requestCards || '<p class="muted">No requests have been tracked yet.</p>'}
      <section class="panel tracker-card"><h3>Deal impacts</h3>
        ${tracker.can_review && approvedFindings.length ? `<details><summary>Add a deal impact</summary><form data-tracker-form="impacts">
          <label>Approved finding<select name="finding_id" required>${opts([["", "Select a finding"], ...approvedFindings.map((item) => [item.finding_id, item.title])])}</select></label>
          ${impactFields()}${saveButton("Add deal impact")}</form></details>` : tracker.can_review ? '<p>Approve a cited finding before adding a deal impact.</p>' : ""}
      </section>
      ${impactCards || '<p class="muted">No deal impacts have been recorded yet.</p>'}`;
    const sourceRequest = pageContent.querySelector('[name="source_item_id"]');
    if (sourceRequest) sourceRequest.addEventListener("change", () => {
      const manual = pageContent.querySelector("[data-manual-request]");
      manual.hidden = manual.disabled = Boolean(sourceRequest.value);
    });
    pageContent.querySelectorAll("[data-tracker-form]").forEach((form) => {
      form.addEventListener("submit", async (event) => {
        event.preventDefault();
        const target = form.dataset.trackerForm;
        const body = Object.fromEntries([...new FormData(form)].filter(([, value]) => value !== ""));
        if (form.dataset.version) body.version = Number(form.dataset.version);
        if (body.source_item_id || body.finding_id) body.source_run_id = state.run?.run_id;
        if (body.status === "resolved") {
          const current = requests.find((item) => target === `requests/${item.id}`);
          body.review_run_id = current?.review_run_id || state.run?.run_id;
        }
        const button = form.querySelector('button[type="submit"]');
        const error = form.querySelector(".form-error");
        button.disabled = true;
        error.hidden = true;
        try {
          await api(`${path}/${target}`, {
            method: body.version ? "PUT" : "POST", body: JSON.stringify(body),
          });
          if (revision === viewRevision) await renderTracker();
        } catch (failure) {
          error.textContent = failure.message;
          error.hidden = false;
        } finally {
          button.disabled = false;
        }
      });
    });
    pageContent.querySelectorAll("[data-tracker-history], [data-tracker-finding]").forEach((details) => {
      details.addEventListener("toggle", async () => {
        if (!details.open || details.dataset.loaded) return;
        const content = details.querySelector(":scope > div");
        content.textContent = "Loading…";
        try {
          if (details.dataset.trackerHistory) {
            const result = await api(`${path}/${details.dataset.trackerHistory}/history`);
            content.innerHTML = `<ol>${result.revisions.map((item) => `<li>
              <strong>${e(pretty(item.status))}</strong> · ${e(item.owner_name)} · ${e(item.updated_by)} · ${e(new Date(item.updated_at).toLocaleString())}
              ${item.due_date ? `<p>Due ${e(item.due_date)}</p>` : ""}
              ${item.response || item.action ? `<p>${e(item.response || item.action)}</p>` : ""}
              ${item.document_name ? `<p>Evidence: ${e(item.document_name)}</p>` : ""}
              ${item.rationale ? `<p>${e(item.rationale)}</p>` : ""}</li>`).join("")}</ol>`;
          } else {
            const run = await api(`${root}/runs/${details.dataset.trackerFinding}`);
            const finding = run.findings.find((item) => item.finding_id === details.dataset.findingId);
            content.innerHTML = finding ? findingList([finding]) : "<p>Finding unavailable.</p>";
          }
          details.dataset.loaded = "true";
        } catch (failure) {
          content.textContent = failure.message;
        }
      });
    });
  }

  function renderRunRules(run) {
    const policy = run.rule_policy;
    if (!policy || policy.version === 0) return "";
    const results = new Map((run.rule_results || []).map((item) => [item.rule_id, item]));
    return `<details class="question-results"><summary>Deal rules · ${policy.version === 0 ? "Built-in defaults" : `Version ${policy.version}`}</summary>
      <ul>${policy.rules.map((rule) => {
        const result = results.get(rule.rule_id);
        return `<li><strong>${escapeHtml(rule.title)}</strong>${result ? ` · ${escapeHtml(pretty(result.outcome))}<p>${escapeHtml(result.explanation)}</p>` : ""}</li>`;
      }).join("") || "<li>No configurable rules were active.</li>"}</ul></details>`;
  }

  async function renderDealRules() {
    const revision = viewRevision;
    const deal = state.deal;
    setHeading(`Deals / ${deal.name}`, "Rules & Methodology");
    pageContent.innerHTML = loading("Loading deal rules…");
    const path = `/pilot/deals/${deal.deal_id}/rules`;
    let config;
    try { config = await api(path); }
    catch (failure) {
      if (revision === viewRevision) pageContent.innerHTML = `<p class="form-error">${escapeHtml(failure.message)}</p>`;
      return;
    }
    if (revision !== viewRevision) return;
    const rules = config.rules;
    let suggestion = null;
    const metric = (id) => config.metrics.find((item) => item.id === id);
    const operator = (id) => config.operators.find((item) => item.id === id);
    const select = (values, chosen) => values.map(({ id, label }) =>
      `<option value="${escapeHtml(id)}" ${id === chosen ? "selected" : ""}>${escapeHtml(label)}</option>`).join("");
    const ruleDescription = (rule) => rule.conditions.map((condition) => {
      const definition = metric(condition.metric);
      return `${definition.label} ${operator(condition.operator).label} ${condition.threshold || "…"} ${definition.unit}`;
    }).join(rule.match === "all" ? " AND " : " OR ");
    const newCondition = () => ({ metric: config.metrics[0].id, operator: "gte", threshold: "" });

    function draw() {
      const list = rules.map((rule, index) => `<article class="panel rule-card" data-rule-index="${index}">
        <h3>${escapeHtml(rule.title || "New rule")}</h3>
        <p class="rule-description">${escapeHtml(ruleDescription(rule))}</p>
        ${config.can_edit ? `<div class="field-grid">
          <label>Rule name<input data-rule-field="title" required maxlength="96" value="${escapeHtml(rule.title)}"></label>
          <label>Finding severity<select data-rule-field="severity">${select(config.severities.map((id) => ({ id, label: pretty(id) })), rule.severity)}</select></label>
          <label>Match conditions<select data-rule-field="match">${select([{ id: "all", label: "All (AND)" }, { id: "any", label: "Any (OR)" }], rule.match)}</select></label>
          <label>Rule status<select data-rule-field="enabled"><option value="true" ${rule.enabled ? "selected" : ""}>Enabled</option><option value="false" ${!rule.enabled ? "selected" : ""}>Disabled</option></select></label>
        </div>
        ${rule.conditions.map((condition, row) => `<div class="rule-condition" data-condition-index="${row}">
          <label>Metric<select data-condition-field="metric">${select(config.metrics, condition.metric)}</select></label>
          <label>Comparison<select data-condition-field="operator">${select(config.operators, condition.operator)}</select></label>
          <label>Threshold<input type="number" inputmode="decimal" step="any" required data-condition-field="threshold" value="${escapeHtml(condition.threshold)}"><small class="rule-unit">${escapeHtml(metric(condition.metric).unit)}</small></label>
          <button type="button" class="button button-secondary" data-rule-action="remove-condition" ${rule.conditions.length === 1 ? "disabled" : ""}>Remove condition</button>
        </div>`).join("")}
        <div class="rule-buttons">
          <button type="button" class="button button-secondary" data-rule-action="add-condition" ${rule.conditions.length >= 8 ? "disabled" : ""}>Add condition</button>
          <button type="button" class="button button-secondary" data-rule-action="remove-rule">Remove rule</button>
        </div>` : `<p>${rule.enabled ? "Enabled" : "Disabled"} · ${escapeHtml(pretty(rule.severity))} severity</p>`}
      </article>`).join("");
      pageContent.innerHTML = `<div class="page-heading"><div><h2>Deal rules</h2>
        <p>${config.version ? `Published version ${config.version}` : "Built-in defaults"} · ${escapeHtml(deal.reporting_currency)}</p></div></div>
        <form id="deal-rule-form">
          ${config.can_suggest ? `<section class="panel"><h3>Draft a rule change</h3>
            <label>Describe a rule change<textarea id="rule-instruction" rows="3" maxlength="1200"></textarea></label>
            <button type="button" class="button button-secondary" data-rule-action="suggest">Suggest rule change</button>
            <div class="rule-suggestion" aria-live="polite"></div></section>` : config.can_edit ? '<p class="muted">Plain-language rule drafting is awaiting a model provider.</p>' : ""}
          ${list || '<section class="panel"><p>No configurable rules.</p></section>'}
          ${config.can_edit ? `<section class="panel"><div class="rule-buttons">
            <button class="button button-secondary" type="button" data-rule-action="add-rule" ${rules.length >= 40 ? "disabled" : ""}>Add rule</button>
            <button class="button button-secondary" type="button" data-rule-action="preview">Preview changes</button>
            <button class="button button-primary" type="submit">Publish rules</button></div>
            <p class="muted">Published rules apply to future runs of this deal. Core calculations, evidence and review controls apply to every run.</p>
            <p class="form-error" role="alert" hidden></p><div class="rule-preview" aria-live="polite"></div></section>` : ""}
        </form>`;
      if (!config.can_edit) return;
      const form = pageContent.querySelector("#deal-rule-form");
      form.addEventListener("input", (event) => {
        const field = event.target;
        suggestion = null;
        const draftOutput = form.querySelector(".rule-suggestion");
        if (draftOutput) draftOutput.textContent = "";
        const card = field.closest("[data-rule-index]");
        if (!card) return;
        const rule = rules[Number(card.dataset.ruleIndex)];
        const row = field.closest("[data-condition-index]");
        if (field.dataset.ruleField) {
          const name = field.dataset.ruleField;
          rule[name] = name === "enabled" ? field.value === "true" : field.value;
          card.querySelector("h3").textContent = rule.title || "New rule";
        } else if (row && field.dataset.conditionField) {
          const condition = rule.conditions[Number(row.dataset.conditionIndex)];
          condition[field.dataset.conditionField] = field.value;
          row.querySelector(".rule-unit").textContent = metric(condition.metric).unit;
        }
        card.querySelector(".rule-description").textContent = ruleDescription(rule);
        form.querySelector(".rule-preview").textContent = "";
      });
      form.addEventListener("click", (event) => {
        const button = event.target.closest("[data-rule-action]");
        if (!button) return;
        const action = button.dataset.ruleAction;
        if (action === "suggest") {
          if (form.reportValidity()) void requestRuleSuggestion(form);
          return;
        }
        if (action === "apply-suggestion") {
          if (suggestion) {
            rules.splice(0, rules.length, ...suggestion.rules);
            suggestion = null;
            draw();
            toast("Rule suggestion applied to the draft. Preview and publish when ready.");
          }
          return;
        }
        if (action === "preview") {
          if (form.reportValidity()) void save(form, true);
          return;
        }
        const card = button.closest("[data-rule-index]");
        const index = card ? Number(card.dataset.ruleIndex) : -1;
        if (action === "add-rule") rules.push({
          rule_id: `rule-${crypto.randomUUID()}`, title: "", severity: "medium",
          enabled: true, match: "all", conditions: [newCondition()],
        });
        if (action === "remove-rule") rules.splice(index, 1);
        if (action === "add-condition") rules[index].conditions.push(newCondition());
        if (action === "remove-condition") rules[index].conditions.splice(Number(button.closest("[data-condition-index]").dataset.conditionIndex), 1);
        suggestion = null;
        draw();
      });
      form.addEventListener("submit", (event) => { event.preventDefault(); void save(form, false); });
    }

    async function requestRuleSuggestion(form) {
      const output = form.querySelector(".rule-suggestion");
      const instruction = form.querySelector("#rule-instruction").value.trim();
      suggestion = null;
      if (!instruction) {
        output.textContent = "Describe the rule change first.";
        return;
      }
      const controls = [...form.querySelectorAll("button:enabled, input:enabled, select:enabled, textarea:enabled")];
      controls.forEach((control) => { control.disabled = true; });
      output.textContent = "Drafting rule change…";
      try {
        const proposed = await api(`${path}/suggest`, {
          method: "POST", body: JSON.stringify({ expected_version: config.version, rules, instruction }),
        });
        if (revision !== viewRevision) return;
        const describe = (rule) => `${rule.title} · ${ruleDescription(rule)} · ${pretty(rule.severity)} · ${rule.enabled ? "Enabled" : "Disabled"}`;
        const before = new Map(rules.map((rule) => [rule.rule_id, describe(rule)]));
        const after = new Map(proposed.rules.map((rule) => [rule.rule_id, describe(rule)]));
        const changes = [];
        for (const [id, text] of after) {
          if (!before.has(id)) changes.push(`Add ${text}`);
          else if (text !== before.get(id)) changes.push(`Update ${before.get(id)} → ${text}`);
        }
        for (const [id, text] of before) if (!after.has(id)) changes.push(`Remove ${text}`);
        suggestion = changes.length ? proposed : null;
        output.innerHTML = `<p>${escapeHtml(proposed.message)}</p>${changes.length
          ? `<ul>${changes.map((change) => `<li>${escapeHtml(change)}</li>`).join("")}</ul>
            <button class="button button-secondary" type="button" data-rule-action="apply-suggestion">Apply to draft</button>` : ""}`;
      } catch (failure) {
        output.textContent = failure.message;
      } finally {
        controls.forEach((control) => { control.disabled = false; });
      }
    }

    async function save(form, preview) {
      const error = form.querySelector(".form-error");
      error.hidden = true;
      const controls = [...form.querySelectorAll("button:enabled, input:enabled, select:enabled")];
      controls.forEach((control) => { control.disabled = true; });
      try {
        const result = await api(preview ? `${path}/preview` : path, {
          method: preview ? "POST" : "PUT",
          body: JSON.stringify({ expected_version: config.version, rules }),
        });
        if (revision !== viewRevision) return;
        if (preview) {
          const old = new Map(result.current.map((item) => [item.rule_id, item]));
          const ids = new Set(result.proposed.map((item) => item.rule_id));
          const rows = result.proposed.map((item) => `<li><strong>${escapeHtml(rules.find((rule) => rule.rule_id === item.rule_id).title)}</strong>
            · ${escapeHtml(pretty(old.get(item.rule_id)?.outcome || "new rule"))} → ${escapeHtml(pretty(item.outcome))}
            <p>${escapeHtml(item.explanation)}</p></li>`);
          const removed = config.publishedRules.filter((rule) => !ids.has(rule.rule_id));
          for (const rule of removed) rows.push(`<li>${escapeHtml(rule.title)} · Removed from future runs</li>`);
          form.querySelector(".rule-preview").innerHTML = `<h3>Preview changes</h3><p>${result.run_id ? "Evaluated against the latest run’s evidence." : "Run analysis to preview outcomes against deal evidence."}</p><ul>${rows.join("")}</ul>`;
        } else {
          toast(`Published rule version ${result.version}.`);
          void renderDealRules();
        }
      } catch (failure) {
        if (revision === viewRevision) { error.textContent = failure.message; error.hidden = false; }
      } finally { controls.forEach((control) => { control.disabled = false; }); }
    }

    config.publishedRules = structuredClone(rules);
    draw();
  }

  async function renderFinancials() {
    const revision = viewRevision;
    setHeading(`Deals / ${state.deal.name}`, "Financials");
    if (!state.methodology) {
      pageContent.innerHTML = loading("Loading the versioned financial methodology…");
      try {
        const methodology = await api(`/pilot/deals/${state.deal.deal_id}/financial-methodology`);
        if (revision !== viewRevision) return;
        state.methodology = methodology;
      } catch (failure) {
        if (revision === viewRevision) pageContent.innerHTML = `<p class="form-error">${escapeHtml(failure.message)}</p>`;
        return;
      }
    }
    const financial = state.run?.financial;
    const methodology = state.methodology;
    const assumptions = methodology.engagement_assumptions;
    const rules = methodology.rules.map((rule) => `<details class="methodology-rule"><summary><span>${escapeHtml(rule.code)}</span><strong>${escapeHtml(rule.title)}</strong></summary><p>${escapeHtml(rule.policy)}</p>${rule.formula ? `<p><strong>Formula:</strong> ${escapeHtml(rule.formula)}</p>` : ""}<p><strong>Reviewer challenges:</strong> ${rule.challenge_questions.map((item) => escapeHtml(item)).join(" · ")}</p></details>`).join("");
    const trace = financial?.calculation_trace;
    pageContent.innerHTML = `
      <div class="page-heading"><div><h2>Deterministic financial analysis</h2><p>Methodology ${escapeHtml(methodology.version)} · ${escapeHtml(methodology.fingerprint_sha256.slice(0, 12))} · values retain full Decimal precision.</p></div></div>
      ${financial ? `<div class="financial-grid">
        ${financialValue("Reported EBITDA", money(financial.reported_ebitda, financial))}
        ${financialValue("Accepted adjustments", money(financial.accepted_adjustments, financial))}
        ${financialValue("Diligence-adjusted EBITDA", money(financial.adjusted_ebitda, financial))}
        ${financialValue("Largest customer", `${financial.largest_customer_percent}%`)}
        ${financialValue("Normalized NWC", money(financial.normalized_nwc, financial))}
        ${financialValue("Adjusted net debt", money(financial.adjusted_net_debt, financial))}
      </div>${trace ? `<section class="panel"><h3>Reproducible calculation trace</h3><p class="muted">Each bridge below shows its formula, signed inputs, source identifiers, and reconciliation result.</p>${calculationTrace(trace)}</section>` : ""}` : empty("£", "No financial output yet", "Complete an analysis run to calculate the QoE, working-capital, concentration, and net-debt outputs.", "Open analysis", "analysis")}
      <section class="panel"><div class="page-heading"><div><h3>Methodology and engagement assumptions</h3><p>Currency ${escapeHtml(assumptions.reporting_currency)} · unit ${escapeHtml(assumptions.unit)} · as of ${escapeHtml(assumptions.as_of_date)} · materiality ${escapeHtml(assumptions.materiality_threshold || "not preset")}</p></div><span class="status">Version ${escapeHtml(methodology.version)}</span></div><div class="methodology-list">${rules}</div></section>`;
    bindRouteButtons();
  }

  function calculationTrace(trace) {
    const ebitda = trace.ebitda_bridge;
    const netDebt = trace.net_debt;
    const concentration = trace.customer_concentration;
    const reconciliation = trace.revenue_reconciliation;
    const nwc = trace.working_capital.map((item) => calculationBlock(`NWC · ${item.period}`, item.formula, item.lines, item.result, item.reconciles)).join("");
    const customerInputs = concentration.customers.map((item) => `<div><span>${escapeHtml(item.customer_id)}<small>Period ${escapeHtml(item.period)} · evidence ${escapeHtml(item.evidence_ids.join(", ") || "not available")}</small></span><strong>${escapeHtml(item.revenue)}</strong></div>`).join("");
    const sourceObservations = reconciliation.observations.map((item) => `<div><span>${escapeHtml(item.observation_id)}<small>${escapeHtml(pretty(item.source_document_type))} · ${escapeHtml(item.period)} · ${escapeHtml(pretty(item.reporting_status))} / ${escapeHtml(pretty(item.basis))} · evidence ${escapeHtml(item.evidence_ids.join(", ") || "not available")}</small></span><strong>${escapeHtml(item.value)}</strong></div>`).join("");
    const peg = trace.nwc_peg;
    return `${calculationBlock("EBITDA bridge", ebitda.formula, ebitda.lines, ebitda.result, ebitda.reconciles)}${nwc}<details class="methodology-rule"><summary><span>PEG</span><strong>NWC peg</strong></summary><p>Method: ${escapeHtml(pretty(peg.method))} · periods ${escapeHtml(peg.period_labels.join(", ") || "none")}</p><p>Normalized NWC: ${escapeHtml(peg.normalized_nwc ?? "unknown")} · current NWC: ${escapeHtml(peg.current_nwc ?? "unknown")} · surplus/(shortfall): ${escapeHtml(peg.surplus_or_shortfall ?? "unknown")}</p></details><details class="methodology-rule"><summary><span>CONC</span><strong>Customer concentration</strong></summary><p><strong>Formula:</strong> ${escapeHtml(concentration.formula)}</p><div class="calculation-lines">${customerInputs}</div><p>Total identified revenue: ${escapeHtml(concentration.total_revenue ?? "unknown")} · largest ${escapeHtml(concentration.largest_customer_percent ?? "unknown")}% · top five ${escapeHtml(concentration.top_five_percent ?? "unknown")}% · top ten ${escapeHtml(concentration.top_ten_percent ?? "unknown")}%</p></details>${calculationBlock("Adjusted net debt", netDebt.formula, netDebt.lines, netDebt.result, netDebt.reconciles)}<details class="methodology-rule"><summary><span>RECON</span><strong>Revenue source reconciliation</strong></summary><p>${escapeHtml(reconciliation.rationale)}</p><div class="calculation-lines">${sourceObservations}</div><p>Preferred source: ${escapeHtml(reconciliation.preferred_observation_id || "none")} · absolute variance ${escapeHtml(reconciliation.absolute_variance || "unknown")} · percentage variance ${escapeHtml(reconciliation.percent_variance || "unknown")} · ${escapeHtml(pretty(reconciliation.status))}</p></details>`;
  }

  function calculationBlock(title, formula, lines, result, reconciles) {
    const indicator = reconciles === true ? "✓" : reconciles === false ? "!" : "?";
    const conclusion = reconciles === true ? "reconciled" : reconciles === false ? "does not reconcile" : "input incomplete";
    return `<details class="methodology-rule"><summary><span>${indicator}</span><strong>${escapeHtml(title)}</strong></summary><p><strong>Formula:</strong> ${escapeHtml(formula)}</p><div class="calculation-lines">${lines.map((line) => `<div><span>${escapeHtml(line.operation)} ${escapeHtml(line.label)}<small>Source ${escapeHtml(line.source_ids.join(", ") || "not available")} · evidence ${escapeHtml(line.evidence_ids.join(", ") || "not available")}</small></span><strong>${escapeHtml(line.amount)}</strong></div>`).join("")}</div><p><strong>Result:</strong> ${escapeHtml(result ?? "unknown")} · ${conclusion}</p></details>`;
  }

  function groupedReview(run) {
    const topics = new Map();
    for (const conflict of run.conflicts) {
      if (!run.review_conflict_ids.includes(conflict.conflict_id)) continue;
      if (!topics.has(conflict.topic)) topics.set(conflict.topic, []);
      topics.get(conflict.topic).push(conflict);
    }
    if (topics.size > 2 || !run.findings.length) return null;
    const titles = {
      customer_concentration_present: "Customer concentration evidence",
      supplier_diversified: "Supplier evidence",
    };
    const evidence = new Map(run.findings.flatMap((finding) =>
      finding.evidence.map((item) => [item.chunk_id, item.source_text])));
    const groups = Array.from(topics, ([topic, conflicts]) => ({
      title: titles[topic] ?? `${pretty(topic)} evidence`, conflicts,
    }));
    for (const group of groups) {
      const sides = new Map();
      const pending = [...group.conflicts];
      while (pending.length) {
        const index = sides.size === 0 ? 0 : pending.findIndex((item) =>
          item.observation_fact_ids.some((id) => sides.has(id)));
        if (index < 0) return null;
        const [conflict] = pending.splice(index, 1);
        const [left, right] = conflict.observation_fact_ids;
        if (conflict.observation_fact_ids.length !== 2 || left === right) return null;
        const side = sides.get(left) ?? (1 - (sides.get(right) ?? 1));
        if (sides.get(right) === side) return null;
        sides.set(left, side);
        sides.set(right, 1 - side);
      }
      group.options = [0, 1].map((side) => group.conflicts.map((conflict) => {
        const source = conflict.observation_fact_ids.find((id) => sides.get(id) === side);
        return { id: conflict.conflict_id, source, text: evidence.get(source.slice(source.indexOf("chunk:"))) };
      }));
      if (group.options.flat().some((item) => !item.text)) return null;
    }
    const findings = pendingFindings(run);
    const financialAndCommercial = findings.filter((item) => ["financial", "commercial"].includes(item.workstream));
    const other = findings.filter((item) => !financialAndCommercial.includes(item));
    const findingGroups = groups.length === 2
      ? [{ title: "Findings", findings }]
      : groups.length === 1
        ? [
          { title: "Financial and commercial findings", findings: financialAndCommercial },
          { title: "Legal and operational findings", findings: other },
        ]
        : [
          { title: "Financial and commercial findings", findings: financialAndCommercial },
          { title: "Legal findings", findings: other.filter((item) => item.workstream === "legal_contractual") },
          { title: "Operational and other findings", findings: other.filter((item) => item.workstream !== "legal_contractual") },
        ];
    const pendingGroups = run.carried_approvals?.length
      ? findingGroups.filter((group) => group.findings.length)
      : findingGroups;
    return [...pendingGroups, ...groups];
  }

  function pendingFindings(run) {
    const carried = new Set((run.carried_approvals || []).map((approval) => approval.finding_id));
    return run.findings.filter((finding) => !carried.has(finding.finding_id));
  }

  function carriedReview(run) {
    const approvals = run.carried_approvals || [];
    if (!approvals.length) return "";
    const findings = new Map(run.findings.map((finding) => [finding.finding_id, finding.title]));
    return `<details class="panel"><summary>${approvals.length} approvals carried forward</summary><ul>${
      approvals.map((approval) => `<li><strong>${escapeHtml(findings.get(approval.finding_id))}</strong> ·
        ${escapeHtml(approval.reviewer)} · Run ${escapeHtml(approval.run_id.slice(-8))}
        <p>${escapeHtml(approval.rationale)}</p></li>`).join("")
    }</ul></details>`;
  }

  function informationReviewCards(run, allowExceptions) {
    const sources = run.review_evidence_documents.map((document) => `<option value="${escapeHtml(document.document_id)}">${escapeHtml(document.filename)}</option>`).join("");
    return run.review_information_items.map((item) => `
      <article class="review-decision" data-information-id="${escapeHtml(item.item_id)}">
        <span class="severity">Unverified</span>
        <h3>${escapeHtml(item.title)}</h3>
        <p>${escapeHtml(item.reason)}</p>
        <label>Disposition<select class="information-action" required>
          <option value="">Choose a disposition</option>
          <option value="request_more_evidence">Request evidence and hold report</option>
          ${sources ? '<option value="confirm_information_evidence">Confirm supporting evidence</option>' : ""}
          ${allowExceptions ? '<option value="accept_information_exception">Accept release exception and own follow-up</option>' : ""}
        </select></label>
        ${sources ? `<label class="information-source-field" hidden>Supporting document
          <select class="information-source" disabled><option value="">Choose a document from this run</option>${sources}</select></label>` : ""}
        <label>Reason<textarea class="review-rationale" rows="2" maxlength="2000" placeholder="If confirming evidence, include its location and why it resolves this item." required></textarea></label>
      </article>`).join("");
  }

  function bindInformationSources() {
    pageContent.querySelectorAll("[data-information-id]").forEach((card) => {
      const action = card.querySelector(".information-action");
      const field = card.querySelector(".information-source-field");
      if (!field) return;
      const source = field.querySelector("select");
      action.addEventListener("change", () => {
        const confirming = action.value === "confirm_information_evidence";
        field.hidden = !confirming;
        source.disabled = !confirming;
        source.required = confirming;
      });
    });
  }

  function appendInformationDecisions(form, decisions) {
    for (const card of form.querySelectorAll("[data-information-id]")) {
      const action = card.querySelector(".information-action").value;
      const rationale = card.querySelector(".review-rationale").value.trim();
      if (!action || !rationale) {
        toast("Choose a disposition and enter a reason for every unverified item.", true);
        return false;
      }
      const decision = { subject_type: "missing_information", subject_id: card.dataset.informationId, action, rationale };
      if (action === "confirm_information_evidence") {
        const documentId = card.querySelector(".information-source")?.value;
        if (!documentId) {
          toast("Choose a supporting document for each confirmed item.", true);
          return false;
        }
        decision.preferred_source_id = documentId;
      }
      decisions.push(decision);
    }
    return true;
  }

  function groupedReviewForm(groups, policy) {
    const rationale = '<label>Reason<textarea class="review-rationale" rows="2" maxlength="500" required></textarea></label>';
    const cards = groups.map((group, index) => `
      <article class="review-decision" data-review-group="${index}">
        <h3>${index + 1}. ${escapeHtml(group.title)}</h3>
        ${group.findings ? `
          ${group.findings.length
            ? `<details><summary>See all ${group.findings.length} findings in this batch</summary><ul>${group.findings.map((finding) => `<li><strong>${escapeHtml(finding.title)}</strong> ${escapeHtml(finding.description ?? "")}</li>`).join("")}</ul></details>`
            : "<p>No findings were raised in this group.</p>"}
          <label>Decision<select class="review-action" required><option value="">Choose a decision</option><option value="approve_finding">${group.findings.length ? "Approve findings as a batch" : "Acknowledge this group"}</option>${group.findings.length ? '<option value="request_more_evidence">Request more evidence for this batch</option>' : ""}</select></label>`
          : `<p>Choose one set of source passages for the ${group.conflicts.length === 1 ? "source conflict" : `${group.conflicts.length} related source conflicts`}.</p>
          ${group.options.map((option, side) => `<strong>Evidence set ${side === 0 ? "A" : "B"}</strong><ul>${[...new Set(option.map((item) => item.text))].map((excerpt) => `<li>${escapeHtml(excerpt)}</li>`).join("")}</ul>`).join("")}
          <label>Preferred evidence<select class="review-source" required><option value="">Choose which evidence set to use</option><option value="0">Evidence set A</option><option value="1">Evidence set B</option></select></label>`}
        ${rationale}
      </article>`).join("");
    const three = groups.length === 3 && !state.run.review_information_items.length;
    return `<section class="panel"><h3>${three ? "Three review decisions" : "Pending review decisions"}</h3>
      <p class="muted">Review findings and conflicts. Give each unverified information item its own disposition.</p>
      <form id="grouped-review-form" class="review-decision-list">
        ${cards}
        ${informationReviewCards(state.run, policy.allow_information_exceptions)}
        <button class="button button-primary" type="submit">${three ? "Record the three decisions" : "Record pending decisions"}</button>
      </form>
      <details><summary>Individual exceptions</summary><p>Open the detailed form to override a single finding or conflict.</p><button class="button button-secondary" id="review-individually" type="button">Open detailed review</button></details></section>`;
  }

  function completeGroupedReview(event, groups) {
    event.preventDefault();
    const form = event.currentTarget;
    const decisions = [];
    const reasons = [];
    for (const [index, group] of groups.entries()) {
      const card = form.querySelector(`[data-review-group="${index}"]`);
      const reason = card.querySelector(".review-rationale").value.trim();
      const action = card.querySelector("select").value;
      if (!action || !reason) {
        toast("Choose a decision and enter a reason for each section.", true);
        return;
      }
      reasons.push(`${group.title}: ${reason}`);
      if (group.findings) {
        for (const item of group.findings) {
          decisions.push({subject_type: "finding", subject_id: item.finding_id, action, rationale: reason});
        }
      } else {
        for (const item of group.options[Number(action)]) {
          decisions.push({
            subject_type: "conflict", subject_id: item.id, action: "resolve_conflict",
            preferred_source_id: item.source, rationale: reason,
          });
        }
      }
    }
    if (!appendInformationDecisions(form, decisions)) return;
    return submitReview(form.querySelector('button[type="submit"]'), reasons.join("\n\n"), decisions);
  }

  async function renderReview(detailed = false) {
    const revision = viewRevision;
    setHeading(`Deals / ${state.deal.name}`, "Review queue");
    if (!state.run) {
      pageContent.innerHTML = empty("✓", "Nothing to review", "Start an analysis run to create the material-review queue.", "Open analysis", "analysis");
      bindRouteButtons();
      return;
    }
    if (!state.reviewHistory) {
      try {
        const history = await api(`/pilot/deals/${state.deal.deal_id}/runs/${state.run.run_id}/review-history`);
        if (revision !== viewRevision) return;
        state.reviewHistory = history;
      } catch (failure) {
        if (revision === viewRevision) pageContent.innerHTML = `<p class="form-error">${escapeHtml(failure.message)}</p>`;
        return;
      }
    }
    if (!state.aiPolicy) {
      const policy = await api(`/pilot/deals/${state.deal.deal_id}/ai-policy`)
        .catch(() => ({ enabled: false, human_approval_required: true }));
      if (revision !== viewRevision) return;
      state.aiPolicy = policy;
    }
    if (state.run.review_required && !state.permissions.can_review) {
      pageContent.innerHTML = empty("✓", "Reviewer sign-off pending", "An assigned reviewer can record the outstanding decisions.");
      return;
    }
    const required = state.run.review_required;
    let policy;
    if (required) {
      try {
        policy = await api(`/pilot/deals/${state.deal.deal_id}/review-policy`);
      } catch (failure) {
        if (revision === viewRevision) pageContent.innerHTML = `<p class="form-error">${escapeHtml(failure.message)}</p>`;
        return;
      }
      if (revision !== viewRevision) return;
    }
    const findingPriority = ["critical", "high", "medium", "low"];
    const findingDecisions = pendingFindings(state.run)
      .slice().sort((a, b) => findingPriority.indexOf(a.severity) - findingPriority.indexOf(b.severity))
      .map((finding) => `
      <article class="review-decision" data-finding-id="${escapeHtml(finding.finding_id)}">
        <div class="review-decision-heading"><div><span class="severity severity-${escapeHtml(finding.severity)}">${escapeHtml(finding.severity)}</span><h3>${escapeHtml(finding.title)}</h3></div><small>${escapeHtml(pretty(finding.workstream))} · ${finding.evidence.length} evidence item(s)</small></div>
        <p>${escapeHtml(finding.description)}</p>
        ${finding.evidence.length ? `<details><summary>Inspect source evidence</summary>
          ${finding.evidence.map((source) => `<blockquote><strong>${escapeHtml(source.document_id || "Source")} · ${escapeHtml(evidenceLocator(source))}</strong><br>${escapeHtml(source.source_text || "")}</blockquote>`).join("")}</details>` : ""}
        <div class="review-fields">
          <label>Decision<select class="review-action" required><option value="">Choose a disposition</option><option value="approve_finding">Approve finding</option><option value="reject_finding">Reject finding</option><option value="change_severity">Change severity</option><option value="mark_nonmaterial">Mark non-material</option><option value="request_more_evidence">Request more evidence</option></select></label>
          <label class="review-severity-field" hidden>Revised severity<select class="review-severity"><option value="low">Low</option><option value="medium">Medium</option><option value="high">High</option><option value="critical">Critical</option></select></label>
        </div>
        <div class="ai-draft-panel">
          <button class="button button-secondary ai-draft-request" type="button" ${state.aiPolicy.enabled ? "" : "disabled"}>Draft evidence-bound rationale</button>
          <span class="ai-draft-status muted">${state.aiPolicy.enabled ? "Optional assistance; no decision is selected or submitted." : "Controlled drafting is disabled."}</span>
          <div class="ai-draft-output" hidden></div>
        </div>
        <label>Decision rationale<textarea class="review-rationale" rows="2" maxlength="2000" placeholder="State what you reviewed and why this disposition is appropriate." required></textarea></label>
      </article>`).join("");
    const conflictDecisions = state.run.conflicts
      .filter((conflict) => state.run.review_conflict_ids.includes(conflict.conflict_id))
      .map((conflict) => `<article class="review-decision" data-conflict-id="${escapeHtml(conflict.conflict_id)}"><div class="review-decision-heading"><div><span class="severity">Conflict</span><h3>${escapeHtml(conflict.topic)}</h3></div><small>${escapeHtml(conflict.conflict_id)} · ${conflict.observation_fact_ids.length} source claims</small></div><div class="review-fields"><label>Preferred source<select class="review-source" required><option value="">Choose the controlling source</option>${conflict.observation_fact_ids.map((sourceId) => `<option value="${escapeHtml(sourceId)}">${escapeHtml(sourceId)}</option>`).join("")}</select></label></div><label>Resolution rationale<textarea class="review-rationale" rows="2" maxlength="2000" placeholder="Explain why this source should control final presentation." required></textarea></label></article>`).join("");
    const history = reviewHistory(state.reviewHistory.events);
    if (required && !pendingFindings(state.run).length && !state.run.review_conflict_ids.length && !state.run.review_information_items.length) {
      const rerun = state.run.rerun;
      const removed = rerun?.finding_changes.filter((finding) => finding.change === "removed") ?? [];
      pageContent.innerHTML = `<div class="page-heading"><div><h2>${rerun ? "Confirm rerun scope" : "Review analysis scope"}</h2>
        <p>${rerun ? "Review the updated scope and remaining information gaps before releasing this run." : "There are no item-level decisions for this run. Review the document coverage and evidence limits before releasing it."}</p></div></div>
        ${carriedReview(state.run)}
        <section class="panel"><ul>${state.run.review_reasons.map((reason) => `<li>${escapeHtml(reason)}</li>`).join("")}</ul>
        ${removed.length ? `<h3>Findings outside the current scope</h3><ul>${removed.map((finding) => `<li>${escapeHtml(finding.title)}</li>`).join("")}</ul>` : ""}
        <label>Overall review comment<textarea id="review-overall-rationale" rows="3" maxlength="2000" required></textarea></label>
        <button id="complete-review" class="button button-primary" type="button">Record scope review</button></section>
        <section class="panel"><h3>Decision history</h3>${history}</section>`;
      document.querySelector("#complete-review").addEventListener("click", completeReview);
      return;
    }
    const groups = policy?.layout === "demo_grouped" ? groupedReview(state.run) : null;
    if (groups && !detailed) {
      pageContent.innerHTML = `
        <div class="page-heading"><div><h2>Human review gate</h2><p>Review findings and choose which evidence controls the report.</p></div>${status(state.run.status)}</div>
        <details class="panel"><summary>Why review was requested</summary><ul>${state.run.review_reasons.map((reason) => `<li>${escapeHtml(reason)}</li>`).join("")}</ul></details>
        ${carriedReview(state.run)}
        ${groupedReviewForm(groups, policy)}
        <section class="panel"><h3>Decision history</h3>${history}</section>`;
      document.querySelector("#grouped-review-form").addEventListener("submit", (event) => completeGroupedReview(event, groups));
      document.querySelector("#review-individually").addEventListener("click", () => renderReview(true));
      bindInformationSources();
      return;
    }
    pageContent.innerHTML = `
      <div class="page-heading"><div><h2>Human review gate</h2><p>Material ambiguity must be explicitly dispositioned before report release.</p></div>${status(state.run.status)}</div>
      ${groups ? '<button class="button button-secondary" id="review-as-groups" type="button">Back to grouped review</button>' : ""}
      ${carriedReview(state.run)}
      <section class="panel">
        ${required ? `<div class="warning-box">${state.run.review_reasons.length} policy reasons require attention. Every pending finding needs one explicit disposition.</div>` : `<div class="warning-box">Review has been recorded in the immutable decision history.</div>`}
        <div class="review-list">${state.run.review_reasons.map((reason) => `<div class="review-row"><span>${escapeHtml(reason)}</span><span class="status">${required ? "Required" : "Reviewed trigger"}</span></div>`).join("") || '<p class="muted">No review triggers were recorded.</p>'}</div>
      </section>
      ${required ? `<section class="panel ai-policy"><div><span class="eyebrow">CONTROLLED AI POLICY</span><h3>${state.aiPolicy.enabled ? `${escapeHtml(state.aiPolicy.provider_id)} · ${escapeHtml(state.aiPolicy.model_id)}` : "Drafting disabled"}</h3><p>${state.aiPolicy.enabled ? `${state.aiPolicy.external_processing ? "Approved external processing" : "No external data transfer"} · retention: ${escapeHtml(state.aiPolicy.retention_policy)} · training use: ${state.aiPolicy.training_use ? "yes" : "no"}` : "Review remains fully manual."}</p></div><div class="ai-policy-controls"><strong>Human approval required</strong><span>Cannot change finance, select a disposition, or submit review</span></div></section><section class="panel"><h3>Finding dispositions</h3><p class="muted">Review each finding independently. A request for more evidence records the request and prevents report release.</p><div class="review-decision-list">${informationReviewCards(state.run, policy?.allow_information_exceptions)}${conflictDecisions}${findingDecisions}</div><label>Overall review comment<textarea id="review-overall-rationale" rows="3" maxlength="2000" placeholder="Summarize the review performed across the complete findings set." required></textarea></label><button id="complete-review" class="button button-primary" type="button">Record decisions and apply review</button></section>` : state.run.report_available ? '<section class="panel"><button class="button button-secondary" data-action="report" type="button">Open reviewed report</button></section>' : '<section class="panel"><div class="warning-box">The run is waiting for requested information. No report has been released.</div></section>'}
      <section class="panel"><div class="page-heading"><div><h3>Immutable decision history</h3><p>${state.reviewHistory.event_count} append-only event(s) retained for this run.</p></div></div>${history}</section>`;
    document.querySelectorAll(".review-action").forEach((select) => select.addEventListener("change", () => {
      const severityField = select.closest(".review-decision").querySelector(".review-severity-field");
      severityField.hidden = select.value !== "change_severity";
    }));
    document.querySelectorAll(".ai-draft-request").forEach((button) => button.addEventListener("click", generateAiDraft));
    document.querySelector("#complete-review")?.addEventListener("click", completeReview);
    document.querySelector("#review-as-groups")?.addEventListener("click", () => renderReview());
    bindInformationSources();
    bindRouteButtons();
  }

  async function generateAiDraft(event) {
    const button = event.currentTarget;
    const card = button.closest("[data-finding-id]");
    const output = card.querySelector(".ai-draft-output");
    const statusText = card.querySelector(".ai-draft-status");
    button.disabled = true;
    statusText.textContent = "Creating a bounded draft from this finding's cited evidence…";
    try {
      const draft = await api(`/pilot/deals/${state.deal.deal_id}/runs/${state.run.run_id}/ai-drafts/findings/${card.dataset.findingId}`, { method: "POST" });
      output.hidden = false;
      output.innerHTML = `<div class="ai-draft-heading"><strong>Draft awaiting your approval</strong><span>${escapeHtml(draft.provider_id)} · ${draft.external_processing ? "external" : "local"} · $${escapeHtml(draft.estimated_cost_usd)}</span></div><p>${escapeHtml(draft.narrative)}</p><small>Citations: ${escapeHtml(draft.citation_ids.join(", "))} · ${draft.input_tokens} input / ${draft.output_tokens} output tokens</small><button class="button button-secondary ai-use-draft" type="button">Use as editable rationale</button>`;
      output.querySelector(".ai-use-draft").addEventListener("click", () => {
        card.querySelector(".review-rationale").value = draft.narrative;
        card.dataset.aiDraftId = draft.draft_id;
        statusText.textContent = "Draft applied as editable text. You still choose and submit the decision.";
      });
      statusText.textContent = "Inspect the draft and citations before choosing whether to use it.";
    } catch (failure) {
      output.hidden = true;
      statusText.textContent = failure.message;
      toast(failure.message, true);
    } finally {
      button.disabled = false;
    }
  }

  async function completeReview(event) {
    const button = event.currentTarget;
    const rationale = document.querySelector("#review-overall-rationale").value.trim();
    if (!rationale) {
      toast("Enter the overall review comment.", true);
      return;
    }
    const decisions = [];
    for (const card of document.querySelectorAll("[data-finding-id]")) {
      const action = card.querySelector(".review-action").value;
      const decisionRationale = card.querySelector(".review-rationale").value.trim();
      if (!action || !decisionRationale || !rationale) {
        toast("Choose a decision and provide rationale for every finding, plus the overall review comment.", true);
        return;
      }
      const decision = { subject_type: "finding", subject_id: card.dataset.findingId, action, rationale: decisionRationale };
      if (action === "change_severity") decision.severity = card.querySelector(".review-severity").value;
      if (card.dataset.aiDraftId) decision.ai_draft_id = card.dataset.aiDraftId;
      decisions.push(decision);
    }
    for (const card of document.querySelectorAll("[data-conflict-id]")) {
      const sourceId = card.querySelector(".review-source").value;
      const decisionRationale = card.querySelector(".review-rationale").value.trim();
      if (!sourceId || !decisionRationale) {
        toast("Select a controlling source and provide rationale for every required conflict.", true);
        return;
      }
      decisions.push({
        subject_type: "conflict",
        subject_id: card.dataset.conflictId,
        action: "resolve_conflict",
        rationale: decisionRationale,
        preferred_source_id: sourceId,
      });
    }
    if (!appendInformationDecisions(pageContent, decisions)) return;
    return submitReview(button, rationale, decisions);
  }

  async function submitReview(button, rationale, decisions) {
    const revision = viewRevision;
    const deal = state.deal;
    const runId = state.run.run_id;
    const path = `/pilot/deals/${deal.deal_id}/runs/${runId}`;
    button.disabled = true;
    button.textContent = "Applying review…";
    try {
      const run = await api(`${path}/review`, {
        method: "POST",
        body: JSON.stringify({ rationale, decisions }),
      });
      if (state.deal !== deal || state.run?.run_id !== runId) return;
      state.run = run;
      state.reviewHistory = null;
      state.report = null;
      toast(run.report_available ? "Review history recorded and report generated."
        : "Review history recorded; the run is waiting for requested information.");
      if (revision === viewRevision) route(run.report_available ? "report" : "review");
    } catch (failure) {
      toast(failure.message, true);
      if (revision === viewRevision) route("review");
    }
  }

  function reviewHistory(events) {
    if (!events.length) return '<div class="empty-history"><p>No decisions have been recorded yet.</p></div>';
    return `<div class="decision-history">${events.map((item) => `<article><div><span class="status">${escapeHtml(pretty(item.event_type))}</span><strong>${escapeHtml(item.subject_type)} · ${escapeHtml(item.subject_id)}</strong></div><p>${escapeHtml(item.rationale)}</p><small>${escapeHtml(item.actor_display_name)} · ${escapeHtml(item.occurred_at)}${Object.keys(item.prior_state).length ? ` · ${escapeHtml(stateTransition(item.prior_state, item.resulting_state))}` : ""}</small></article>`).join("")}</div>`;
  }

  function stateTransition(prior, resulting) {
    const keys = [...new Set([...Object.keys(prior), ...Object.keys(resulting)])];
    return keys.map((key) => `${pretty(key)}: ${prior[key] ?? "—"} → ${resulting[key] ?? "—"}`).join(" · ");
  }

  async function renderReport() {
    const revision = viewRevision;
    setHeading(`Deals / ${state.deal.name}`, "Report");
    if (state.run && !state.run.report_available
        && ["completed", "completed_with_warnings"].includes(state.run.status)) {
      pageContent.innerHTML = empty("▣", "Report release needs a new review", "Run analysis again to review blocking information and release a new report.", "Open analysis", "analysis");
      bindRouteButtons();
      return;
    }
    if (!state.run?.report_available) {
      pageContent.innerHTML = empty("▣", "Report is not available", "Complete the required human review before generating the diligence report.", "Open review queue", "review");
      bindRouteButtons();
      return;
    }
    pageContent.innerHTML = loading("Loading reviewed report…");
    try {
      const path = `/pilot/deals/${state.deal.deal_id}`;
      const [report, permissions] = await Promise.all([
        api(`${path}/runs/${state.run.run_id}/report`), api(`${path}/permissions`),
      ]);
      if (revision !== viewRevision) return;
      state.report = report;
      state.permissions = permissions;
    } catch (failure) {
      if (revision === viewRevision) pageContent.innerHTML = `<p class="form-error">${escapeHtml(failure.message)}</p>`;
      return;
    }
    const report = state.report.report;
    const citationCount = report.sections.reduce((total, section) => total + section.findings.reduce((sectionTotal, finding) => sectionTotal + finding.citations.length, 0), 0);
    const financial = report.financial_summary;
    const reviewedFindings = Object.fromEntries(state.run.findings.map((finding) => [finding.finding_id, finding]));
    pageContent.innerHTML = `
      <div class="page-heading"><div><h2>${escapeHtml(report.target_name)} diligence report</h2><p>Evidence-linked output · ${escapeHtml(report.status)} · human reviewed</p></div>${status(state.run.status)}</div>
      ${state.permissions.can_export ? `<section class="panel export-panel">
        <div><h3>Reviewed export package</h3><p class="muted">Download the professional PDF report or the Excel findings register and financial schedules. Both are generated from this exact released state.</p></div>
        <div class="export-actions"><button id="download-report" class="button button-primary" type="button">Download PDF report</button><button id="download-workbook" class="button button-secondary" type="button">Download Excel workbook</button></div>
      </section>` : '<p class="muted">A deal administrator can grant permission to export this report.</p>'}
      <section class="stats report-validation">
        ${stat("Final findings", state.run.finding_count)}
        ${stat("Citation instances", citationCount)}
        ${stat("Unsupported material conclusions", 0)}
        ${stat("Review actions", state.run.review_action_count)}
      </section>
      <section class="panel report-document">
        ${renderRunRules(state.report)}
        <article class="report-section"><h3>Financial summary</h3><div class="financial-grid">${financialValue("Reported EBITDA", reportMoney(financial.reported_ebitda, financial))}${financialValue("Accepted adjustments", reportMoney(financial.accepted_adjustments, financial))}${financialValue("Diligence-adjusted EBITDA", reportMoney(financial.diligence_adjusted_ebitda, financial))}${financialValue("Largest customer", financial.customer_concentration_percent == null ? "Unknown" : `${financial.customer_concentration_percent}%`)}${financialValue("Normalized NWC", reportMoney(financial.normalized_nwc, financial))}${financialValue("Adjusted net debt", reportMoney(financial.adjusted_net_debt, financial))}</div></article>
        ${report.sections.map((section) => `<article class="report-section"><h3>${escapeHtml(section.title)}</h3><p>${escapeHtml(section.narrative)}</p>${section.findings.map((finding, index) => `<details class="report-finding"><summary><strong>${index + 1}. ${escapeHtml(finding.title)}</strong><span class="severity severity-${escapeHtml(finding.severity)}">${escapeHtml(finding.severity)}</span></summary><p>${escapeHtml(finding.narrative)}</p><p><strong>Support:</strong> ${escapeHtml(pretty(finding.support_status))} · <strong>Review:</strong> ${escapeHtml(pretty(reviewedFindings[finding.finding_id]?.analyst_review_status || "not recorded"))}${finding.uncertainty ? ` · <strong>Uncertainty:</strong> ${escapeHtml(finding.uncertainty)}` : ""}</p><div class="report-citations">${finding.citations.map((citation) => `<blockquote><strong>${escapeHtml(citation.evidence_id)}</strong> · ${escapeHtml(citation.document_id || "External source")} · ${escapeHtml(citation.locator)}${citation.source_excerpt ? `<br>${escapeHtml(citation.source_excerpt)}` : ""}</blockquote>`).join("")}</div></details>`).join("")}<p><strong>${section.findings.length}</strong> findings · <strong>${section.request_ids.length}</strong> requests</p></article>`).join("")}
        <article class="report-section"><h3>Limitations</h3>${report.limitations.map((item) => `<p>• ${escapeHtml(item)}</p>`).join("")}</article>
      </section>`;
    document.querySelector("#download-report")?.addEventListener("click", (event) => downloadExport("report.pdf", event.currentTarget));
    document.querySelector("#download-workbook")?.addEventListener("click", (event) => downloadExport("workbook.xlsx", event.currentTarget));
  }

  async function downloadExport(kind, button, runId = state.run.run_id) {
    button.disabled = true;
    try {
      const response = await fetch(`/pilot/deals/${state.deal.deal_id}/runs/${runId}/exports/${kind}`, {
        headers: { Authorization: `Bearer ${state.token}` },
      });
      if (!response.ok) {
        const body = await response.json().catch(() => ({}));
        if (response.status === 401) resetSession();
        throw new Error(body.detail || "The export could not be generated.");
      }
      const disposition = response.headers.get("Content-Disposition") || "";
      const match = disposition.match(/filename="([^"]+)"/);
      const filename = match ? match[1] : kind;
      const url = URL.createObjectURL(await response.blob());
      const link = document.createElement("a");
      link.href = url;
      link.download = filename;
      document.body.appendChild(link);
      link.click();
      link.remove();
      URL.revokeObjectURL(url);
      toast(`${filename} downloaded.`);
    } catch (failure) {
      toast(failure.message, true);
    } finally {
      button.disabled = false;
    }
  }

  async function createDeal(event) {
    event.preventDefault();
    const form = event.currentTarget;
    const error = document.querySelector("#deal-form-error");
    error.hidden = true;
    const fields = new FormData(form);
    setBusy(form, true);
    try {
      const created = await api("/pilot/deals", {
        method: "POST",
        body: JSON.stringify({
          name: fields.get("name"), target_name: fields.get("target_name"),
          buyer_name: fields.get("buyer_name") || null,
          transaction_type: fields.get("transaction_type"),
          reporting_currency: fields.get("reporting_currency"),
          as_of_date: fields.get("as_of_date"),
          workstreams: fields.get("transaction_type") === "equity_research" ? [] : ["financial", "commercial", "legal_contractual", "operational"],
          notes: fields.get("notes") || null,
        }),
      });
      state.deals.unshift(created);
      dialog.close();
      toast("Workspace created.");
      if (!state.deal) renderDeals();
    } catch (failure) {
      error.textContent = failure.message;
      error.hidden = false;
    } finally { setBusy(form, false); }
  }

  function findingList(findings) {
    if (!findings.length) return '<div class="panel"><p class="muted">No findings returned.</p></div>';
    return `<div class="finding-list">${findings.map((item) => `<details class="finding" data-severity="${escapeHtml(item.severity)}"><summary><span class="severity severity-${escapeHtml(item.severity)}">${escapeHtml(item.severity)}</span><span><h3>${escapeHtml(item.title)}</h3><p>${escapeHtml(pretty(item.workstream))} · ${escapeHtml(pretty(item.support_status))} · ${escapeHtml(pretty(item.status))} · ${escapeHtml(pretty(item.analyst_review_status))}</p></span><span>＋</span></summary><div class="evidence"><p>${escapeHtml(item.description)}</p>${item.evidence.map((evidence) => `<blockquote><strong>${escapeHtml(evidence.document_id || "Source")}</strong> · Evidence ID ${escapeHtml(evidence.evidence_id)} · ${escapeHtml(evidenceLocator(evidence))}<br>${escapeHtml(evidence.source_text || "Evidence reference retained in the workflow.")}</blockquote>`).join("")}</div></details>`).join("")}</div>`;
  }

  function evidenceLocator(evidence) {
    const parts = [];
    if (evidence.pages?.length) parts.push(`page ${evidence.pages.join(", ")}`);
    if (evidence.section) parts.push(`section ${evidence.section}`);
    if (evidence.table) parts.push(`table ${evidence.table}`);
    if (evidence.row) parts.push(`row ${evidence.row}`);
    if (evidence.column) parts.push(`column ${evidence.column}`);
    if (evidence.sheet_name) parts.push(`sheet ${evidence.sheet_name}`);
    if (evidence.cell_range) parts.push(`cells ${evidence.cell_range}`);
    if (evidence.chunk_id) parts.push(`chunk ${evidence.chunk_id}`);
    return parts.join(" · ") || "document-level reference";
  }

  function priorityFindings(findings) { return `<section class="panel"><h3>Priority findings</h3>${findingList(findings)}</section>`; }
  function progress(label, complete, detail) { return `<div class="review-row"><span><strong>${complete ? "✓" : "○"} ${escapeHtml(label)}</strong><small class="muted"> · ${escapeHtml(detail)}</small></span></div>`; }
  function stat(label, value) { return `<div class="stat"><span>${escapeHtml(label)}</span><strong>${escapeHtml(String(value))}</strong></div>`; }
  function financialValue(label, value) { return `<div class="financial-value"><span>${escapeHtml(label)}</span><strong>${escapeHtml(String(value))}</strong></div>`; }
  function money(value, financial) {
    if (value == null) return "—";
    const numericValue = Number(value);
    const displayValue = Number.isFinite(numericValue)
      ? numericValue.toLocaleString("en-GB", { maximumFractionDigits: 2 })
      : String(value);
    const prefix = financial.currency === "USD" ? "$" : `${financial.currency} `;
    return `${prefix}${displayValue}${financial.unit === "million" ? "m" : ""}`;
  }
  function reportMoney(value, financial) {
    if (value == null) return "Unknown";
    const prefix = financial.currency === "USD" ? "$" : `${financial.currency} `;
    return `${prefix}${value}${financial.unit === "million" ? "m" : ""}`;
  }
  function formatBytes(value) {
    if (value < 1024) return `${value} B`;
    if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KB`;
    return `${(value / (1024 * 1024)).toFixed(1)} MB`;
  }
  function status(value) { return `<span class="status status-${escapeHtml(value)}">${escapeHtml(pretty(value))}</span>`; }
  function empty(icon, title, copy, action, routeName) { return `<section class="panel empty-state"><div class="empty-icon">${icon}</div><h3>${escapeHtml(title)}</h3><p>${escapeHtml(copy)}</p>${action ? `<button class="button button-primary" type="button" data-action="${escapeHtml(routeName)}">${escapeHtml(action)}</button>` : ""}</section>`; }
  function loading(text) { return `<div class="panel loading"><span class="spinner" aria-hidden="true"></span>${escapeHtml(text)}</div>`; }
  function setHeading(path, title) { breadcrumb.textContent = path; pageTitle.textContent = title; }
  function bindRouteButtons() { document.querySelectorAll("[data-action]").forEach((button) => { if (button.dataset.action !== "start-run") button.addEventListener("click", () => route(button.dataset.action)); }); }
  function setBusy(form, busy) { form.querySelectorAll("button, input, select, textarea").forEach((control) => { control.disabled = busy; }); }
  function initials(name) { return name.split(/\s+/).map((part) => part[0]).join("").slice(0, 2).toUpperCase(); }
  function pretty(value) { return String(value).replaceAll("_", " ").replace(/\b\w/g, (letter) => letter.toUpperCase()); }
  function escapeHtml(value) { return String(value ?? "").replace(/[&<>'"]/g, (character) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", "'": "&#39;", '"': "&quot;" })[character]); }
  function toast(message, destructive = false) { const element = document.querySelector("#toast"); element.textContent = message; element.style.background = destructive ? "var(--red)" : "var(--ink)"; element.hidden = false; window.setTimeout(() => { element.hidden = true; }, 4000); }
})();
