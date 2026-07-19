/**
 * screening_individual.js
 * Handles UI behaviour for the Kilalanin Screening – Individual page.
 * Database integration is stubbed via the `db` object at the bottom.
 */

/* ─────────────────────────────────────────────
   COUNTRY LIST (ISO 3166-1 alpha-2 subset)
───────────────────────────────────────────── */
const COUNTRIES = [
  { code: "AE", name: "United Arab Emirates" },
  { code: "AF", name: "Afghanistan" },
  { code: "AL", name: "Albania" },
  { code: "DZ", name: "Algeria" },
  { code: "AR", name: "Argentina" },
  { code: "AU", name: "Australia" },
  { code: "AT", name: "Austria" },
  { code: "BD", name: "Bangladesh" },
  { code: "BE", name: "Belgium" },
  { code: "BR", name: "Brazil" },
  { code: "CA", name: "Canada" },
  { code: "CN", name: "China" },
  { code: "CO", name: "Colombia" },
  { code: "EG", name: "Egypt" },
  { code: "FR", name: "France" },
  { code: "DE", name: "Germany" },
  { code: "GH", name: "Ghana" },
  { code: "GR", name: "Greece" },
  { code: "IN", name: "India" },
  { code: "ID", name: "Indonesia" },
  { code: "IR", name: "Iran" },
  { code: "IQ", name: "Iraq" },
  { code: "IE", name: "Ireland" },
  { code: "IL", name: "Israel" },
  { code: "IT", name: "Italy" },
  { code: "JP", name: "Japan" },
  { code: "JO", name: "Jordan" },
  { code: "KE", name: "Kenya" },
  { code: "KW", name: "Kuwait" },
  { code: "LB", name: "Lebanon" },
  { code: "LY", name: "Libya" },
  { code: "MY", name: "Malaysia" },
  { code: "MX", name: "Mexico" },
  { code: "MA", name: "Morocco" },
  { code: "NL", name: "Netherlands" },
  { code: "NZ", name: "New Zealand" },
  { code: "NG", name: "Nigeria" },
  { code: "NO", name: "Norway" },
  { code: "OM", name: "Oman" },
  { code: "PK", name: "Pakistan" },
  { code: "PH", name: "Philippines" },
  { code: "PL", name: "Poland" },
  { code: "PT", name: "Portugal" },
  { code: "QA", name: "Qatar" },
  { code: "RO", name: "Romania" },
  { code: "RU", name: "Russia" },
  { code: "SA", name: "Saudi Arabia" },
  { code: "SG", name: "Singapore" },
  { code: "ZA", name: "South Africa" },
  { code: "KR", name: "South Korea" },
  { code: "ES", name: "Spain" },
  { code: "LK", name: "Sri Lanka" },
  { code: "SD", name: "Sudan" },
  { code: "SE", name: "Sweden" },
  { code: "CH", name: "Switzerland" },
  { code: "SY", name: "Syria" },
  { code: "TW", name: "Taiwan" },
  { code: "TH", name: "Thailand" },
  { code: "TN", name: "Tunisia" },
  { code: "TR", name: "Turkey" },
  { code: "UA", name: "Ukraine" },
  { code: "GB", name: "United Kingdom" },
  { code: "US", name: "United States" },
  { code: "VN", name: "Vietnam" },
  { code: "YE", name: "Yemen" },
];

/* ─────────────────────────────────────────────
   POPULATE COUNTRY SELECTS
───────────────────────────────────────────── */
function populateCountrySelects() {
  const selects = document.querySelectorAll(
    "#nationality, #countryResidence, #birthCountry",
  );
  selects.forEach((sel) => {
    COUNTRIES.forEach(({ code, name }) => {
      const opt = document.createElement("option");
      opt.value = code;
      opt.textContent = name;
      sel.appendChild(opt);
    });
  });
}

