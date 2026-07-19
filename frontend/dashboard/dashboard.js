/**
 * dashboard.js — Kilalanin Compliance Management Dashboard.
 *
 * Pulls KPIs from GET /v1/analytics with a Day/Month/Year/All-time filter and
 * renders KPI cards, a risk distribution, and system-health (last successful
 * daily sync + local entity-cache size + per-source status). All numbers come
 * from the backend; the frontend stores nothing.
 */
(function () {
  "use strict";
  const API = window.KilalaninAPI;
  const $ = (s) => document.querySelector(s);

  if (!API || !API.isAuthenticated()) {
    window.location.href = "../login_signup_page/login_signup.html";
    return;
  }
  const user = API.getUser();
  if (user) $("#whoami").textContent = user.name + " · " + user.role;
  $("#logoutBtn").onclick = () => { API.logout(); window.location.href = "../login_signup_page/login_signup.html"; };

  function esc(s) { const d = document.createElement("div"); d.textContent = s == null ? "" : String(s); return d.innerHTML; }
  function fmt(n) { return (n == null ? 0 : n).toLocaleString(); }
  function ago(iso) {
    if (!iso) return "never";
    const d = new Date(iso), diff = (Date.now() - d.getTime()) / 3600000;
    const rel = diff < 1 ? Math.round(diff * 60) + "m ago" : diff < 48 ? Math.round(diff) + "h ago" : Math.round(diff / 24) + "d ago";
    return d.toLocaleString() + " (" + rel + ")";
  }

  let period = "month";

  async function load() {
    $("#kpiError").classList.add("is-hidden");
    let data;
    try {
      data = await API.getAnalytics(period);
    } catch (err) {
      const box = $("#kpiError");
      box.textContent = err.status === 401 ? "Session expired — please log in again." : "Could not load analytics: " + err.message;
      box.classList.remove("is-hidden");
      return;
    }
    render(data);
  }

  function render(data) {
    const m = data.metrics, sh = data.system_health;

    $("#kpiTotal").textContent = fmt(m.total_screenings);
    $("#kpiTotalSub").textContent = `${fmt(m.by_mode.individual)} individual · ${fmt(m.by_mode.corporate)} corporate · ${fmt(m.by_mode.batch)} batch`;
    $("#kpiRate").textContent = m.alert_rate + "%";
    $("#kpiRateSub").textContent = `${fmt(m.alerts)} of ${fmt(m.total_screenings)} triggered a match`;
    $("#kpiFP").textContent = fmt(m.false_positives_closed);
    $("#kpiEsc").textContent = fmt(m.escalated);
    $("#kpiEscSub").textContent = `${fmt(m.true_matches)} confirmed true matches · routed to Compliance Officer`;

    // Risk distribution bars
    const order = ["HIGH", "MEDIUM", "LOW", "CLEAR"];
    const dist = m.risk_distribution || {};
    const max = Math.max(1, ...order.map((k) => dist[k] || 0));
    $("#riskBars").innerHTML =
      order
        .map((k) => {
          const n = dist[k] || 0;
          return `<div class="rb"><span>${k}</span>
            <span class="rb__track"><span class="rb__fill ${k}" style="width:${(n / max) * 100}%"></span></span>
            <span class="rb__n">${fmt(n)}</span></div>`;
        })
        .join("") || '<p class="muted">No screenings in this window.</p>';

    // System health
    $("#hSync").textContent = ago(sh.last_successful_sync);
    $("#hCache").textContent = fmt(sh.entity_cache_size) + " entities";
    const pill = $("#hPill");
    const stale = !sh.last_successful_sync || (Date.now() - new Date(sh.last_successful_sync).getTime()) > 26 * 3600000;
    if (!sh.last_successful_sync) { pill.textContent = "No sync recorded — using seed/existing cache"; pill.className = "health__pill warn"; }
    else if (stale) { pill.textContent = "Last sync > 24h ago — check ingestion worker"; pill.className = "health__pill warn"; }
    else { pill.textContent = "Daily sync healthy"; pill.className = "health__pill ok"; }

    const rows = (sh.sources || [])
      .map((s) => {
        const cls = s.status === "ok" ? "s-ok" : s.status === "partial" ? "s-partial" : "s-err";
        return `<tr><td>${esc(s.source)}</td><td class="${cls}">${esc(s.status)}</td>
          <td>${fmt(s.records)}</td><td class="muted">${esc((s.finished_at || "").slice(0, 19))}</td></tr>`;
      })
      .join("");
    $("#sourceRows").innerHTML = rows || '<tr><td colspan="4" class="muted">No ingestion runs yet — run the daily worker or bootstrap.</td></tr>';
  }

  // Period filter
  document.querySelectorAll("#periodFilter button").forEach((b) => {
    b.onclick = () => {
      document.querySelectorAll("#periodFilter button").forEach((x) => x.classList.remove("active"));
      b.classList.add("active");
      period = b.dataset.period;
      load();
    };
  });

  load();
})();
