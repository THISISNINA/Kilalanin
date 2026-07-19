/* ─────────────────────────────────────────────
   Kilalanin — System (Super) Admin Console
   Client-side route guard + platform control plane.
────────────────────────────────────────────── */
(() => {
  "use strict";

  const API = window.KilalaninAPI;
  const $ = (s, c = document) => c.querySelector(s);
  const LOGIN_URL = "../login_signup_page/login_signup.html";
  const DASH_URL = "../dashboard_page/dashboard.html";

  /* ── Route guard (middleware-equivalent) ──
     Redirect ANY non–System-Admin immediately, before rendering the console. */
  function guard() {
    if (!API || !API.isAuthenticated()) {
      window.location.replace(LOGIN_URL);
      return false;
    }
    if (!API.isSystemAdmin()) {
      // A Company Admin / User has no business here — send them to their app.
      window.location.replace(DASH_URL);
      return false;
    }
    return true;
  }

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  }

  function relTime(ts) {
    if (!ts) return "—";
    const d = new Date(ts.replace(" ", "T") + "Z");
    if (isNaN(d)) return esc(ts);
    const secs = Math.floor((Date.now() - d.getTime()) / 1000);
    if (secs < 60) return "just now";
    if (secs < 3600) return `${Math.floor(secs / 60)}m ago`;
    if (secs < 86400) return `${Math.floor(secs / 3600)}h ago`;
    return `${Math.floor(secs / 86400)}d ago`;
  }

  /* ── Toast ── */
  let toastTimer;
  function toast(msg, type = "default") {
    const t = $("#sa-toast");
    clearTimeout(toastTimer);
    t.textContent = msg;
    t.className = `sa-toast sa-toast--show sa-toast--${type}`;
    toastTimer = setTimeout(() => (t.className = "sa-toast"), 3400);
  }

  /* ── Modal ── */
  const modal = $("#sa-modal");
  function openModal(html) {
    $("#sa-modal-body").innerHTML = html;
    modal.hidden = false;
  }
  function closeModal() { modal.hidden = true; }
  modal.addEventListener("click", (e) => { if (e.target.dataset.close !== undefined) closeModal(); });

  /* ── Feed status badge ── */
  function feedStatusBadge(raw) {
    const status = (raw || "").toLowerCase();
    if (status === "partial") return `<span class="sa-badge sa-badge--partial">⚠️ Partial Sync</span>`;
    if (status === "error") return `<span class="sa-badge sa-badge--error">✕ Sync Error</span>`;
    if (status === "ok") return `<span class="sa-badge sa-badge--ok">✓ Synced</span>`;
    return `<span class="sa-badge sa-badge--pending">${esc(raw || "Unknown")}</span>`;
  }

  function renderFeedHealth(syncStatus) {
    const body = $("#sa-feed-body");
    const rows = syncStatus || [];
    $("#sa-feed-count").textContent = `${rows.length} source${rows.length === 1 ? "" : "s"}`;
    if (!rows.length) {
      body.innerHTML = `<tr><td colspan="4" class="sa-empty">No ingestion runs recorded yet.</td></tr>`;
      return;
    }
    body.innerHTML = rows.map((s) => `
      <tr>
        <td>${esc(s.name || s.source)}</td>
        <td>${feedStatusBadge(s.status)}</td>
        <td>${(s.records ?? 0).toLocaleString()}</td>
        <td>${relTime(s.finished_at)}</td>
      </tr>`).join("");
  }

  /* ── Metrics ── */
  async function loadMetrics() {
    try {
      const m = await API.sysMetrics();
      const p = m.platform || {};
      const ai = m.ai || {};
      const up = !!ai.local_up;
      const engineText = up
        ? `${esc(ai.local_model || "llama3.1")}`
        : "Local Rules Engine";
      const tiles = [
        { label: "Registered companies", value: p.total_companies ?? 0,
          sub: `${p.active_companies ?? 0} active · ${p.suspended_companies ?? 0} suspended` },
        { label: "Platform screenings", value: (p.total_screenings ?? 0).toLocaleString(),
          sub: "Aggregate volume, all tenants" },
        { label: "Onboarded users", value: (p.total_users ?? 0).toLocaleString(),
          sub: `${p.pending_requests ?? 0} pending request(s)` },
        { label: "Local AI engine", ai: true,
          value: `<span class="sa-dot sa-dot--${up ? "up" : "down"}"></span>${engineText}`,
          sub: up ? `Ollama online · ${esc(ai.engine || "")}` : "Ollama offline — graceful fallback active" },
      ];
      $("#sa-metrics").innerHTML = tiles.map((t) => `
        <div class="sa-tile${t.ai ? " sa-tile--ai" : ""}">
          <div class="sa-tile__label">${esc(t.label)}</div>
          <div class="sa-tile__value">${t.ai ? t.value : esc(t.value)}</div>
          <div class="sa-tile__sub">${esc(t.sub)}</div>
        </div>`).join("");
      renderFeedHealth(m.sync_status);
    } catch (err) {
      toast(err.message || "Failed to load metrics.", "error");
    }
  }

  /* ── Requests ── */
  async function loadRequests() {
    const body = $("#sa-req-body");
    try {
      const { items } = await API.sysRequests();
      const pending = items.filter((r) => r.status === "pending").length;
      $("#sa-req-count").textContent = `${pending} pending`;
      if (!items.length) {
        body.innerHTML = `<tr><td colspan="6" class="sa-empty">No access requests yet.</td></tr>`;
        return;
      }
      body.innerHTML = items.map((r) => {
        const actions = r.status === "pending"
          ? `<div class="sa-row-actions">
               <button class="sa-btn sa-btn--ok sa-btn--sm" data-approve="${r.id}">Approve &amp; Provision</button>
               <button class="sa-btn sa-btn--danger sa-btn--sm" data-reject="${r.id}">Reject</button>
             </div>`
          : `<span class="sa-badge sa-badge--${esc(r.status)}">${esc(r.status)}</span>`;
        return `<tr>
          <td>${esc(r.requested_name)}</td>
          <td><code>${esc(r.contact_email)}</code></td>
          <td>${r.requested_code ? `<code>${esc(r.requested_code)}</code>` : "—"}</td>
          <td>${relTime(r.created_at)}</td>
          <td><span class="sa-badge sa-badge--${esc(r.status)}">${esc(r.status)}</span></td>
          <td class="sa-actions-col">${actions}</td>
        </tr>`;
      }).join("");
    } catch (err) {
      body.innerHTML = `<tr><td colspan="6" class="sa-empty">${esc(err.message || "Failed to load.")}</td></tr>`;
    }
  }

  async function approve(id, btn) {
    btn.disabled = true;
    btn.textContent = "Provisioning…";
    try {
      const res = await API.sysApprove(id);
      const emailNote = res.email_sent
        ? "An invitation email was sent to the Company Admin."
        : "Email delivery isn't configured here — share the activation link below with the Company Admin.";
      openModal(`
        <div class="sa-kv"><div class="sa-kv__label">Company</div>${esc(res.company.name)} &nbsp;·&nbsp; <code>${esc(res.company.id)}</code></div>
        <div class="sa-kv"><div class="sa-kv__label">Join code</div><code>${esc(res.company.code)}</code></div>
        <div class="sa-kv"><div class="sa-kv__label">Company Admin</div><code>${esc(res.admin_email)}</code></div>
        <div class="sa-kv"><div class="sa-kv__label">Activation registration link</div>
          <div class="sa-linkbox"><code id="sa-reglink">${esc(res.registration_link)}</code>
            <button class="sa-btn sa-btn--ghost sa-btn--sm" id="sa-copy">Copy</button></div>
        </div>
        <p class="sa-note">${esc(emailNote)} The link is single-use and lets the admin set their password.</p>
      `);
      const copyBtn = $("#sa-copy");
      copyBtn && copyBtn.addEventListener("click", () => {
        navigator.clipboard?.writeText(res.registration_link).then(
          () => { copyBtn.textContent = "Copied"; },
          () => toast("Copy failed — select the link manually.", "error"));
      });
      toast("Tenant provisioned.", "success");
      await Promise.all([loadRequests(), loadCompanies(), loadMetrics()]);
    } catch (err) {
      toast(err.message || "Provisioning failed.", "error");
      btn.disabled = false;
      btn.textContent = "Approve & Provision";
    }
  }

  async function reject(id, btn) {
    btn.disabled = true;
    try {
      await API.sysReject(id);
      toast("Request rejected.");
      await Promise.all([loadRequests(), loadMetrics()]);
    } catch (err) {
      toast(err.message || "Reject failed.", "error");
      btn.disabled = false;
    }
  }

  /* ── Companies ── */
  async function loadCompanies() {
    const body = $("#sa-co-body");
    try {
      const { items } = await API.sysCompanies();
      $("#sa-co-count").textContent = `${items.length} companies`;
      if (!items.length) {
        body.innerHTML = `<tr><td colspan="6" class="sa-empty">No tenants provisioned yet.</td></tr>`;
        return;
      }
      body.innerHTML = items.map((c) => {
        const suspended = c.status === "suspended";
        const btn = suspended
          ? `<button class="sa-btn sa-btn--ok sa-btn--sm" data-toggle="${esc(c.id)}" data-to="active">Reactivate</button>`
          : `<button class="sa-btn sa-btn--danger sa-btn--sm" data-toggle="${esc(c.id)}" data-to="suspended">Suspend</button>`;
        return `<tr>
          <td>${esc(c.name)}</td>
          <td><code>${esc(c.id)}</code></td>
          <td><code>${esc(c.code)}</code></td>
          <td>${c.active_users ?? 0}</td>
          <td><span class="sa-badge sa-badge--${esc(c.status)}">${esc(c.status)}</span></td>
          <td class="sa-actions-col">${btn}</td>
        </tr>`;
      }).join("");
    } catch (err) {
      body.innerHTML = `<tr><td colspan="6" class="sa-empty">${esc(err.message || "Failed to load.")}</td></tr>`;
    }
  }

  async function toggle(id, to, btn) {
    btn.disabled = true;
    try {
      await API.sysToggleCompany(id, to);
      toast(to === "suspended" ? "Company suspended — all its users are now blocked." : "Company reactivated.",
            to === "suspended" ? "error" : "success");
      await Promise.all([loadCompanies(), loadMetrics()]);
    } catch (err) {
      toast(err.message || "Status change failed.", "error");
      btn.disabled = false;
    }
  }

  /* ── Event delegation ── */
  document.addEventListener("click", (e) => {
    const a = e.target.closest("[data-approve]");
    const r = e.target.closest("[data-reject]");
    const t = e.target.closest("[data-toggle]");
    if (a) approve(a.dataset.approve, a);
    else if (r) reject(r.dataset.reject, r);
    else if (t) toggle(t.dataset.toggle, t.dataset.to, t);
  });

  /* Bfcache guard: DOMContentLoaded/this IIFE doesn't re-run when the browser
     restores the page from back/forward cache, so re-check the route guard
     on that path too (e.g. Back right after logging out). */
  window.addEventListener("pageshow", (e) => {
    if (e.persisted) guard();
  });

  /* ── Boot ── */
  if (!guard()) return;
  const u = API.getUser();
  $("#sa-user").textContent = (u && u.email) || "system admin";
  $("#sa-shell").hidden = false;
  $("#sa-logout").addEventListener("click", async () => {
    await API.logout();
    window.location.replace(LOGIN_URL);
  });

  // Password-eye toggles are page-agnostic; this page has none, so just load data.
  loadMetrics();
  loadRequests();
  loadCompanies();
  // Light auto-refresh of the AI health tile + queue.
  setInterval(() => { loadMetrics(); loadRequests(); }, 30000);
})();