/* ─────────────────────────────────────────────
   SIDEBAR TOGGLE (mobile)
───────────────────────────────────────────── */
function initSidebar() {
  const sidebar = document.getElementById("sidebar");
  const overlay = document.getElementById("sidebarOverlay");
  const hamburger = document.getElementById("hamburger");

  function open() {
    sidebar.classList.add("open");
    overlay.classList.add("open");
  }
  function close() {
    sidebar.classList.remove("open");
    overlay.classList.remove("open");
  }

  if (hamburger) {
    hamburger.addEventListener("click", () =>
      sidebar.classList.contains("open") ? close() : open(),
    );
  }
  if (overlay) {
    overlay.addEventListener("click", close);
  }
}

/* ─────────────────────────────────────────────
   TABS
───────────────────────────────────────────── */
function initTabs() {
  const tabs = document.querySelectorAll(".tab");
  tabs.forEach((tab) => {
    tab.addEventListener("click", () => {
      tabs.forEach((t) => t.classList.remove("active"));
      tab.classList.add("active");
    });
  });
}

/* ─────────────────────────────────────────────
   WATCHLIST TAG TOGGLE
───────────────────────────────────────────── */
function initWatchlistTags() {
  const container = document.getElementById("watchlistTags");
  if (!container) return;
  container.addEventListener("click", (e) => {
    const tag = e.target.closest(".tag");
    if (!tag) return;
    tag.classList.toggle("tag--active");
  });
}

/* ─────────────────────────────────────────────
   SLIDER THRESHOLD CONTROL
───────────────────────────────────────────── */
function initSlider() {
  const slider = document.getElementById("matchThreshold");
  const valueLabel = document.getElementById("thresholdValue");

  if (!slider || !valueLabel) return;

  function updateSliderTrack() {
    const val = slider.value;
    valueLabel.textContent = `${val}%`;
    document.documentElement.style.setProperty("--slider-progress", `${val}%`);
  }

  slider.addEventListener("input", updateSliderTrack);
  updateSliderTrack(); // Initialization call
}

/* ─────────────────────────────────────────────
   FORM ACTION CONTROLS & VALIDATION
───────────────────────────────────────────── */
function initFormControls() {
  const form = document.getElementById("screeningForm");
  const clearBtn = document.getElementById("clearFormBtn");

  if (!form) return;

  // Real-time inline error clear helper
  const inputs = [
    document.getElementById("firstName"),
    document.getElementById("lastName"),
  ];
  inputs.forEach((input) => {
    if (!input) return;
    input.addEventListener("input", () => {
      if (input.value.trim() !== "") {
        input.classList.remove("error");
        const errSpan = document.getElementById(`${input.id}Err`);
        if (errSpan) errSpan.classList.remove("visible");
      }
    });
  });

  // Handle Submit Form Actions
  form.addEventListener("submit", (e) => {
    e.preventDefault();
    let isFormValid = true;

    const firstName = document.getElementById("firstName");
    const lastName = document.getElementById("lastName");

    // First Name Check
    if (!firstName.value.trim()) {
      firstName.classList.add("error");
      document.getElementById("firstNameErr").classList.add("visible");
      isFormValid = false;
    }

    // Last Name Check
    if (!lastName.value.trim()) {
      lastName.classList.add("error");
      document.getElementById("lastNameErr").classList.add("visible");
      isFormValid = false;
    }

    if (!isFormValid) return;

    // Compile Active Selected Source Badges
    const activeSources = Array.from(
      document.querySelectorAll(".tag--active"),
    ).map((tag) => tag.getAttribute("data-source"));

    // Package payload data structural object mapping properties
    const submissionData = {
      inquiryRef: document.getElementById("inquiryRef").value,
      batchId: document.getElementById("batchId").value,
      title: document.getElementById("title").value,
      firstName: firstName.value.trim(),
      lastName: lastName.value.trim(),
      fatherName: document.getElementById("fatherName").value,
      motherName: document.getElementById("motherName").value,
      nationality: document.getElementById("nationality").value,
      countryResidence: document.getElementById("countryResidence").value,
      passportNo: document.getElementById("passportNo").value,
      dateOfBirth: {
        day: document.getElementById("birthDay").value,
        month: document.getElementById("birthMonth").value,
        year: document.getElementById("birthYear").value,
      },
      birthCountry: document.getElementById("birthCountry").value,
      watchlistSources: activeSources,
      matchThreshold: document.getElementById("matchThreshold").value,
      submittedAt: new Date().toISOString(),
    };

    console.log("[Screening] Payload:", submissionData);

    // ── SEND TO BACKEND API ────────────────────
    const submitBtn = form.querySelector('button[type="submit"]');
    runScreening(submissionData, submitBtn);
  });

  // Handle Clear Button Form Cleanup Actions Reset state variables
  if (clearBtn) {
    clearBtn.addEventListener("click", () => {
      form.reset();

      // Clean visible dynamic error fields
      inputs.forEach((input) => {
        if (!input) return;
        input.classList.remove("error");
        const errSpan = document.getElementById(`${input.id}Err`);
        if (errSpan) errSpan.classList.remove("visible");
      });

      // 🌟 FIXED: Remove active status class from watchlist selector badges
      const activeTags = document.querySelectorAll(".tag--active");
      activeTags.forEach((tag) => tag.classList.remove("tag--active"));

      // Default re-initialization mapping values setup resets track
      const slider = document.getElementById("matchThreshold");
      if (slider) {
        slider.value = 80;
        document.documentElement.style.setProperty("--slider-progress", "80%");
        document.getElementById("thresholdValue").textContent = "80%";
      }
    });
  }
}

