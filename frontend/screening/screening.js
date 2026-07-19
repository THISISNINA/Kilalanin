/**
 * screening.js — Kilalanin multi-mode Screening Workspace.
 *
 * Three modes (Individual / Corporate / Batch) share one backend API. No
 * screening data or matching logic lives here — the page collects inputs,
 * calls the API, and renders comparisons, the flagged queue, the analyst
 * workflow (disposition / escalate / whitelist) and the tamper-evident audit
 * trail returned by the backend.
 */
(function () {
  "use strict";

  const API = window.KilalaninAPI;
  const $ = (s, c = document) => c.querySelector(s);
  const $$ = (s, c = document) => [...c.querySelectorAll(s)];

  // --- Auth guard ----------------------------------------------------------
  if (!API || !API.isAuthenticated()) {
    window.location.href = "../login_signup_page/login_signup.html";
    return;
  }

  function esc(s) {
    const d = document.createElement("div");
    d.textContent = s == null ? "" : String(s);
    return d.innerHTML;
  }

  // Lightweight toast (used by inline actions).
  let toastTimer;
  function toast(msg, kind = "ok") {
    let t = document.getElementById("kToast");
    if (!t) {
      t = document.createElement("div");
      t.id = "kToast";
      t.className = "ktoast";
      document.body.appendChild(t);
    }
    t.textContent = msg;
    t.className = "ktoast show " + kind;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => (t.className = "ktoast"), 3200);
  }

  /**
   * Apply a disposition from an inline control. "Close as False Positive"
   * requires a compliance rationale. On success the change is already in the
   * backend and immediately reflected in the Management Dashboard KPIs.
   */
  async function applyDisposition(caseId, disposition, opts = {}) {
    const label = { FALSE_POSITIVE: "Close as False Positive", TRUE_MATCH: "Confirm True Match" }[disposition];
    const rationale = window.prompt(`${label}\n\nCompliance rationale (required):`, "");
    if (rationale == null) return; // cancelled
    if (rationale.trim().length < 3) return toast("A compliance rationale is required.", "err");
    try {
      await API.setDisposition(caseId, disposition, rationale.trim(), {
        matchEntityId: opts.matchEntityId || null,
        whitelist: disposition === "FALSE_POSITIVE" && !!opts.whitelist,
      });
      toast(`${label} recorded${disposition === "FALSE_POSITIVE" ? " · dashboard KPI updated" : ""}.`, "ok");
      opts.onDone && opts.onDone();
    } catch (err) {
      toast(err.message, "err");
    }
  }

  async function escalateCase(caseId, onDone) {
    const rationale = window.prompt("Escalate to Compliance Officer\n\nRationale (required):", "");
    if (rationale == null) return;
    if (rationale.trim().length < 3) return toast("A rationale is required.", "err");
    const officer = window.prompt("Route to which compliance officer? (optional)") || null;
    try {
      await API.escalate(caseId, rationale.trim(), officer);
      toast("Case escalated to Compliance Officer.", "ok");
      onDone && onDone();
    } catch (err) {
      toast(err.message, "err");
    }
  }

  function dispositionBar(caseId, entityId) {
    const eid = entityId ? ` data-eid="${esc(entityId)}"` : "";
    return `<div class="disp-inline"${eid}>
        <button class="dib dib--fp" data-act="FALSE_POSITIVE">Close as False Positive</button>
        <button class="dib dib--tm" data-act="TRUE_MATCH">Confirm True Match</button>
        <button class="dib dib--esc" data-act="ESCALATE">Escalate Case</button>
      </div>`;
  }

  function wireDispositionBars(container, caseId, onDone) {
    container.querySelectorAll(".disp-inline").forEach((bar) => {
      const eid = bar.getAttribute("data-eid") || null;
      bar.querySelectorAll("button").forEach((btn) => {
        btn.onclick = () => {
          const act = btn.dataset.act;
          if (act === "ESCALATE") return escalateCase(caseId, onDone);
          applyDisposition(caseId, act, { matchEntityId: eid, whitelist: true, onDone });
        };
      });
    });
  }

  // --- Header --------------------------------------------------------------
  const user = API.getUser();
  if (user) $("#whoami").textContent = user.name + " · " + user.role;
  $("#logoutBtn").onclick = () => {
    API.logout();
    window.location.href = "../login_signup_page/login_signup.html";
  };
  API.getSettings()
    .then((s) => {
      const pill = $("#sysStatus");
      pill.textContent = `${s.system.entity_counts.total} entities · AI ${s.system.ai_narratives}`;
      pill.classList.add("ok");
    })
    .catch(() => {
      const pill = $("#sysStatus");
      pill.textContent = "API unreachable";
      pill.classList.add("err");
    });

  // --- Tabs ----------------------------------------------------------------
  $$(".tab").forEach((tab) => {
    tab.onclick = () => {
      $$(".tab").forEach((t) => t.classList.remove("tab--active"));
      tab.classList.add("tab--active");
      $$(".mode").forEach((m) => m.classList.add("is-hidden"));
      $("#mode-" + tab.dataset.mode).classList.remove("is-hidden");
    };
  });

  // --- Threshold sliders ---------------------------------------------------
  function bindSlider(id, outId) {
    const el = $("#" + id);
    const out = $("#" + outId);
    el.oninput = () => (out.textContent = el.value + "%");
  }
  bindSlider("indThresh", "indThreshVal");
  bindSlider("corpThresh", "corpThreshVal");

  /* ======================================================================
     Side-by-side comparison rendering (shared by individual + corporate)
     ====================================================================== */

  const IDENT_LABELS = {
    date_of_birth: "Date of birth",
    nationality: "Nationality",
    passport_no: "Passport / ID",
    national_id: "National ID",
  };

  function compareRow(label, subjectVal, matchVal, state) {
    // state: 'match' | 'missing' | 'plain'
    const cls = state === "match" ? "frow--match" : state === "missing" ? "frow--missing" : "";
    return `<div class="frow ${cls}">
        <span class="frow__k">${esc(label)}</span>
        <span class="frow__v">${esc(matchVal != null && matchVal !== "" ? matchVal : subjectVal || "—")}</span>
      </div>`;
  }

  /** Build a match card with a subject-vs-watchlist comparison. */
  function renderHit(m, subject, caseId) {
    const matched = new Set(m.matched_identifiers || []);
    const missing = new Set(m.missing_identifiers || []);

    const identRows = Object.keys(IDENT_LABELS)
      .map((key) => {
        const sVal = subject[key];
        const state = matched.has(key) ? "match" : missing.has(key) ? "missing" : "plain";
        const shown = missing.has(key) ? "missing on record" : sVal || "—";
        return `<div class="frow ${state === "match" ? "frow--match" : state === "missing" ? "frow--missing" : ""}">
            <span class="frow__k">${esc(IDENT_LABELS[key])}</span>
            <span class="frow__v">${esc(state === "missing" ? shown : sVal || "—")}</span>
          </div>`;
      })
      .join("");

    return `
      <div class="hit">
        <div class="hit__bar">
          <div><span class="hit__tag">${esc(m.category)}</span><span class="hit__title">${esc(m.matched_name)}</span></div>
          <span class="hit__pct">${m.match_percent}%</span>
        </div>
        <div class="compare">
          <div class="compare__col">
            <div class="compare__h">Subject (as entered)</div>
            ${compareRow("Name", subject.name, subject.name, "plain")}
            ${identRows}
          </div>
          <div class="compare__col">
            <div class="compare__h">Watchlist match · ${esc(m.source)}</div>
            ${compareRow("Name", "", m.matched_name, "match")}
            ${compareRow("List / program", "", m.program || "—", "plain")}
            ${compareRow("Reference", "", m.listing_ref || "—", "plain")}
            ${(m.missing_identifiers || [])
              .map((k) => `<div class="frow frow--missing"><span class="frow__k">${esc(IDENT_LABELS[k] || k)}</span><span class="frow__v">missing — request to confirm</span></div>`)
              .join("")}
          </div>
        </div>
        ${m.narrative ? `<div class="narr">${esc(m.narrative)}</div>` : ""}
        ${dispositionBar(caseId, m.entity_id)}
      </div>`;
  }

  /** Multi-source lineage panel — every list each matched identity appears on. */
  function renderLineage(groups) {
    if (!groups || !groups.length) return "";
    const rows = groups
      .slice(0, 8)
      .map((g) => {
        const chips = g.sources.map((s) => `<span class="src-chip">${esc(s)}</span>`).join("");
        const multi = g.sources.length > 1 ? " lineage__row--multi" : "";
        return `<div class="lineage__row${multi}">
            <div class="lineage__name">${esc(g.name)} <span class="lineage__pct">${g.match_percent}%</span></div>
            <div class="lineage__srcs"><span class="muted">Matched Targets:</span> ${chips}</div>
          </div>`;
      })
      .join("");
    return `<div class="lineage">
        <div class="lineage__h">Source lineage — matched identities across lists (no records blended)</div>
        ${rows}</div>`;
  }

  /** Render a full screening result (subject = the entered profile). */
  function renderResult(container, result, subject) {
    const cid = result.case_id;
    const hits = (result.matches || []).map((m) => renderHit(m, subject, cid)).join("");
    const supp =
      result.suppressed > 0
        ? ` · <strong>${result.suppressed}</strong> suppressed by whitelist`
        : "";
    container.innerHTML = `
      <div class="res-head">
        <div>
          <span class="risk risk--${result.risk_level}">${result.risk_level} · ${result.risk_score}/100</span>
          ${result.escalate ? '<span class="pill-esc">Escalation recommended</span>' : ""}
        </div>
        <div class="res-actions">
          <button class="btn btn--ghost btn--sm" id="openCase">Case workspace &amp; audit</button>
          <button class="btn btn--ghost btn--sm" id="dlReport">Report</button>
        </div>
      </div>
      <div class="res-meta">Case <strong>${esc(cid)}</strong> ·
        ${result.hit_count} match${result.hit_count === 1 ? "" : "es"} ·
        threshold ${Math.round(result.threshold * 100)}% · status ${esc(result.status)}${supp}</div>
      <div class="rec-box"><strong>Recommendation:</strong> ${esc(result.recommendation)}</div>
      <div class="case-bar">
        <span class="muted">Case action:</span>
        ${dispositionBar(cid, null)}
      </div>
      ${renderLineage(result.match_groups)}
      ${hits || '<p class="muted">No matches above the configured threshold.</p>'}
      <div id="mediaSection" class="media-sec"></div>`;

    $("#openCase", container).onclick = () => openCaseDrawer(cid, subject);
    $("#dlReport", container).onclick = () => API.downloadReport(cid).catch((e) => alert(e.message));
    wireDispositionBars(container, cid);

    // Kick off the on-demand live adverse-media screen (non-blocking).
    loadMedia($("#mediaSection", container), subject.name, cid);
  }

  /** Submit + poll the async live adverse-media job; render risk cards.
   *  The live `detail` from the backend names the provider being queried
   *  (e.g. "Querying GDELT global crawler…" → "…falling back to Google News RSS…"). */
  async function loadMedia(section, name, caseId) {
    if (!section) return;
    const render = (job) => {
      const stage = (job && job.detail) || "queued";
      const badge = job && job.status === "queued" ? "queued" : "running";
      section.innerHTML = `<h3 class="section-title">Adverse media <span class="muted">· background job ${esc(badge)}</span></h3>
        <p><span class="spinner"></span><strong>${esc(stage)}</strong> <span class="muted">(“${esc(name)}”)</span></p>`;
    };
    render({ status: "queued", detail: "queued" });
    let res;
    try {
      res = await API.mediaScreen(name, caseId, { limit: 8, onProgress: render });
    } catch (err) {
      section.innerHTML = `<h3 class="section-title">Adverse media</h3><p class="muted">Media screen unavailable: ${esc(err.message)}</p>`;
      return;
    }
    const via = res.provider && res.provider.label ? ` <span class="src-chip">via ${esc(res.provider.label)}</span>` : "";
    if (!res.count) {
      section.innerHTML = `<h3 class="section-title">Adverse media${via}</h3><p class="muted">No adverse coverage found for “${esc(name)}”.</p>`;
      return;
    }
    const cards = res.articles
      .map(
        (a) => `<div class="media-card media-card--${esc(a.risk)}">
          <div class="media-card__top">
            <span class="mrisk mrisk--${esc(a.risk)}">${esc(a.risk)}</span>
            ${(a.categories || []).map((c) => `<span class="mcat">${esc(String(c).replace(/_/g, " "))}</span>`).join("")}
          </div>
          <a class="media-card__title" href="${esc(a.url)}" target="_blank" rel="noopener">${esc(a.title)}</a>
          <div class="media-card__meta">${
            a.publisher_url
              ? `<a href="${esc(a.publisher_url)}" target="_blank" rel="noopener">${esc(a.source)}</a>`
              : esc(a.source)
          }${a.published ? " · " + esc(a.published.slice(0, 16)) : ""}</div>
          <p class="media-card__sum">${esc(a.summary)}</p>
          ${dispositionBar(caseId, null)}
        </div>`
      )
      .join("");
    section.innerHTML = `<h3 class="section-title">Adverse media
        <span class="mrisk mrisk--${esc(res.overall_risk)}">${esc(res.overall_risk)}</span>
        <span class="muted">· ${res.count} live article${res.count === 1 ? "" : "s"} classified</span>${via}</h3>
      ${cards}`;
    wireDispositionBars(section, caseId);
  }

  function renderLoading(container) {
    container.innerHTML = `<p><span class="spinner"></span>Screening against sanctions, PEP, criminal, adverse-media & regulatory sources…</p>`;
  }
  function renderError(container, err) {
    const msg = err.status === 401 ? "Session expired — please log in again." : err.message;
    container.innerHTML = `<div class="error-box"><strong>Screening failed.</strong> ${esc(msg)}</div>`;
  }

  async function submitScreen(container, payload, subjectProfile, btn) {
    btn.disabled = true;
    const label = btn.textContent;
    btn.textContent = "Screening…";
    renderLoading(container);
    try {
      const result = await API.screen(payload);
      renderResult(container, result, subjectProfile);
    } catch (err) {
      renderError(container, err);
    } finally {
      btn.disabled = false;
      btn.textContent = label;
    }
  }

  // --- Individual mode -----------------------------------------------------
  $("#individualForm").onsubmit = (e) => {
    e.preventDefault();
    const f = e.target;
    const dob = f.dob.value || null;
    const payload = {
      subject_type: "individual",
      first_name: f.first_name.value.trim(),
      last_name: f.last_name.value.trim(),
      nationality: f.nationality.value.trim() || null,
      country_residence: f.country_residence.value.trim() || null,
      passport_no: f.passport_no.value.trim() || null,
      date_of_birth: dob
        ? { year: dob.slice(0, 4), month: dob.slice(5, 7), day: dob.slice(8, 10) }
        : null,
      match_threshold: Number($("#indThresh").value) / 100,
    };
    const profile = {
      name: `${payload.first_name} ${payload.last_name}`,
      date_of_birth: dob,
      nationality: payload.nationality,
      passport_no: payload.passport_no,
      national_id: null,
    };
    submitScreen($("#individualResults"), payload, profile, $("button[type=submit]", f));
  };

  // --- Corporate mode ------------------------------------------------------
  $("#corporateForm").onsubmit = (e) => {
    e.preventDefault();
    const f = e.target;
    const payload = {
      subject_type: "entity",
      full_name: f.full_name.value.trim(),
      country_registration: f.country_registration.value.trim() || null,
      registry_code: f.registry_code.value.trim() || null,
      strip_noise: $("#stripNoise").checked,
      match_threshold: Number($("#corpThresh").value) / 100,
    };
    const profile = {
      name: payload.full_name,
      nationality: payload.country_registration,
      national_id: payload.registry_code,
      date_of_birth: null,
      passport_no: null,
    };
    submitScreen($("#corporateResults"), payload, profile, $("button[type=submit]", f));
  };

  /* ======================================================================
     Batch mode
     ====================================================================== */
  const CHUNK = 25;
  let flaggedQueue = [];

  const dz = $("#dropzone");
  const fileInput = $("#fileInput");
  $("#browseBtn").onclick = () => fileInput.click();
  dz.onclick = (e) => { if (e.target === dz || e.target.closest(".dropzone__inner")) fileInput.click(); };
  ["dragover", "dragenter"].forEach((ev) =>
    dz.addEventListener(ev, (e) => { e.preventDefault(); dz.classList.add("drag"); })
  );
  ["dragleave", "drop"].forEach((ev) =>
    dz.addEventListener(ev, (e) => { e.preventDefault(); dz.classList.remove("drag"); })
  );
  dz.addEventListener("drop", (e) => {
    const file = e.dataTransfer.files[0];
    if (file) handleFile(file);
  });
  fileInput.onchange = () => fileInput.files[0] && handleFile(fileInput.files[0]);

  function parseCSV(text) {
    const lines = text.split(/\r?\n/).filter((l) => l.trim());
    if (!lines.length) return [];
    const headers = lines[0].split(",").map((h) => h.trim().toLowerCase().replace(/\s+/g, "_"));
    return lines.slice(1).map((line) => {
      const cells = line.split(",");
      const rec = {};
      headers.forEach((h, i) => (rec[h] = (cells[i] || "").trim()));
      return rec;
    });
  }

  /** Normalize a raw record (CSV/JSON) into the API ScreenIn shape. */
  function toRecord(raw) {
    const r = {};
    const g = (k) => raw[k] ?? raw[k.replace(/_/g, "")] ?? null;
    r.subject_type = (g("subject_type") || (g("full_name") ? "entity" : "individual")).toLowerCase();
    r.first_name = g("first_name");
    r.last_name = g("last_name");
    r.full_name = g("full_name") || g("name") || g("company") || null;
    r.nationality = g("nationality");
    r.country_residence = g("country_residence");
    r.country_registration = g("country_registration");
    r.registry_code = g("registry_code") || g("tax_id");
    r.passport_no = g("passport_no") || g("passport");
    const dob = g("dob") || g("date_of_birth");
    if (dob && /^\d{4}-\d{2}-\d{2}$/.test(dob))
      r.date_of_birth = { year: dob.slice(0, 4), month: dob.slice(5, 7), day: dob.slice(8, 10) };
    r.match_threshold = Number(g("threshold") || g("match_threshold") || 0.8);
    if (r.match_threshold > 1) r.match_threshold /= 100;
    // strip empty keys
    Object.keys(r).forEach((k) => (r[k] === null || r[k] === "") && delete r[k]);
    return r;
  }

  async function handleFile(file) {
    let records;
    try {
      const text = await file.text();
      const raw = file.name.endsWith(".json") ? JSON.parse(text) : parseCSV(text);
      const arr = Array.isArray(raw) ? raw : raw.records || [];
      records = arr.map(toRecord).filter((r) => r.first_name || r.last_name || r.full_name);
    } catch (err) {
      alert("Could not parse file: " + err.message);
      return;
    }
    if (!records.length) return alert("No usable records found in the file.");
    await runBatch(records);
  }

  async function runBatch(records) {
    flaggedQueue = [];
    $("#batchProgress").classList.remove("is-hidden");
    $("#batchSummary").classList.add("is-hidden");
    $("#flaggedWrap").classList.add("is-hidden");
    $("#flaggedBody").innerHTML = "";
    const total = records.length;
    let done = 0;
    const agg = { processed: 0, alerts: 0, clear: 0, escalations: 0 };

    for (let i = 0; i < total; i += CHUNK) {
      const chunk = records.slice(i, i + CHUNK);
      let resp;
      try {
        resp = await API.batchScreen(chunk);
      } catch (err) {
        alert("Batch chunk failed: " + err.message);
        break;
      }
      agg.processed += resp.summary.processed;
      agg.alerts += resp.summary.alerts;
      agg.clear += resp.summary.clear;
      agg.escalations += resp.summary.escalations;
      resp.results.filter((r) => r.flagged).forEach((r) => appendFlagged(r));
      done = Math.min(total, i + CHUNK);
      const pct = Math.round((done / total) * 100);
      $("#progressBar").style.width = pct + "%";
      $("#progressLabel").textContent = `Processed ${done} / ${total} (${pct}%)`;
    }

    $("#statProcessed").textContent = agg.processed;
    $("#statAlerts").textContent = agg.alerts;
    $("#statClear").textContent = agg.clear;
    $("#statEsc").textContent = agg.escalations;
    $("#batchSummary").classList.remove("is-hidden");
    if (flaggedQueue.length) $("#flaggedWrap").classList.remove("is-hidden");
  }

  function appendFlagged(r) {
    flaggedQueue.push(r);
    const tr = document.createElement("tr");
    tr.innerHTML = `
      <td>${esc(r.case_id)}</td>
      <td>${esc(r.subject_name)}</td>
      <td>${esc(r.subject_type)}</td>
      <td><span class="risk risk--${r.risk_level}">${r.risk_level}</span></td>
      <td>${r.hit_count}</td>
      <td><span class="status ${esc(r.status)}">${esc(r.status)}</span></td>
      <td><button class="btn btn--ghost btn--sm">Review</button></td>`;
    tr.querySelector("button").onclick = () =>
      openCaseDrawer(r.case_id, { name: r.subject_name });
    $("#flaggedBody").appendChild(tr);
  }

  $("#downloadFlagged").onclick = () => {
    if (!flaggedQueue.length) return;
    const header = "case_id,subject,type,risk_level,risk_score,hits,status\n";
    const rows = flaggedQueue
      .map((r) => [r.case_id, r.subject_name, r.subject_type, r.risk_level, r.risk_score, r.hit_count, r.status].join(","))
      .join("\n");
    const blob = new Blob([header + rows], { type: "text/csv" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = "flagged_review_queue.csv";
    a.click();
    URL.revokeObjectURL(a.href);
  };

  /* ======================================================================
     Case workspace drawer: disposition, escalate, whitelist, audit trail
     ====================================================================== */
  const drawer = $("#caseDrawer");
  const overlay = $("#drawerOverlay");
  overlay.onclick = closeDrawer;

  function closeDrawer() {
    drawer.classList.add("is-hidden");
    overlay.classList.add("is-hidden");
  }

  async function openCaseDrawer(caseId, subject) {
    drawer.classList.remove("is-hidden");
    overlay.classList.remove("is-hidden");
    drawer.innerHTML = `<button class="drawer__close">&times;</button><p><span class="spinner"></span>Loading case…</p>`;
    drawer.querySelector(".drawer__close").onclick = closeDrawer;

    let caseData, audit;
    try {
      [caseData, audit] = await Promise.all([API.getCase(caseId), API.verifyAudit()]);
    } catch (err) {
      drawer.innerHTML = `<button class="drawer__close" onclick="void 0">&times;</button><div class="error-box">${esc(err.message)}</div>`;
      drawer.querySelector(".drawer__close").onclick = closeDrawer;
      return;
    }
    const ledger = await API.listAudit(200, caseId).then((r) => r.items).catch(() => []);
    renderDrawer(caseId, caseData, subject, ledger, audit);
  }

  function renderDrawer(caseId, caseData, subject, ledger, chain) {
    const entityOptions = (caseData.matches || [])
      .map((m) => `<option value="${esc(m.entity_id)}">${esc(m.matched_name)} (${esc(m.source)})</option>`)
      .join("");

    const ledgerHtml = ledger
      .slice()
      .sort((a, b) => a.seq - b.seq)
      .map(
        (e) => `<li>
          <div class="ledger__act">${esc(e.action)}</div>
          <div class="ledger__meta">seq ${e.seq} · ${esc(e.actor)} · ${esc(e.recorded_at.slice(0, 19))}</div>
          <div class="ledger__hash">${esc(e.entry_hash)}</div>
        </li>`
      )
      .join("");

    drawer.innerHTML = `
      <button class="drawer__close">&times;</button>
      <h2 style="margin:0 0 4px">${esc(caseData.subject_name)}</h2>
      <div class="muted">Case ${esc(caseId)} ·
        <span class="risk risk--${caseData.risk_level}">${caseData.risk_level} ${caseData.risk_score}/100</span> ·
        status <span class="status ${esc(caseData.status)}">${esc(caseData.status)}</span></div>

      <h3 class="section-title">Alert disposition & routing</h3>
      <div class="disp-btns">
        <button class="disp-btn" data-d="FALSE_POSITIVE">False Positive</button>
        <button class="disp-btn" data-d="POTENTIAL_MATCH">Potential Match</button>
        <button class="disp-btn" data-d="TRUE_MATCH">True Match</button>
      </div>
      ${entityOptions ? `<label class="field">Applies to match
        <select id="dispEntity"><option value="">Whole case</option>${entityOptions}</select></label>` : ""}
      <textarea id="dispNote" placeholder="Compliance justification (required)…"></textarea>
      <label class="toggle" style="margin-top:10px">
        <input type="checkbox" id="wlToggle" />
        <span>Good-Guy whitelist — permanently suppress future alerts for this subject</span>
      </label>
      <div class="res-actions">
        <button class="btn btn--primary" id="saveDisp" style="width:auto">Save disposition</button>
        <button class="btn btn--ghost btn--sm" id="escBtn">Escalate to Compliance Officer</button>
      </div>
      <div id="dispMsg" class="muted" style="margin-top:8px"></div>

      <h3 class="section-title">Audit trail
        <span class="${chain.valid ? "chain-ok" : "chain-bad"}">
          ${chain.valid ? "✓ SHA-256 chain verified" : "✗ integrity broken at seq " + chain.broken_at}
        </span>
      </h3>
      <ul class="ledger">${ledgerHtml || '<li class="muted">No audit entries yet.</li>'}</ul>`;

    drawer.querySelector(".drawer__close").onclick = closeDrawer;

    let selected = null;
    $$(".disp-btn", drawer).forEach((b) => {
      b.onclick = () => {
        $$(".disp-btn", drawer).forEach((x) => x.classList.remove("sel"));
        b.classList.add("sel");
        selected = b.dataset.d;
      };
    });

    $("#saveDisp", drawer).onclick = async () => {
      const note = $("#dispNote", drawer).value.trim();
      if (!selected) return ($("#dispMsg", drawer).textContent = "Pick a disposition first.");
      if (note.length < 3) return ($("#dispMsg", drawer).textContent = "Justification is required.");
      const entitySel = $("#dispEntity", drawer);
      try {
        await API.setDisposition(caseId, selected, note, {
          matchEntityId: entitySel ? entitySel.value || null : null,
          whitelist: $("#wlToggle", drawer).checked,
        });
        $("#dispMsg", drawer).textContent = "Saved. Refreshing audit trail…";
        openCaseDrawer(caseId, subject);
      } catch (err) {
        $("#dispMsg", drawer).textContent = err.message;
      }
    };

    $("#escBtn", drawer).onclick = async () => {
      const note = $("#dispNote", drawer).value.trim() || "Escalated for compliance review.";
      const officer = prompt("Route to which compliance officer? (optional)") || null;
      try {
        await API.escalate(caseId, note, officer);
        openCaseDrawer(caseId, subject);
      } catch (err) {
        $("#dispMsg", drawer).textContent = err.message;
      }
    };
  }
})();