/* ─────────────────────────────────────────────
   INITIALIZE DOM CONTENT LOAD EVENT HANDLERS
───────────────────────────────────────────── */
document.addEventListener("DOMContentLoaded", () => {
  populateCountrySelects();
  initSidebar();
  initTabs();
  initWatchlistTags();
  initSlider();
  initFormControls();
});

/* ─────────────────────────────────────────────
   BACKEND INTEGRATION
   All screening data & logic live on the API. This page maps the form payload
   to the API contract, POSTs it, and renders loading / error / success states.
───────────────────────────────────────────── */

const RISK_COLORS = {
  HIGH: "#c2410c",
  MEDIUM: "#a16207",
  LOW: "#2563eb",
  CLEAR: "#15803d",
};

/** Map the UI form payload to the API's POST /v1/screen contract. */
function toApiPayload(form) {
  return {
    inquiry_ref: form.inquiryRef || null,
    batch_id: form.batchId || null,
    subject_type: "individual",
    title: form.title || null,
    first_name: form.firstName,
    last_name: form.lastName,
    father_name: form.fatherName || null,
    mother_name: form.motherName || null,
    nationality: form.nationality || null,
    country_residence: form.countryResidence || null,
    passport_no: form.passportNo || null,
    date_of_birth: {
      day: form.dateOfBirth.day || null,
      month: form.dateOfBirth.month || null,
      year: form.dateOfBirth.year || null,
    },
    birth_country: form.birthCountry || null,
    // Analyst tags are recorded, but every enabled module is screened (compliant
    // default). Sending [] lets the backend screen all modules.
    watchlist_sources: [],
    // Slider is 0-100%; API expects a 0.60-0.95 float and clamps out-of-range.
    match_threshold: Number(form.matchThreshold) / 100,
  };
}

/** Ensure a results panel exists in the DOM and return it. */
function ensureResultsPanel() {
  let panel = document.getElementById("screeningResults");
  if (panel) return panel;

  // One-time styles for the results panel (self-contained; no CSS file edits).
  const style = document.createElement("style");
  style.textContent = `
    #screeningResults{max-width:100%;margin:20px auto 60px;padding:0 4px}
    .kres-card{background:#fff;border:1px solid #e5e7eb;border-radius:14px;padding:20px 22px;box-shadow:0 1px 3px rgba(0,0,0,.05);margin-bottom:16px}
    .kres-head{display:flex;flex-wrap:wrap;align-items:center;gap:12px;justify-content:space-between}
    .kres-badge{color:#fff;font-weight:700;padding:6px 14px;border-radius:8px;font-size:14px;letter-spacing:.02em}
    .kres-meta{color:#6b7280;font-size:13px;margin-top:6px}
    .kres-score{font-size:13px;color:#374151}
    .kres-escalate{display:inline-block;background:#fef3c7;color:#92400e;border:1px solid #fde68a;border-radius:6px;padding:2px 9px;font-size:12px;font-weight:600}
    .kres-rec{background:#f8fafc;border-left:4px solid #94a3b8;padding:10px 14px;border-radius:6px;margin-top:12px;font-size:14px;color:#334155}
    .kres-hit{border:1px solid #e5e7eb;border-radius:10px;padding:14px 16px;margin-top:12px}
    .kres-hit h4{margin:0 0 4px;font-size:15px;display:flex;justify-content:space-between;gap:10px;align-items:center}
    .kres-pct{background:#111827;color:#fff;border-radius:6px;padding:2px 8px;font-size:13px;font-weight:600}
    .kres-tag{display:inline-block;background:#eef2ff;color:#3730a3;border-radius:5px;padding:1px 8px;font-size:11px;font-weight:600;margin-right:6px}
    .kres-missing{color:#b45309;font-size:12px;margin:6px 0}
    .kres-narr{font-size:13px;color:#374151;line-height:1.5;margin:6px 0 0}
    .kres-actions{display:flex;gap:10px;flex-wrap:wrap;margin-top:14px}
    .kres-btn{border:1px solid #d1d5db;background:#fff;border-radius:8px;padding:8px 14px;font-size:13px;cursor:pointer;font-weight:600;color:#374151}
    .kres-btn:hover{background:#f9fafb}
    .kres-btn--primary{background:#4f46e5;border-color:#4f46e5;color:#fff}
    .kres-btn--primary:hover{background:#4338ca}
    .kres-spinner{display:inline-block;width:16px;height:16px;border:2px solid #c7d2fe;border-top-color:#4f46e5;border-radius:50%;animation:kspin .7s linear infinite;vertical-align:middle;margin-right:8px}
    @keyframes kspin{to{transform:rotate(360deg)}}
    .kres-error{background:#fef2f2;border:1px solid #fecaca;color:#991b1b;border-radius:10px;padding:14px 16px}
  `;
  document.head.appendChild(style);

  panel = document.createElement("section");
  panel.id = "screeningResults";
  const main = document.querySelector(".main") || document.body;
  main.appendChild(panel);
  return panel;
}

function escapeHtml(s) {
  const d = document.createElement("div");
  d.textContent = s == null ? "" : String(s);
  return d.innerHTML;
}

/** Render the API screening result into the results panel. */
function renderResults(result) {
  const panel = ensureResultsPanel();
  const color = RISK_COLORS[result.risk_level] || "#334155";

  const hits = (result.matches || [])
    .map((m) => {
      const missing =
        m.missing_identifiers && m.missing_identifiers.length
          ? `<div class="kres-missing">Missing identifiers: ${m.missing_identifiers
              .join(", ")
              .replace(/_/g, " ")} — homonym risk, request before adjudicating.</div>`
          : "";
      return `
        <div class="kres-hit">
          <h4><span>${escapeHtml(m.matched_name)}</span><span class="kres-pct">${m.match_percent}%</span></h4>
          <div><span class="kres-tag">${escapeHtml(m.category)}</span>${escapeHtml(m.source)}${
        m.program ? " · " + escapeHtml(m.program) : ""
      }</div>
          ${missing}
          <p class="kres-narr">${escapeHtml(m.narrative || "")}</p>
        </div>`;
    })
    .join("");

  panel.innerHTML = `
    <div class="kres-card">
      <div class="kres-head">
        <div>
          <span class="kres-badge" style="background:${color}">${result.risk_level} · ${result.risk_score}/100</span>
          ${result.escalate ? '<span class="kres-escalate">Escalation recommended</span>' : ""}
          <div class="kres-meta">Case <strong>${escapeHtml(result.case_id)}</strong> ·
            ${result.hit_count} match${result.hit_count === 1 ? "" : "es"} ·
            threshold ${Math.round(result.threshold * 100)}% · status ${escapeHtml(result.status)}</div>
        </div>
        <div class="kres-score">${escapeHtml(result.rationale)}</div>
      </div>
      <div class="kres-rec" style="border-left-color:${color}">
        <strong>Recommendation:</strong> ${escapeHtml(result.recommendation)}
      </div>
      ${hits || '<p class="kres-meta" style="margin-top:14px">No matches above the configured threshold.</p>'}
      <div class="kres-actions">
        <button class="kres-btn kres-btn--primary" id="kresReport">Download report</button>
        <button class="kres-btn" id="kresMonitor">Add to ongoing monitoring</button>
        <button class="kres-btn" id="kresNote">Add analyst note</button>
      </div>
    </div>`;

  panel.scrollIntoView({ behavior: "smooth", block: "start" });

  document.getElementById("kresReport").onclick = () =>
    KilalaninAPI.downloadReport(result.case_id).catch((e) => alert(e.message));
  document.getElementById("kresMonitor").onclick = () => {
    const freq = prompt("Monitoring frequency (daily / weekly / monthly):", "weekly");
    if (!freq) return;
    KilalaninAPI.scheduleMonitoring({
      case_id: result.case_id,
      subject_name: result.subject_name,
      frequency: freq.toLowerCase(),
      threshold: result.threshold,
    })
      .then((r) => alert("Monitoring scheduled: " + r.monitoring_id))
      .catch((e) => alert(e.message));
  };
  document.getElementById("kresNote").onclick = () => {
    const note = prompt("Analyst note (added to the tamper-evident audit log):");
    if (!note) return;
    KilalaninAPI.addNote(result.case_id, note)
      .then(() => alert("Note recorded in audit ledger."))
      .catch((e) => alert(e.message));
  };
}

function renderLoading() {
  const panel = ensureResultsPanel();
  panel.innerHTML = `<div class="kres-card"><span class="kres-spinner"></span>Screening against sanctions, PEP, criminal, adverse-media and regulatory sources…</div>`;
}

function renderError(err) {
  const panel = ensureResultsPanel();
  const msg =
    err.status === 401
      ? "Your session has expired. Please log in again."
      : err.message || "Screening failed. Please try again.";
  panel.innerHTML = `<div class="kres-card kres-error"><strong>Screening failed.</strong> ${escapeHtml(msg)}</div>`;
}

/** Orchestrate a screening request with loading / error / success states. */
async function runScreening(formData, submitBtn) {
  if (typeof KilalaninAPI === "undefined") {
    alert("API client not loaded. Include shared/api-client.js before this script.");
    return;
  }
  if (submitBtn) {
    submitBtn.disabled = true;
    submitBtn.dataset.label = submitBtn.textContent;
    submitBtn.textContent = "Screening…";
  }
  renderLoading();
  try {
    const result = await KilalaninAPI.screen(toApiPayload(formData));
    renderResults(result);
  } catch (err) {
    console.error("[Screening] failed:", err);
    renderError(err);
  } finally {
    if (submitBtn) {
      submitBtn.disabled = false;
      submitBtn.textContent = submitBtn.dataset.label || "Run Screening";
    }
  }
}
